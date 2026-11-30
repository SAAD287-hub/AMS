"""Sign-in events from Django's own auth signals (e.g. the /admin/ login).

The cookie-JWT API login records LOGIN / LOGIN_FAILED / LOGOUT explicitly in
ams/auth_views.py. Session logins never pass through there, so without these
receivers an admin-site sign-in — or a password-guessing run against it —
would leave no trace.
"""
from audit.models import AuditAction
from audit.recorder import record_auth_event


def on_logged_in(sender, request, user, **kwargs):
    if request is not None:
        record_auth_event(request, AuditAction.LOGIN, user=user, summary='Signed in')


def on_logged_out(sender, request, user, **kwargs):
    if request is not None and user is not None:
        record_auth_event(request, AuditAction.LOGOUT, user=user, summary='Signed out')


def on_login_failed(sender, credentials, request=None, **kwargs):
    # No request means authenticate() was called from a shell or a command.
    if request is None:
        return
    username = credentials.get('username') or credentials.get('email') or ''
    record_auth_event(request, AuditAction.LOGIN_FAILED, username=str(username)[:150])
