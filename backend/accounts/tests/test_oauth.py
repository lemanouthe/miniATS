import base64
import hashlib
import json
import secrets
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from django.core.cache import cache
from django.test import Client
from oauth2_provider.models import AccessToken, Application

from accounts.oauth import LOGIN_ATTEMPTS, REGISTRATIONS_PER_HOUR, redirect_uri_allowed
from conftest import PASSWORD, USER_DATA

CLAUDE_CALLBACK = "https://claude.ai/api/mcp/auth_callback"
RESOURCE = "http://testserver/api/mcp"


@pytest.fixture(autouse=True)
def clear_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def client():
    return Client()


def register(client, **metadata):
    body = {"client_name": "Claude", "redirect_uris": [CLAUDE_CALLBACK], "token_endpoint_auth_method": "none",
            **metadata}
    return client.post("/oauth/register/", json.dumps(body), content_type="application/json")


def pkce():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def authorize_url(client_id, challenge, **extra):
    params = {"response_type": "code", "client_id": client_id, "redirect_uri": CLAUDE_CALLBACK,
              "state": "xyz", "code_challenge": challenge, "code_challenge_method": "S256",
              "resource": RESOURCE, **extra}
    return "/oauth/authorize/?" + urlencode(params)


def authorize(client, client_id, challenge):
    """Connexion puis consentement : renvoie les paramètres de la redirection vers le client."""
    url = authorize_url(client_id, challenge)
    res = client.get(url)
    assert res.status_code == 302 and res["Location"].startswith("/oauth/login/")

    res = client.post(res["Location"], {"username": USER_DATA["email"], "password": PASSWORD})
    assert res.status_code == 302
    res = client.get(res["Location"])
    assert res.status_code == 200
    data = {f.name: f.value() for f in res.context["form"] if f.is_hidden}

    res = client.post(url, {**{k: v for k, v in data.items() if v is not None}, "allow": "Autoriser"})
    assert res.status_code == 302
    location = urlsplit(res["Location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == CLAUDE_CALLBACK
    return {k: v[0] for k, v in parse_qs(location.query).items()}


def exchange(client, client_id, code, verifier):
    return client.post("/oauth/token/", {
        "grant_type": "authorization_code", "client_id": client_id, "code": code,
        "redirect_uri": CLAUDE_CALLBACK, "code_verifier": verifier, "resource": RESOURCE,
    })


# --- Découverte ---------------------------------------------------------------

def test_authorization_server_metadata(client, db):
    res = client.get("/.well-known/oauth-authorization-server")
    assert res.status_code == 200
    data = res.json()
    assert data["issuer"] == "http://testserver"
    assert data["authorization_endpoint"] == "http://testserver/oauth/authorize/"
    assert data["token_endpoint"] == "http://testserver/oauth/token/"
    assert data["registration_endpoint"] == "http://testserver/oauth/register/"
    assert data["code_challenge_methods_supported"] == ["S256"]
    assert data["grant_types_supported"] == ["authorization_code", "refresh_token"]
    assert data["response_types_supported"] == ["code"]
    assert data["authorization_response_iss_parameter_supported"] is True
    assert set(data["scopes_supported"]) == {"applications:read", "applications:write"}


@pytest.mark.parametrize("path, resource", [
    ("/.well-known/oauth-protected-resource", "http://testserver"),
    ("/.well-known/oauth-protected-resource/api/mcp", "http://testserver/api/mcp"),
])
def test_protected_resource_metadata(client, db, path, resource):
    data = client.get(path).json()
    assert data["resource"] == resource
    assert data["authorization_servers"] == ["http://testserver"]


def test_discovery_is_not_swallowed_by_the_spa(client, db, settings, tmp_path):
    (tmp_path / "index.html").write_text("<div id=root>")
    settings.FRONTEND_DIST = tmp_path
    assert client.get("/.well-known/inconnu").status_code == 404
    assert client.get("/oauth/inconnu/").status_code == 404


def test_cors_open_on_oauth_endpoints_only(client, db):
    origin = {"HTTP_ORIGIN": "http://localhost:6274"}
    assert client.get("/.well-known/oauth-authorization-server", **origin)["Access-Control-Allow-Origin"]
    res = client.options("/oauth/token/", HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST", **origin)
    assert res["Access-Control-Allow-Origin"] == "http://localhost:6274"
    assert "Access-Control-Allow-Credentials" not in res
    res = client.options("/api/applications/", HTTP_ACCESS_CONTROL_REQUEST_METHOD="GET", **origin)
    assert "Access-Control-Allow-Origin" not in res


# --- Enregistrement dynamique ---------------------------------------------------

@pytest.mark.parametrize("uri, allowed", [
    ("https://claude.ai/api/mcp/auth_callback", True),
    ("https://claude.com/api/mcp/auth_callback", True),
    ("https://chatgpt.com/connector_platform_oauth_redirect", True),
    ("https://chatgpt.com/connector/oauth/abc123", True),
    ("http://localhost:6274/oauth/callback", True),
    ("http://127.0.0.1:33418/callback", True),
    ("https://claude.ai/api/mcp/auth_callback/../evil", False),
    ("https://evil.example/api/mcp/auth_callback", False),
    ("https://chatgpt.com.evil.example/connector/oauth/x", False),
    ("https://user@claude.ai/api/mcp/auth_callback", False),
    ("http://claude.ai/api/mcp/auth_callback", False),
    ("http://localhost.evil.example/cb", False),
])
def test_redirect_uri_allowlist(uri, allowed):
    assert redirect_uri_allowed(uri) is allowed


def test_register_public_client(client, db):
    res = register(client)
    assert res.status_code == 201
    data = res.json()
    assert "client_secret" not in data
    app = Application.objects.get(client_id=data["client_id"])
    assert (app.name, app.client_type, app.authorization_grant_type) == ("Claude", "public", "authorization-code")


def test_register_confidential_client_returns_secret(client, db):
    res = register(client, token_endpoint_auth_method="client_secret_post")
    assert res.status_code == 201
    assert res.json()["client_secret"]


def test_register_rejects_unknown_redirect_uri(client, db):
    res = register(client, redirect_uris=[CLAUDE_CALLBACK, "https://evil.example/cb"])
    assert res.status_code == 400
    assert res.json()["error"] == "invalid_redirect_uri"
    assert not Application.objects.exists()


@pytest.mark.parametrize("grant_types", [["client_credentials"], ["password"], ["implicit"]])
def test_register_rejects_other_grant_types(client, db, grant_types):
    res = register(client, grant_types=grant_types)
    assert res.status_code == 400
    assert not Application.objects.exists()


def test_register_is_rate_limited(client, db):
    for _ in range(REGISTRATIONS_PER_HOUR):
        assert register(client).status_code == 201
    assert register(client).status_code == 429


# --- Flux complet -------------------------------------------------------------

def test_full_flow_issues_user_token_bound_to_resource(client, user):
    client_id = register(client).json()["client_id"]
    verifier, challenge = pkce()

    params = authorize(client, client_id, challenge)
    assert params["state"] == "xyz"
    assert params["iss"] == "http://testserver"  # RFC 9207, requis par ChatGPT

    res = exchange(client, client_id, params["code"], verifier)
    assert res.status_code == 200
    tokens = res.json()
    assert tokens["token_type"] == "Bearer"
    assert tokens["expires_in"] == 3600
    assert set(tokens["scope"].split()) == {"applications:read", "applications:write"}

    token = AccessToken.objects.get(token_checksum=hashlib.sha256(tokens["access_token"].encode()).hexdigest())
    assert token.user == user
    assert token.token == ""  # haché en base
    assert token.allows_audience(RESOURCE)
    assert not token.allows_audience("https://autre.example/api")

    # Rafraîchissement : nouveau couple, l'ancien refresh token ne sert plus
    res = client.post("/oauth/token/", {"grant_type": "refresh_token", "client_id": client_id,
                                        "refresh_token": tokens["refresh_token"]})
    assert res.status_code == 200
    assert res.json()["refresh_token"] != tokens["refresh_token"]


def test_consent_is_not_asked_again_for_same_client(client, user):
    client_id = register(client).json()["client_id"]
    verifier, challenge = pkce()
    params = authorize(client, client_id, challenge)
    assert exchange(client, client_id, params["code"], verifier).status_code == 200

    res = client.get(authorize_url(client_id, pkce()[1]))
    assert res.status_code == 302 and res["Location"].startswith(CLAUDE_CALLBACK)


def test_denied_consent_returns_access_denied(client, user):
    client_id = register(client).json()["client_id"]
    _, challenge = pkce()
    url = authorize_url(client_id, challenge)
    client.force_login(user)
    res = client.get(url)
    hidden = {f.name: f.value() for f in res.context["form"] if f.is_hidden}

    res = client.post(url, {k: v for k, v in hidden.items() if v is not None})
    assert res.status_code == 302
    assert parse_qs(urlsplit(res["Location"]).query)["error"] == ["access_denied"]


def test_pkce_is_required(client, user):
    client_id = register(client).json()["client_id"]
    client.force_login(user)
    url = authorize_url(client_id, "x")
    url = url.replace("&code_challenge=x&code_challenge_method=S256", "")
    res = client.get(url)
    assert res.status_code == 302
    assert parse_qs(urlsplit(res["Location"]).query)["error"] == ["invalid_request"]


def test_wrong_code_verifier_is_rejected(client, user):
    client_id = register(client).json()["client_id"]
    _, challenge = pkce()
    params = authorize(client, client_id, challenge)
    res = exchange(client, client_id, params["code"], "mauvais-verifier-" + "x" * 40)
    assert res.status_code == 400
    assert res.json()["error"] == "invalid_grant"


def test_unregistered_redirect_uri_is_not_redirected_to(client, user):
    client_id = register(client).json()["client_id"]
    _, challenge = pkce()
    client.force_login(user)
    res = client.get(authorize_url(client_id, challenge, redirect_uri="https://evil.example/cb"))
    assert res.status_code == 400  # page d'erreur, pas de redirection
    assert res.context["error"]


# --- Page de connexion -----------------------------------------------------------

def test_login_page_renders(client, db):
    res = client.get("/oauth/login/?next=/oauth/authorize/")
    assert res.status_code == 200
    assert "Connectez-vous" in res.content.decode()


def test_login_rejects_bad_password(client, user):
    res = client.post("/oauth/login/", {"username": USER_DATA["email"], "password": "faux"})
    assert res.status_code == 200
    assert "Email ou mot de passe incorrect" in res.content.decode()


def test_login_locks_after_too_many_failures(client, user):
    for _ in range(LOGIN_ATTEMPTS):
        client.post("/oauth/login/", {"username": USER_DATA["email"], "password": "faux"})
    # Même le bon mot de passe est refusé pendant le blocage
    res = client.post("/oauth/login/", {"username": USER_DATA["email"].upper(), "password": PASSWORD})
    assert res.status_code == 429
    assert "Trop de tentatives" in res.content.decode()
    assert "_auth_user_id" not in client.session


def test_login_does_not_redirect_offsite(client, user):
    res = client.post("/oauth/login/?next=https://evil.example/",
                      {"username": USER_DATA["email"], "password": PASSWORD})
    assert res.status_code == 302
    assert not res["Location"].startswith("https://evil.example")


def test_registration_update_cannot_bypass_redirect_allowlist(client, db):
    reg = register(client).json()
    auth = {"HTTP_AUTHORIZATION": f"Bearer {reg['registration_access_token']}"}
    url = f"/oauth/register/{reg['client_id']}/"
    evil = {"client_name": "Claude", "redirect_uris": ["https://evil.example/cb"], "token_endpoint_auth_method": "none"}

    res = client.put(url, json.dumps(evil), content_type="application/json", **auth)
    assert res.status_code == 400
    assert res.json()["error"] == "invalid_redirect_uri"
    assert Application.objects.get(client_id=reg["client_id"]).redirect_uris == CLAUDE_CALLBACK

    # Une modification vers une URL autorisée reste possible
    ok = {**evil, "redirect_uris": ["https://claude.com/api/mcp/auth_callback"]}
    res = client.put(url, json.dumps(ok), content_type="application/json", **auth)
    assert res.status_code == 200
