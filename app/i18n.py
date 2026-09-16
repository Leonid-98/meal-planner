"""Tiny translation layer: Russian strings are the source text in templates
and code; `_()` returns the English wording when the signed-in user chose it."""
from flask import g

LANGS = [("ru", "Русский"), ("en", "English")]

EN = {
    # navigation and common
    "Неделя": "Week", "Рецепты": "Recipes", "Ингредиенты": "Ingredients", "Покупки": "Shopping",
    "Продукты": "Ingredients", "Сегодня": "Today", "Разделы": "Sections", "Недели": "Weeks", "Гость": "Guest",
    "⚙ Настройки": "⚙ Settings", "Настройки": "Settings", "Личные настройки": "Personal settings",
    "Общие настройки": "Shared settings", "Закрыть": "Close", "Сохранить": "Save", "Добавить": "Add",
    "Удалить": "Delete", "Отмена": "Cancel", "Создать": "Create", "Изменить": "Edit", "Показать": "Show",
    "Поиск": "Search", "Фильтр": "Filter", "Ещё": "More", "Больше": "More", "Меньше": "Less",
    "Ничего не найдено": "Nothing found", "Ничего не найдено.": "Nothing found.",
    "сегодня": "today", "новый": "new", "нет": "none",
    # week / plan
    "Предыдущая неделя": "Previous week", "Следующая неделя": "Next week",
    "Предыдущий день": "Previous day", "Следующий день": "Next day",
    "Заполнить неделю": "Fill the week", "Список покупок": "Shopping list",
    "Выбор блюда": "Pick a dish", "Блюдо": "Dish", "Случайное": "Random", "Случайное блюдо": "Random dish",
    "Другое блюдо": "Another dish", "Своё блюдо": "Custom dish", "Порций": "Portions", "Скопировать": "Copy",
    "На завтра": "To tomorrow", "Принять": "Accept", "Только пустые ячейки": "Only empty cells",
    "Заменить всё в выбранных приёмах": "Replace everything in the chosen meals",
    "Не повторять блюда, дней": "Do not repeat dishes, days", "Ужин в будни — тег": "Weekday dinner tag",
    "Найти рецепт…": "Find a recipe…", "Поменять": "Change", "остатки": "leftovers", "новых": "new",
    "заменить": "to replace", "с": "from", "на завтра →": "tomorrow →", "остатки с": "leftovers from",
    "Завтрак": "Breakfast", "Обед": "Lunch", "Ужин": "Dinner", "Перекус": "Snack",
    "завтрак": "breakfast", "обед": "lunch", "ужин": "dinner", "перекус": "snack",
    # recipes
    "Новый рецепт": "New recipe", "Название": "Name", "Время, мин": "Time, min", "Вес готового, г": "Cooked weight, g",
    "Теги": "Tags", "Шаги": "Steps", "Ингредиент": "Ingredient", "Ингредиент…": "Ingredient…", "Кол-во": "Qty",
    "кол-во": "qty", "Ед.": "Unit", "≈ г": "≈ g", "ккал": "kcal", "ккал / порц.": "kcal / portion",
    "ккал / 100 г": "kcal / 100 g", "1 шт, г": "1 pc, g", "На порцию": "Per portion", "Порция ≈": "Portion ≈",
    "На 100 г готового": "Per 100 g cooked", "Всё блюдо": "Whole dish", "≈ нет данных": "≈ no data",
    "нет веса 1 шт": "no piece weight", "без КБЖУ": "no macros", "порц.": "portions", "мин": "min",
    "Фото": "Photo", "Убрать фото": "Remove photo", "В план": "Plan it", "Рецепт": "Recipe", "Рецептов пока нет.": "No recipes yet.",
    "давно не ели": "not eaten for a while", "ещё не готовили": "never cooked", "вчера": "yesterday",
    "дн. назад": "days ago", "в плане:": "planned:",
    # ingredients
    "Новый ингредиент": "New ingredient", "Найти ингредиент…": "Find an ingredient…", "Отдел": "Section",
    "Базовый": "Staple", "В рецептах": "In recipes",
    "Б": "P", "Ж": "F", "У": "C",
    # shopping
    "Период": "Period", "Свои даты": "Custom dates", "Убрать купленное": "Clear bought items",
    "Куплено": "Bought", "Есть дома": "Have at home", "есть дома": "have at home", "Проверить дома": "Check at home",
    "Своё": "Custom", "Добавить строку": "Add a line", "Для каких блюд": "For which dishes",
    "На этот период ничего готовить не запланировано.": "Nothing is planned to cook in this period.",
    "Завтра": "Tomorrow", "3 дня": "3 days", "Даты": "Dates",
    "шт": "pcs", "мл": "ml", "г": "g", "ст. л.": "tbsp", "ч. л.": "tsp",
    # settings
    "Приёмы пищи в календаре": "Meals shown in the calendar", "Планирование": "Planning",
    "Порций по умолчанию": "Default portions", "Б/Ж/У в календаре": "Macros in the calendar",
    "Период по умолчанию": "Default period", "Округлять граммы до": "Round grams to",
    "Отделы магазина": "Store sections", "новый тег": "new tag", "Удалить тег": "Delete tag", "Разрешить": "Allow", "Предложить ещё раз": "Suggest again",
    "Цвет акцента": "Accent colour", "Тема": "Theme", "Язык": "Language",
    "Бирюзовый": "Teal", "Фиолетовый": "Violet", "Синий": "Ocean", "Коралловый": "Coral",
    "Графитовый": "Graphite", "Розовый": "Rose", "◐ Системная": "◐ System", "☀ Светлая": "☀ Light", "☾ Тёмная": "☾ Dark",
    # confirmations / messages with values (formatted with .format)
    "Удалить рецепт «{name}»?": "Delete recipe “{name}”?", "Удалить «{name}»?": "Delete “{name}”?",
    "Удалить «{name}» из плана?": "Remove “{name}” from the plan?", "Удалить тег «{name}»?": "Delete tag “{name}”?",
    "≈ у {n} без КБЖУ": "≈ {n} without macros",
    # page titles
    "Меню — рецепты": "Menu — recipes", "Меню — ингредиенты": "Menu — ingredients", "Меню — покупки": "Menu — shopping",
}

DAY_SHORT = {"ru": ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"],
             "en": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]}
DAY_FULL = {"ru": ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"],
            "en": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]}
MONTH_GEN = {"ru": ["января", "февраля", "марта", "апреля", "мая", "июня",
                    "июля", "августа", "сентября", "октября", "ноября", "декабря"],
             "en": ["January", "February", "March", "April", "May", "June",
                    "July", "August", "September", "October", "November", "December"]}
MONTH_SHORT = {"ru": ["янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"],
               "en": ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]}


def current_lang():
    try:
        user = getattr(g, "user", None)
    except RuntimeError:  # outside any Flask context (pure helper tests, CLI)
        return "ru"
    return user.language if user is not None and user.language in dict(LANGS) else "ru"


def _(text, **values):
    if current_lang() == "en":
        text = EN.get(text, text)
    return text.format(**values) if values else text
