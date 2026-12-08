"""Serveur MCP de Mini ATS (connecteurs Claude et ChatGPT), servi sur /api/mcp/ par config/asgi.py.

Les jetons sont émis par le serveur OAuth de Mini ATS (django-oauth-toolkit, voir accounts/oauth.py).
Les outils sont déclarés dans applications/mcp_tools.py.
"""

import hashlib

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import get_user_model
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from oauth2_provider.models import get_access_token_model

MCP_PATH = "/api/mcp/"
READ_SCOPE = "applications:read"
WRITE_SCOPE = "applications:write"


def resource_url():
    """Identifiant de la ressource MCP (RFC 8707/9728), sans barre finale comme dans les métadonnées."""
    return settings.PUBLIC_URL + MCP_PATH.rstrip("/")


def _verify(raw_token):
    checksum = hashlib.sha256(raw_token.encode()).hexdigest()
    token = (
        get_access_token_model()
        .objects.select_related("user", "application")
        .filter(token_checksum=checksum)
        .first()
    )
    # Refusés : jeton inconnu ou expiré, jeton d'enregistrement de client (sans utilisateur
    # ni scope MCP), compte désactivé.
    if token is None or token.is_expired() or token.user is None or not token.user.is_active:
        return None
    scopes = [s for s in token.scope.split() if s in settings.MCP_SCOPES]
    if not scopes:
        return None
    # Jeton émis pour une autre ressource (RFC 8707). Sans « resource », il n'est pas restreint.
    # Comparaison par préfixe : /api/mcp/ couvre les jetons émis pour /api/mcp et /api/mcp/.
    if not token.allows_audience(settings.PUBLIC_URL + MCP_PATH):
        return None
    return AccessToken(
        token=raw_token,
        client_id=token.application.client_id if token.application else "",
        scopes=scopes,
        expires_at=int(token.expires.timestamp()),
        resource=resource_url(),
        subject=str(token.user_id),
    )


class DjangoTokenVerifier:
    """Vérifie les jetons Bearer contre la base de django-oauth-toolkit (jetons hachés)."""

    async def verify_token(self, token):
        return await sync_to_async(_verify)(token)


def current_user(scope):
    """Utilisateur du jeton de la requête MCP en cours. À appeler dans un thread synchrone (ORM)."""
    access_token = get_access_token()
    if access_token is None or access_token.subject is None:
        raise ToolError("Authentification requise.")
    if scope not in access_token.scopes:
        raise ToolError(f"Accès refusé : cette autorisation n'inclut pas « {settings.MCP_SCOPES[scope]} ».")
    user = get_user_model().objects.filter(pk=access_token.subject, is_active=True).first()
    if user is None:
        raise ToolError("Compte introuvable ou désactivé.")
    return user


server = MCPServer(
    name="mini-ats",
    title="Mini ATS",
    version="1.0.0",
    instructions=(
        "Mini ATS suit les candidatures de l'utilisateur : entreprise, poste, statut "
        "(to_apply, applied, interview, offer, rejected), lien de l'offre, notes et date de candidature. "
        "Utiliser list_applications pour chercher, get_stats pour un bilan. "
        "Demander confirmation avant delete_application."
    ),
    token_verifier=DjangoTokenVerifier(),
    auth=AuthSettings(
        issuer_url=settings.PUBLIC_URL,
        resource_server_url=resource_url(),
        required_scopes=[],  # contrôlés outil par outil (lecture / écriture)
        validate_token_resource=False,  # vérifié par DjangoTokenVerifier
    ),
)


def transport_security():
    # Protection DNS rebinding : mêmes hôtes que Django, ports quelconques.
    if "*" in settings.ALLOWED_HOSTS:
        return TransportSecuritySettings(enable_dns_rebinding_protection=False)
    origins = [*settings.CSRF_TRUSTED_ORIGINS, *settings.CORS_ALLOWED_ORIGINS]
    if settings.DEBUG:
        # MCP Inspector en local
        origins += ["http://localhost:*", "http://127.0.0.1:*"]
    return TransportSecuritySettings(
        allowed_hosts=[h for host in settings.ALLOWED_HOSTS for h in (host, f"{host}:*")],
        allowed_origins=origins,
    )


def build_app():
    # Déclare les outils sur `server` (import différé : les modèles exigent django.setup()).
    import applications.mcp_tools  # noqa: F401

    # Stateless + JSON : ni session en mémoire ni SSE, compatible avec plusieurs workers.
    # Chaque appel crée un nouveau gestionnaire de sessions (démarrable une seule fois).
    return server.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=True,
        transport_security=transport_security(),
    )
