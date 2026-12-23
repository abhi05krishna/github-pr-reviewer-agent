import re

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.reviews import router as reviews_router
from app.dashboard import STATIC_DIR, mount_dashboard

HTML = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
JS = (STATIC_DIR / "dashboard.js").read_text(encoding="utf-8")


def make_app():
    app = FastAPI()
    app.include_router(reviews_router, prefix="/api")
    mount_dashboard(app)
    return app


def test_dashboard_page_is_served():
    response = TestClient(make_app()).get("/dashboard/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "PR Review Agent" in response.text


def test_root_sends_visitors_to_the_dashboard():
    response = TestClient(make_app()).get("/", follow_redirects=False)
    assert response.status_code in (302, 307)
    assert response.headers["location"] == "/dashboard/"


def test_stylesheet_and_script_are_served():
    client = TestClient(make_app())
    assert client.get("/dashboard/dashboard.css").status_code == 200
    assert client.get("/dashboard/dashboard.js").status_code == 200


def test_security_headers_are_set_on_the_dashboard():
    headers = TestClient(make_app()).get("/dashboard/").headers
    assert "default-src 'self'" in headers["content-security-policy"]
    assert "frame-ancestors 'none'" in headers["content-security-policy"]
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"


def test_page_loads_nothing_from_other_sites():
    assert re.search(r'<(script|link|img)[^>]+(src|href)="https?://', HTML) is None


def test_page_has_no_inline_scripts_styles_or_handlers():
    # The security policy blocks all three, so they would silently fail.
    assert re.search(r"<script(?![^>]*\bsrc=)", HTML) is None
    assert "<style" not in HTML
    assert ' style="' not in HTML
    assert re.search(r'\son[a-z]+="', HTML) is None


def test_javascript_never_writes_html():
    # Review text can include content from someone else's pull request.
    for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
        assert forbidden not in JS


def test_javascript_only_calls_routes_that_exist():
    app = make_app()
    routes = {route.path for route in app.routes}
    called = set(re.findall(r"""["'](/api/[A-Za-z0-9_/{}-]+)""", JS))
    assert called, "the dashboard should call the API"
    assert called <= routes


def test_token_stays_in_session_storage_and_request_headers():
    assert "localStorage" not in JS
    assert "?token" not in JS and "&token" not in JS
    assert 'Authorization: "Bearer "' in JS
