"""Serveur MCP de Mini ATS (connecteurs Claude et ChatGPT), servi sur /api/mcp/ par config/asgi.py."""

from django.conf import settings
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

MCP_PATH = "/api/mcp/"

server = MCPServer(
    name="mini-ats",
    title="Mini ATS",
    version="1.0.0",
    instructions="Suivi des candidatures de l'utilisateur : entreprises, postes, statuts et notes.",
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
    # Stateless + JSON : ni session en mémoire ni SSE, compatible avec plusieurs workers.
    # Chaque appel crée un nouveau gestionnaire de sessions (démarrable une seule fois).
    return server.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=True,
        transport_security=transport_security(),
    )
