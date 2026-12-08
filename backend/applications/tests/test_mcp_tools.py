import json
from datetime import date

import pytest

from applications.models import Application
from config.tests.asgi_client import mcp_request, run_with_lifespan

ALL_TOOLS = {
    "list_applications", "get_application", "get_stats", "get_profile",
    "create_application", "update_application", "delete_application", "search", "fetch",
}


def call(token, tool=None, method="tools/call", **arguments):
    params = {"name": tool, "arguments": arguments} if tool else None
    [res] = run_with_lifespan(mcp_request(method, params, token))
    return res


def result(token, tool, **arguments):
    """Appel d'outil réussi : renvoie le contenu structuré."""
    res = call(token, tool, **arguments)
    assert res["status"] == 200, res
    body = json.loads(res["body"])["result"]
    assert not body.get("isError"), body["content"][0]["text"]
    return body["structuredContent"]


def error(token, tool, **arguments):
    """Appel d'outil refusé : renvoie le message lu par le modèle."""
    body = json.loads(call(token, tool, **arguments)["body"])["result"]
    assert body["isError"] is True
    return body["content"][0]["text"]


# --- Authentification -----------------------------------------------------------

def test_missing_token_gets_oauth_challenge(db, settings):
    res = call(None, method="tools/list")
    assert res["status"] == 401
    challenge = res["headers"]["www-authenticate"]
    assert challenge.startswith("Bearer")
    # Indique où trouver le serveur OAuth (RFC 9728) : déclenche le bouton « Connecter »
    assert f'resource_metadata="{settings.PUBLIC_URL}/.well-known/oauth-protected-resource/api/mcp"' in challenge


@pytest.mark.parametrize("token_kwargs", [
    {"expires_in": -1},
    {"scope": "oauth2_provider:registration"},  # jeton d'enregistrement de client (RFC 7592)
    {"resource": ["https://autre.example/api"]},  # émis pour une autre ressource (RFC 8707)
])
def test_invalid_tokens_are_rejected(make_mcp_token, token_kwargs):
    assert call(make_mcp_token(**token_kwargs), method="tools/list")["status"] == 401


def test_unknown_token_is_rejected(db):
    assert call("jeton-inconnu", method="tools/list")["status"] == 401


def test_inactive_user_is_rejected(user, mcp_token):
    user.is_active = False
    user.save()
    assert call(mcp_token, method="tools/list")["status"] == 401


@pytest.mark.parametrize("resource", ["http://localhost:8000/api/mcp", "http://localhost:8000/api/mcp/"])
def test_token_bound_to_this_resource_is_accepted(make_mcp_token, settings, resource):
    settings.PUBLIC_URL = "http://localhost:8000"
    assert call(make_mcp_token(resource=[resource]), method="tools/list")["status"] == 200


def test_tools_list(mcp_token):
    res = call(mcp_token, method="tools/list")
    tools = {t["name"]: t for t in json.loads(res["body"])["result"]["tools"]}
    assert set(tools) == ALL_TOOLS
    assert tools["delete_application"]["annotations"]["destructiveHint"] is True
    assert tools["list_applications"]["annotations"]["readOnlyHint"] is True
    assert tools["update_application"]["annotations"]["idempotentHint"] is True


def test_read_only_token_cannot_write(make_mcp_token):
    token = make_mcp_token(scope="applications:read")
    assert result(token, "list_applications")["count"] == 0
    assert "Accès refusé" in error(token, "create_application", company="X", position="Y")
    assert not Application.objects.exists()


# --- Isolation entre utilisateurs -------------------------------------------------

@pytest.fixture
def bobs_application(other_user):
    return Application.objects.create(owner=other_user, company="Secret", position="Poste de Bob")


def test_user_never_sees_other_users_applications(make_application, bobs_application, mcp_token):
    make_application(company="Zenith")
    listed = result(mcp_token, "list_applications")
    assert [a["company"] for a in listed["results"]] == ["Zenith"]
    assert result(mcp_token, "search", query="Secret")["results"] == []
    assert result(mcp_token, "get_stats")["total"] == 1

    for tool in ("get_application", "update_application", "delete_application"):
        extra = {"notes": "piraté"} if tool == "update_application" else {}
        assert "introuvable" in error(mcp_token, tool, id=bobs_application.pk, **extra)
    assert "introuvable" in error(mcp_token, "fetch", id=str(bobs_application.pk))

    bobs_application.refresh_from_db()
    assert bobs_application.notes == ""


# --- Lecture ------------------------------------------------------------------

def test_list_filters_search_and_pagination(make_application, mcp_token):
    make_application(company="Alpha", position="Dev React", status="applied", applied_at=date(2026, 3, 1))
    make_application(company="Beta", position="Dev Django", status="interview", applied_at=date(2026, 5, 1))
    make_application(company="Gamma", position="Data", status="applied", notes="contact via React meetup")

    assert result(mcp_token, "list_applications", status="applied")["count"] == 2
    assert {a["company"] for a in result(mcp_token, "list_applications", search="react")["results"]} == {
        "Alpha", "Gamma"}
    assert result(mcp_token, "list_applications", search="dev django")["count"] == 1
    dated = result(mcp_token, "list_applications", applied_after="2026-04-01")
    assert [a["company"] for a in dated["results"]] == ["Beta"]

    page = result(mcp_token, "list_applications", ordering="company", page=2, page_size=2)
    assert (page["count"], page["has_next"], [a["company"] for a in page["results"]]) == (3, False, ["Gamma"])


def test_list_rejects_invalid_arguments(mcp_token):
    for bad in ({"status": "inconnu"}, {"page_size": 500}, {"ordering": "owner__email"}):
        assert error(mcp_token, "list_applications", **bad)


def test_get_application(make_application, mcp_token, settings):
    app = make_application(company="Zenith", notes="Relancer lundi")
    data = result(mcp_token, "get_application", id=app.pk)
    assert data["company"] == "Zenith"
    assert data["notes"] == "Relancer lundi"
    assert data["url"] == f"{settings.PUBLIC_URL}/applications/{app.pk}"


def test_get_stats(make_application, mcp_token):
    make_application(status="applied")
    make_application(status="applied")
    make_application(status="offer")
    stats = result(mcp_token, "get_stats")
    assert stats["total"] == 3
    assert stats["created_last_30_days"] == 3
    by_status = {s["status"]: s for s in stats["by_status"]}
    assert by_status["applied"] == {"status": "applied", "label": "Postulé", "count": 2}
    assert by_status["rejected"]["count"] == 0


def test_get_profile(user, mcp_token):
    profile = result(mcp_token, "get_profile")
    assert profile["email"] == user.email
    assert profile["avatar"] is None


# --- Écriture -----------------------------------------------------------------

def test_create_application(user, mcp_token):
    data = result(mcp_token, "create_application", company="Nova", position="Lead dev",
                  status="applied", job_url="https://nova.example/jobs/1", applied_at="2026-12-01")
    app = Application.objects.get(pk=data["id"])
    assert (app.owner, app.company, app.status, app.applied_at) == (user, "Nova", "applied", date(2026, 12, 1))


def test_create_application_validates_like_the_api(mcp_token):
    assert "job_url" in error(mcp_token, "create_application", company="Nova", position="Dev", job_url="pas-une-url")
    assert error(mcp_token, "create_application", company="", position="Dev")
    assert not Application.objects.exists()


def test_update_application_changes_only_given_fields(make_application, mcp_token):
    app = make_application(company="Zenith", notes="Garder", applied_at=date(2026, 1, 5))
    data = result(mcp_token, "update_application", id=app.pk, status="interview")
    assert (data["status"], data["notes"], data["applied_at"]) == ("interview", "Garder", "2026-01-05")

    result(mcp_token, "update_application", id=app.pk, notes="", clear_applied_at=True)
    app.refresh_from_db()
    assert (app.notes, app.applied_at, app.company) == ("", None, "Zenith")

    assert "Aucun champ" in error(mcp_token, "update_application", id=app.pk)


def test_delete_application(make_application, mcp_token):
    app = make_application()
    assert result(mcp_token, "delete_application", id=app.pk)["deleted"] is True
    assert not Application.objects.filter(pk=app.pk).exists()
    assert "introuvable" in error(mcp_token, "delete_application", id=app.pk)


# --- search / fetch (recherche approfondie de ChatGPT) ------------------------------

def test_search_and_fetch(make_application, mcp_token):
    app = make_application(company="Zenith", position="Dev full stack", status="interview")
    [hit] = result(mcp_token, "search", query="zenith")["results"]
    assert hit == {"id": str(app.pk), "title": "Dev full stack · Zenith (Entretien)", "url": hit["url"]}

    doc = result(mcp_token, "fetch", id=hit["id"])
    assert doc["title"] == "Dev full stack · Zenith"
    assert json.loads(doc["text"])["company"] == "Zenith"
    assert doc["metadata"] == {"status": "interview"}
    assert "invalide" in error(mcp_token, "fetch", id="abc")
