"""CORS: local development origins and Vercel deployments are allowed, nothing
else is, and credentials never come with a wildcard."""
import pytest
from fastapi.testclient import TestClient

import main

ALLOWED = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "https://enterprise-knowledge-assistant.vercel.app",
    "https://enterprise-knowledge-assistant-h7v06ttuf-jkall.vercel.app",
]
REJECTED = [
    "https://evil.example",
    "http://localhost:3001",
    "http://localhost",
    "https://localhost:3000",                 # wrong scheme
    "http://localhost:3000.evil.com",         # suffix trick
    "http://evil.com/http://localhost:3000",
    "http://127.0.0.1:3001",
    "http://0.0.0.0:3000",
    "https://enterprise-knowledge-assistant.evil.com",
    "https://enterprise-knowledge-assistant.vercel.app.evil.com",
    "https://other-project.vercel.app",
    "null",
]


@pytest.fixture(scope="module")
def client():
    # No `with`: no lifespan, so no conversation database is touched.
    return TestClient(main.app)


def preflight(client, origin, method="POST"):
    return client.options("/chat/", headers={
        "Origin": origin,
        "Access-Control-Request-Method": method,
        "Access-Control-Request-Headers": "content-type",
    })


@pytest.mark.parametrize("method", ["POST", "GET", "DELETE"])
@pytest.mark.parametrize("origin", ALLOWED)
def test_allowed_origins_pass_preflight(client, origin, method):
    res = preflight(client, origin, method)
    assert res.status_code == 200
    assert res.headers["access-control-allow-origin"] == origin   # echoed, never "*"
    assert res.headers["access-control-allow-credentials"] == "true"
    assert method in res.headers["access-control-allow-methods"]
    assert "content-type" in res.headers["access-control-allow-headers"].lower()


@pytest.mark.parametrize("origin", REJECTED)
def test_other_origins_fail_preflight(client, origin):
    res = preflight(client, origin)
    assert res.status_code == 400
    assert "access-control-allow-origin" not in res.headers


@pytest.mark.parametrize("origin", ALLOWED)
def test_allowed_origins_get_the_header_on_real_requests(client, origin):
    res = client.get("/health", headers={"Origin": origin})
    assert res.status_code == 200
    assert res.headers["access-control-allow-origin"] == origin


@pytest.mark.parametrize("origin", REJECTED)
def test_other_origins_get_no_cors_header_on_real_requests(client, origin):
    res = client.get("/health", headers={"Origin": origin})
    assert "access-control-allow-origin" not in res.headers


def test_no_wildcard_is_configured():
    cors = next(m for m in main.app.user_middleware if m.cls.__name__ == "CORSMiddleware")
    assert cors.kwargs["allow_origins"] == ["http://localhost:3000", "http://127.0.0.1:3000"]
    assert "*" not in cors.kwargs["allow_origins"]
    assert cors.kwargs["allow_origin_regex"] == r"https://enterprise-knowledge-assistant.*\.vercel\.app"


def test_same_origin_requests_without_an_origin_header_are_unaffected(client):
    res = client.get("/health")
    assert res.status_code == 200
    assert "access-control-allow-origin" not in res.headers
