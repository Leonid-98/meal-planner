# meal planner

A personal web app for two people: recipes with calories and macros computed
from their ingredients, a week plan that supports batch cooking (cook once,
eat the leftovers tomorrow), and a shopping list for a chosen period. It is
not a calorie tracker: per-portion numbers are a reference for an external
tracking app.

The UI is Russian by default; each user can switch it to English in the
personal settings (the user chip in the header). Templates keep Russian as the
source text and `app/i18n.py` holds the English catalog, so a new string is
added in Russian in the template and translated once in that dictionary.
User data (recipe names, tags, store sections, the seed ingredient library)
is not translated. Code, comments and docs are in English.

Stack and deployment mirror `budget-app`: Flask + SQLite + HTMX, an image on
GHCR, Google sign-in via oauth2-proxy in front of Caddy. For the web UI the
app does no authentication of its own; it trusts the identity header set by
the proxy. The [API](#api) has its own token.

## Run locally

With a virtualenv:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
MOCK_AUTH_EMAIL=user1@example.com .venv/bin/flask --app wsgi run --port 8000
```

With Docker (same as budget-app; data lives in `./data-local`):

```sh
docker compose up --build
```

Open <http://127.0.0.1:8000>. The database is created on first start
(`instance/food.db`, or `/data/food.db` in the container) and seeded with a
library of about 70 common ingredients whose per-100 g values are
approximate: check them against the package and correct as you go.

A few sample recipes to play with:

```sh
MOCK_AUTH_EMAIL=user1@example.com .venv/bin/flask --app wsgi seed-demo
```

Tests: `.venv/bin/pytest -q`.

## Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_PATH` | `instance/food.db` | SQLite file |
| `PHOTO_DIR` | `photos/` next to the database | recipe photos (in the container `/data/photos`, on the same volume) |
| `API_TOKEN_FILE` | `api-token` next to the database | file with the API token; missing or empty = the API refuses everyone |
| `IDENTITY_HEADER` | `X-Forwarded-Email` | header carrying the signed-in email (production: `X-Auth-Request-Email`) |
| `MOCK_AUTH_EMAIL` | empty | stand-in identity when no proxy is present (local development) |
| `FOOD_USER1_EMAIL` / `FOOD_USER1_NAME` | `user1@example.com` / `Лёня` | first user |
| `FOOD_USER2_EMAIL` / `FOOD_USER2_NAME` | `user2@example.com` / `Аня` | second user |

## Layout

- `app/models.py` — tables: users, ingredients, recipes and their lines,
  tags, plan entries (`meal_entries`, leftovers via `leftover_of_id`),
  servings per person, shopping marks, manual shopping lines, settings.
- `app/services.py` — grams and macro math, calendar helpers, shopping list
  aggregation, the "fill the week" randomizer.
- `app/routes.py` — all routes; plain forms, HTMX swaps the page.
- `app/api.py` — the JSON API; `app/schema.py` — request validation and the
  schemas published in its OpenAPI document.
- `app/templates/` — one base template plus one page per section.
- `design/` — the design mockup (screen sources and the assembly script).

The schema is created with `db.create_all()`; migrations (Alembic) come
before the first schema change in production, once the data is valuable.

## API

`/api/v1` does everything the web UI does, for scripts and LLMs. The full
description is an OpenAPI 3.1 document at `/api/v1/openapi.json`: it is
generated from the same declarations that validate the requests.

There is one token, kept in a file on the server and not tied to a Google
account. Every request needs it, the OpenAPI document included; identity
headers are ignored under `/api`. To use it locally:

```sh
openssl rand -hex 32 > instance/api-token
curl -H "Authorization: Bearer $(cat instance/api-token)" http://127.0.0.1:8000/api/v1/plan
```

The file is read on every request, so replacing it changes the token at once,
without a restart.

[LLM.md](LLM.md) is a short instruction to hand to an LLM: setup, rules and
examples. To let an LLM plan meals, give it that file, the base URL, the token (as a secret of the
tool that makes the requests, not in the prompt) and the OpenAPI document.
The usual flow:

1. `GET /recipes?sort=old` — what has not been eaten for a while.
2. `GET /plan?from=…&to=…` — what is already planned.
3. `POST /plan/entries` for single dishes, or `POST /plan/fill/preview` and
   then `POST /plan/fill/accept` for a week. Accept also takes a list the
   client made itself, including leftovers.
4. `GET /shopping?from=…&to=…` — the resulting shopping list.

New recipes go in with one `POST /recipes`, ingredients included. Unknown
ingredient names are created, so search `GET /ingredients?q=…` first.

| Web UI | API |
|---|---|
| week and day view | `GET /plan` |
| add a dish, random dish | `POST /plan/entries`, `GET /recipes?random=true` |
| portions, "to tomorrow", copy, delete | `PATCH`, `POST …/copy`, `DELETE /plan/entries/{id}` |
| fill the week, another dish, accept | `POST /plan/fill/preview`, `/reroll`, `/accept` |
| recipes: search, view for N portions, create, edit, delete | `/recipes`, `/recipes/{id}?portions=N` |
| recipe lines and photo | `/recipes/{id}/ingredients`, `/recipes/{id}/photo` |
| ingredient library | `/ingredients` |
| shopping list, marks, own lines, clear bought | `/shopping`, `/shopping/marks/{id}`, `/shopping/extras`, `/shopping/clear-bought` |
| shared settings, tags | `/settings`, `/tags` |
| theme, accent, language | `/users/{id}` |

`tests/test_e2e.py` starts the app and checks the API over HTTP; its header
says how to run the same check against the live site.

## Deployment

As with budget-app: pushing a tag `vX.Y.Z` makes GitHub Actions build
`ghcr.io/leonid-98/meal-planner:<tag>` and run `deploy-app food <tag>` on
the server over SSH. The server side (Compose service `food`, the
`food.leonid98.eu` site, the `FOOD_TAG=` entry in `.env`, backups) lives in
`homelab-infra`, section "Adding an app". The repository needs the same
Actions secret `DEPLOY_SSH_KEY` and variables `DEPLOY_KNOWN_HOSTS`,
`DEPLOY_USER`, `DEPLOY_HOST` as budget-app. The GHCR package must be public:
the server pulls the image without logging in.

The API token is `/srv/homelab/food/data/api-token` on the server; see
"API token for the meal planner" in the `homelab-infra` README.
