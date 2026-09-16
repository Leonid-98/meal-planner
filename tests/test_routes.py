from datetime import date

from werkzeug.datastructures import MultiDict

from app import db, services
from app.models import Ingredient, MealEntry, Recipe, ShoppingExtra, ShoppingMark


def test_index_redirects_to_current_week(as_lenya):
    r = as_lenya.get("/")
    assert r.status_code == 302 and r.headers["Location"].endswith("/w/2026/37")
    page = as_lenya.get("/w/2026/37")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "07.09 – 13.09" in html and "Лёня" in html and "сегодня" in html
    assert "Список покупок" not in html.split("<dialog")[0]


def test_guest_without_header(client):
    assert "Гость" in client.get("/w/2026/37").get_data(as_text=True)


def test_recipe_flow_with_inline_ingredient(as_lenya, app):
    r = as_lenya.post("/recipes", data={"name": "Тест"})
    assert r.status_code == 302
    recipe_id = int(r.headers["Location"].rstrip("/").split("/")[-2])
    with app.app_context():
        assert db.session.get(Recipe, recipe_id).portions == 2  # default portions

    # known ingredient from the seed library: macro fields are ignored
    r = as_lenya.post(f"/recipes/{recipe_id}/ingredients", data={"name": "рис", "qty": "200", "unit": "g",
                                                               "category": "Бакалея", "kcal": ""})
    assert r.status_code == 302
    # unknown name with macros: created and attached in the same request
    r = as_lenya.post(f"/recipes/{recipe_id}/ingredients", data={
        "name": "Соус терияки", "qty": "2", "unit": "tbsp", "category": "Специи и соусы",
        "kcal": "80", "protein": "2", "fat": "0", "carbs": "15", "piece_grams": ""})
    assert r.headers["Location"].endswith(f"/recipes/{recipe_id}/edit")
    # unknown name without macros: created without data, flagged in the editor
    r = as_lenya.post(f"/recipes/{recipe_id}/ingredients", data={"name": "Хрен", "qty": "1", "unit": "tsp",
                                                               "category": "Специи и соусы", "kcal": ""})
    assert r.status_code == 302

    page = as_lenya.get(f"/recipes/{recipe_id}/edit").get_data(as_text=True)
    assert "≈ нет данных" in page and "Удалить" in page
    assert "Добавить в план" not in page and "Архивировать" not in page
    assert "690" in page and "357" in page  # rice line 690 kcal; (690 + 24 sauce) / 2 portions

    with app.app_context():
        recipe = db.session.get(Recipe, recipe_id)
        assert [ri.ingredient.name for ri in recipe.ingredients] == ["Рис", "Соус терияки", "Хрен"]
        sauce = Ingredient.query.filter_by(name="Соус терияки").one()
        assert (sauce.kcal_100, sauce.carbs_100_dg, sauce.default_unit, sauce.category) == (80, 150, "tbsp", "Специи и соусы")
        assert Ingredient.query.filter_by(name="Хрен").one().kcal_100 is None
        assert Ingredient.query.filter(Ingredient.name.in_(["рис"])).count() == 0  # no duplicate of Рис

    r = as_lenya.post(f"/recipes/{recipe_id}", data={"name": "Тест 2", "portions": "3", "steps": "Раз\nДва"})
    assert r.headers["Location"].endswith("/recipes")  # save returns to the list
    view = as_lenya.get(f"/recipes/{recipe_id}?portions=6").get_data(as_text=True)
    assert "Тест 2" in view and "400\u00a0г" in view  # 200 g × 6/3


def test_delete_recipe_keeps_plan_as_free_text(as_lenya, app, demo):
    with app.app_context():
        borsch = Recipe.query.filter_by(name="Борщ").one()
        services.create_entry(date(2026, 9, 9), "dinner", recipe=borsch, leftover_slot="lunch")
        db.session.commit()
        rid = borsch.id
    assert "Свёкла" in as_lenya.get("/shopping?period=custom&from=2026-09-09&to=2026-09-09").get_data(as_text=True)

    r = as_lenya.post(f"/recipes/{rid}/delete")
    assert r.status_code == 302 and r.headers["Location"].endswith("/recipes")
    with app.app_context():
        from app.models import RecipeIngredient
        assert db.session.get(Recipe, rid) is None
        assert RecipeIngredient.query.filter_by(recipe_id=rid).count() == 0
        entries = MealEntry.query.order_by(MealEntry.date).all()
        assert len(entries) == 2
        assert all(e.recipe_id is None and e.free_text == "Борщ" for e in entries)
        assert entries[1].leftover_of_id == entries[0].id
    assert "Свёкла" not in as_lenya.get("/shopping?period=custom&from=2026-09-09&to=2026-09-09").get_data(as_text=True)
    week = as_lenya.get("/w/2026/37").get_data(as_text=True)
    assert 'class="dish free"' in week and "Борщ" in week
    recipes = as_lenya.get("/recipes").get_data(as_text=True)
    assert "Борщ" not in recipes and "Архив" not in recipes


def test_plan_entry_with_leftover_and_shopping(as_lenya, app, demo):
    with app.app_context():
        borsch = Recipe.query.filter_by(name="Борщ").one()
    r = as_lenya.post("/entries", data={
        "date": "2026-09-09", "slot": "dinner", "recipe_id": str(borsch.id),
        "portions": "2,5", "next": "/w/2026/37",
    })
    assert r.status_code == 302 and r.headers["Location"].endswith("/w/2026/37")
    with app.app_context():
        cook = MealEntry.query.filter_by(leftover_of_id=None).one()
        assert cook.portions_tenths == 25
        services.add_leftover(cook, "lunch")  # leftovers come from «Заполнить неделю»
        db.session.commit()
        assert services.total_portions_tenths(cook) == 50
    week = as_lenya.get("/w/2026/37").get_data(as_text=True)
    assert week.count("Борщ") >= 2 and "на завтра → обед" in week and "с ср 9" in week and "×2,5" in week
    r = as_lenya.post(f"/entries/{cook.id}/portions", data={"portions": "3", "next": "/w/2026/37"})
    assert r.status_code == 302
    with app.app_context():
        assert db.session.get(MealEntry, cook.id).portions_tenths == 30

    # shopping for the cook day lists beetroot; the leftover day alone does not
    day = as_lenya.get("/shopping?period=custom&from=2026-09-09&to=2026-09-09").get_data(as_text=True)
    assert "Свёкла" in day
    assert "Свёкла" not in as_lenya.get("/shopping?period=custom&from=2026-09-10&to=2026-09-10").get_data(as_text=True)

    with app.app_context():
        beet = Ingredient.query.filter_by(name="Свёкла").one()
    r = as_lenya.post(f"/shopping/marks/{beet.id}", data={"state": "bought", "valid_until": "2026-09-13",
                                                          "next": "/shopping?period=week"})
    assert r.headers["Location"] == "/shopping?period=week"
    with app.app_context():
        assert db.session.get(ShoppingMark, beet.id).state == "bought"

    r = as_lenya.post("/shopping/extras", data={"name": "Кофе", "qty": "1"})
    assert r.status_code == 302
    page = as_lenya.get("/shopping?period=week").get_data(as_text=True)
    assert "Кофе" in page and "Своё" in page and "<h1" not in page

    # entry dialog and delete
    with app.app_context():
        cook_id = MealEntry.query.filter_by(leftover_of_id=None).one().id
    dlg = as_lenya.get(f"/w/2026/37?dlg=entry&entry={cook_id}").get_data(as_text=True)
    assert 'id="dlg-entry"' in dlg and "И на завтра" not in dlg and "09.09 · Ужин" in dlg
    assert f'class="title-link" href="/recipes/{borsch.id}"' in dlg and "Рецепт</a>" not in dlg
    r = as_lenya.post(f"/entries/{cook_id}/copy", data={"next": "/w/2026/37"})
    assert r.status_code == 302
    with app.app_context():
        copy = MealEntry.query.filter_by(date=date(2026, 9, 10), slot="dinner").one()
        assert copy.recipe_id == borsch.id and copy.portions_tenths == 30 and copy.leftover_of_id is None
        db.session.delete(copy)
        db.session.commit()
    as_lenya.post(f"/entries/{cook_id}/delete", data={"next": "/w/2026/37"})
    with app.app_context():
        assert MealEntry.query.count() == 0  # leftover cascades


def test_picker_and_fill_dialogs_render(as_lenya, app, demo):
    pick = as_lenya.get("/w/2026/37?dlg=pick&date=2026-09-08&slot=dinner&q=бор").get_data(as_text=True)
    assert 'id="dlg-pick"' in pick and "Борщ" in pick and "Паста" not in pick
    fill = as_lenya.get("/w/2026/37?dlg=fill&seed=5").get_data(as_text=True)
    assert 'id="dlg-fill"' in fill and 'name="p"' in fill and "Принять" in fill

    # accept whatever was proposed
    import re
    props = re.findall(r'name="p" value="([^"]+)"', fill)
    r = as_lenya.post("/fill/accept", data=MultiDict([("p", p) for p in props] + [("next", "/w/2026/37")]))
    assert r.status_code == 302
    week = as_lenya.get("/w/2026/37").get_data(as_text=True)
    in_week = [p for p in props if p[:10] <= "2026-09-13"]  # a leftover may spill into next week
    assert week.count('class="dish ') == len(in_week)
    with app.app_context():
        assert MealEntry.query.count() == len(props)


def test_day_view_and_recipes_and_ingredients_pages(as_lenya, demo):
    today = as_lenya.get("/d/today").get_data(as_text=True)
    assert "Сегодня · 11.09" in today and "Покупки на завтра" not in today
    cards = as_lenya.get("/recipes").get_data(as_text=True)
    assert "Борщ" in cards and 'class="mbar"' in cards and "На порцию" in cards
    assert "Борщ" in as_lenya.get("/recipes?tag=суп").get_data(as_text=True)
    assert "Паста" not in as_lenya.get("/recipes?tag=суп").get_data(as_text=True)
    ing = as_lenya.get("/ingredients?q=свёк").get_data(as_text=True)
    assert "Свёкла" in ing and "Картофель" not in ing
    assert as_lenya.get("/ingredients?new=1").status_code == 200


def test_settings_and_prefs(as_lenya, app):
    r = as_lenya.post("/settings", data=MultiDict([("repeat_days", "7"),                                           ("shopping_period", "tomorrow"), ("visible_slots", "dinner"),
                                          ("round_grams", "100"), ("weekday_tag", "быстро"),
                                          ("sections", "Овощи\nМясо"), ("default_portions", "3"),
                                          ("next", "/w/2026/37")]))
    assert r.status_code == 302
    with app.app_context():
        assert services.get_setting("repeat_days") == "7"
        assert services.visible_slots() == ["dinner"]
        assert services.sections() == ["Овощи", "Мясо"]
        assert services.default_portions_tenths() == 30
    week = as_lenya.get("/w/2026/37").get_data(as_text=True)
    assert "Завтрак" not in week.split("<dialog")[0]  # grid shows dinner only
    assert as_lenya.get("/shopping").get_data(as_text=True).count('class="on"') >= 1

    assert as_lenya.post("/prefs", data={"theme": "dark", "accent": "rose"}).status_code == 204
    assert 'data-theme="dark"' in as_lenya.get("/w/2026/37").get_data(as_text=True)

    r = as_lenya.post("/tags", data={"name": "детское", "next": "/w/2026/37?dlg=settings"})
    assert r.headers["Location"] == "/w/2026/37?dlg=settings"
    assert "детское" in as_lenya.get("/recipes").get_data(as_text=True)


def test_fill_rules_can_be_switched_off(as_lenya, demo):
    on = as_lenya.get("/w/2026/37?dlg=fill&seed=5").get_data(as_text=True)
    assert 'name="weekday" value="1" checked' in on and 'name="two_days" value="1" checked' in on
    off = as_lenya.get("/w/2026/37?dlg=fill&seed=5&regen=1&only_empty=1&fslot=dinner").get_data(as_text=True)
    assert 'name="weekday" value="1" checked' not in off and 'name="two_days" value="1" checked' not in off


def test_ingredient_delete_and_plan_button(as_lenya, app, demo):
    with app.app_context():
        unused = Ingredient.query.filter_by(name="Авокадо").one().id
        used = Ingredient.query.filter_by(name="Свёкла").one().id
        rid = Recipe.query.filter_by(name="Борщ").one().id
    as_lenya.post(f"/ingredients/{unused}/delete")
    as_lenya.post(f"/ingredients/{used}/delete")
    with app.app_context():
        assert db.session.get(Ingredient, unused) is None
        assert db.session.get(Ingredient, used).archived is True  # still used by Борщ
    r = as_lenya.get(f"/recipes/{rid}/plan")
    assert r.status_code == 302 and "/d/today?" in r.headers["Location"] and "dlg=pick" in r.headers["Location"]
    assert 'id="dlg-pick"' in as_lenya.get(r.headers["Location"]).get_data(as_text=True)


PNG_1PX = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d4944415478"
    "9c6360f8cfc000000301010018dd8db00000000049454e44ae426082")


def test_recipe_photo_upload_serve_delete(as_lenya, app, demo):
    import io
    with app.app_context():
        rid = Recipe.query.filter_by(name="Борщ").one().id
    page = as_lenya.get("/recipes").get_data(as_text=True)
    assert 'class="avatar placeholder' in page and ">Б</span>" in page
    assert as_lenya.get(f"/recipes/{rid}/photo").status_code == 404

    r = as_lenya.post(f"/recipes/{rid}/photo", data={"photo": (io.BytesIO(PNG_1PX), "x.png")},
                      content_type="multipart/form-data")
    assert r.status_code == 302
    photo = as_lenya.get(f"/recipes/{rid}/photo")
    assert photo.status_code == 200 and photo.mimetype == "image/png" and photo.data == PNG_1PX
    assert f'src="/recipes/{rid}/photo?v=' in as_lenya.get("/recipes").get_data(as_text=True)
    assert "Убрать фото" in as_lenya.get(f"/recipes/{rid}/edit").get_data(as_text=True)

    # not an image → ignored
    as_lenya.post(f"/recipes/{rid}/photo", data={"photo": (io.BytesIO(b"hello"), "x.txt")},
                  content_type="multipart/form-data")
    assert as_lenya.get(f"/recipes/{rid}/photo").data == PNG_1PX

    as_lenya.post(f"/recipes/{rid}/photo/delete")
    assert as_lenya.get(f"/recipes/{rid}/photo").status_code == 404

    as_lenya.post(f"/recipes/{rid}/photo", data={"photo": (io.BytesIO(PNG_1PX), "x.png")},
                  content_type="multipart/form-data")
    as_lenya.post(f"/recipes/{rid}/delete")
    assert as_lenya.get(f"/recipes/{rid}/photo").status_code == 404  # file removed with the recipe


def test_english_ui_per_user(as_lenya, app, demo):
    assert as_lenya.post("/prefs", data={"language": "en"}).status_code == 204
    week = as_lenya.get("/w/2026/37").get_data(as_text=True)
    assert 'lang="en"' in week and "Fill the week" in week and "Mon" in week and "Recipes" in week
    assert "Заполнить" not in week.split("<dialog")[0]
    cards = as_lenya.get("/recipes").get_data(as_text=True)
    assert "Per portion" in cards and "kcal" in cards and "never cooked" in cards or "days ago" in cards
    shop = as_lenya.get("/shopping?period=week").get_data(as_text=True)
    assert "Tomorrow" in shop and "3 days" in shop
    day = as_lenya.get("/d/today").get_data(as_text=True)
    assert "Today" in day and "Dinner" in day
    # the other user still sees Russian
    other = app.test_client(); other.environ_base["HTTP_X_FORWARDED_EMAIL"] = "anya@example.com"
    assert "Заполнить неделю" in other.get("/w/2026/37").get_data(as_text=True)
