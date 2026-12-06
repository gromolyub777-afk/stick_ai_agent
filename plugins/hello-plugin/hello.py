"""hello-plugin — минимальный пример плагина стика.

Показывает три хука: routes() для HTTP, settings_schema() для формы настроек и
необязательный on_user_message() перед запуском агента.
"""
DEFAULT_GREETING = "Привет из плагина!"


def settings_schema():
    return [
        {"key": "greeting", "type": "text", "label": "Приветствие",
         "default": DEFAULT_GREETING},
    ]


def hello(ctx):
    # ctx["config"] — настройки плагина из БД; значение по умолчанию подставляет
    # и менеджер, но плагин остаётся рабочим и при пустом config
    message = str(ctx["config"].get("greeting") or DEFAULT_GREETING)
    return {"message": message}


def routes():
    # путь относительный: ядро добавит префикс /api/plugin/hello-plugin
    return [("GET", "/hello", hello)]


def on_user_message(text, ctx):
    # заготовка для будущих плагинов: ядро вызывает хук, возврат игнорируется
    return None
