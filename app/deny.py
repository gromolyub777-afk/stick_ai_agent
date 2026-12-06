"""Запрет доступа к каталогам сторонних приложений.

Агент не должен читать конфигурацию других программ: там ключи и личные данные,
которые он не должен ни видеть, ни пересылать в модель. Список задаётся
переменной окружения STICK_DENY_PATHS — подстроки путей через запятую:

    STICK_DENY_PATHS="appdata\\local\\some-agent,appdata\\roaming\\other-tool"

Сравнение регистронезависимое, разделители путей нормализуются к обратному слешу,
поэтому один и тот же шаблон работает и на Windows, и на POSIX.
"""
import os


def patterns() -> list[str]:
    raw = os.environ.get("STICK_DENY_PATHS", "")
    return [p.strip().lower().replace("/", "\\") for p in raw.split(",") if p.strip()]


def is_denied(path) -> bool:
    pats = patterns()
    if not pats:
        return False
    low = str(path).lower().replace("/", "\\")
    return any(p in low for p in pats)
