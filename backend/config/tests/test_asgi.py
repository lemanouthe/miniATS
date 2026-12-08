import json

import pytest

from config.tests.asgi_client import INITIALIZE, MCP_HEADERS, req, run_with_lifespan


@pytest.mark.parametrize("path", ["/api/mcp/", "/api/mcp"])
def test_mcp_initialize(db, mcp_token, path):
    headers = {**MCP_HEADERS, "authorization": f"Bearer {mcp_token}"}
    [res] = run_with_lifespan(req("POST", path, json.dumps(INITIALIZE).encode(), headers))
    assert res["status"] == 200
    assert res["headers"]["content-type"].startswith("application/json")
    result = json.loads(res["body"])["result"]
    assert result["serverInfo"]["name"] == "mini-ats"


def test_mcp_rejects_unknown_host(db, mcp_token):
    headers = {**MCP_HEADERS, "authorization": f"Bearer {mcp_token}"}
    [res] = run_with_lifespan(
        req("POST", "/api/mcp/", json.dumps(INITIALIZE).encode(), headers, host="evil.example")
    )
    assert res["status"] == 421


@pytest.fixture
def frontend_dist(settings, tmp_path):
    (tmp_path / "index.html").write_text("<!doctype html><div id=root></div>")
    settings.FRONTEND_DIST = tmp_path


def test_other_paths_go_to_django(db, frontend_dist):
    spa, api = run_with_lifespan(req("GET", "/applications"), req("GET", "/api/inconnu/"))
    assert spa["status"] == 200
    assert b"<div id=root>" in spa["body"]
    assert api["status"] == 404


def test_mcp_get_is_not_allowed():
    # Pas de flux SSE en mode stateless : sinon la connexion reste ouverte indéfiniment.
    [res] = run_with_lifespan(req("GET", "/api/mcp/", headers={"accept": "text/event-stream"}))
    assert res["status"] == 405
    assert res["headers"]["allow"] == "POST"
