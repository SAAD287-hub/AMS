"""Per-request audit state, carried in a ContextVar.

The middleware opens a ``RequestAuditContext`` for every request it watches.
Model-change receivers look it up when they capture a change: committed
changes are appended to it and the middleware writes them with the request's
event. Outside a request the lookup returns ``None`` and each committed
change becomes its own "System" event.

Each change's on_commit callback captures the context *object* (not the
ContextVar), so a change committed after the ContextVar was reset (e.g. in a
test's outer transaction) still lands in the right buffer.
"""
from __future__ import annotations

import contextvars
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

_current: contextvars.ContextVar['RequestAuditContext | None'] = contextvars.ContextVar(
    'audit_request_context', default=None,
)


@dataclass
class RequestAuditContext:
    request_id: uuid.UUID = field(default_factory=uuid.uuid4)
    started: float = field(default_factory=time.perf_counter)
    # Committed AuditChange payloads (dicts, see audit.signals._change).
    changes: list[dict[str, Any]] = field(default_factory=list)
    # Sanitised JSON body, read before the view ran.
    payload: Any = None
    # Set by record_auth_event(): explicit action/actor/summary for this
    # request's event (sign-in, failed sign-in, sign-out) so the middleware
    # writes that instead of a generic event.
    override: dict[str, Any] | None = None
    # True once the request's event has been written; later commits (e.g. a
    # streaming response body touching the DB) are written on their own.
    closed: bool = False
    # Actor of the request, filled in when the event is written, for any
    # change that commits after the context closed.
    actor: Any = None


def current() -> RequestAuditContext | None:
    return _current.get()


def activate(ctx: RequestAuditContext) -> contextvars.Token:
    return _current.set(ctx)


def deactivate(token: contextvars.Token) -> None:
    _current.reset(token)
