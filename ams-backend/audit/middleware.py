"""AuditMiddleware: one AuditEvent per auditable request.

Placed after AuthenticationMiddleware. For each request it:
  1. opens a RequestAuditContext (request id, timer, change buffer) and reads
     the JSON body of a mutation *before* the view runs (DRF re-uses the
     cached body);
  2. lets the view run - with ATOMIC_REQUESTS the view's transaction has
     committed (or rolled back) by the time control returns here, so the
     buffer holds exactly the committed changes;
  3. writes the event outside the view's transaction, so a failed request is
     still logged (with success=false and no changes).

A failure to audit is logged and never affects the response.
"""
import logging

from . import context
from .recorder import finish_request, read_json_payload, should_watch

log = logging.getLogger(__name__)


class AuditMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not should_watch(request):
            return self.get_response(request)

        ctx = context.RequestAuditContext()
        try:
            ctx.payload = read_json_payload(request)
        except Exception:  # pragma: no cover - defensive
            log.exception('audit: could not read request payload')

        token = context.activate(ctx)
        try:
            response = self.get_response(request)
        finally:
            context.deactivate(token)

        try:
            finish_request(request, response, ctx)
        except Exception:
            log.exception('audit: could not record %s %s', request.method, request.path)
        return response
