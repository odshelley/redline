"""HTTP API and static files. The server is the only writer of review state."""
from __future__ import annotations

import functools
import json
import queue
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Iterator
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel

from . import appconfig, equations, latex, macros, passages, projects, store as store_mod
from .store import ReviewStore
from .regions import merge_boxes
from .store import read_text
from .service import Conflict, NotFound, Refused, Service

WEB = Path(__file__).parent / "web"
NO_STORE = {"Cache-Control": "no-store"}
VIEWS = ("original", "changes", "proposed")
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


class Decision(BaseModel):
    status: str
    version: int | None = None


class ApplyRequest(BaseModel):
    ids: list[str]


class Comment(BaseModel):
    change: str | None = None
    passage: dict | None = None
    text: str
    note: bool = False


class NoteText(BaseModel):
    text: str


class Post(BaseModel):
    author: str
    text: str
    resolve: bool = False
    answers: str | None = None
    note: bool = False


class Note(BaseModel):
    note: str | None = None


class Resolve(BaseModel):
    resolved: bool = True


class Revision(BaseModel):
    edits: list[dict]
    why: str | None = None
    note: str | None = None
    answers: str | None = None


class Proposal(BaseModel):
    change: dict
    before: str | None = None
    after: str | None = None
    note: str | None = None


class OpenPaper(BaseModel):
    path: str


class Settings(BaseModel):
    auto_answer: bool


class ClientLog(BaseModel):
    message: str = ""
    where: str = ""
    agent: str = ""


class Wait(BaseModel):
    known: list[str] = []
    timeout: float = 25.0
    since: str | None = None


def event_stream(service: Service, heartbeat: float = 15.0) -> Iterator[str]:
    """Server-sent events: one ``data:`` line per event, a comment line when idle."""
    q = service.subscribe()
    try:
        yield ": connected\n\n"
        while True:
            try:
                event = q.get(timeout=heartbeat)
            except queue.Empty:
                yield ": idle\n\n"
                continue
            yield f"data: {json.dumps(event)}\n\n"
    finally:
        service.unsubscribe(q)


@functools.lru_cache(maxsize=512)
def _equation_box(pdf: str, tex: str, mtime_ns: int, size: int, label: str) -> dict | None:
    """Cached per build: the PDF's time and size are part of the key."""
    box = equations.equation_box(Path(pdf), Path(tex), label)
    return box.to_dict() if box else None


def create_app(service: Service, on_shutdown=None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app):
        yield
        if on_shutdown:
            on_shutdown()

    app = FastAPI(title="Redline", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    @app.middleware("http")
    async def local_only(request, call_next):
        # The server is for this machine only. A web page elsewhere must not reach it
        # by pointing its own name at this port, or by posting a form to it.
        if request.url.hostname not in LOCAL_HOSTS:
            return JSONResponse({"detail": "this server only answers to 127.0.0.1 or localhost"}, status_code=400)
        origin = request.headers.get("origin")
        if request.method not in ("GET", "HEAD") and origin and urlparse(origin).hostname not in LOCAL_HOSTS:
            return JSONResponse({"detail": "requests from other sites are refused"}, status_code=403)
        return await call_next(request)

    @app.exception_handler(Conflict)
    def _conflict(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(NotFound)
    def _not_found(request, exc):
        return JSONResponse({"detail": f"not found: {exc.args[0]}"}, status_code=404)

    @app.get("/api/reviews")
    def reviews():
        out = []
        for key in service.keys():
            try:
                out.append(service.summary(key))
            except Exception as exc:  # one unreadable review must not hide the others
                out.append({"key": key, "title": key, "error": str(exc)})
        return out

    @app.get("/api/reviews/{key}")
    def review(key: str):
        return service.detail(key)

    @app.post("/api/reviews/{key}/changes/{cid}/decision")
    def decide(key: str, cid: str, body: Decision):
        if body.status not in ("proposed", "approved", "rejected"):
            raise HTTPException(422, "status must be proposed, approved or rejected")
        try:
            return service.decide(key, cid, body.status, body.version)
        except Refused as exc:
            raise HTTPException(409, str(exc)) from None

    def guarded(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Refused as exc:
            raise HTTPException(422, str(exc)) from None

    @app.post("/api/reviews/{key}/threads")
    def comment(key: str, body: Comment):
        if body.passage is not None:
            return guarded(service.comment_passage, key, body.passage, body.text, body.note)
        if body.change is None:
            raise HTTPException(422, "a comment needs a change or a passage")
        return guarded(service.comment, key, body.change, body.text, body.note)

    @app.post("/api/reviews/{key}/threads/{tid}/messages")
    def post_message(key: str, tid: str, body: Post):
        return guarded(service.reply, key, tid, body.text, body.resolve, body.author, body.answers, body.note)

    @app.put("/api/reviews/{key}/threads/{tid}/messages/{mid}")
    def edit_note(key: str, tid: str, mid: str, body: NoteText):
        return guarded(service.edit_note, key, tid, mid, body.text)

    @app.delete("/api/reviews/{key}/threads/{tid}/messages/{mid}")
    def delete_message(key: str, tid: str, mid: str):
        return service.delete_message(key, tid, mid)

    @app.post("/api/reviews/{key}/threads/{tid}/messages/{mid}/keep")
    def keep_as_note(key: str, tid: str, mid: str):
        return service.keep_as_note(key, tid, mid)

    @app.post("/api/reviews/{key}/threads/{tid}/seen")
    def seen(key: str, tid: str):
        return service.seen(key, tid)

    @app.post("/api/reviews/{key}/threads/{tid}/resolve")
    def resolve(key: str, tid: str, body: Resolve):
        return service.resolve(key, tid, body.resolved)

    @app.post("/api/reviews/{key}/changes/{cid}/revise")
    def revise(key: str, cid: str, body: Revision):
        return guarded(service.revise, key, cid, body.edits, body.why, body.note, body.answers)

    @app.post("/api/reviews/{key}/changes/{cid}/withdraw")
    def withdraw(key: str, cid: str, body: Note | None = None):
        return service.withdraw(key, cid, body.note if body else None)

    @app.post("/api/reviews/{key}/changes")
    def propose(key: str, body: Proposal):
        return service.propose(key, body.change, body.before, body.after, body.note)

    @app.get("/api/reviews/{key}/pending")
    def pending(key: str):
        return {"items": service.pending(key)}

    @app.post("/api/reviews/{key}/wait")
    def wait(key: str, body: Wait):
        return {"items": service.wait(key, set(body.known), min(max(body.timeout, 0.0), 60.0), body.since)}

    @app.post("/api/reviews/{key}/build", status_code=202)
    def rebuild(key: str):
        service.store(key)
        service.request_build(key, force=True)
        return {"ok": True}

    @app.post("/api/reviews/{key}/rebase", status_code=202)
    def rebase(key: str):
        service.rebase(key)
        return {"ok": True}

    @app.get("/api/reviews/{key}/apply/preview")
    def apply_preview(key: str):
        return service.preview_apply(key)

    @app.post("/api/reviews/{key}/apply")
    def apply(key: str, body: ApplyRequest):
        return service.apply(key, body.ids)

    @app.get("/api/reviews/{key}/pdf/{view}")
    def pdf(key: str, view: str):
        path = service.pdf_path(key, view) if view in VIEWS else None
        if path is None:
            raise HTTPException(404, "no PDF for this view yet")
        return FileResponse(path, media_type="application/pdf", headers=NO_STORE)

    @app.get("/api/reviews/{key}/macros")
    def paper_macros(key: str):
        s = service.store(key)
        return macros.for_paper(s.base_text(), s.project_dir)

    def _view_files(key: str, view: str):
        found = passages.view_source(service.store(key), view) if view in VIEWS else None
        if found is None:
            raise HTTPException(404, "no document for this view yet")
        return found

    @app.get("/api/reviews/{key}/labels")
    def labels(key: str, view: str = "changes"):
        pdf, tex = _view_files(key, view)
        return latex.labels(pdf.with_suffix(".aux"))

    @app.get("/api/reviews/{key}/labels/{label:path}")
    def label(key: str, label: str, view: str = "changes"):
        pdf, tex = _view_files(key, view)
        known = latex.labels(pdf.with_suffix(".aux")).get(label)
        if known is None:
            raise HTTPException(404, f"no label {label}")
        box = None
        needle = "\\label{" + label + "}"
        for n, line in enumerate(read_text(tex).split("\n"), 1):
            if needle in line:
                merged = merge_boxes(latex.line_boxes(pdf, tex, n))
                if merged:
                    box = merged[0].to_dict()
                break
        # The .aux gives the printed page number, which is not the PDF page when the
        # front matter is numbered separately. Where the label is typeset is the truth.
        return {"page": box["page"] if box else known["page"], "number": known["number"], "box": box}

    @app.get("/api/reviews/{key}/anchors")
    def anchors(key: str, view: str = "changes"):
        """``{hyperref anchor: label}``, to trace a link in the PDF back to its label."""
        pdf, tex = _view_files(key, view)
        return equations.anchors(pdf.with_suffix(".aux"))

    @app.get("/api/reviews/{key}/equations/{label:path}")
    def equation(key: str, label: str, view: str = "changes"):
        """Where the display holding ``label`` is typeset, for the preview shown on hover."""
        pdf, tex = _view_files(key, view)
        stat = pdf.stat()
        box = _equation_box(str(pdf), str(tex), stat.st_mtime_ns, stat.st_size, label)
        if box is None:
            raise HTTPException(404, f"{label} is not a displayed equation")
        known = latex.labels(pdf.with_suffix(".aux")).get(label) or {}
        return {"box": box, "number": known.get("number")}

    @app.get("/api/projects")
    def list_projects():
        """The papers in the user's project folders, each with the reviews it already has."""
        by_main: dict[str, list[dict]] = {}
        for key in service.keys():
            try:
                s = service.store(key)
            except Exception:
                continue
            by_main.setdefault(str(s.main), []).append({"key": key, "title": s.review.title, "changes": len(s.changes)})
        found = projects.scan(appconfig.load().roots)
        for project in found:
            for paper in project["papers"]:
                paper["reviews"] = by_main.get(str(Path(paper["path"]).resolve()), [])
        return found

    @app.post("/api/open")
    def open_paper(body: OpenPaper):
        """Open a paper for reading: its newest review without changes, or a new one."""
        path = Path(body.path).expanduser()
        if not projects.under_roots(path, appconfig.load().roots):
            raise HTTPException(403, "that file is not in one of the project folders")
        path = path.resolve()
        if not path.is_file():
            raise HTTPException(404, "no such file")
        if not projects.is_paper(path):
            raise HTTPException(422, "that file is not a LaTeX document")
        reading = []
        for key in service.keys():
            try:
                s = service.store(key)
            except Exception:  # one unreadable review must not stop every paper from opening
                continue
            if s.main == path and not s.changes:
                reading.append((s.review.created, key))
        if reading:
            return {"key": max(reading)[1], "created": False}
        stem = "".join(c if c.isalnum() or c in "-_" else "-" for c in path.stem)
        review_id, n = f"reading-{stem}", 1
        while (path.parent / ".redline" / review_id).exists():
            n += 1
            review_id = f"reading-{stem}-{n}"
        s = ReviewStore.create(path, review_id, path.stem, [], None)
        return {"key": store_mod.register(s.folder), "created": True}

    @app.get("/api/settings")
    def get_settings():
        cfg = appconfig.load()
        return {"auto_answer": cfg.auto_answer, "roots": cfg.roots}

    @app.put("/api/settings")
    def put_settings(body: Settings):
        cfg = appconfig.set_auto_answer(body.auto_answer)
        return {"auto_answer": cfg.auto_answer, "roots": cfg.roots}

    @app.post("/api/client-log")
    def client_log(body: ClientLog):
        """An error the page caught in the browser, written where a session can read it."""
        from .store import home, now_iso

        home().mkdir(parents=True, exist_ok=True)
        path = home() / "client.log"
        one_line = lambda text, limit: " ".join(text.split())[:limit]  # one entry is one line, whatever the page sent
        try:
            if path.stat().st_size > 1_000_000:  # keep the newer half
                keep = path.read_bytes()[-500_000:]
                path.write_bytes(keep[keep.find(b"\n") + 1 :])
        except OSError:
            pass
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{now_iso()} {one_line(body.message, 2000)} | {one_line(body.where, 300)} | {one_line(body.agent, 200)}\n")
        return {"ok": True}

    @app.get("/api/events")
    def events():
        return StreamingResponse(event_stream(service), media_type="text/event-stream", headers={**NO_STORE, "X-Accel-Buffering": "no"})

    @app.get("/{path:path}")
    def static(path: str):
        if path.startswith("api/"):
            raise HTTPException(404, "not found")
        target = (WEB / path).resolve()
        if path and target.is_file() and WEB.resolve() in target.parents:
            return FileResponse(target, headers=NO_STORE)
        return FileResponse(WEB / "index.html", headers=NO_STORE)

    return app
