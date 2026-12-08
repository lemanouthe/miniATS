"""Serveur OAuth des connecteurs MCP : filtrage de l'enregistrement dynamique et page de connexion."""

import json
import logging
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.auth.views import LoginView
from django.core.cache import cache
from django.http import JsonResponse
from oauth2_provider.views import DynamicClientRegistrationManagementView, DynamicClientRegistrationView

logger = logging.getLogger(__name__)

LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "[::1]"}
ALLOWED_GRANT_TYPES = {"authorization_code", "refresh_token"}

REGISTRATIONS_PER_HOUR = 20
LOGIN_ATTEMPTS = 10
LOGIN_LOCK_SECONDS = 15 * 60

# Chemins appelés par des clients OAuth (sans cookie) : CORS ouvert, voir AccountsConfig.ready()
CORS_OPEN_PATHS = ("/.well-known/", "/oauth/token/", "/oauth/register/", "/oauth/revoke_token/")


def client_ip(request):
    # nginx-proxy pose X-Real-IP ; REMOTE_ADDR serait l'IP du proxy.
    return request.META.get("HTTP_X_REAL_IP") or request.META.get("REMOTE_ADDR", "")


def redirect_uri_allowed(uri):
    parts = urlsplit(uri)
    if parts.username or parts.password or parts.fragment:
        return False
    # Applications locales (Claude Code, MCP Inspector…) : port libre, RFC 8252
    if parts.scheme in ("http", "https") and parts.netloc.rsplit(":", 1)[0] in LOOPBACK_HOSTS:
        return True
    for allowed in settings.OAUTH_REDIRECT_URIS:
        if allowed.endswith("*"):
            prefix = urlsplit(allowed[:-1])
            if (parts.scheme, parts.netloc) == (prefix.scheme, prefix.netloc) and parts.path.startswith(
                prefix.path
            ):
                return True
        elif uri == allowed:
            return True
    return False


def _rate_limited(key, limit, seconds):
    cache.add(key, 0, seconds)
    try:
        count = cache.incr(key)
    except ValueError:  # clé expirée entre add() et incr()
        cache.set(key, 1, seconds)
        count = 1
    return count > limit


def _registration_error(error, description, status=400):
    return JsonResponse({"error": error, "error_description": description}, status=status)


def _metadata_error(request):
    """Vérifie redirect_uris et grant_types d'une requête RFC 7591/7592. Renvoie la réponse d'erreur ou None."""
    try:
        data = json.loads(request.body)
    except ValueError:
        return None  # la vue parente renvoie l'erreur RFC 7591
    if not isinstance(data, dict):
        return None
    redirect_uris = data.get("redirect_uris")
    if isinstance(redirect_uris, list):
        refused = [u for u in redirect_uris if not isinstance(u, str) or not redirect_uri_allowed(u)]
        if refused:
            # Visible dans les logs : à ajouter à OAUTH_REDIRECT_URIS si le client est légitime
            logger.warning("Enregistrement OAuth refusé, redirect_uris non autorisées : %s", refused)
            return _registration_error(
                "invalid_redirect_uri", f"URL de retour non autorisée : {', '.join(map(str, refused))}"
            )
    grant_types = data.get("grant_types", ["authorization_code"])
    if isinstance(grant_types, list) and not set(grant_types) <= ALLOWED_GRANT_TYPES:
        return _registration_error("invalid_client_metadata", "Seuls authorization_code et refresh_token sont acceptés.")
    return None


class ConnectorRegistrationView(DynamicClientRegistrationView):
    """RFC 7591 ouvert à tous, mais limité aux URL de retour connues et au flux code + PKCE."""

    def post(self, request, *args, **kwargs):
        if _rate_limited(f"oauth-dcr:{client_ip(request)}", REGISTRATIONS_PER_HOUR, 3600):
            return _registration_error("too_many_requests", "Trop d'enregistrements, réessayez plus tard.", 429)
        if error := _metadata_error(request):
            return error
        response = super().post(request, *args, **kwargs)
        if response.status_code == 201:
            body = json.loads(response.content)
            logger.info("Client OAuth enregistré : %s (%s)", body.get("client_name", "?"), body["client_id"])
        return response


class ConnectorRegistrationManagementView(DynamicClientRegistrationManagementView):
    """RFC 7592 : un client ne peut pas contourner la liste des URL de retour en modifiant son enregistrement."""

    def put(self, request, *args, **kwargs):
        if error := _metadata_error(request):
            return error
        return super().put(request, *args, **kwargs)


class ConnectorLoginView(LoginView):
    """Connexion par email et mot de passe pendant le flux OAuth, avec blocage après trop d'échecs."""

    template_name = "oauth/login.html"

    def _attempts_key(self):
        email = self.request.POST.get("username", "").strip().lower()
        return f"oauth-login:{email}"

    def post(self, request, *args, **kwargs):
        if cache.get(self._attempts_key(), 0) >= LOGIN_ATTEMPTS:
            # Formulaire non lié : on ne tente même pas l'authentification.
            form = self.get_form_class()(request=request)
            context = self.get_context_data(form=form, locked=True)
            return self.render_to_response(context, status=429)
        return super().post(request, *args, **kwargs)

    def form_invalid(self, form):
        _rate_limited(self._attempts_key(), LOGIN_ATTEMPTS, LOGIN_LOCK_SECONDS)
        return super().form_invalid(form)

    def form_valid(self, form):
        cache.delete(self._attempts_key())
        return super().form_valid(form)
