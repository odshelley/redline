"""The change model shared by every part of Redline."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

#: Statuses a change can be stored with. "conflict" is not one of them: it is
#: recomputed on every build and kept in ``Change.conflict``.
STATUSES = ("proposed", "approved", "rejected", "applied", "superseded")
#: Statuses whose text is part of the Proposed view.
LIVE = ("proposed", "approved")


@dataclass
class Edit:
    old: str
    new: str
    count: int = 1
    regex: bool = False

    @classmethod
    def from_dict(cls, d: dict) -> "Edit":
        return cls(old=d["old"], new=d["new"], count=int(d.get("count", 1)), regex=bool(d.get("regex", False)))


@dataclass
class Change:
    id: str
    kind: str
    where: str
    why: str
    edits: list[Edit] = field(default_factory=list)
    status: str = "proposed"
    conflict: str | None = None
    version: int = 1
    origin: str = "claude"
    applied: dict | None = None
    #: earlier versions of this change, oldest first: {version, edits, why, time}
    history: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Change":
        status = d.get("status", "proposed")
        if status not in STATUSES:
            raise ValueError(f"unknown status {status!r} for change {d.get('id')!r}")
        return cls(
            id=str(d["id"]),
            kind=d.get("kind", d.get("group", "change")),
            where=d.get("where", ""),
            why=d.get("why", ""),
            edits=[Edit.from_dict(e) for e in d.get("edits", [])],
            status=status,
            conflict=d.get("conflict"),
            version=int(d.get("version", 1)),
            origin=d.get("origin", "claude"),
            applied=d.get("applied"),
            history=list(d.get("history", [])),
        )


@dataclass
class Scope:
    """Edits are matched, counted and replaced only between these two markers."""

    start: str
    end: str


@dataclass
class Review:
    id: str
    title: str
    main: str
    scope: Scope | None = None
    created: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Review":
        scope = d.get("scope")
        return cls(
            id=d["id"],
            title=d.get("title", d["id"]),
            main=d["main"],
            scope=Scope(scope["start"], scope["end"]) if scope else None,
            created=d.get("created", ""),
        )


@dataclass
class Message:
    id: str
    author: str  # "user" or "claude"
    text: str
    time: str
    #: a note the user wrote for himself: kept in the thread, never sent to Claude as a question
    note: bool = False
    edited: str | None = None
    #: for a note made from someone's message ("Keep as note"): who wrote it first
    origin: str | None = None


@dataclass
class Thread:
    """A conversation anchored to a change (or, later, to a passage)."""

    id: str
    anchor: dict
    messages: list[Message] = field(default_factory=list)
    state: str = "open"  # open | resolved
    waiting: str | None = None  # "claude", "user" or None
    created: str = ""
    #: highest message number ever used in this thread, so ids are not reused after a delete
    next_id: int = 0
    #: who resolved it: "user" (the conversation is then put away, notes stay) or "claude"
    resolved_by: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Thread":
        return cls(
            id=d["id"],
            anchor=d.get("anchor", {}),
            messages=[Message(**m) for m in d.get("messages", [])],
            state=d.get("state", "open"),
            waiting=d.get("waiting"),
            created=d.get("created", ""),
            next_id=int(d.get("next_id", 0)),
            resolved_by=d.get("resolved_by"),
        )
