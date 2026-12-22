"""End-to-end check over real HTTP. By default it starts the app under
gunicorn, as production does. To check a deployed site instead:

    E2E_BASE_URL=https://food.leonid98.eu E2E_TOKEN_FILE=~/.config/meal-planner/token \
        .venv/bin/pytest tests/test_e2e.py

It then uses its own ingredient and recipe and the year 2099, and removes
everything it created."""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import pytest

LIVE = os.environ.get("E2E_BASE_URL", "").rstrip("/")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def http(method, url, token=None, body=None, headers=None):
    request = urllib.request.Request(url, method=method, headers=dict(headers or {}))
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    if body is not None:
        request.data = json.dumps(body).encode()
        request.add_header("Content-Type", "application/json")
    try:
        response = urllib.request.build_opener(NoRedirect).open(request, timeout=15)
    except urllib.error.HTTPError as e:
        response = e
    with response:
        raw = response.read()
        is_json = "json" in response.headers.get("Content-Type", "")
        return response.status, json.loads(raw) if is_json else raw, response.headers


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    if LIVE:
        yield LIVE, Path(os.environ["E2E_TOKEN_FILE"]).expanduser().read_text().strip()
        return
    data = tmp_path_factory.mktemp("data")
    token = uuid.uuid4().hex
    (data / "api-token").write_text(token)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "DATABASE_PATH": str(data / "food.db"), "IDENTITY_HEADER": "X-Auth-Request-Email",
           "MOCK_AUTH_EMAIL": ""}
    env.pop("API_TOKEN_FILE", None)
    env.pop("PHOTO_DIR", None)
    server = subprocess.Popen([sys.executable, "-m", "gunicorn", "-w", "1", "--threads", "4",
                               "-b", f"127.0.0.1:{port}", "wsgi:app"], env=env, cwd=Path(__file__).parent.parent)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                http("GET", base + "/api")
                break
            except OSError:
                assert server.poll() is None, "the server did not start"
                time.sleep(0.1)
        yield base, token
    finally:
        server.terminate()
        server.wait(10)


def test_token_is_required(site):
    base, token = site
    forged = {"X-Auth-Request-Email": "user1@example.com", "X-Forwarded-Email": "user1@example.com"}
    for path in ("/api/v1/plan", "/api/v1/openapi.json"):
        assert http("GET", base + path)[0] == 401
        assert http("GET", base + path, token="wrong")[0] == 401
        assert http("GET", base + path, headers=forged)[0] == 401
        assert http("GET", base + path, token=token)[0] == 200
    assert http("POST", base + "/api/v1/tags", body={"name": "e2e"})[0] == 401


@pytest.mark.skipif(not LIVE, reason="needs the proxy")
@pytest.mark.parametrize("path", ["/", "/recipes", "/apix", "/api/../recipes", "/api/%2e%2e/recipes"])
def test_web_ui_still_asks_for_google_sign_in(site, path):
    base, token = site
    status, _body, headers = http("GET", base + path, token=token)
    # 404 = the raw path reached the API route, where no such page exists
    assert (status == 302 and headers["Location"].startswith("/oauth2/sign_in")) or (".." in path.replace("%2e", ".") and status in (401, 404))


def test_create_read_update_delete(site):
    base, token = site
    name = f"e2e {uuid.uuid4().hex[:8]}"
    cleanup = []

    def api(method, path, body=None, expect=200):
        status, data, _headers = http(method, base + "/api/v1" + path, token=token, body=body)
        assert status == expect, data
        return data

    try:
        ingredient = api("POST", "/ingredients", {"name": name, "kcal_100g": 100}, 201)
        cleanup.append(f"/ingredients/{ingredient['id']}")
        recipe = api("POST", "/recipes", {"name": name, "portions": 2, "ingredients": [
            {"ingredient_id": ingredient["id"], "qty": 300, "unit": "g"}]}, 201)
        recipe_url = f"/recipes/{recipe['id']}"
        cleanup.append(recipe_url)
        assert recipe["per_portion"]["kcal"] == 150

        assert api("GET", recipe_url)["name"] == name
        assert api("PATCH", recipe_url, {"steps": "Boil"})["steps"] == "Boil"
        assert api("GET", recipe_url)["steps"] == "Boil"

        entry = api("POST", "/plan/entries", {"date": "2099-01-05", "slot": "dinner",
                                              "recipe_id": recipe["id"], "portions": 4}, 201)
        entry_url = f"/plan/entries/{entry['id']}"
        cleanup.append(entry_url)
        shopping = api("GET", "/shopping?from=2099-01-05&to=2099-01-05")
        items = [i for s in shopping["sections"] for i in s["items"]]
        assert [(i["name"], i["grams"]) for i in items] == [(name, 600)]

        for url in reversed(cleanup):
            api("DELETE", url, expect=200 if url.startswith("/ingredients") else 204)
            api("GET", url, expect=404)
        cleanup.clear()
    finally:
        for url in reversed(cleanup):
            http("DELETE", base + "/api/v1" + url, token=token)
