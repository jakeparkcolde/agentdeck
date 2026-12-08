"""Terminal-independent semantics for the OSC 7501 Program Status Protocol.

This module knows nothing about Rex, Windows Terminal, hooks or AgentDeck UI.
A terminal provider supplies the records it has retained; this module validates
and aggregates them into one current status per reported application.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import re


STATES = frozenset({"idle", "working", "done", "blocked", "error"})
# Alerting states outrank completion, which outranks active work.  blocked and
# error have equal urgency, so a newer report decides between them.
STATE_PRIORITY = {"idle": 0, "working": 1, "done": 2, "blocked": 3, "error": 3}
APP_RE = re.compile(r"^[A-Za-z0-9_.+-]{1,32}$")


def timestamp(value: object) -> float:
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        return 0.0


def _text(value: object, limit: int = 1024) -> str:
    # OSC text is untrusted terminal input.  Rex already validates control
    # characters; bounding it here also protects other future providers.
    raw = str(value or "").encode("utf-8", "replace")[:limit]
    return raw.decode("utf-8", "ignore")


def _app(value: object) -> str:
    value = str(value or "").strip()
    return value.lower() if APP_RE.fullmatch(value) else ""


def _record_id(value: object) -> str:
    value = str(value or "").strip()
    if not value:
        return ""
    parts = value.split("/")
    if len(value) > 128 or len(parts) > 8:
        return ""
    return value if all(APP_RE.fullmatch(part) for part in parts) else ""


@dataclass(frozen=True)
class ProgramStatus:
    app: str
    state: str
    updated_at: str
    updated_ts: float
    record_id: str = ""
    kind: str = ""
    title: str = ""
    message: str = ""
    progress: int | None = None
    owner_pid: int = 0
    owner_name: str = ""

    @property
    def alert_token(self) -> str:
        """A repeated done/blocked report is a new alert even on one block."""
        return f"osc7501:{self.app}:{self.record_id}:{self.state}:{self.updated_at}"


def aggregate(records: list[dict]) -> list[ProgramStatus]:
    """Return the most important current record for every effective app.

    OSC 7501 allows a root record and hierarchical child records at the same
    time.  A terminal tile represents the app, so an urgent child must surface
    even while its parent is idle.  Multiple apps remain separate.
    """
    valid = [raw for raw in records if isinstance(raw, dict)
             and (not raw.get("id") or _record_id(raw.get("id")))]
    explicit_apps = {_record_id(raw.get("id")): _app(raw.get("app"))
                     for raw in valid if _app(raw.get("app"))}

    def effective_app(raw: dict) -> str:
        reported = _app(raw.get("effective_app"))
        if reported:
            return reported
        record_id = _record_id(raw.get("id"))
        while True:
            if explicit_apps.get(record_id):
                return explicit_apps[record_id]
            if not record_id:
                return ""
            record_id = record_id.rsplit("/", 1)[0] if "/" in record_id else ""

    grouped: dict[str, list[ProgramStatus]] = {}
    for raw in valid:
        app = effective_app(raw)
        if not app:
            continue
        state = _text(raw.get("state"), 16).lower()
        if state not in STATES:
            continue  # unrecognized values are absent; they are not idle
        updated_at = _text(raw.get("updated_at"), 64)
        owner = raw.get("owner") if isinstance(raw.get("owner"), dict) else {}
        try:
            owner_pid = max(0, int(owner.get("pid") or 0))
        except (TypeError, ValueError, OverflowError):
            owner_pid = 0
        progress = raw.get("progress")
        try:
            progress = int(progress) if progress is not None and 0 <= int(progress) <= 100 else None
        except (TypeError, ValueError, OverflowError):
            progress = None
        if state not in ("working", "blocked"):
            progress = None
        grouped.setdefault(app, []).append(ProgramStatus(
            app=app,
            state=state,
            updated_at=updated_at,
            updated_ts=timestamp(updated_at),
            record_id=_record_id(raw.get("id")),
            kind=_text(raw.get("kind"), 32),
            title=_text(raw.get("title"), 192),
            message=_text(raw.get("msg"), 2048),
            progress=progress,
            owner_pid=owner_pid,
            owner_name=_text(owner.get("name"), 256),
        ))

    out = []
    for app, values in grouped.items():
        out.append(max(values, key=lambda r: (STATE_PRIORITY[r.state], r.updated_ts, r.record_id)))
    return sorted(out, key=lambda r: r.app)
