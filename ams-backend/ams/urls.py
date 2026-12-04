"""
URL configuration for ams project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from ams.auth_views import CookieLoginView, CookieRefreshView, CookieLogoutView, CsrfTokenView
from ams.capabilities_view import capabilities as capabilities_view
from ams.voice import VoicePermitView

urlpatterns = [
    path('admin/', admin.site.urls),
    # Cookie-based JWT auth (httpOnly, XSS-safe)
    path('auth/cookie/login/', CookieLoginView.as_view(), name='cookie-login'),
    path('auth/cookie/csrf/', CsrfTokenView.as_view(), name='cookie-csrf'),
    path('auth/cookie/refresh/', CookieRefreshView.as_view(), name='cookie-refresh'),
    path('auth/cookie/logout/', CookieLogoutView.as_view(), name='cookie-logout'),
    path('auth/capabilities/', capabilities_view, name='auth-capabilities'),
    path('auth/voice-permit/', VoicePermitView.as_view(), name='voice-permit'),
    # Djoser endpoints (only /auth/users/me/ for identity bootstrap; every
    # write action is locked via DJOSER['PERMISSIONS'] in settings.py).
    # We DO NOT mount djoser.urls.jwt: /auth/jwt/create/ would be a parallel,
    # less-rate-limited, CSRF-exempt login path. Clients use /auth/cookie/login/.
    path('auth/', include('djoser.urls')),
    
    # App endpoints
    path('api/users/', include('user_management.urls')),
    path('api/inventory/', include('inventory.urls')),
    path('api/notifications/', include('notifications.urls')),
    path('api/ai/', include('ai_assistant.urls')),
    path('api/audit/', include('audit.urls')),
]

if settings.ENABLE_SILK:
    urlpatterns.append(path('silk/', include('silk.urls', namespace='silk')))

# Media is served locally only while DEBUG=True; the deployment web server
# serves MEDIA_ROOT when DEBUG=False. Inspection documents are never served
# from here: they go through the authenticated, scope-checked
# /api/inventory/inspections/<id>/documents/<doc>/download/ view (audit M-9).
if settings.DEBUG:
    from django.urls import re_path
    from django.views.static import serve as serve_media

    urlpatterns += [
        re_path(
            r'^%s(?!inspection_docs/)(?P<path>.*)$' % settings.MEDIA_URL.lstrip('/'),
            serve_media,
            {'document_root': settings.MEDIA_ROOT},
        ),
    ]
