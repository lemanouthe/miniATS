from django.apps import AppConfig


def _cors_for_oauth_clients(sender, request, **kwargs):
    from .oauth import CORS_OPEN_PATHS

    return request.path.startswith(CORS_OPEN_PATHS)


class AccountsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "accounts"

    def ready(self):
        from corsheaders.signals import check_request_enabled

        # Endpoints OAuth publics et sans cookie : appelables depuis un navigateur (MCP Inspector…)
        check_request_enabled.connect(_cors_for_oauth_clients, dispatch_uid="oauth-cors")
