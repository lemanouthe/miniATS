import io
import secrets

import pytest
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image
from rest_framework.test import APIClient

from applications.models import Application

PASSWORD = "pass12345"

USER_DATA = {"email": "alice@example.com", "first_name": "Alice", "last_name": "Martin"}
OTHER_USER_DATA = {"email": "bob@example.com", "first_name": "Bob", "last_name": "Durand"}

PROFILE_DATA = {
    "job_title": "Développeuse React",
    "phone": "+33 6 12 34 56 78",
    "location": "Lyon",
    "linkedin_url": "https://www.linkedin.com/in/alice",
    "bio": "Front avant tout.",
}

APPLICATION_DATA = {"company": "Zenith", "position": "Dev full stack"}


@pytest.fixture(autouse=True)
def media_root(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    return tmp_path


@pytest.fixture
def user(db):
    return get_user_model().objects.create_user(password=PASSWORD, **USER_DATA)


@pytest.fixture
def other_user(db):
    return get_user_model().objects.create_user(password=PASSWORD, **OTHER_USER_DATA)


@pytest.fixture
def anon_client():
    return APIClient()


@pytest.fixture
def api_client(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


@pytest.fixture
def make_application(user):
    def make(**overrides):
        return Application.objects.create(**{"owner": user, **APPLICATION_DATA, **overrides})
    return make


@pytest.fixture
def make_image():
    def make(name="photo.png", size=(10, 10)):
        buf = io.BytesIO()
        Image.new("RGB", size, "blue").save(buf, format="PNG")
        return SimpleUploadedFile(name, buf.getvalue(), content_type="image/png")
    return make


@pytest.fixture
def make_mcp_token(user):
    """Jeton OAuth comme ceux émis aux connecteurs (haché en base). Renvoie la valeur brute."""
    from datetime import timedelta

    from django.utils import timezone
    from oauth2_provider.models import AccessToken, set_token_value
    from oauth2_provider.models import Application as OAuthClient

    client = OAuthClient.objects.create(
        name="Claude", client_type="public", authorization_grant_type="authorization-code",
        redirect_uris="https://claude.ai/api/mcp/auth_callback",
    )

    def make(owner=None, scope="applications:read applications:write", expires_in=3600, resource=None):
        raw = secrets.token_urlsafe(32)
        token = AccessToken(user=owner or user, application=client, scope=scope,
                            expires=timezone.now() + timedelta(seconds=expires_in), resource=resource or [])
        set_token_value(token, raw)
        token.save()
        return raw
    return make


@pytest.fixture
def mcp_token(make_mcp_token):
    return make_mcp_token()
