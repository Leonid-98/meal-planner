"""JSON API under /api/v1: everything the web UI can do, for scripts and LLMs.

Authentication is one bearer token kept in a file on the server. It is not
tied to a Google account, and the proxy's identity header is ignored here.
Each operation is declared once with @op; the same declaration validates the
request and feeds the OpenAPI document at /api/v1/openapi.json."""
import hmac
import random
from datetime import timedelta

from flask import Blueprint, current_app, g, jsonify, request
from sqlalchemy import func
from werkzeug.exceptions import HTTPException

from . import db, services
from .models import (
    SLOTS, UNITS, Ingredient, MealEntry, Recipe, RecipeIngredient, ShoppingExtra, ShoppingMark,
    Tag, User, recipe_tags,
)
from .routes import recipe_photo
from .schema import (
    array, boolean, day, integer, nullable, number, obj, one_of, parse_day, string, text, validate,
)

PREFIX = "/api/v1"
bp = Blueprint("api", __name__, url_prefix=PREFIX)
OPERATIONS = []

ACCENTS = ("teal", "violet", "ocean", "coral", "graphite", "rose")
THEMES = ("system", "light", "dark")
STATES = ("todo", "bought", "have")
PERIOD_KEYS = tuple(key for key, _name in services.PERIODS if key != "custom")

INTRO = """Personal meal planner: recipes, a week plan, a shopping list.

- Send `Authorization: Bearer <token>` with every request.
- Bodies are JSON. Dates are `YYYY-MM-DD`. Weeks start on Monday.
- Slots: breakfast, lunch, dinner, snack. Units: g, ml, pcs, tbsp, tsp.
- Recipe, tag, ingredient and store-section names are mostly Russian. Search
  the ingredients before adding one, so the library gets no duplicates.
- A plan entry is one dish in one slot. An entry with `leftover_of` is eaten
  from an earlier cooking: it adds nothing to the shopping list by itself,
  its portions are added to the entry it comes from.
- The shopping list is computed from the plan; only marks and extra lines
  are stored.
- Errors look like `{"error": {"code": 422, "message": "...", "details": []}}`.

Typical flow: GET /recipes?sort=old, GET /plan, POST /plan/entries for each
meal (or /plan/fill/preview then /plan/fill/accept), then GET /shopping."""


# ---------- plumbing ----------

class ApiError(Exception):
    def __init__(self, code, message, details=()):
        super().__init__(message)
        self.code, self.message, self.details = code, message, list(details)


def _error(code, message, details=()):
    response = jsonify(error={"code": code, "message": message, "details": list(details)})
    response.status_code = code
    if code == 401:
        response.headers["WWW-Authenticate"] = "Bearer"
    return response


def is_api_path(path):
    path = path.lower()
    return path == "/api" or path.startswith("/api/")


def _server_token():
    """Read per request, so replacing the file rotates the token at once."""
    try:
        with open(current_app.config["API_TOKEN_FILE"], encoding="utf-8") as f:
            return f.read().strip()
    except FileNotFoundError:
        return ""


def authenticate():
    """before_request for /api: None to go on, or a 401 response."""
    g.user = None
    scheme, _sep, given = request.headers.get("Authorization", "").partition(" ")
    expected = _server_token()
    if (not expected or scheme.lower() != "bearer"
            or not hmac.compare_digest(given.strip().encode(), expected.encode())):
        return _error(401, "Missing or wrong API token")
    return None


def init_app(app):
    app.register_blueprint(bp)

    @app.errorhandler(ApiError)
    def api_error(e):
        db.session.rollback()
        return _error(e.code, e.message, e.details)

    @app.errorhandler(HTTPException)
    def http_error(e):
        if not is_api_path(request.path):
            return e
        db.session.rollback()
        return _error(e.code, e.description)


def op(method, path, summary, body=None, query=None, status=200,
       description=None, binary=None):
    """Declare one operation. `body` is a schema for the JSON body, `query`
    maps parameter names to schemas; the view gets them as `data` / `args`."""
    def register(view):
        OPERATIONS.append({"method": method, "path": path, "summary": summary, "body": body,
                           "query": query or {}, "status": status,
                           "description": description, "binary": binary, "name": view.__name__})

        def handler(**kwargs):
            if body is not None:
                kwargs["data"] = _read_body(body)
            if query is not None:
                kwargs["args"] = _read_query(query)
            result = view(**kwargs)
            if result is None:
                return "", 204
            if isinstance(result, (dict, list)):
                return jsonify(result), status
            return result

        bp.add_url_rule(path, view.__name__, handler, methods=[method])
        return view
    return register


def _read_body(schema):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ApiError(400, "The body must be a JSON object (Content-Type: application/json)")
    errors = validate(data, schema)
    if errors:
        raise ApiError(422, "Invalid request body", errors)
    return data


def _read_query(schemas):
    unknown = sorted(set(request.args) - set(schemas))
    if unknown:
        raise ApiError(422, "Unknown query parameter",
                       [f"{k}: allowed are {', '.join(schemas)}" for k in unknown])
    out, errors = {}, []
    for name, schema in schemas.items():
        raw = request.args.get(name)
        if raw is None or raw == "":
            continue
        value = raw
        if schema["type"] == "boolean":
            value = {"true": True, "1": True, "false": False, "0": False}.get(raw.lower(), raw)
        elif schema["type"] == "integer":
            try:
                value = int(raw)
            except ValueError:
                pass
        errors += validate(value, schema, name)
        out[name] = value
    if errors:
        raise ApiError(422, "Invalid query", errors)
    return out


def _get(model, item_id, what):
    row = db.session.get(model, item_id)
    if row is None:
        raise ApiError(404, f"No {what} with id {item_id}")
    return row


def _tenths(value):
    return max(int(round(value * 10)), 1)


def _dg(value):
    return None if value is None else int(round(value * 10))


def _num(tenths):
    if tenths is None:
        return None
    return tenths // 10 if tenths % 10 == 0 else tenths / 10


def _round(value, digits=1):
    return None if value is None else round(value, digits)


def _macros(values):
    return {"kcal": round(values["kcal"]), "protein": _round(values["protein"]),
            "fat": _round(values["fat"]), "carbs": _round(values["carbs"])}


# ---------- output ----------

def ingredient_json(ing, usage=None):
    out = {"id": ing.id, "name": ing.name, "section": ing.category, "default_unit": ing.default_unit,
           "kcal_100g": ing.kcal_100, "protein_100g": _num(ing.protein_100_dg),
           "fat_100g": _num(ing.fat_100_dg), "carbs_100g": _num(ing.carbs_100_dg),
           "piece_grams": ing.piece_grams, "staple": ing.is_staple, "archived": ing.archived}
    if usage is not None:
        out["used_in_recipe_lines"] = usage.get(ing.id, 0)
    return out


def recipe_summary(recipe, last):
    totals = services.recipe_totals(recipe)
    return {"id": recipe.id, "name": recipe.name, "portions": recipe.portions,
            "prep_minutes": recipe.prep_minutes, "tags": [t.name for t in recipe.tags],
            "per_portion": _macros(totals["per_portion"]) if totals["has_data"] else None,
            "macros_complete": totals["has_data"] and totals["complete"],
            "last_cooked": last.isoformat() if last else None}


def line_json(ri, factor=1.0):
    grams, kcal, *_rest = services.line_macros(ri)
    return {"id": ri.id, "ingredient_id": ri.ingredient_id, "name": ri.ingredient.name,
            "qty": _num(services.scaled_qty(ri, factor)), "unit": ri.unit,
            "grams": _round(None if grams is None else grams * factor),
            "kcal": _round(None if kcal is None else kcal * factor, 0)}


def recipe_json(recipe, portions=None):
    totals = services.recipe_totals(recipe)
    shown = portions or recipe.portions
    factor = shown / max(recipe.portions, 1)
    return {**recipe_summary(recipe, services.last_cooked(recipe, g.today)),
            "cooked_weight_g": recipe.cooked_weight_g, "steps": recipe.steps,
            "has_photo": services.photo_url(recipe) is not None,
            "shown_for_portions": shown,
            "ingredients": [line_json(ri, factor) for ri in recipe.ingredients],
            "total": _macros(totals["total"]) if totals["has_data"] else None,
            "kcal_per_100g": _round(totals["per_100g"], 0) if totals["has_data"] else None,
            "portion_grams": _round(totals["portion_grams"], 0),
            "ingredients_without_macros": totals["missing"]}


def entry_json(entry):
    return {"id": entry.id, "date": entry.date.isoformat(), "slot": entry.slot,
            "recipe_id": entry.recipe_id, "title": entry.label,
            "portions": _num(entry.portions_tenths), "leftover_of": entry.leftover_of_id,
            "kcal_per_portion": _round(services.entry_kcal(entry), 0)}


def extra_json(extra):
    return {"id": extra.id, "name": extra.name, "qty": extra.qty_text, "state": extra.state}


def settings_json():
    get = services.get_setting
    return {"default_portions": _num(services.default_portions_tenths()),
            "repeat_days": int(get("repeat_days")), "visible_slots": services.visible_slots(),
            "weekday_tag": get("weekday_tag"), "two_days_tag": get("two_days_tag"),
            "show_macros": get("show_macros") == "1", "shopping_period": get("shopping_period"),
            "round_grams": int(get("round_grams")), "sections": services.sections()}


def user_json(user):
    return {"id": user.id, "name": user.display_name, "theme": user.theme,
            "accent": user.accent_color, "language": user.language}


# ---------- schemas ----------

DATE = day()
SLOT = one_of(SLOTS)
UNIT = one_of(UNITS)
NAME = string(minLength=1)
PORTIONS = number("Portions, in steps of 0.1", minimum=0.1, maximum=1000)
QTY = number("Amount in `unit`, in steps of 0.1", minimum=0.1)
MACRO = nullable(number("Per 100 g", maximum=1000))

INGREDIENT_FIELDS = {
    "section": string("Store section, one of `sections` in /settings", minLength=1),
    "default_unit": UNIT,
    "kcal_100g": nullable(integer("Per 100 g; null = unknown", maximum=2000)),
    "protein_100g": MACRO, "fat_100g": MACRO, "carbs_100g": MACRO,
    "piece_grams": nullable(integer("Weight of one piece; needed to count `pcs`", minimum=1)),
    "staple": boolean("Usually at home: listed apart in the shopping list"),
}
LINE = obj({
    "ingredient_id": integer("Either this or `name`"),
    "name": string("Existing ingredient, case-insensitive. An unknown name creates it.", minLength=1),
    "qty": QTY, "unit": UNIT,
    "new_ingredient": obj(INGREDIENT_FIELDS, description="Used only when `name` is unknown"),
}, required=["qty", "unit"])
RECIPE_FIELDS = {
    "name": NAME,
    "portions": integer("How many portions the ingredient list makes", minimum=1, maximum=1000),
    "prep_minutes": nullable(integer()),
    "cooked_weight_g": nullable(integer("Weight of the finished dish", minimum=1)),
    "steps": nullable(text("Cooking steps, one per line")),
    "tags": array(string(), "Existing tag names; replaces the whole set"),
}
PROPOSAL = obj({
    "date": DATE, "slot": SLOT, "recipe_id": integer(),
    "leftover_of": nullable(obj({"date": DATE, "slot": SLOT}, required=["date", "slot"],
                                description="Cell of the cooking this is eaten from")),
}, required=["date", "slot", "recipe_id"])
FILL_RULES = {
    "week_of": day("Any date in the week to fill"),
    "slots": array(SLOT, "Default: dinner"),
    "only_empty": boolean("true (default): skip cells that have a dish. false: replace them on accept"),
    "repeat_days": integer("Skip recipes cooked within this many days; default from settings", maximum=365),
    "use_weekday_tag": boolean("Prefer recipes with `weekday_tag` for Mon-Fri dinners; default true"),
    "allow_two_days": boolean("Dinners tagged `two_days_tag` also cover the next lunch; default true"),
    "seed": integer("Same seed, same proposal"),
}


# ---------- plan ----------

@op("GET", "/plan", "Read the plan for a date range",
    query={"from": day("Default: Monday of the current week"), "to": day("Default: 6 days after `from`")})
def plan_get(args):
    start = parse_day(args["from"]) if "from" in args else services.week_dates(*services.week_of(g.today))[0]
    end = parse_day(args["to"]) if "to" in args else start + timedelta(days=6)
    if end < start or (end - start).days > 366:
        raise ApiError(422, "`to` must be 0 to 366 days after `from`")
    return {"today": g.today.isoformat(), "from": start.isoformat(), "to": end.isoformat(),
            "entries": _entries_between(start, end)}


def _entries_between(start, end):
    rows = MealEntry.query.filter(MealEntry.date >= start, MealEntry.date <= end).all()
    rows.sort(key=lambda e: (e.date, SLOTS.index(e.slot), e.sort_order, e.id))
    return [entry_json(e) for e in rows]


@op("POST", "/plan/entries", "Add a dish to the plan", status=201,
    description="Give `recipe_id`, or `free_text` for a dish without a recipe.",
    body=obj({"date": DATE, "slot": SLOT, "recipe_id": integer(), "free_text": NAME, "portions": PORTIONS},
             required=["date", "slot"]))
def entry_create(data):
    if ("recipe_id" in data) == ("free_text" in data):
        raise ApiError(422, "Give exactly one of `recipe_id` and `free_text`")
    recipe = _get(Recipe, data["recipe_id"], "recipe") if "recipe_id" in data else None
    entry = services.create_entry(
        parse_day(data["date"]), data["slot"], recipe=recipe,
        free_text=None if recipe else data["free_text"].strip(),
        portions_tenths=_tenths(data["portions"]) if "portions" in data else None)
    db.session.commit()
    return entry_json(entry)


@op("GET", "/plan/entries/<int:entry_id>", "Read one plan entry")
def entry_get(entry_id):
    return entry_json(_get(MealEntry, entry_id, "plan entry"))


@op("PATCH", "/plan/entries/<int:entry_id>", "Change portions, or move to another date or slot",
    description="Moving the date also shifts the leftovers eaten from this entry.",
    body=obj({"date": DATE, "slot": SLOT, "portions": PORTIONS}))
def entry_update(entry_id, data):
    entry = _get(MealEntry, entry_id, "plan entry")
    if "date" in data:
        services.shift_entry(entry, (parse_day(data["date"]) - entry.date).days)
    if "slot" in data:
        entry.slot = data["slot"]
    if "portions" in data:
        entry.portions_tenths = _tenths(data["portions"])
    db.session.commit()
    return entry_json(entry)


@op("DELETE", "/plan/entries/<int:entry_id>", "Remove a dish and the leftovers eaten from it", status=204)
def entry_delete(entry_id):
    db.session.delete(_get(MealEntry, entry_id, "plan entry"))
    db.session.commit()


@op("POST", "/plan/entries/<int:entry_id>/copy", "Cook the same dish again the next day, same slot", status=201)
def entry_copy(entry_id):
    entry = _get(MealEntry, entry_id, "plan entry")
    copy = services.create_entry(entry.date + timedelta(days=1), entry.slot, recipe=entry.recipe,
                                 free_text=entry.free_text, portions_tenths=entry.portions_tenths)
    db.session.commit()
    return entry_json(copy)


def _fill_rules(data):
    use_tag = data.get("use_weekday_tag", True)
    return {
        "dates": services.week_dates(*services.week_of(parse_day(data["week_of"]))),
        "only_empty": data.get("only_empty", True),
        "repeat_days": data.get("repeat_days", int(services.get_setting("repeat_days"))),
        "weekday_tag": services.get_setting("weekday_tag") if use_tag else None,
        "allow_two_days": data.get("allow_two_days", True),
        "seed": data.get("seed", random.randrange(1_000_000)),
    }


def _proposals_in(items):
    out = []
    for p in items:
        parent = p.get("leftover_of")
        out.append({"date": parse_day(p["date"]), "slot": p["slot"],
                    "recipe": _get(Recipe, p["recipe_id"], "recipe"),
                    "leftover_of": (parse_day(parent["date"]), parent["slot"]) if parent else None})
    return out


def _proposals_out(proposals, rules):
    existing = services.entries_for(rules["dates"])
    replaced = [e for p in proposals for e in existing.get((p["date"], p["slot"]), [])]
    return {
        "seed": rules["seed"],
        "proposals": [{"date": p["date"].isoformat(), "slot": p["slot"], "recipe_id": p["recipe"].id,
                       "title": p["recipe"].name,
                       "leftover_of": {"date": p["leftover_of"][0].isoformat(), "slot": p["leftover_of"][1]}
                       if p["leftover_of"] else None} for p in proposals],
        "would_replace": [] if rules["only_empty"] else [entry_json(e) for e in replaced],
    }


@op("POST", "/plan/fill/preview", "Suggest dishes for a week (saves nothing)",
    body=obj(FILL_RULES, required=["week_of"]))
def fill_preview(data):
    rules = _fill_rules(data)
    return _proposals_out(services.fill_week(slots=data.get("slots") or ["dinner"], **rules), rules)


@op("POST", "/plan/fill/reroll", "Swap one suggested dish for another (saves nothing)",
    body=obj({**{k: v for k, v in FILL_RULES.items() if k != "slots"}, "proposals": array(PROPOSAL),
              "cell": obj({"date": DATE, "slot": SLOT}, required=["date", "slot"])},
             required=["week_of", "proposals", "cell"]))
def fill_reroll(data):
    rules = _fill_rules(data)
    key = (parse_day(data["cell"]["date"]), data["cell"]["slot"])
    return _proposals_out(services.reroll(_proposals_in(data["proposals"]), key=key, **rules), rules)


@op("POST", "/plan/fill/accept", "Save suggested dishes to the plan", status=201,
    description="Takes proposals from preview/reroll, or your own list. This is also the way to plan "
                "leftovers: send the cooking and, with `leftover_of`, the later meal. "
                "`replace: true` first deletes whatever is in the listed cells.",
    body=obj({"proposals": array(PROPOSAL), "replace": boolean("Default false"),
              "portions": number("Per meal; default from settings", minimum=0.1, maximum=1000)},
             required=["proposals"]))
def fill_accept(data):
    proposals = _proposals_in(data["proposals"])
    if not proposals:
        raise ApiError(422, "`proposals` is empty")
    portions = _tenths(data["portions"]) if "portions" in data else services.default_portions_tenths()
    created = services.accept_proposals(proposals, portions, replace=data.get("replace", False))
    if created != len(proposals):
        raise ApiError(422, "A `leftover_of` points at a cell where that recipe is not cooked; nothing was saved")
    db.session.commit()
    days = [p["date"] for p in proposals]
    return {"created": created, "entries": _entries_between(min(days), max(days))}


# ---------- recipes ----------

@op("GET", "/recipes", "List or search recipes",
    query={"q": string("Part of the name"), "tag": string("Exact tag name"),
           "sort": one_of(["name", "old"], "old = not eaten for the longest time first"),
           "random": boolean("Return one random match")})
def recipe_list(args):
    query = Recipe.query.filter_by(archived=False)
    if "q" in args:
        query = query.filter(func.ulower(Recipe.name).contains(args["q"].strip().lower()))
    if "tag" in args:
        query = query.filter(Recipe.tags.any(Tag.name == args["tag"]))
    last = services.last_cooked_map(g.today)
    rows = query.order_by(Recipe.name).all()
    if args.get("sort") == "old":
        rows.sort(key=lambda r: (r.id in last, last.get(r.id) or g.today))
    if args.get("random") and rows:
        rows = [random.choice(rows)]
    return {"recipes": [recipe_summary(r, last.get(r.id)) for r in rows]}


def _set_recipe_fields(recipe, data):
    if "name" in data:
        recipe.name = data["name"].strip()
    if "steps" in data:
        recipe.steps = (data["steps"] or "").strip() or None
    for field in ("portions", "prep_minutes", "cooked_weight_g"):
        if field in data:
            setattr(recipe, field, data[field])
    if "tags" in data:
        known = {t.name: t for t in Tag.query.all()}
        unknown = [name for name in data["tags"] if name not in known]
        if unknown:
            raise ApiError(422, f"Unknown tags: {', '.join(unknown)}. Add them with POST /tags first",
                           [f"known: {', '.join(known)}"])
        recipe.tags = [known[name] for name in dict.fromkeys(data["tags"])]


def _add_line(recipe, data):
    if ("ingredient_id" in data) == ("name" in data):
        raise ApiError(422, "An ingredient line needs exactly one of `ingredient_id` and `name`")
    if "ingredient_id" in data:
        ing = _get(Ingredient, data["ingredient_id"], "ingredient")
    else:
        ing = services.find_ingredient(data["name"])
    if ing is None:
        ing = Ingredient(name=data["name"].strip())
        _set_ingredient_fields(ing, {"default_unit": data["unit"], **data.get("new_ingredient", {})})
        db.session.add(ing)
    return services.append_line(recipe, ing, _tenths(data["qty"]), data["unit"])


@op("POST", "/recipes", "Create a recipe, with its ingredients and tags in one request", status=201,
    body=obj({**RECIPE_FIELDS, "ingredients": array(LINE)}, required=["name"]))
def recipe_create(data):
    recipe = Recipe(name=data["name"].strip(), portions=2)
    db.session.add(recipe)
    _set_recipe_fields(recipe, data)
    for line in data.get("ingredients", []):
        _add_line(recipe, line)
        db.session.flush()  # so a repeated new name finds the first one
    db.session.commit()
    return recipe_json(recipe)


@op("GET", "/recipes/<int:recipe_id>", "Read a recipe with ingredients, steps and macros",
    query={"portions": integer("Scale the ingredient amounts to this many portions", minimum=1, maximum=1000)})
def recipe_get(recipe_id, args):
    return recipe_json(_get(Recipe, recipe_id, "recipe"), args.get("portions"))


@op("PATCH", "/recipes/<int:recipe_id>", "Change recipe fields; only the fields sent are changed",
    description="Ingredient lines have their own operations.", body=obj(RECIPE_FIELDS))
def recipe_update(recipe_id, data):
    recipe = _get(Recipe, recipe_id, "recipe")
    _set_recipe_fields(recipe, data)
    db.session.commit()
    return recipe_json(recipe)


@op("DELETE", "/recipes/<int:recipe_id>", "Delete a recipe", status=204,
    description="Planned days keep the dish name as free text.")
def recipe_delete(recipe_id):
    services.delete_recipe(_get(Recipe, recipe_id, "recipe"))


@op("POST", "/recipes/<int:recipe_id>/ingredients", "Add an ingredient line", body=LINE, status=201)
def line_create(recipe_id, data):
    line = _add_line(_get(Recipe, recipe_id, "recipe"), data)
    db.session.commit()
    return line_json(line)


def _get_line(recipe_id, line_id):
    line = _get(RecipeIngredient, line_id, "ingredient line")
    if line.recipe_id != recipe_id:
        raise ApiError(404, f"Recipe {recipe_id} has no ingredient line {line_id}")
    return line


@op("PATCH", "/recipes/<int:recipe_id>/ingredients/<int:line_id>", "Change the amount or unit of a line",
    body=obj({"qty": QTY, "unit": UNIT}))
def line_update(recipe_id, line_id, data):
    line = _get_line(recipe_id, line_id)
    if "qty" in data:
        line.qty_tenths = _tenths(data["qty"])
    if "unit" in data:
        line.unit = data["unit"]
    db.session.commit()
    return line_json(line)


@op("DELETE", "/recipes/<int:recipe_id>/ingredients/<int:line_id>", "Remove an ingredient line", status=204)
def line_delete(recipe_id, line_id):
    db.session.delete(_get_line(recipe_id, line_id))
    db.session.commit()


@op("GET", "/recipes/<int:recipe_id>/photo", "Download the recipe photo", binary="response")
def photo_get(recipe_id):
    return recipe_photo(recipe_id)


@op("PUT", "/recipes/<int:recipe_id>/photo", "Set the recipe photo", status=204, binary="request",
    description="Send the image bytes as the body: JPEG, PNG, WebP or GIF, at most 12 MB.")
def photo_put(recipe_id):
    recipe = _get(Recipe, recipe_id, "recipe")
    if not services.save_photo(recipe.id, request.get_data()):
        raise ApiError(415, "The body is not a JPEG, PNG, WebP or GIF image")


@op("DELETE", "/recipes/<int:recipe_id>/photo", "Remove the recipe photo", status=204)
def photo_delete(recipe_id):
    services.remove_photo(_get(Recipe, recipe_id, "recipe").id)


# ---------- ingredients ----------

def _set_ingredient_fields(ing, data):
    columns = {"section": "category", "default_unit": "default_unit", "kcal_100g": "kcal_100",
               "piece_grams": "piece_grams", "staple": "is_staple"}
    for field, column in columns.items():
        if field in data:
            setattr(ing, column, data[field])
    for field, column in (("protein_100g", "protein_100_dg"), ("fat_100g", "fat_100_dg"),
                          ("carbs_100g", "carbs_100_dg")):
        if field in data:
            setattr(ing, column, _dg(data[field]))


def _check_name_free(name, ing=None):
    other = services.find_ingredient(name)
    if other is not None and other is not ing:
        raise ApiError(409, f"Ingredient “{other.name}” already exists with id {other.id}"
                            + (" (archived)" if other.archived else ""))


@op("GET", "/ingredients", "List or search the ingredient library",
    query={"q": string("Part of the name"), "section": string("Exact store section"),
           "missing_macros": boolean("Only ingredients without calorie data")})
def ingredient_list(args):
    query = Ingredient.query.filter_by(archived=False)
    if "q" in args:
        query = query.filter(func.ulower(Ingredient.name).contains(args["q"].strip().lower()))
    if "section" in args:
        query = query.filter_by(category=args["section"])
    if args.get("missing_macros"):
        query = query.filter(Ingredient.kcal_100.is_(None))
    usage = services.recipe_usage()
    return {"ingredients": [ingredient_json(i, usage)
                            for i in query.order_by(Ingredient.category, Ingredient.name)]}


@op("POST", "/ingredients", "Add an ingredient to the library", status=201,
    body=obj({"name": NAME, **INGREDIENT_FIELDS}, required=["name"]))
def ingredient_create(data):
    _check_name_free(data["name"])
    ing = Ingredient(name=data["name"].strip())
    _set_ingredient_fields(ing, data)
    db.session.add(ing)
    db.session.commit()
    return ingredient_json(ing)


@op("GET", "/ingredients/<int:ingredient_id>", "Read one ingredient")
def ingredient_get(ingredient_id):
    return ingredient_json(_get(Ingredient, ingredient_id, "ingredient"), services.recipe_usage())


@op("PATCH", "/ingredients/<int:ingredient_id>", "Change an ingredient; only the fields sent are changed",
    body=obj({"name": NAME, **INGREDIENT_FIELDS}))
def ingredient_update(ingredient_id, data):
    ing = _get(Ingredient, ingredient_id, "ingredient")
    if "name" in data:
        _check_name_free(data["name"], ing)
        ing.name = data["name"].strip()
    _set_ingredient_fields(ing, data)
    if ing.source == "seed":
        ing.source = "manual"
    db.session.commit()
    return ingredient_json(ing)


@op("DELETE", "/ingredients/<int:ingredient_id>", "Delete an ingredient",
    description="One that recipes still use is archived instead: hidden from the library, kept in the recipes.")
def ingredient_delete(ingredient_id):
    deleted = services.delete_ingredient(_get(Ingredient, ingredient_id, "ingredient"))
    db.session.commit()
    return {"deleted": deleted, "archived": not deleted}


# ---------- shopping ----------

def _shopping_item(item):
    ing = item["ingredient"]
    return {"ingredient_id": ing.id, "name": ing.name, "qty": item["qty"].replace(services.NBSP, " "),
            "grams": _round(item["grams"]), "pieces": _round(item["pieces"]),
            "state": item["state"], "for": item["dishes"]}


@op("GET", "/shopping", "Shopping list computed from the plan",
    description="`qty` is rounded for the shop; `grams` and `pieces` are the exact need. "
                "`staples` are things usually at home: check them.",
    query={"period": one_of(PERIOD_KEYS, "Default from settings; ignored when `from` and `to` are given"),
           "from": DATE, "to": DATE})
def shopping_get(args):
    if ("from" in args) != ("to" in args):
        raise ApiError(422, "Give both `from` and `to`, or neither")
    preset = "custom" if "from" in args else args.get("period") or services.get_setting("shopping_period")
    start, end = services.period_range(preset, g.today, parse_day(args.get("from")), parse_day(args.get("to")))
    data = services.shopping_items(start, end, g.today)
    return {"from": start.isoformat(), "to": end.isoformat(), "total": data["total"], "done": data["done"],
            "sections": [{"name": s["name"], "items": [_shopping_item(i) for i in s["items"]]}
                         for s in data["sections"]],
            "staples": [_shopping_item(i) for i in data["staples"]],
            "extras": [extra_json(x) for x in data["extras"]], "dishes": data["dishes"]}


@op("PUT", "/shopping/marks/<int:ingredient_id>", "Mark an ingredient as bought, at home, or to buy",
    body=obj({"state": one_of(STATES, "have = already at home"),
              "valid_until": day("Last day the mark counts, normally `to` of the list; default today")},
             required=["state"]))
def shopping_mark(ingredient_id, data):
    ing = _get(Ingredient, ingredient_id, "ingredient")
    until = max(parse_day(data["valid_until"]) if "valid_until" in data else g.today, g.today)
    services.set_mark(ing.id, data["state"], until)
    db.session.commit()
    return {"ingredient_id": ing.id, "state": data["state"],
            "valid_until": None if data["state"] == "todo" else until.isoformat()}


@op("POST", "/shopping/extras", "Add a line that does not come from the plan", status=201,
    body=obj({"name": NAME, "qty": string("Free text, e.g. “2 packs”")}, required=["name"]))
def extra_create(data):
    extra = ShoppingExtra(name=data["name"].strip(), qty_text=data.get("qty", "").strip() or None)
    db.session.add(extra)
    db.session.commit()
    return extra_json(extra)


@op("PATCH", "/shopping/extras/<int:extra_id>", "Mark an extra line as bought or to buy",
    body=obj({"state": one_of(["todo", "bought"])}, required=["state"]))
def extra_update(extra_id, data):
    extra = _get(ShoppingExtra, extra_id, "extra line")
    extra.state = data["state"]
    db.session.commit()
    return extra_json(extra)


@op("DELETE", "/shopping/extras/<int:extra_id>", "Remove an extra line", status=204)
def extra_delete(extra_id):
    db.session.delete(_get(ShoppingExtra, extra_id, "extra line"))
    db.session.commit()


@op("POST", "/shopping/clear-bought", "Forget bought marks and remove bought extra lines", status=204)
def shopping_clear():
    ShoppingMark.query.filter_by(state="bought").delete()
    ShoppingExtra.query.filter_by(state="bought").delete()
    db.session.commit()


# ---------- settings, tags, users ----------

@op("GET", "/settings", "Read the shared settings")
def settings_get():
    return settings_json()


@op("PATCH", "/settings", "Change shared settings; only the fields sent are changed",
    body=obj({
        "default_portions": PORTIONS, "repeat_days": integer(maximum=365),
        "visible_slots": array(SLOT, "Meals shown in the calendar"),
        "weekday_tag": string("Tag preferred for Mon-Fri dinners; empty = none"),
        "show_macros": boolean(), "shopping_period": one_of(PERIOD_KEYS),
        "round_grams": integer(minimum=1, maximum=1000),
        "sections": array(string(minLength=1), "Store sections in walking order; replaces the list"),
    }))
def settings_update(data):
    values = {}
    if "default_portions" in data:
        values["default_portions"] = services.fmt_tenths(_tenths(data["default_portions"]))
    for field in ("repeat_days", "round_grams"):
        if field in data:
            values[field] = str(data[field])
    for field in ("weekday_tag", "shopping_period"):
        if field in data:
            values[field] = data[field].strip()
    if "show_macros" in data:
        values["show_macros"] = "1" if data["show_macros"] else "0"
    for field in ("visible_slots", "sections"):
        if field in data:
            if not data[field] or any("," in item for item in data[field]):
                raise ApiError(422, f"`{field}` must be a non-empty list of names without commas")
            values[field] = ",".join(item.strip() for item in data[field])
    for key, value in values.items():
        services.set_setting(key, value)
    db.session.commit()
    return settings_json()


@op("GET", "/tags", "List recipe tags")
def tag_list():
    return {"tags": [{"id": t.id, "name": t.name} for t in Tag.query.order_by(Tag.sort_order, Tag.id)]}


@op("POST", "/tags", "Add a recipe tag", body=obj({"name": NAME}, required=["name"]), status=201)
def tag_create(data):
    name = data["name"].strip()
    if Tag.query.filter(func.ulower(Tag.name) == name.lower()).first():
        raise ApiError(409, f"Tag “{name}” already exists")
    tag = Tag(name=name, sort_order=max([t.sort_order for t in Tag.query], default=-1) + 1)
    db.session.add(tag)
    db.session.commit()
    return {"id": tag.id, "name": tag.name}


@op("DELETE", "/tags/<int:tag_id>", "Delete a tag and take it off every recipe", status=204)
def tag_delete(tag_id):
    tag = _get(Tag, tag_id, "tag")
    # SQLite reuses ids, so leftover links would stick to the next new tag.
    db.session.execute(recipe_tags.delete().where(recipe_tags.c.tag_id == tag.id))
    db.session.delete(tag)
    db.session.commit()


@op("GET", "/users", "List the two people and their display preferences")
def user_list():
    return {"users": [user_json(u) for u in User.query.order_by(User.side)]}


@op("PATCH", "/users/<int:user_id>", "Change a person's theme, accent colour or language",
    body=obj({"theme": one_of(THEMES), "accent": one_of(ACCENTS), "language": one_of(["ru", "en"])}))
def user_update(user_id, data):
    user = _get(User, user_id, "user")
    for field, column in (("theme", "theme"), ("accent", "accent_color"), ("language", "language")):
        if field in data:
            setattr(user, column, data[field])
    db.session.commit()
    return user_json(user)


# ---------- OpenAPI ----------

def openapi_document():
    paths = {}
    for o in OPERATIONS:
        parts, params = [], []
        for part in o["path"].split("/"):
            if part.startswith("<int:"):
                name = part[5:-1]
                part = "{" + name + "}"
                params.append({"name": name, "in": "path", "required": True, "schema": {"type": "integer"}})
            parts.append(part)
        params += [{"name": k, "in": "query", "schema": v} for k, v in o["query"].items()]
        spec = {"operationId": o["name"], "summary": o["summary"], "responses": {
            str(o["status"]): {"description": "OK"},
            "default": {"description": "Error", "content": {"application/json": {
                "schema": {"$ref": "#/components/schemas/Error"}}}}}}
        if o["description"]:
            spec["description"] = o["description"]
        if params:
            spec["parameters"] = params
        image = {"image/*": {"schema": {"type": "string", "format": "binary"}}}
        if o["binary"] == "request":
            spec["requestBody"] = {"required": True, "content": image}
        elif o["body"] is not None:
            spec["requestBody"] = {"required": True, "content": {"application/json": {"schema": o["body"]}}}
        if o["binary"] == "response":
            spec["responses"]["200"]["content"] = image
        elif o["status"] != 204:
            spec["responses"][str(o["status"])]["content"] = {
                "application/json": {"schema": {"type": "object"}, "example": EXAMPLES.get(o["name"], {})}}
        paths.setdefault("/".join(parts), {})[o["method"].lower()] = spec
    return {
        "openapi": "3.1.0",
        "info": {"title": "Meal planner API", "version": "1", "description": INTRO},
        "servers": [{"url": PREFIX}],
        "security": [{"token": []}],
        "paths": paths,
        "components": {
            "securitySchemes": {"token": {"type": "http", "scheme": "bearer"}},
            "schemas": {"Error": {"type": "object", "properties": {"error": {
                "type": "object", "properties": {
                    "code": {"type": "integer"}, "message": {"type": "string"},
                    "details": {"type": "array", "items": {"type": "string"}}}}}}}},
    }


@bp.get("/openapi.json")
def openapi():
    return jsonify(openapi_document())


# Response examples; tests/test_api.py checks that their keys match reality.
_MACROS = {"kcal": 480, "protein": 32.5, "fat": 14, "carbs": 55.1}
_ENTRY = {"id": 12, "date": "2026-09-14", "slot": "dinner", "recipe_id": 3, "title": "Борщ",
          "portions": 2, "leftover_of": None, "kcal_per_portion": 480}
_LINE = {"id": 40, "ingredient_id": 7, "name": "Рис", "qty": 200, "unit": "g", "grams": 200, "kcal": 690}
_SUMMARY = {"id": 3, "name": "Борщ", "portions": 4, "prep_minutes": 90, "tags": ["суп"],
            "per_portion": _MACROS, "macros_complete": True, "last_cooked": "2026-09-01"}
_RECIPE = {**_SUMMARY, "cooked_weight_g": None, "steps": "Step one\nStep two", "has_photo": False,
           "shown_for_portions": 4, "ingredients": [_LINE], "total": _MACROS, "kcal_per_100g": 95,
           "portion_grams": 420, "ingredients_without_macros": []}
_INGREDIENT = {"id": 7, "name": "Рис", "section": "Бакалея", "default_unit": "g", "kcal_100g": 345,
               "protein_100g": 7, "fat_100g": 1, "carbs_100g": 77, "piece_grams": None, "staple": False,
               "archived": False}
_PROPOSALS = {"seed": 5, "proposals": [{"date": "2026-09-14", "slot": "dinner", "recipe_id": 3,
                                        "title": "Борщ", "leftover_of": None}], "would_replace": []}
_ITEM = {"ingredient_id": 7, "name": "Рис", "qty": "250 г", "grams": 210.5, "pieces": 0, "state": "todo",
         "for": ["пн 14 · Борщ"]}
_EXTRA = {"id": 2, "name": "Кофе", "qty": "1", "state": "todo"}
_SETTINGS = {"default_portions": 2, "repeat_days": 14, "visible_slots": ["lunch", "dinner"],
             "weekday_tag": "быстро", "two_days_tag": "на два дня", "show_macros": False,
             "shopping_period": "days3", "round_grams": 50, "sections": ["Бакалея", "Прочее"]}
_USER = {"id": 1, "name": "Лёня", "theme": "system", "accent": "teal", "language": "ru"}
EXAMPLES = {
    "plan_get": {"today": "2026-09-14", "from": "2026-09-14", "to": "2026-09-20", "entries": [_ENTRY]},
    "entry_create": _ENTRY, "entry_get": _ENTRY, "entry_update": _ENTRY, "entry_copy": _ENTRY,
    "fill_preview": _PROPOSALS, "fill_reroll": _PROPOSALS, "fill_accept": {"created": 1, "entries": [_ENTRY]},
    "recipe_list": {"recipes": [_SUMMARY]}, "recipe_create": _RECIPE, "recipe_get": _RECIPE,
    "recipe_update": _RECIPE, "line_create": _LINE, "line_update": _LINE,
    "ingredient_list": {"ingredients": [{**_INGREDIENT, "used_in_recipe_lines": 2}]},
    "ingredient_get": {**_INGREDIENT, "used_in_recipe_lines": 2},
    "ingredient_create": _INGREDIENT, "ingredient_update": _INGREDIENT,
    "ingredient_delete": {"deleted": True, "archived": False},
    "shopping_get": {"from": "2026-09-14", "to": "2026-09-16", "total": 2, "done": 0,
                     "sections": [{"name": "Бакалея", "items": [_ITEM]}], "staples": [],
                     "extras": [_EXTRA], "dishes": ["пн 14 · Борщ"]},
    "shopping_mark": {"ingredient_id": 7, "state": "bought", "valid_until": "2026-09-16"},
    "extra_create": _EXTRA, "extra_update": _EXTRA, "settings_get": _SETTINGS, "settings_update": _SETTINGS,
    "tag_list": {"tags": [{"id": 1, "name": "суп"}]}, "tag_create": {"id": 1, "name": "суп"},
    "user_list": {"users": [_USER]}, "user_update": _USER,
}
