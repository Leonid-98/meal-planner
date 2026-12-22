import re
from datetime import date

import pytest

from app import api, db, services
from app.models import MealEntry, Recipe, User, recipe_tags
from tests.test_routes import PNG_1PX

TOKEN = "test-token"

# Every state-changing web route and the API operation that covers it.
WEB_TO_API = {
    "entry_create": "entry_create", "entry_portions": "entry_update", "entry_copy": "entry_copy",
    "entry_move": "entry_update", "entry_delete": "entry_delete", "fill_accept": "fill_accept",
    "recipe_create": "recipe_create", "recipe_save": "recipe_update", "recipe_delete": "recipe_delete",
    "recipe_photo_upload": "photo_put", "recipe_photo_delete": "photo_delete",
    "recipe_line_add": "line_create", "recipe_line_update": "line_update", "recipe_line_delete": "line_delete",
    "ingredient_create": "ingredient_create", "ingredient_save": "ingredient_update",
    "ingredient_delete": "ingredient_delete", "shopping_mark": "shopping_mark",
    "shopping_extra_add": "extra_create", "shopping_extra_state": "extra_update",
    "shopping_extra_delete": "extra_delete", "shopping_clear": "shopping_clear",
    "settings_save": "settings_update", "tag_add": "tag_create", "tag_delete": "tag_delete",
    "prefs": "user_update",
}


@pytest.fixture()
def call(app, client, tmp_path, demo):
    path = tmp_path / "api-token"
    path.write_text(TOKEN + "\n")
    app.config["API_TOKEN_FILE"] = str(path)

    def call(method, url, body=None, status=200, **kwargs):
        r = client.open(api.PREFIX + url, method=method, json=body,
                        headers={"Authorization": f"Bearer {TOKEN}"}, **kwargs)
        assert r.status_code == status, r.get_data(as_text=True)
        return r.get_json()
    return call


def find(call, name):
    return call("GET", f"/recipes?q={name}")["recipes"][0]


def test_every_web_action_has_an_operation(app):
    web = {r.endpoint.split(".")[1] for r in app.url_map.iter_rules()
           if r.endpoint.startswith("main.") and "POST" in r.methods}
    assert web == set(WEB_TO_API)
    assert set(WEB_TO_API.values()) <= {o["name"] for o in api.OPERATIONS}


@pytest.mark.parametrize("auth", [None, "Bearer wrong", "Bearer ", "Bearer", f"Basic {TOKEN}", TOKEN, "Bearer тест"])
def test_rejected_without_the_token(app, client, call, auth):
    app.config["MOCK_AUTH_EMAIL"] = "lenya@example.com"
    headers = {"X-Forwarded-Email": "lenya@example.com"}  # a forged identity changes nothing
    if auth:
        headers["Authorization"] = auth.encode().decode("latin-1")
    for path in ("/api", "/api/v1/plan", "/api/v1/openapi.json", "/api/nope", "/API/v1/plan"):
        r = client.get(path, headers=headers)
        assert r.status_code == 401 and r.headers["WWW-Authenticate"] == "Bearer"
        assert r.get_json()["error"]["code"] == 401


@pytest.mark.parametrize("content", [None, "", "\n"])
def test_no_token_configured_refuses_everyone(app, client, tmp_path, content):
    path = tmp_path / "missing"
    if content is not None:
        path.write_text(content)
    app.config["API_TOKEN_FILE"] = str(path)
    for auth in ("Bearer ", "Bearer", ""):
        assert client.get("/api/v1/plan", headers={"Authorization": auth}).status_code == 401


def test_token_does_not_open_the_web_ui_as_a_user(client, call):
    page = client.get("/w/2026/37", headers={"Authorization": f"Bearer {TOKEN}"}).get_data(as_text=True)
    assert "Гость" in page


def test_recipe_round_trip(call, client):
    recipe = call("POST", "/recipes", {
        "name": "Плов", "portions": 4, "tags": ["будни"], "steps": "Раз\nДва",
        "ingredients": [{"name": "рис", "qty": 400, "unit": "g"},
                        {"name": "Зира", "qty": 1.5, "unit": "tsp",
                         "new_ingredient": {"section": "Специи и соусы", "kcal_100g": 375, "protein_100g": 17.8}}],
    }, 201)
    assert [i["name"] for i in recipe["ingredients"]] == ["Рис", "Зира"]
    assert recipe["ingredients"][1]["qty"] == 1.5 and recipe["macros_complete"]
    url = f"/recipes/{recipe['id']}"
    assert call("GET", url + "?portions=2")["ingredients"][0]["qty"] == 200

    changed = call("PATCH", url, {"name": "Плов 2", "prep_minutes": 60})
    assert (changed["name"], changed["prep_minutes"], changed["steps"], changed["tags"]) == \
        ("Плов 2", 60, "Раз\nДва", ["будни"])
    line = call("POST", url + "/ingredients", {"ingredient_id": recipe["ingredients"][0]["ingredient_id"],
                                               "qty": 10, "unit": "g"}, 201)
    line_url = f"{url}/ingredients/{line['id']}"
    assert call("PATCH", line_url, {"qty": 0.5})["qty"] == 0.5
    call("DELETE", line_url, status=204)
    call("PATCH", line_url, {"qty": 1}, status=404)

    auth = {"Authorization": f"Bearer {TOKEN}"}
    assert client.put(api.PREFIX + url + "/photo", data=b"hello", headers=auth).status_code == 415
    assert client.put(api.PREFIX + url + "/photo", data=PNG_1PX, headers=auth).status_code == 204
    assert client.get(api.PREFIX + url + "/photo", headers=auth).data == PNG_1PX
    assert call("GET", url)["has_photo"] is True
    call("DELETE", url + "/photo", status=204)
    call("GET", url + "/photo", status=404)

    call("DELETE", url, status=204)
    call("GET", url, status=404)


def test_macros_complete_needs_ingredients_with_data(call):
    recipe = call("POST", "/recipes", {"name": "Пусто"}, 201)
    url = f"/recipes/{recipe['id']}"
    assert recipe["macros_complete"] is False and recipe["per_portion"] is None
    call("POST", url + "/ingredients", {"name": "Рис", "qty": 100, "unit": "g"}, 201)
    assert call("GET", url)["macros_complete"] is True
    call("POST", url + "/ingredients", {"name": "Без данных", "qty": 100, "unit": "g"}, 201)
    assert call("GET", url)["macros_complete"] is False


def test_failed_create_leaves_nothing_behind(call):
    call("POST", "/recipes", {"name": "Брак", "ingredients": [
        {"name": "Новинка", "qty": 1, "unit": "g"}, {"ingredient_id": 99999, "qty": 1, "unit": "g"}]}, 404)
    call("POST", "/recipes", {"name": "Брак", "tags": ["нет такого"]}, 422)
    assert call("GET", "/recipes?q=брак")["recipes"] == []
    assert call("GET", "/ingredients?q=новинка")["ingredients"] == []


def test_recipe_search_sort_random(call):
    assert {r["name"] for r in call("GET", "/recipes?tag=суп")["recipes"]} == {"Борщ", "Чечевичный суп"}
    call("POST", "/plan/entries", {"date": "2026-09-10", "slot": "dinner", "recipe_id": find(call, "борщ")["id"]}, 201)
    ordered = call("GET", "/recipes?sort=old")["recipes"]
    assert ordered[-1]["name"] == "Борщ" and ordered[-1]["last_cooked"] == "2026-09-10"
    assert len(call("GET", "/recipes?random=true")["recipes"]) == 1


def test_plan_with_leftovers_and_shopping(call):
    borsch = find(call, "борщ")["id"]
    done = call("POST", "/plan/fill/accept", {"portions": 2.5, "proposals": [
        {"date": "2026-09-10", "slot": "lunch", "recipe_id": borsch,
         "leftover_of": {"date": "2026-09-09", "slot": "dinner"}},
        {"date": "2026-09-09", "slot": "dinner", "recipe_id": borsch}]}, 201)
    cook, rest = done["entries"]
    assert done["created"] == 2 and rest["leftover_of"] == cook["id"] and rest["portions"] == 2.5

    moved = call("PATCH", f"/plan/entries/{cook['id']}", {"date": "2026-09-14", "portions": 3})
    assert (moved["date"], moved["portions"]) == ("2026-09-14", 3)
    assert call("GET", f"/plan/entries/{rest['id']}")["date"] == "2026-09-15"

    listed = call("GET", "/shopping?from=2026-09-14&to=2026-09-14")
    items = {i["name"]: i for s in listed["sections"] for i in s["items"]}
    assert items["Свёкла"]["grams"] == pytest.approx(500 * 5.5 / 6, abs=0.1)
    assert call("GET", "/shopping?from=2026-09-15&to=2026-09-15")["total"] == 0  # leftovers add nothing
    beet = items["Свёкла"]["ingredient_id"]
    call("PUT", f"/shopping/marks/{beet}", {"state": "bought", "valid_until": "2026-09-14"})
    assert call("GET", "/shopping?from=2026-09-14&to=2026-09-14")["done"] == 1

    copy = call("POST", f"/plan/entries/{cook['id']}/copy", status=201)
    assert (copy["date"], copy["leftover_of"]) == ("2026-09-15", None)
    call("DELETE", f"/plan/entries/{cook['id']}", status=204)
    left = call("GET", "/plan?from=2026-09-14")["entries"]
    assert [e["id"] for e in left] == [copy["id"]]

    text = call("POST", "/plan/entries", {"date": "2026-09-16", "slot": "snack", "free_text": "Яблоко"}, 201)
    assert text["title"] == "Яблоко" and text["recipe_id"] is None and text["portions"] == 2


def test_orphan_leftover_saves_nothing(call):
    r = find(call, "борщ")["id"]
    call("POST", "/plan/fill/accept", {"proposals": [
        {"date": "2026-09-08", "slot": "dinner", "recipe_id": r},
        {"date": "2026-09-10", "slot": "lunch", "recipe_id": r,
         "leftover_of": {"date": "2026-09-09", "slot": "dinner"}}]}, 422)
    assert call("GET", "/plan")["entries"] == []


def test_fill_preview_reroll_replace(call):
    rules = {"week_of": "2026-09-11", "seed": 5}
    first = call("POST", "/plan/fill/preview", rules)
    assert first == call("POST", "/plan/fill/preview", rules)
    assert first["proposals"] and call("GET", "/plan")["entries"] == []
    strip = [{k: v for k, v in p.items() if k != "title"} for p in first["proposals"]]
    cell = {"date": strip[0]["date"], "slot": strip[0]["slot"]}
    again = call("POST", "/plan/fill/reroll", {**rules, "proposals": strip, "cell": cell})
    assert again["proposals"][0]["recipe_id"] != strip[0]["recipe_id"]
    call("POST", "/plan/fill/accept", {"proposals": strip}, 201)
    swap = call("POST", "/plan/fill/preview", {**rules, "only_empty": False})
    assert swap["would_replace"]
    strip = [{k: v for k, v in p.items() if k != "title"} for p in swap["proposals"]]
    call("POST", "/plan/fill/accept", {"proposals": strip, "replace": True}, 201)
    cells = [(e["date"], e["slot"]) for e in call("GET", "/plan?to=2026-09-14")["entries"]]
    assert len(cells) == len(set(cells))


def test_ingredients(call):
    new = call("POST", "/ingredients", {"name": "Тестовый нут", "section": "Бакалея", "kcal_100g": 360, "fat_100g": 6.1}, 201)
    url = f"/ingredients/{new['id']}"
    call("POST", "/ingredients", {"name": "тестовый НУТ"}, 409)
    changed = call("PATCH", url, {"kcal_100g": None, "staple": True})
    assert changed["kcal_100g"] is None and changed["fat_100g"] == 6.1 and changed["staple"] is True
    assert "Тестовый нут" in [i["name"] for i in call("GET", "/ingredients?missing_macros=true")["ingredients"]]
    call("PATCH", url, {"name": "РИС"}, 409)
    assert call("DELETE", url) == {"deleted": True, "archived": False}
    beet = call("GET", "/ingredients?q=свёк")["ingredients"][0]
    assert beet["used_in_recipe_lines"] == 1
    assert call("DELETE", f"/ingredients/{beet['id']}") == {"deleted": False, "archived": True}


def test_extras_settings_tags_users(app, call):
    coffee = call("POST", "/shopping/extras", {"name": "Кофе", "qty": "1"}, 201)
    bread = call("POST", "/shopping/extras", {"name": "Хлеб"}, 201)
    call("PATCH", f"/shopping/extras/{coffee['id']}", {"state": "bought"})
    call("POST", "/shopping/clear-bought", status=204)
    assert [x["name"] for x in call("GET", "/shopping")["extras"]] == ["Хлеб"]
    call("DELETE", f"/shopping/extras/{bread['id']}", status=204)

    before = call("GET", "/settings")
    after = call("PATCH", "/settings", {"default_portions": 2.5, "sections": ["Овощи", "Мясо"], "show_macros": True})
    assert after == {**before, "default_portions": 2.5, "sections": ["Овощи", "Мясо"], "show_macros": True}
    call("PATCH", "/settings", {"sections": ["a,b"]}, 422)
    call("PATCH", "/settings", {"visible_slots": []}, 422)

    tag = call("POST", "/tags", {"name": "детское"}, 201)
    call("POST", "/tags", {"name": "Детское"}, 409)
    call("PATCH", f"/recipes/{find(call, 'борщ')['id']}", {"tags": ["детское", "суп"]})
    call("DELETE", f"/tags/{tag['id']}", status=204)
    assert db.session.query(recipe_tags).filter_by(tag_id=tag["id"]).count() == 0

    user = call("GET", "/users")["users"][0]
    assert "email" not in user
    assert call("PATCH", f"/users/{user['id']}", {"theme": "dark"})["theme"] == "dark"
    assert db.session.get(User, user["id"]).accent_color == "teal"


@pytest.mark.parametrize("method,url,body,problem", [
    ("POST", "/plan/entries", {"date": "11.09.2026", "slot": "dinner", "free_text": "x"}, "YYYY-MM-DD"),
    ("POST", "/plan/entries", {"date": "2026-09-11", "slot": "brunch", "free_text": "x"}, "must be one of"),
    ("POST", "/plan/entries", {"date": "2026-09-11", "slot": "dinner"}, "exactly one"),
    ("POST", "/plan/entries", {"date": "2026-09-11", "slot": "dinner", "free_text": "x", "portion": 1}, "unknown field"),
    ("POST", "/recipes", {"name": "  "}, "must not be empty"),
    ("POST", "/recipes", {"name": "x", "portions": True}, "expected integer"),
    ("GET", "/recipes?query=x", None, "allowed are"),
    ("GET", "/recipes/1?portions=many", None, "expected integer"),
    ("GET", "/plan?from=2026-09-11&to=2026-09-10", None, "after `from`"),
])
def test_validation_messages(call, method, url, body, problem):
    error = call(method, url, body, 422)["error"]
    assert problem in " ".join([error["message"], *error["details"]])


def test_errors_are_json(call, client):
    r = client.post(api.PREFIX + "/recipes", data="{", headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 400 and r.get_json()["error"]
    assert call("GET", "/nope", status=404)["error"]["code"] == 404
    assert call("DELETE", "/plan", status=405)["error"]["code"] == 405
    assert client.get("/nope").mimetype == "text/html"  # the web UI keeps its own error pages


def test_cyrillic_is_sent_as_plain_utf8(call, client):
    auth = {"Authorization": f"Bearer {TOKEN}"}
    for path in ("/recipes", "/tags", "/openapi.json"):
        body = client.get(api.PREFIX + path, headers=auth).data
        assert "суп".encode() in body and b"\\u04" not in body


def test_openapi_describes_every_route_and_real_responses(app, call):
    doc = call("GET", "/openapi.json")
    listed = {(m.upper(), re.sub(r"{\w+}", "{}", p)) for p, ops in doc["paths"].items() for m in ops}
    served = {(m, re.sub(r"<int:\w+>", "{}", r.rule[len(api.PREFIX):])) for r in app.url_map.iter_rules()
              if r.endpoint.startswith("api.") for m in r.methods - {"HEAD", "OPTIONS"}}
    assert served - listed == {("GET", "/openapi.json")} and listed <= served
    needs_example = {o["name"] for o in api.OPERATIONS if o["status"] != 204 and o["binary"] is None}
    assert needs_example == set(api.EXAMPLES)

    # the documented examples have the same fields as real answers
    borsch = find(call, "борщ")["id"]
    entry = call("POST", "/plan/entries", {"date": "2026-09-11", "slot": "dinner", "recipe_id": borsch}, 201)
    call("POST", "/shopping/extras", {"name": "Кофе"}, 201)
    for name, url in {"plan_get": "/plan", "entry_get": f"/plan/entries/{entry['id']}", "recipe_list": "/recipes",
                      "recipe_get": f"/recipes/{borsch}", "ingredient_list": "/ingredients",
                      "shopping_get": "/shopping", "settings_get": "/settings", "tag_list": "/tags",
                      "user_list": "/users"}.items():
        assert same_fields(api.EXAMPLES[name], call("GET", url)), name


def same_fields(example, real):
    """Same keys at every level; null and empty lists match anything."""
    if isinstance(example, dict) and isinstance(real, dict):
        return example.keys() == real.keys() and all(same_fields(example[k], real[k]) for k in example)
    if isinstance(example, list) and isinstance(real, list) and example and real:
        return same_fields(example[0], real[0])
    return True
