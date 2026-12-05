"""The running application: every open review, its lock, its background build, and events."""
from __future__ import annotations

import json
import queue
import re
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Callable

from . import applying, build, latex, passages, pending as pending_mod, store as store_mod
from .build import BuildState
from .model import LIVE, Change, Edit, Message, Thread
from .store import ReviewStore, now_iso
from .textops import apply_changes

DECIDABLE = ("proposed", "approved", "rejected")


class NotFound(KeyError):
    pass


class Refused(ValueError):
    pass


class Conflict(ValueError):
    """The request is well formed but does not fit the review as it stands."""


class _Entry:
    def __init__(self, store: ReviewStore):
        self.store = store
        self.lock = threading.RLock()  # guards the changes and review state
        self.build_lock = threading.Lock()  # held while anything writes the build directory
        self.thread: threading.Thread | None = None
        self.dirty = False
        self.force = False
        self.waiters = 0  # `redline wait` requests in flight
        self.last_wait = float("-inf")


class Service:
    def __init__(self, builder: Callable[[ReviewStore], tuple[BuildState, dict[str, str]]] = build.build_views, listening_grace: float = 40.0):
        self._builder = builder
        self._grace = listening_grace
        self._cond = threading.Condition()
        self.auto = None  # an AutoAnswer, when the server runs with automatic answers
        self._entries: dict[str, _Entry] = {}
        self._guard = threading.Lock()
        self._subscribers: list[queue.Queue] = []

    # -- registry -----------------------------------------------------------
    def keys(self) -> list[str]:
        return list(store_mod.registry())

    def _entry(self, key: str) -> _Entry:
        with self._guard:
            entry = self._entries.get(key)
            if entry is None:
                folder = store_mod.registry().get(key)
                if folder is None:
                    raise NotFound(key)
                entry = self._entries[key] = _Entry(ReviewStore(Path(folder)))
                first = True
            else:
                first = False
        if first:
            state = build.load_state(entry.store)
            if state.status in ("idle", "running"):
                # Never built, or the server died mid-build.
                build.save_state(entry.store, BuildState("idle", "", state.views))
                self.request_build(key)
            elif state.views and not (entry.store.build_dir / "lines.json").exists():
                # Built by an earlier version: the record that ties PDF lines to the source is missing.
                self.request_build(key)
        return entry

    def store(self, key: str) -> ReviewStore:
        return self._entry(key).store

    # -- reading ------------------------------------------------------------
    def summary(self, key: str) -> dict:
        s = self.store(key)
        counts = {status: 0 for status in ("proposed", "approved", "rejected", "applied", "superseded")}
        for c in s.changes:
            counts[c.status] += 1
        return {
            "key": key,
            "title": s.review.title,
            "project": s.project_dir.name,
            "main": str(s.main),
            "created": s.review.created,
            "counts": counts,
            "conflicts": sum(1 for c in s.changes if c.conflict),
            "build": self._build_state(key).status,
            "claude": self.claude(key),
            "threads": {"waiting": sum(1 for t in s.threads if t.waiting == "claude"), "answered": sum(1 for t in s.threads if t.waiting == "user")},
        }

    def _build_state(self, key: str) -> BuildState:
        entry = self._entry(key)
        state = build.load_state(entry.store)
        if entry.thread is not None and entry.thread.is_alive() and state.status != "running":
            state.status = "running"
        return state

    def detail(self, key: str) -> dict:
        s = self.store(key)
        try:
            regions = json.loads((s.build_dir / "regions.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            regions = {}
        try:
            drift = s.source_text() != s.base_text()
        except OSError:
            drift = True
        return {
            "key": key,
            "review": s.review.to_dict(),
            "project": s.project_dir.name,
            "changes": [c.to_dict() for c in s.changes],
            "threads": [t.to_dict() for t in s.threads],
            "build": self._build_state(key).to_dict(),
            "regions": regions,
            "drift": drift,
            "claude": self.claude(key),
        }

    def pdf_path(self, key: str, view: str) -> Path | None:
        s = self.store(key)
        state = build.load_state(s)
        v = state.views.get(view)
        if v is None or not v.pdf:
            return None
        path = s.build_dir / v.pdf
        return path if path.is_file() else None

    # -- decisions ----------------------------------------------------------
    def decide(self, key: str, cid: str, status: str, version: int | None = None) -> dict:
        """Record a decision. ``version`` is the version the user was looking at."""
        if status not in DECIDABLE:
            raise Refused(f"status must be one of {', '.join(DECIDABLE)}")
        entry = self._entry(key)
        with entry.lock:
            try:
                change = entry.store.change(cid)
            except KeyError:
                raise NotFound(cid) from None
            if change.status == "superseded":
                pass  # withdrawn by Claude: the user may bring it back, as undecided or decided
            elif change.status not in DECIDABLE:
                raise Refused(f"{cid} is {change.status} and can no longer be decided")
            if version is not None and version != change.version:
                raise Refused(f"{cid} was revised while you were looking at it (it is now version {change.version}). Read the new version, then decide.")
            before = change.status
            change.status = status
            if status not in LIVE:
                change.conflict = None
            entry.store.save()
            entry.store.log({"type": "decision", "change": cid, "status": status, "was": before})
            result = change.to_dict()
        self.emit({"type": "review", "key": key})
        if (before in LIVE) != (status in LIVE):
            self.request_build(key)
        return result

    # -- threads ------------------------------------------------------------
    def _post(self, entry: _Entry, thread: Thread, author: str, text: str, note: bool = False) -> None:
        # Ids only ever grow, so an id is never reused after a note is deleted.
        used = [int(m.id[1:]) for m in thread.messages if m.id[1:].isdigit()]
        thread.next_id = max([getattr(thread, "next_id", 0), *used]) + 1
        thread.messages.append(Message(f"m{thread.next_id}", author, text, now_iso(), note))

    def comment(self, key: str, change_id: str, text: str, note: bool = False) -> dict:
        """The user's comment on a change. Saved before this returns, listener or not.

        With ``note`` it is a note to himself: kept in the thread, not a question for Claude."""
        if not text or not text.strip():
            raise Refused("a comment needs some text")
        entry = self._entry(key)
        with entry.lock:
            try:
                entry.store.change(change_id)
            except KeyError:
                raise NotFound(change_id) from None
            tid = f"c:{change_id}"
            try:
                thread = entry.store.thread(tid)
            except KeyError:
                thread = Thread(tid, {"change": change_id}, created=now_iso())
                entry.store.threads.append(thread)
            self._post(entry, thread, "user", text.strip(), note)
            if not note:
                thread.state, thread.waiting, thread.resolved_by = "open", "claude", None
            entry.store.save_threads()
            entry.store.log({"type": "note" if note else "comment", "thread": tid, "author": "user"})
            result = thread.to_dict()
        self.emit({"type": "review", "key": key})
        return result

    def comment_passage(self, key: str, passage: dict, text: str, note: bool = False) -> dict:
        """The user's comment on a selected passage of the document, changed or not."""
        if not text or not text.strip():
            raise Refused("a comment needs some text")
        view, quote, rects = passage.get("view"), (passage.get("quote") or "").strip(), passage.get("rects") or []
        try:
            page = int(passage.get("page"))
            rects = [{"page": int(r.get("page", page)), **{k: float(r[k]) for k in ("x", "y", "w", "h")}} for r in rects]
        except (TypeError, ValueError, KeyError):
            raise Refused("a passage needs a page and rectangles") from None
        if view not in build.VIEWS or not quote or not rects:
            raise Refused("a passage needs a view, the quoted text and where it is on the page")
        entry = self._entry(key)
        if entry.thread is not None:  # a build is running: its files are half written, so wait for it
            self.wait_idle(key, timeout=30)
        with entry.lock:
            store = entry.store
            base_line, reason = None, None
            info = passages.built(store)
            # Which PDF the selection was made in. A caller that does not say is taken to mean the built one;
            # the page says "" when it was still showing the previous PDF, and then the rectangles mean nothing.
            seen_build = (info or {}).get("build_id", "") if passage.get("build") is None else str(passage.get("build"))
            found = passages.view_source(store, view)
            if info is not None and found is not None and seen_build and seen_build == info["build_id"] and entry.thread is None:
                # The selection was made in the PDF that is on disk: SyncTeX can say which line it is.
                pdf, tex = found
                first = rects[0]
                for x, y in ((first["x"] + min(3.0, first["w"] / 2), first["y"] + first["h"] / 2), (first["x"] + first["w"] / 2, first["y"] + first["h"] / 2)):
                    line = latex.source_line(pdf, tex, int(first.get("page", page)), x, y)
                    if line is not None:
                        base_line = passages.to_base_line(store, view, line)
                        break
                if base_line is None:
                    reason = "this text is not in the main source file (it comes from an included file, the bibliography or a caption), so it is listed here but not marked in the document"
            else:
                # The document has been rebuilt since: its rectangles mean nothing now. Go by the words.
                base_line = passages.find_by_quote(store.base_text(), quote)
                if base_line is None:
                    reason = "it could not be placed in the source: the document was being rebuilt and the selected words are not unique there"
            base_lines = store.base_text().split("\n")
            n = 1 + max([int(t.id[1:]) for t in store.threads if t.id[:1] == "p" and t.id[1:].isdigit()] or [0])
            thread = Thread(f"p{n}", {"passage": {
                "view": view, "page": page, "quote": quote[:2000], "rects": rects[:40],
                "build": seen_build,
                "base_line": base_line,
                "line_text": base_lines[base_line] if base_line is not None and base_line < len(base_lines) else "",
                "detached": base_line is None,
                **({"detached_reason": reason} if reason else {}),
            }}, created=now_iso())
            store.threads.append(thread)
            self._post(entry, thread, "user", text.strip(), note)
            thread.state, thread.waiting = "open", (None if note else "claude")
            store.save_threads()
            store.log({"type": "note" if note else "comment", "thread": thread.id, "author": "user"})
            if base_line is not None and entry.thread is None:
                # Mark it in every view now, not only after the next rebuild.
                try:
                    regions = json.loads((store.build_dir / "regions.json").read_text(encoding="utf-8"))
                    here = passages.locate(store, {thread.id: base_line})
                    marks = regions.setdefault("passages", {})
                    for v, boxes in here.items():
                        marks.setdefault(v, {}).update(boxes)
                    store_mod.atomic_write(store.build_dir / "regions.json", json.dumps(regions, indent=1))
                except (OSError, ValueError):
                    pass  # the next build will place it
            result = thread.to_dict()
        self.emit({"type": "review", "key": key})
        return result

    def _thread(self, entry: _Entry, tid: str) -> Thread:
        try:
            return entry.store.thread(tid)
        except KeyError:
            raise NotFound(tid) from None

    @staticmethod
    def _newer_comment(thread: Thread, answers: str | None) -> bool:
        """Did the user write again after the message a reply says it answers?"""
        if answers is None:
            return False
        ids = [m.id for m in thread.messages]
        if answers not in ids:
            raise Refused(f"thread {thread.id} has no message {answers}")
        return any(m.author == "user" and not m.note for m in thread.messages[ids.index(answers) + 1 :])

    def reply(self, key: str, tid: str, text: str, resolve: bool = False, author: str = "claude", answers: str | None = None, note: bool = False) -> dict:
        """Post in a thread. Claude's reply names the last message it has seen (``answers``),
        so a comment that arrived meanwhile stays owed."""
        if author not in ("claude", "user"):
            raise Refused("author must be claude or user")
        if not text or not text.strip():
            raise Refused("a reply needs some text")
        entry = self._entry(key)
        with entry.lock:
            thread = self._thread(entry, tid)
            if author == "user" and note:
                state, waiting = thread.state, thread.waiting  # a note changes nothing about who owes what
            elif author == "user":
                state, waiting = "open", "claude"
            elif self._newer_comment(thread, answers):
                state, waiting = "open", "claude"
            elif resolve:
                state, waiting = "resolved", None
            else:
                state, waiting = "open", "user"
            thread.state, thread.waiting = state, waiting  # before the message, so no reader sees it half done
            thread.resolved_by = "claude" if state == "resolved" and author == "claude" else (thread.resolved_by if state == "resolved" else None)
            self._post(entry, thread, author, text.strip(), note and author == "user")
            entry.store.save_threads()
            entry.store.log({"type": ("note" if note else "comment") if author == "user" else "reply", "thread": tid, "author": author})
            result = thread.to_dict()
        self.emit({"type": "review", "key": key})
        return result

    def _message(self, entry: _Entry, tid: str, mid: str) -> tuple[Thread, Message]:
        thread = self._thread(entry, tid)
        for m in thread.messages:
            if m.id == mid:
                return thread, m
        raise NotFound(mid)

    @staticmethod
    def _settle(thread: Thread) -> None:
        """After messages were removed or turned into notes: is anything still owed, either way?"""
        last_reply = max((i for i, m in enumerate(thread.messages) if m.author == "claude"), default=-1)
        asked = any(m.author == "user" and not m.note for m in thread.messages[last_reply + 1 :])
        if thread.waiting == "claude" and not asked:
            thread.waiting = None
        if thread.waiting == "user" and last_reply < 0:
            thread.waiting = None

    def edit_note(self, key: str, tid: str, mid: str, text: str) -> dict:
        if not text or not text.strip():
            raise Refused("a note needs some text")
        entry = self._entry(key)
        with entry.lock:
            thread, message = self._message(entry, tid, mid)
            if not message.note:
                raise Conflict("only notes can be edited. Use \"Keep as note\" on a message first: it then becomes your own note")
            entry.store.log({"type": "note-edited", "thread": tid, "message": mid, "was": message.text})  # the earlier text stays recoverable
            message.text, message.edited = text.strip(), now_iso()
            entry.store.save_threads()
            result = thread.to_dict()
        self.emit({"type": "review", "key": key})
        return result

    def keep_as_note(self, key: str, tid: str, mid: str) -> dict:
        """Turn a message (one of Claude's answers, or a question) into the user's own note."""
        entry = self._entry(key)
        with entry.lock:
            thread, message = self._message(entry, tid, mid)
            if message.note:
                raise Conflict("this is already a note")
            entry.store.log({"type": "kept-as-note", "thread": tid, "message": mid, "author": message.author, "text": message.text})
            message.origin = "claude" if message.author == "claude" else None
            message.author, message.note = "user", True
            self._settle(thread)
            entry.store.save_threads()
            result = thread.to_dict()
        self.emit({"type": "review", "key": key})
        return result

    def delete_message(self, key: str, tid: str, mid: str) -> dict:
        """Remove one message from a thread. Its text is kept in the review's event log."""
        entry = self._entry(key)
        with entry.lock:
            thread, message = self._message(entry, tid, mid)
            used = [int(m.id[1:]) for m in thread.messages if m.id[1:].isdigit()]
            thread.next_id = max([getattr(thread, "next_id", 0), *used])
            last = len(thread.messages) == 1
            # Logged before anything is removed, with the anchor when the whole thread goes.
            entry.store.log({"type": "message-deleted", "thread": tid, "message": mid, "author": message.author, "text": message.text, **({"anchor": thread.anchor} if last else {})})
            thread.messages.remove(message)
            if not thread.messages:
                entry.store.threads.remove(thread)  # nothing left to show
            else:
                self._settle(thread)
            entry.store.save_threads()
            result = thread.to_dict()
        self.emit({"type": "review", "key": key})
        return result

    def seen(self, key: str, tid: str) -> dict:
        """The user has read Claude's reply."""
        entry = self._entry(key)
        with entry.lock:
            thread = self._thread(entry, tid)
            if thread.waiting == "user":
                thread.waiting = None
                entry.store.save_threads()
            result = thread.to_dict()
        self.emit({"type": "review", "key": key})
        return result

    def resolve(self, key: str, tid: str, resolved: bool) -> dict:
        entry = self._entry(key)
        with entry.lock:
            thread = self._thread(entry, tid)
            thread.state = "resolved" if resolved else "open"
            thread.resolved_by = "user" if resolved else None
            if resolved:
                thread.waiting = None
            entry.store.save_threads()
            entry.store.log({"type": "resolve" if resolved else "reopen", "thread": tid})
            result = thread.to_dict()
        self.emit({"type": "review", "key": key})
        return result

    # -- Claude's revisions -------------------------------------------------
    def _claude_note(self, entry: _Entry, change_id: str, note: str, answers: str | None = None) -> None:
        """A note from Claude in a change's thread. It counts as the answer to a waiting
        comment only if it says which message it answers and nothing newer has arrived."""
        tid = f"c:{change_id}"
        try:
            thread = entry.store.thread(tid)
        except KeyError:
            thread = Thread(tid, {"change": change_id}, created=now_iso())
            entry.store.threads.append(thread)
        if thread.waiting == "claude" and (answers is None or self._newer_comment(thread, answers)):
            pass  # a comment is still owed
        else:
            thread.state, thread.waiting = "open", "user"
        self._post(entry, thread, "claude", note)
        entry.store.save_threads()

    def _check_fits(self, entry: _Entry, candidate: Change, before: list[Change]) -> None:
        """A change must match the text as it stands at its place in the list."""
        earlier = [c for c in before if c.status in LIVE]
        result = apply_changes(entry.store.base_text(), earlier + [candidate], entry.store.review.scope)
        if candidate.id in result.conflicts:
            raise Conflict(f"the edits do not match the text at this change's place in the list: {result.conflicts[candidate.id]}")

    def revise(self, key: str, cid: str, edits: list[dict], why: str | None = None, note: str | None = None, answers: str | None = None) -> dict:
        """A new version of a change. The old version is kept in its history."""
        entry = self._entry(key)
        with entry.lock:
            try:
                change = entry.store.change(cid)
            except KeyError:
                raise NotFound(cid) from None
            if change.status in ("applied", "superseded"):
                raise Conflict(f"{cid} is {change.status} and cannot be revised")
            try:
                new_edits = [Edit.from_dict(e) for e in edits]
            except (KeyError, TypeError, ValueError) as exc:
                raise Conflict(f"not a valid edit list (each edit needs old and new): {exc!r}") from None
            if not new_edits:
                raise Conflict("a revision needs at least one edit")
            at = entry.store.changes.index(change)
            candidate = Change(cid, change.kind, change.where, why or change.why, new_edits)
            self._check_fits(entry, candidate, entry.store.changes[:at])
            change.history.append({"version": change.version, "edits": [e.__dict__.copy() for e in change.edits], "why": change.why, "time": now_iso()})
            change.edits = new_edits
            change.why = why or change.why
            change.version += 1
            change.status, change.conflict = "proposed", None
            entry.store.save()
            self._claude_note(entry, cid, (note or "").strip() or "Revised.", answers)
            entry.store.log({"type": "revised", "change": cid, "version": change.version})
            result = change.to_dict()
        self.emit({"type": "review", "key": key})
        self.request_build(key)
        return result

    def withdraw(self, key: str, cid: str, note: str | None = None) -> dict:
        """Claude takes back one of its own changes, for instance one in conflict that is no longer wanted."""
        entry = self._entry(key)
        with entry.lock:
            try:
                change = entry.store.change(cid)
            except KeyError:
                raise NotFound(cid) from None
            if change.status in ("applied", "superseded"):
                raise Conflict(f"{cid} is {change.status} and cannot be withdrawn")
            was_live = change.status in LIVE
            change.status, change.conflict = "superseded", None
            entry.store.save()
            self._claude_note(entry, cid, (note or "").strip() or "Withdrawn.")
            entry.store.log({"type": "withdrawn", "change": cid})
            result = change.to_dict()
        self.emit({"type": "review", "key": key})
        if was_live:
            self.request_build(key)
        return result

    def propose(self, key: str, change: dict, before: str | None = None, after: str | None = None, note: str | None = None) -> dict:
        """Add a change, at the end of the list unless a neighbour is named."""
        entry = self._entry(key)
        with entry.lock:
            ids = [c.id for c in entry.store.changes]
            try:
                new = Change.from_dict({**change, "status": "proposed", "conflict": None, "applied": None, "origin": change.get("origin", "claude")})
            except (KeyError, ValueError) as exc:
                raise Conflict(f"not a valid change: {exc}") from None
            if not re.fullmatch(r"[A-Za-z0-9._-]{1,32}", new.id):
                raise Conflict("a change id is 1 to 32 letters, digits, dots, dashes or underscores")
            if new.id in ids:
                raise Conflict(f"a change called {new.id} already exists")
            if not new.edits:
                raise Conflict("a change needs at least one edit")
            if before and after:
                raise Conflict("name a change to go before or after, not both")
            anchor = before or after
            if anchor and anchor not in ids:
                raise NotFound(anchor)
            at = len(ids) if not anchor else ids.index(anchor) + (1 if after else 0)
            self._check_fits(entry, new, entry.store.changes[:at])
            entry.store.changes.insert(at, new)
            entry.store.save()
            if note and note.strip():
                self._claude_note(entry, new.id, note.strip())
            entry.store.log({"type": "proposed", "change": new.id})
            result = new.to_dict()
        self.emit({"type": "review", "key": key})
        self.request_build(key)
        return result

    # -- what Claude owes ---------------------------------------------------
    def pending(self, key: str, since: str | None = None) -> list[dict]:
        entry = self._entry(key)
        return pending_mod.items(entry.store, self._build_state(key), key, since)

    def _listening(self, entry: _Entry) -> bool:
        return entry.waiters > 0 or (time.monotonic() - entry.last_wait) < self._grace

    def listening(self, key: str) -> bool:
        return self._listening(self._entry(key))

    def claude(self, key: str) -> dict:
        """Is a session listening for this review, how much is waiting, and is Redline answering by itself?"""
        entry = self._entry(key)
        state = {"listening": self._listening(entry), "waiting": len(self.pending(key))}
        if self.auto is not None:
            state.update(self.auto.state(key))
        return state

    def wait(self, key: str, known: set[str], timeout: float, since: str | None = None) -> list[dict]:
        """Block until something is owed that the caller has not been told, or the time is up."""
        entry = self._entry(key)
        with entry.lock:
            was = self._listening(entry)
            entry.waiters += 1
        if not was:
            self.emit({"type": "review", "key": key})
        try:
            deadline = time.monotonic() + timeout
            while True:
                fresh = [i for i in self.pending(key, since) if i["token"] not in known]
                remaining = deadline - time.monotonic()
                if fresh or remaining <= 0:
                    return fresh
                with self._cond:
                    self._cond.wait(min(remaining, 1.0))
        finally:
            with entry.lock:
                entry.waiters -= 1
                entry.last_wait = time.monotonic()

    # -- building -----------------------------------------------------------
    def request_build(self, key: str, force: bool = False) -> None:
        """Schedule a build. ``force`` recompiles everything instead of reusing earlier results."""
        entry = self._entries.get(key) or self._entry(key)
        with entry.lock:
            entry.force = entry.force or force
            if entry.thread is not None and entry.thread.is_alive():
                entry.dirty = True
                return
            entry.dirty = False
            entry.thread = threading.Thread(target=self._build_loop, args=(key, entry), daemon=True, name=f"build-{key}")
            entry.thread.start()

    def _build_loop(self, key: str, entry: _Entry) -> None:
        while True:
            with entry.lock:
                entry.dirty = False
                force, entry.force = entry.force, False
            self.emit({"type": "build", "key": key})
            try:
                with entry.build_lock:
                    snapshot = ReviewStore(entry.store.folder)
                    state, conflicts = self._builder(snapshot, force=True) if force else self._builder(snapshot)
            except Exception as exc:  # a build must never take the server down
                state, conflicts = BuildState("failed", "", {}, f"build crashed: {exc!r}"), None
                build.save_state(entry.store, state)
            with entry.lock:
                if conflicts is not None:
                    for c in entry.store.changes:
                        c.conflict = conflicts.get(c.id) if c.status in LIVE else None
                    entry.store.save()
                again = entry.dirty
                if not again:
                    entry.thread = None
            self.emit({"type": "build", "key": key})
            self.emit({"type": "review", "key": key})
            if not again:
                return

    def wait_idle(self, key: str, timeout: float = 10.0) -> bool:
        """Block until no build is running for the review. For tests and the command line."""
        entry = self._entry(key)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with entry.lock:
                thread = entry.thread
            if thread is None:
                return True
            thread.join(0.02)
        return False

    # -- applying -----------------------------------------------------------
    def preview_apply(self, key: str) -> dict:
        entry = self._entry(key)
        with entry.lock:
            return asdict(applying.preview_apply(entry.store))

    def apply(self, key: str, ids: list[str]) -> dict:
        entry = self._entry(key)
        with entry.build_lock, entry.lock:
            outcome = applying.apply_approved(entry.store, ids)
        self.emit({"type": "review", "key": key})
        if outcome.ok:
            self.request_build(key)
        return asdict(outcome)

    def rebase(self, key: str) -> None:
        entry = self._entry(key)
        with entry.build_lock, entry.lock:
            new_base = entry.store.source_text()
            passages.relocate(entry.store.threads, new_base)
            entry.store.save_threads()
            entry.store.set_base(new_base)
            entry.store.log({"type": "rebase"})
        self.emit({"type": "review", "key": key})
        self.request_build(key)

    # -- events -------------------------------------------------------------
    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue()
        with self._guard:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._guard:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def emit(self, event: dict) -> None:
        with self._guard:
            targets = list(self._subscribers)
        for q in targets:
            q.put(event)
        with self._cond:
            self._cond.notify_all()
