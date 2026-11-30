import logging

from django.conf import settings
from django.contrib.auth import authenticate
from django.contrib.auth.models import User, update_last_login
from django.middleware.csrf import get_token, rotate_token
from rest_framework.authentication import SessionAuthentication
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle, SimpleRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.tokens import RefreshToken

from audit.models import AuditAction
from audit.recorder import record_auth_event

log = logging.getLogger(__name__)


class LoginRateThrottle(AnonRateThrottle):
    """Login attempts per IP to limit brute-force. Rate from DEFAULT_THROTTLE_RATES['login']."""
    scope = 'login'


class LoginUsernameRateThrottle(SimpleRateThrottle):
    """Per-username throttle on login. Catches distributed-IP brute-force
    targeting a single account where the IP-only throttle does not help.

    Keys on the normalized submitted username. Non-string / empty bodies
    skip the throttle (the view returns 400 anyway).
    """
    scope = 'login_username'

    def get_cache_key(self, request, view):
        username = request.data.get('username') if hasattr(request, 'data') else None
        if not isinstance(username, str) or not username.strip():
            return None
        return self.cache_format % {
            'scope': self.scope,
            'ident': username.strip().lower(),
        }

ACCESS_COOKIE = 'ams_access'
REFRESH_COOKIE = 'ams_refresh'


class CsrfTokenView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        response = Response({'csrfToken': get_token(request)})
        response['Cache-Control'] = 'no-store'
        return response


def _set_token_cookies(response, access_token: str, refresh_token: str | None = None):
    secure = settings.COOKIE_SECURE
    samesite = 'Lax'

    response.set_cookie(
        ACCESS_COOKIE,
        access_token,
        max_age=int(settings.SIMPLE_JWT['ACCESS_TOKEN_LIFETIME'].total_seconds()),
        httponly=True,
        secure=secure,
        samesite=samesite,
        path='/',
        domain=settings.COOKIE_DOMAIN,
    )
    if refresh_token is not None:
        response.set_cookie(
            REFRESH_COOKIE,
            refresh_token,
            max_age=int(settings.SIMPLE_JWT['REFRESH_TOKEN_LIFETIME'].total_seconds()),
            httponly=True,
            secure=secure,
            samesite=samesite,
            path='/',
            domain=settings.COOKIE_DOMAIN,
        )


def _blacklist_outstanding_refresh_tokens(user) -> None:
    """Blacklist every outstanding refresh token for the user.

    Safe to call even when there are none. Used on login and on password
    change to invalidate previously leaked sessions.
    """
    try:
        from rest_framework_simplejwt.token_blacklist.models import OutstandingToken
    except Exception:  # pragma: no cover - app always installed in this project
        return
    for outstanding in OutstandingToken.objects.filter(user=user):
        try:
            RefreshToken(outstanding.token).blacklist()
        except TokenError:
            # Already blacklisted / expired; nothing to do.
            continue


class CookieLoginView(APIView):
    """
    POST /auth/cookie/login/
    Body: { username, password }
    On success sets ams_access and ams_refresh httpOnly cookies.
    Returns 200 with { "detail": "Login successful." }
    """
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [LoginRateThrottle, LoginUsernameRateThrottle]

    def post(self, request):
        SessionAuthentication().enforce_csrf(request)
        username = request.data.get('username')
        password = request.data.get('password')

        if not username or not password:
            record_auth_event(
                request, AuditAction.LOGIN_FAILED,
                username=username if isinstance(username, str) else '',
            )
            return Response(
                {'detail': 'username and password are required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user = authenticate(request, username=username, password=password)
        if user is None:
            # Uniform response for every failure path (wrong password, no such
            # user, inactive account). The previous code returned 403 'Account
            # disabled.' when the submitted password matched a disabled user's
            # hash, which doubled as a user-enumeration oracle. We log the
            # disabled-login attempt server-side instead.
            if username:
                try:
                    inactive = User.objects.filter(username=username, is_active=False).first()
                    if inactive is not None:
                        log.info(
                            'login attempt against disabled account username=%r',
                            username,
                        )
                except Exception:  # pragma: no cover - logging must never break login
                    pass
            # Audit the attempt under the submitted username (never the password).
            record_auth_event(
                request, AuditAction.LOGIN_FAILED,
                username=username if isinstance(username, str) else '',
            )
            return Response(
                {'detail': 'Invalid credentials.'},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        # Revoke any refresh tokens issued to this user before this login so a
        # stolen ams_refresh cookie cannot survive a fresh login from the
        # legitimate user. Access cookies are stateless and will expire on
        # their own ACCESS_TOKEN_LIFETIME.
        _blacklist_outstanding_refresh_tokens(user)

        rotate_token(request)
        update_last_login(None, user)
        refresh = RefreshToken.for_user(user)
        response = Response({'detail': 'Login successful.'}, status=status.HTTP_200_OK)
        _set_token_cookies(response, str(refresh.access_token), str(refresh))
        record_auth_event(request, AuditAction.LOGIN, user=user, summary='Signed in')
        return response


class CookieRefreshView(APIView):
    """
    POST /auth/cookie/refresh/
    Reads ams_refresh cookie, returns a new ams_access cookie.
    No throttle: a valid refresh cookie is required, so there is no
    brute-force risk, and the global anonymous throttle would wrongly
    block legitimate silent refreshes.
    """
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = []  # exempt from global throttle

    def post(self, request):
        SessionAuthentication().enforce_csrf(request)
        raw_refresh = request.COOKIES.get(REFRESH_COOKIE)
        if not raw_refresh:
            return Response(
                {'detail': 'No refresh token cookie found.'},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        # Validate and extract user_id BEFORE the rotate+blacklist step below
        # (TokenRefreshSerializer with BLACKLIST_AFTER_ROTATION blacklists the
        # incoming refresh, so re-reading the user id after serializer.is_valid()
        # would raise TokenError even for a legitimately valid request).
        try:
            user_id = RefreshToken(raw_refresh).get('user_id')
        except (TokenError, InvalidToken) as exc:
            log.info('refresh rejected: %s', exc)
            return Response(
                {'detail': 'Invalid or expired session.'},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        # Re-check account activity: SimpleJWT only validates the signature
        # and lifetime, so without this an admin-disabled user would keep
        # receiving fresh access tokens until the refresh itself expired.
        if user_id is not None:
            db_user = User.objects.select_related('profile').filter(pk=user_id).first()
            profile_active = getattr(getattr(db_user, 'profile', None), 'is_active', True)
            if db_user is None or not db_user.is_active or not profile_active:
                log.info('refresh rejected: disabled user_id=%s', user_id)
                return Response(
                    {'detail': 'Invalid or expired session.'},
                    status=status.HTTP_401_UNAUTHORIZED,
                )

        try:
            serializer = TokenRefreshSerializer(data={'refresh': raw_refresh})
            serializer.is_valid(raise_exception=True)
        except (TokenError, InvalidToken) as exc:
            # Do not leak SimpleJWT's distinguishable exception strings
            # ("Token is invalid or expired", "Token is blacklisted", ...)
            # — they would let an attacker who grabbed a refresh cookie probe
            # its status. Return a single opaque message; log the detail.
            log.info('refresh rejected: %s', exc)
            return Response(
                {'detail': 'Invalid or expired session.'},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        access = serializer.validated_data['access']
        refresh = serializer.validated_data.get('refresh')
        response = Response({'detail': 'Token refreshed.'}, status=status.HTTP_200_OK)
        if refresh:
            _set_token_cookies(response, access, refresh)
        else:
            _set_token_cookies(response, access)
        return response


class CookieLogoutView(APIView):
    """
    POST /auth/cookie/logout/
    Clears auth cookies. Requires authentication so accidental calls from
    unauthenticated clients don't silently fail in a confusing way.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        raw_refresh = request.COOKIES.get(REFRESH_COOKIE)
        if raw_refresh:
            try:
                RefreshToken(raw_refresh).blacklist()
            except TokenError:
                pass  # An invalid/already-revoked token must not prevent logout.
        record_auth_event(request, AuditAction.LOGOUT, user=request.user, summary='Signed out')
        response = Response({'detail': 'Logged out.'}, status=status.HTTP_200_OK)
        response.delete_cookie(ACCESS_COOKIE, path='/', domain=settings.COOKIE_DOMAIN)
        response.delete_cookie(REFRESH_COOKIE, path='/', domain=settings.COOKIE_DOMAIN)
        return response
