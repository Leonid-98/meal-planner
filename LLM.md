# Using the meal planner as an LLM

You work with the live planner through its JSON API. This file is enough to
start; the exact fields of every operation are in `GET /openapi.json`.

- Base URL: `https://food.leonid98.eu/api/v1`
- Auth: `Authorization: Bearer <token>` on every request
- The web pages outside `/api` need a Google sign-in. Do not try to use them.

## Setup

The token is expected in `~/.config/meal-planner/token`. Never print it, put
it in a chat, or commit it. Define this helper in each new shell:

```bash
api() {  # api METHOD PATH [JSON]
  curl -sS -X "$1" "https://food.leonid98.eu/api/v1$2" \
    -H "Authorization: Bearer $(cat ~/.config/meal-planner/token)" \
    -H "Content-Type: application/json" ${3:+--data} ${3:+"$3"}
}
api GET /plan
```

- An answer with `entries` means access works.
- `401` means the token is missing or was replaced.
- A redirect to `/oauth2/sign_in` means the path is wrong: it must start with
  `/api/`.

If the token file is missing, ask the user to run these, one at a time. The
first needs their sudo password:

```bash
ssh -t droplet 'sudo install -o leonid -m 600 /srv/homelab/food/data/api-token ~/food-api-token'
mkdir -p ~/.config/meal-planner && scp droplet:food-api-token ~/.config/meal-planner/token
ssh droplet rm food-api-token
```

A tool without a shell needs the same three things: the base URL, the token
stored as a secret, and the OpenAPI document.

## Rules

- This is real data used by two people, and there is no undo. Read before you
  write. Ask before you delete anything, use `"replace": true`, or change
  `/settings`, unless the user asked for exactly that.
- Recipe, ingredient, tag and section names are mostly Russian. Keep it so.
- `PATCH` changes only the fields you send. `tags` and `sections` are lists
  that replace the old list as a whole.
- Send numbers as numbers (`2.5`), dates as `YYYY-MM-DD`.
- Slots: `breakfast`, `lunch`, `dinner`, `snack`. Units: `g`, `ml`, `pcs`,
  `tbsp`, `tsp`.
- Cyrillic in a query must be URL-encoded:
  `curl -G … --data-urlencode "q=рис"`, or list everything and filter.
- Errors say what is wrong: `{"error": {"code", "message", "details"}}`.
  Fix the request; do not repeat it unchanged.
- After an error or a timeout on a `POST`, read first: sending it again may
  create a duplicate.

## Reading

```bash
api GET "/recipes?sort=old"                          # longest not eaten first
api GET "/recipes/2?portions=4"                      # amounts for 4 portions
api GET "/plan?from=2026-12-28&to=2027-01-03"        # default: this week
api GET "/shopping?from=2026-12-28&to=2027-01-03"
api GET /ingredients
api GET /tags
```

`"macros_complete": false` on a recipe means its numbers cannot be relied on:
some ingredients have no calorie data, or no ingredients were entered at all
(then `per_portion` is null and it adds nothing to the shopping list).
`GET /recipes/{id}` shows which.

## Writing

Create a recipe in one request. Look each ingredient up in `GET /ingredients`
first and use its exact name: an unknown name creates a new ingredient.
`portions` is how many portions the amounts make.

```bash
api POST /recipes '{
  "name": "Рис с нутом", "portions": 2, "prep_minutes": 30,
  "steps": "Отварить рис.\nДобавить нут.",
  "ingredients": [
    {"name": "Рис", "qty": 200, "unit": "g"},
    {"name": "Нут варёный", "qty": 250, "unit": "g",
     "new_ingredient": {"section": "Бакалея", "kcal_100g": 164,
                        "protein_100g": 8.9, "fat_100g": 2.6, "carbs_100g": 27.4}}
  ]}'
```

Plan a dish, with a recipe or as free text:

```bash
api POST /plan/entries '{"date": "2026-12-28", "slot": "dinner", "recipe_id": 2, "portions": 2}'
api POST /plan/entries '{"date": "2026-12-29", "slot": "lunch", "free_text": "Кафе"}'
```

Cook once, eat twice. The leftovers' portions are added to the shopping list
of the cooking day:

```bash
api POST /plan/fill/accept '{"portions": 2, "proposals": [
  {"date": "2026-12-30", "slot": "dinner", "recipe_id": 2},
  {"date": "2026-12-31", "slot": "lunch", "recipe_id": 2,
   "leftover_of": {"date": "2026-12-30", "slot": "dinner"}}]}'
```

Add something to the shopping list that no recipe needs:

```bash
api POST /shopping/extras '{"name": "Кофе", "qty": "1"}'
```

## Editing and deleting

Replace the ids with ones you have read.

```bash
api PATCH /recipes/2 '{"prep_minutes": 40, "tags": ["будни"]}'
api POST /recipes/2/ingredients '{"name": "Морковь", "qty": 1, "unit": "pcs"}'
api PATCH /recipes/2/ingredients/15 '{"qty": 300}'   # line id, not ingredient id
api PATCH /plan/entries/12 '{"date": "2027-01-02", "portions": 3}'
api PATCH /ingredients/7 '{"kcal_100g": 345}'
api PUT /shopping/marks/7 '{"state": "bought", "valid_until": "2027-01-03"}'
api DELETE /plan/entries/12                          # also removes its leftovers
```

Deletes answer with an empty `204`, except `DELETE /ingredients/{id}`, which
says whether the ingredient was deleted or, if recipes use it, archived.

## Planning a week

1. Read `/plan` for the week, `/recipes?sort=old` and `/settings`.
2. Suggest dishes for the empty slots and let the user agree.
3. Save them with `POST /plan/entries` or `POST /plan/fill/accept`.
4. Read `/plan` again to check, then `/shopping` for the same dates.
