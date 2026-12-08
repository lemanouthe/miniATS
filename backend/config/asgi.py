"""Point d'entrée ASGI : /api/mcp/ va au serveur MCP, tout le reste à Django."""

import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

# Avant tout import qui touche aux modèles (django.setup()).
django_app = get_asgi_application()

from config.mcp import MCP_PATH, build_app  # noqa: E402


async def _method_not_allowed(send):
    await send({"type": "http.response.start", "status": 405, "headers": [(b"allow", b"POST")]})
    await send({"type": "http.response.body", "body": b""})


def build_application():
    mcp_app = build_app()

    async def application(scope, receive, send):
        # Django ne gère pas le lifespan : c'est lui qui démarre le serveur MCP.
        if scope["type"] == "lifespan":
            return await mcp_app(scope, receive, send)
        if scope["type"] == "http" and scope["path"].rstrip("/") == MCP_PATH.rstrip("/"):
            if scope["method"] == "GET":
                # Flux SSE inutile en mode stateless : il resterait ouvert indéfiniment (ping).
                return await _method_not_allowed(send)
            # /api/mcp et /api/mcp/ : pas de redirection, certains clients ne la suivent pas en POST.
            scope = {**scope, "path": MCP_PATH, "raw_path": MCP_PATH.encode()}
            return await mcp_app(scope, receive, send)
        return await django_app(scope, receive, send)

    return application


application = build_application()
