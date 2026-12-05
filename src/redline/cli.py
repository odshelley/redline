"""The ``redline`` command."""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import webbrowser
from datetime import date
from pathlib import Path

import click
import httpx

from . import applying, build, export as export_mod, pending as pending_mod, store as store_mod
from .importer import load_changes
from .model import LIVE, Scope
from .store import ReviewStore, now_iso, read_text
from .textops import ScopeError, apply_changes

DEFAULT_PORT = 18700


def default_port() -> int:
    return int(os.environ.get("REDLINE_PORT") or DEFAULT_PORT)


# -- the server ---------------------------------------------------------------
def probe(port: int) -> bool:
    """Is a Redline server answering on this port?"""
    try:
        return httpx.get(f"http://127.0.0.1:{port}/api/reviews", timeout=1.0).status_code == 200
    except httpx.HTTPError:
        return False


def running_port() -> int | None:
    try:
        info = json.loads((store_mod.home() / "server.json").read_text())
    except (OSError, ValueError):
        return None
    port = int(info.get("port", 0))
    return port if port and probe(port) else None


def start_server(port: int) -> int:
    """Start ``redline serve`` detached and wait until it answers."""
    home = store_mod.home()
    home.mkdir(parents=True, exist_ok=True)
    log = open(home / "server.log", "ab")
    subprocess.Popen(
        [sys.executable, "-m", "redline.cli", "serve", "--port", str(port)],
        stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True,
    )
    for _ in range(100):
        if probe(port):
            return port
        time.sleep(0.15)
    raise click.ClickException(f"the server did not start; see {home / 'server.log'}")


def _app_browser() -> list[str] | None:
    """A Chromium-family browser that can open a page as its own window (``--app``), if one is installed."""
    if os.environ.get("REDLINE_BROWSER"):
        return [os.environ["REDLINE_BROWSER"]]
    if sys.platform == "darwin":
        for name in ("Google Chrome", "Chromium", "Microsoft Edge", "Brave Browser"):
            if Path(f"/Applications/{name}.app").exists():
                return ["open", "-na", name, "--args"]
        return None
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge", "brave-browser", "chrome", "msedge"):
        found = shutil.which(name)
        if found:
            return [found]
    return None


def launch(url: str) -> None:
    """Open the app in its own window when a Chromium-family browser is installed, else in the default browser."""
    browser = _app_browser()
    if browser:
        try:
            subprocess.Popen([*browser, f"--app={url}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return
        except OSError:
            pass
    webbrowser.open(url)


def _api(port: int, method: str, path: str, **kwargs):
    response = httpx.request(method, f"http://127.0.0.1:{port}{path}", timeout=900.0, **kwargs)
    if response.status_code >= 400:
        raise click.ClickException(f"{response.status_code}: {response.text}")
    return response.json()


# -- helpers --------------------------------------------------------------------
def _store(key: str) -> ReviewStore:
    reg = store_mod.registry()
    if key not in reg:
        known = ", ".join(reg) or "none"
        raise click.ClickException(f"no review called {key!r}. Known reviews: {known}")
    return ReviewStore(Path(reg[key]))


from contextlib import contextmanager


@contextmanager
def _alone():
    """Write review state directly only when no server holds the writer lock."""
    try:
        with store_mod.server_lock():
            yield
    except store_mod.ServerRunning:
        raise click.ClickException("a Redline server is running but did not answer. Try again, or run `redline stop` first.") from None


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "review"


def _open(key: str | None) -> None:
    port = running_port() or start_server(default_port())
    launch(f"http://127.0.0.1:{port}/#/" + (f"review/{key}" if key else ""))


def _server() -> int:
    return running_port() or start_server(default_port())


def _read(path: str) -> str:
    """Text from a file, or from standard input for ``-`` (use a quoted heredoc: no shell expansion)."""
    return sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")


# -- commands -------------------------------------------------------------------
#: Should a Claude run started by Redline itself ever reach this command (it has no shell, so it
#: should not), it may only read. It may never apply or withdraw changes, create, forget or rebuild
#: reviews, or manage the server.
UNATTENDED_MAY = {"text", "pending", "status", "export", "list"}


@click.group()
@click.pass_context
def main(ctx) -> None:
    """Review proposed changes to a document inside the typeset document."""
    if os.environ.get("REDLINE_UNATTENDED") and ctx.invoked_subcommand not in UNATTENDED_MAY:
        raise click.ClickException(
            f"`redline {ctx.invoked_subcommand}` is not available to an unattended run. "
            "Changes are applied only by the user, in the app or in a session he is in.")


@main.command()
@click.argument("main_file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--changes", "changes_file", type=click.Path(exists=True, dir_okay=False, path_type=Path), help="JSON list of changes, or a .py file defining CHANGES.")
@click.option("--id", "review_id", help="Folder name of the review. Default: today's date and the title.")
@click.option("--title")
@click.option("--scope-start", help="Edits are matched only between this text ...")
@click.option("--scope-end", help="... and this text.")
@click.option("--no-open", is_flag=True, help="Do not open the app.")
def new(main_file, changes_file, review_id, title, scope_start, scope_end, no_open):
    """Create a review of MAIN_FILE. With no --changes, a review for reading and commenting."""
    title = title or f"{main_file.stem} review"
    review_id = review_id or f"{date.today():%Y-%m-%d}-{_slug(title)}"
    if bool(scope_start) != bool(scope_end):
        raise click.ClickException("give both --scope-start and --scope-end, or neither")
    scope = Scope(scope_start, scope_end) if scope_start else None
    changes = load_changes(changes_file) if changes_file else []
    try:
        apply_changes(read_text(main_file), [], scope)
    except ScopeError:
        raise click.ClickException("the scope markers were not found in the source") from None
    try:
        store = ReviewStore.create(main_file, review_id, title, changes, scope)
    except FileExistsError as exc:
        raise click.ClickException(str(exc)) from None
    key = store_mod.register(store.folder)
    if not no_open:
        _open(key)
    click.echo(key)


@main.command("list")
def list_():
    """List known reviews."""
    for key, folder in store_mod.registry().items():
        s = ReviewStore(Path(folder))
        undecided = sum(1 for c in s.changes if c.status == "proposed")
        click.echo(f"{key}\t{s.review.title}\t{undecided} of {len(s.changes)} undecided")


@main.command()
@click.argument("key")
def status(key):
    """Counts, conflicts and build state of a review."""
    s = _store(key)
    click.echo(f"{s.review.title}  ({s.main})")
    for name in ("proposed", "approved", "rejected", "applied", "superseded"):
        click.echo(f"{name} {sum(1 for c in s.changes if c.status == name)}")
    for c in s.changes:
        if c.conflict:
            click.echo(f"conflict {c.id}: {c.conflict}")
    click.echo(f"build {build.load_state(s).status}")


@main.command()
@click.argument("key")
@click.option("--at", "at", help="Stop before this change: the text its edits must match.")
def text(key, at):
    """Print the source with the live changes applied."""
    s = _store(key)
    live = [c for c in s.changes if c.status in LIVE]
    if at:
        ids = [c.id for c in s.changes]
        if at not in ids:
            raise click.ClickException(f"no change called {at!r}")
        before = set(ids[: ids.index(at)])
        live = [c for c in live if c.id in before]
    click.echo(apply_changes(s.base_text(), live, s.review.scope).text, nl=False)


@main.command("build")
@click.argument("key")
def build_(key):
    """Rebuild the three views now."""
    s = _store(key)
    port = running_port()
    if port:
        _api(port, "POST", f"/api/reviews/{key}/build")
        click.echo("build requested")
        return
    with _alone():
        state = build.build_review(s, force=True)
    click.echo(f"build {state.status}" + (f"\n{state.error}" if state.error else ""))


@main.command()
@click.argument("key")
@click.option("--yes", is_flag=True, help="Do not ask for confirmation.")
def apply(key, yes):
    """Apply the approved changes to the official source."""
    s = _store(key)
    port = running_port()
    preview = _api(port, "GET", f"/api/reviews/{key}/apply/preview") if port else applying.preview_apply(s).__dict__
    blocked = [b if isinstance(b, dict) else b.__dict__ for b in preview["blocked"]]
    if preview["drift"]:
        raise click.ClickException(applying.DRIFT)
    for b in blocked:
        depends = f"; depends on {', '.join(b['depends_on'])}" if b["depends_on"] else ""
        click.echo(f"held back: {b['id']} ({b['reason']}{depends})")
    ids = preview["applicable"]
    if not ids:
        click.echo("Nothing is approved and applicable, so there is nothing to apply.")
        return
    click.echo(f"to apply: {', '.join(ids)}")
    if not yes:
        click.confirm(f"Apply {len(ids)} change(s) to {s.main}?", abort=True)
    if port:
        outcome = _api(port, "POST", f"/api/reviews/{key}/apply", json={"ids": ids})
    else:
        with _alone():
            outcome = applying.apply_approved(s, ids).__dict__
    if not outcome["ok"]:
        raise click.ClickException(outcome["error"])
    click.echo(f"applied {', '.join(outcome['applied'])}; backup at {outcome['backup']}")


@main.command()
@click.option("--port", default=None, type=int, help="Default 18700, or $REDLINE_PORT.")
def serve(port):
    """Run the server in the foreground."""
    import uvicorn

    from .responder import AutoAnswer
    from .server import create_app
    from .service import Service

    port = port or default_port()
    info = store_mod.home() / "server.json"

    def forget_me():
        try:
            if json.loads(info.read_text()).get("pid") == os.getpid():
                info.unlink()
        except (OSError, ValueError):
            pass

    try:
        with store_mod.server_lock():
            info.write_text(json.dumps({"pid": os.getpid(), "port": port}))
            try:
                # Open pages hold an event stream that never ends; do not wait for them on shutdown.
                service = Service()
                # Comments made while no Claude session listens are answered by a Claude run
                # that Redline starts itself, if the user has that switched on.
                service.auto = AutoAnswer(service)
                service.auto.start()
                uvicorn.run(create_app(service, on_shutdown=forget_me), host="127.0.0.1", port=port, log_level="info", access_log=True, timeout_graceful_shutdown=2)
            finally:
                forget_me()
    except store_mod.ServerRunning:
        raise click.ClickException("a Redline server is already running") from None


@main.command("open")
@click.argument("key", required=False)
def open_(key):
    """Open the app, on a review if one is named. Starts the server if needed."""
    if key:
        _store(key)
    _open(key)


@main.command()
@click.argument("key")
def pending(key):
    """Print everything in this review that is waiting for Claude."""
    s = _store(key)
    found = pending_mod.items(s, build.load_state(s), key)
    if not found:
        click.echo("nothing waiting")
    for item in found:
        click.echo(item["text"])


@main.command()
@click.argument("key")
@click.option("--once", is_flag=True, help="Return after the first item or items instead of listening on.")
def wait(key, once):
    """Listen for comments and other things that need Claude, printing each one once.

    Made to run under the Monitor tool. Prints whatever is already waiting when it starts.
    """
    _store(key)
    known: list[str] = []
    since = now_iso()
    failures = 0
    while True:
        try:
            port = _server()
            answer = _api(port, "POST", f"/api/reviews/{key}/wait", json={"known": known, "timeout": 25, "since": since})
        except (click.ClickException, httpx.HTTPError) as exc:
            if str(getattr(exc, "message", exc)).startswith("404"):
                click.echo(f"redline wait: the review {key} no longer exists on the server. Stopping.")
                sys.exit(1)
            failures += 1
            if failures == 5:  # say it once, on standard output, so whoever is watching knows
                click.echo("redline wait: the Redline server is not answering. Still trying every 2 seconds; comments made meanwhile are saved by the app.")
                sys.stdout.flush()
            time.sleep(2)  # the server is restarting; keep trying
            continue
        failures = 0
        for item in answer["items"]:
            click.echo(item["text"])
            known.append(item["token"])
        sys.stdout.flush()
        if once and answer["items"]:
            return


@main.command()
@click.argument("key")
@click.argument("thread")
@click.option("--answers", required=True, help="Id of the last message you have read in the thread (shown in the block, for example m3). A newer comment then stays waiting.")
@click.option("--file", "file_", help="Markdown with LaTeX. Use - for standard input with a quoted heredoc.")
@click.option("--text", "text_", help="Short plain text only: the shell expands $ and backticks inside double quotes.")
@click.option("--resolve", is_flag=True, help="Close the thread with this reply.")
def reply(key, thread, answers, file_, text_, resolve):
    """Claude's reply in a thread (for example c:F3)."""
    if bool(file_) == bool(text_):
        raise click.ClickException("give the reply with --file (a path, or - for standard input) or with --text")
    body = (_read(file_) if file_ else text_).strip()
    answer = _api(_server(), "POST", f"/api/reviews/{key}/threads/{thread}/messages", json={"author": "claude", "text": body, "resolve": resolve, "answers": answers})
    if answer.get("waiting") == "claude":
        click.echo("replied. A newer comment arrived in this thread and is still waiting: run `redline pending` to read it.")
    else:
        click.echo("replied")


@main.command()
@click.argument("key")
@click.argument("change")
@click.option("--file", "file_", required=True, help='JSON: a list of edits, or {"edits": [...], "why": "...", "note": "..."}. Use - for standard input.')
@click.option("--why", help="New reason, if the reason changed.")
@click.option("--note", help="What to tell the user in the thread. Prefer the \"note\" key in the file: the shell expands $ here.")
@click.option("--answers", help="Id of the user's message this revision answers. With it, the note counts as the answer.")
def revise(key, change, file_, why, note, answers):
    """A new version of a change. Its edits must match the text shown by `redline text KEY --at CHANGE`."""
    data = json.loads(_read(file_))
    edits = data["edits"] if isinstance(data, dict) else data
    if isinstance(data, dict):
        why, note = why or data.get("why"), note or data.get("note")
    answer = _api(_server(), "POST", f"/api/reviews/{key}/changes/{change}/revise", json={"edits": edits, "why": why, "note": note, "answers": answers})
    click.echo(f"{change} is now version {answer.get('version')}")


@main.command()
@click.argument("key")
@click.option("--file", "file_", required=True, help='JSON: one change (id, kind, where, why, edits, and optionally "note"). Use - for standard input.')
@click.option("--before", help="Place it before this change.")
@click.option("--after", help="Place it after this change.")
@click.option("--note", help="What to tell the user in the new change's thread. Prefer the \"note\" key in the file.")
def propose(key, file_, before, after, note):
    """Add a change. By default it goes last, so its edits match the text of `redline text KEY`."""
    change = json.loads(_read(file_))
    note = note or change.pop("note", None)
    answer = _api(_server(), "POST", f"/api/reviews/{key}/changes", json={"change": change, "before": before, "after": after, "note": note})
    click.echo(f"proposed {answer.get('id')}")


@main.command()
@click.argument("key")
@click.argument("change")
@click.option("--note", help="What to tell the user in the thread.")
def withdraw(key, change, note):
    """Take back one of the proposed changes (it is no longer shown or applied)."""
    _api(_server(), "POST", f"/api/reviews/{key}/changes/{change}/withdraw", json={"note": note})
    click.echo(f"withdrew {change}")


@main.command()
@click.argument("key")
def export(key):
    """A Markdown record of the review: changes, decisions, threads."""
    click.echo(export_mod.markdown(_store(key)), nl=False)


@main.command()
@click.argument("key")
def forget(key):
    """Remove a review from the list. Its folder is left alone."""
    click.echo("forgotten" if store_mod.unregister(key) else f"no review called {key!r}")


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


@main.command()
def stop():
    """Stop the background server and wait until it has gone."""
    info = store_mod.home() / "server.json"
    try:
        pid = int(json.loads(info.read_text())["pid"])
    except (OSError, ValueError, KeyError):
        click.echo("no server running")
        return
    command = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True).stdout
    if "redline" not in command:  # a stale record: that pid is gone or belongs to something else
        info.unlink(missing_ok=True)
        click.echo("no server running")
        return
    os.kill(pid, signal.SIGTERM)
    for _ in range(60):
        if not _alive(pid):
            break
        time.sleep(0.1)
    else:
        os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
        for _ in range(30):
            if not _alive(pid):
                break
            time.sleep(0.1)
    info.unlink(missing_ok=True)
    click.echo("stopped")


if __name__ == "__main__":
    main()
