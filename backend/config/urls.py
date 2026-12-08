from django.conf import settings
from django.contrib import admin
from django.urls import include, path, re_path
from django.views.static import serve
from oauth2_provider import views as oauth_views
from oauth2_provider.urls import metadata_urlpatterns
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from accounts.oauth import ConnectorLoginView, ConnectorRegistrationManagementView, ConnectorRegistrationView
from accounts.views import MeView

from .views import health, spa_index

# OAuth des connecteurs MCP. Pas de gestion d'applications ni de device flow.
oauth_urlpatterns = [
    *metadata_urlpatterns,  # /.well-known/oauth-authorization-server et oauth-protected-resource
    path("oauth/authorize/", oauth_views.AuthorizationView.as_view(), name="authorize"),
    path("oauth/token/", oauth_views.TokenView.as_view(), name="token"),
    path("oauth/revoke_token/", oauth_views.RevokeTokenView.as_view(), name="revoke-token"),
    path("oauth/register/", ConnectorRegistrationView.as_view(), name="dcr-register"),
    path(
        "oauth/register/<str:client_id>/",
        ConnectorRegistrationManagementView.as_view(),
        name="dcr-register-management",
    ),
]

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/health/", health, name="health"),
    path("api/auth/token/", TokenObtainPairView.as_view(), name="token_obtain_pair"),
    path("api/auth/token/refresh/", TokenRefreshView.as_view(), name="token_refresh"),
    path("api/auth/me/", MeView.as_view(), name="me"),
    path("api/", include("applications.urls")),
    path("oauth/login/", ConnectorLoginView.as_view(), name="oauth_login"),
    path("", include((oauth_urlpatterns, "oauth2_provider"))),
]

if settings.SERVE_MEDIA:
    urlpatterns += [re_path(r"^media/(?P<path>.*)$", serve, {"document_root": settings.MEDIA_ROOT})]

# routes du front React
urlpatterns += [re_path(r"^(?!api/|admin/|static/|media/|oauth/|\.well-known/).*$", spa_index)]
