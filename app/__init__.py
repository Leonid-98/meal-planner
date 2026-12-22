import csv
import os

from flask import Flask, g, request
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import event, func

db = SQLAlchemy()

APP_VERSION = "0.1.0"


def users_from_env():
    return [
        {
            "email": os.environ.get("FOOD_USER1_EMAIL", "user1@example.com").lower(),
            "name": os.environ.get("FOOD_USER1_NAME", "Лёня"),
            "side": "left",
        },
        {
            "email": os.environ.get("FOOD_USER2_EMAIL", "user2@example.com").lower(),
            "name": os.environ.get("FOOD_USER2_NAME", "Аня"),
            "side": "right",
        },
    ]


def create_app(config=None):
    app = Flask(__name__)
    os.makedirs(app.instance_path, exist_ok=True)
    db_path = os.environ.get("DATABASE_PATH", os.path.join(app.instance_path, "food.db"))
    app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///" + db_path
    app.config["IDENTITY_HEADER"] = os.environ.get("IDENTITY_HEADER", "X-Forwarded-Email")
    app.config["MOCK_AUTH_EMAIL"] = os.environ.get("MOCK_AUTH_EMAIL", "")
    app.config["USERS"] = users_from_env()
    app.config["SEED_INGREDIENTS"] = True
    # Recipe photos live next to the database (/data/photos in production),
    # so the same volume and backup cover them.
    app.config["PHOTO_DIR"] = os.environ.get("PHOTO_DIR", os.path.join(os.path.dirname(db_path), "photos"))
    # The token for /api, on the same volume. No file (or an empty one) means
    # the API refuses everyone.
    app.config["API_TOKEN_FILE"] = os.environ.get("API_TOKEN_FILE", os.path.join(os.path.dirname(db_path), "api-token"))
    app.config["MAX_CONTENT_LENGTH"] = 12 * 1024 * 1024
    app.json.ensure_ascii = False  # Cyrillic as is, not as \u escapes
    if config:
        app.config.update(config)

    db.init_app(app)

    from . import models  # noqa: F401  (register models before create_all)
    from . import api, i18n, services
    from .routes import bp

    with app.app_context():
        # SQLite's own lower() is ASCII-only; register a Unicode one for
        # case-insensitive matching of Cyrillic names.
        @event.listens_for(db.engine, "connect")
        def _register_functions(dbapi_conn, _record):
            dbapi_conn.create_function("ulower", 1, lambda s: s.lower() if isinstance(s, str) else s)

        db.create_all()
        _migrate()
        _seed(app)

    app.register_blueprint(bp)
    api.init_app(app)

    app.jinja_env.filters["qty"] = services.fmt_qty
    app.jinja_env.filters["tenths"] = services.fmt_tenths
    app.jinja_env.filters["g1"] = services.fmt_g
    app.jinja_env.filters["num"] = services.fmt_int
    app.jinja_env.filters["dlong"] = services.fmt_long
    app.jinja_env.filters["dshort"] = services.fmt_short
    app.jinja_env.filters["dnum"] = lambda d: f"{d:%d.%m}"
    app.jinja_env.filters["since"] = services.fmt_since
    app.jinja_env.globals.update(
        APP_VERSION=APP_VERSION,
        SLOTS=models.SLOTS, SLOT_LABEL=models.SLOT_LABEL,
        UNITS=models.UNITS, UNIT_LABEL=models.UNIT_LABEL,
        PERIODS=services.PERIODS,
        setting=services.get_setting,
        totals_of=services.recipe_totals, kcal_of=services.entry_kcal,
        photo_url=services.photo_url, hue_of=services.hue_of, macro_split=services.macro_split,
        _=i18n._, LANGS=i18n.LANGS, lang=i18n.current_lang,
        day_short=lambda i: i18n.DAY_SHORT[i18n.current_lang()][i],
    )

    @app.context_processor
    def inject_common():
        from .models import Tag, User
        return {
            "dlg": request.args.get("dlg"),
            "all_users": User.query.order_by(User.side).all(),
            "all_tags": Tag.query.order_by(Tag.sort_order, Tag.id).all(),
        }

    @app.before_request
    def identify():
        from .models import User

        g.today = services.today()
        if api.is_api_path(request.path):
            # The proxy lets /api through without Google sign-in, so the
            # identity header means nothing there: only a token counts.
            return api.authenticate()

        header = app.config["IDENTITY_HEADER"]
        email = (request.headers.get(header) or app.config["MOCK_AUTH_EMAIL"] or "").strip().lower()
        g.user = None
        if email:
            g.user = User.query.filter(func.lower(User.email) == email).first()

    @app.cli.command("seed-demo")
    def seed_demo():
        """Create a few sample recipes so the planner is not empty on first run."""
        n = services.seed_demo_recipes()
        print(f"recipes added: {n}")

    return app


def _migrate():
    """create_all() never alters existing tables — evolve databases created
    by earlier releases here (idempotent, keyed on the schema)."""
    from sqlalchemy import text

    tables = {row[0] for row in db.session.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))}
    user_cols = {row[1] for row in db.session.execute(text("PRAGMA table_info(users)"))}
    if "language" not in user_cols:
        db.session.execute(text("ALTER TABLE users ADD COLUMN language VARCHAR NOT NULL DEFAULT 'ru'"))
    # Per-person servings were dropped in favour of one portions number per
    # entry: fold what people had into that number, then remove the table.
    if "meal_servings" in tables:
        db.session.execute(text(
            "UPDATE meal_entries SET guest_portions_tenths = guest_portions_tenths + COALESCE("
            "(SELECT SUM(portions_tenths) FROM meal_servings WHERE meal_servings.entry_id = meal_entries.id), 0)"))
        db.session.execute(text("UPDATE meal_entries SET guest_portions_tenths = 10 WHERE guest_portions_tenths <= 0"))
        db.session.execute(text("DROP TABLE meal_servings"))
    db.session.commit()


def _seed(app):
    from . import services
    from .models import Ingredient, User

    for cfg in app.config["USERS"]:
        user = User.query.filter_by(side=cfg["side"]).first()
        if user is None:
            db.session.add(User(email=cfg["email"], display_name=cfg["name"], side=cfg["side"]))
        else:
            user.email = cfg["email"]
            user.display_name = cfg["name"]

    services.ensure_tags()

    if app.config["SEED_INGREDIENTS"] and Ingredient.query.count() == 0:
        path = os.path.join(os.path.dirname(__file__), "seed_ingredients.csv")
        with open(path, encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f):
                db.session.add(Ingredient(
                    name=row["name"].strip(),
                    category=row["category"].strip(),
                    kcal_100=int(row["kcal"]) if row["kcal"] else None,
                    protein_100_dg=services.to_dg(row["protein"]),
                    fat_100_dg=services.to_dg(row["fat"]),
                    carbs_100_dg=services.to_dg(row["carbs"]),
                    default_unit=row["unit"] or "g",
                    piece_grams=int(row["piece_grams"]) if row["piece_grams"] else None,
                    density_x100=int(row["density"]) if row["density"] else 100,
                    is_staple=row["staple"] == "1",
                    source="seed",
                ))

    db.session.commit()
