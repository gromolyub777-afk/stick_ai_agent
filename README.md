# стик

> Портативная однопользовательская агентная оболочка, которая целиком живёт на флешке: встроенный Python, локальная SQLite-память с полнотекстовым поиском, скиллы в формате Hermes SKILL.md, собственный портативный Chromium и ванильный фронтенд без сборки.

![Windows](https://img.shields.io/badge/Windows-portable-0078D6) ![Python](https://img.shields.io/badge/Python-3.12-3776AB) ![Chromium](https://img.shields.io/badge/Chromium-158-4285F4) ![SQLite](https://img.shields.io/badge/SQLite-FTS5-003B57) ![frontend](https://img.shields.io/badge/frontend-no_build-FFB13B)

> **⚠️ Исключительно для домашнего / личного использования.** Проект собран под одного пользователя на собственной машине: здесь нет системы логинов, шифрования и защиты от «выдёргивания флешки». Не используй на чужих или многопользовательских машинах.

## Скриншоты

<p align="center">
  <img src="screenshots/home-empty-dark.png" width="48%" alt="стик — тёмная тема">
  <img src="screenshots/home-empty-light.png" width="48%" alt="стик — светлая тема">
  <img src="screenshots/settings.png" width="62%" alt="стик — настройки провайдеров и модели">
</p>

---

## Что это

- **На флешке целиком** — Python и Chromium встроены в `runtime/`, ничего в систему не ставится.
- **Агент с инструментами** — работа с файлами, shell, SQL по базе проекта, веб-поиск и чтение страниц; «полный доступ» к папке проекта включается отдельной галочкой.
- **Память + скиллы** — факты живут в SQLite (FTS5/BM25), повторяемые задачи агент сам предлагает сохранить как скилл (формат Hermes SKILL.md).
- **Проекты и чаты** — у каждого проекта своя привязанная папка, много чатов, история, архив, отдельная модель на каждый чат; проект удаляется правым кликом по нему (вместе со своими чатами).
- **Провайдеры** — DeepSeek, Qwen (DashScope), OpenAI, OpenRouter, GigaChat (через локальный прокси gpt2giga) + любые кастомные OpenAI-совместимые эндпоинты.
- **Интерфейс** — тёмная/светлая тема с одним оттенком, переключатель языков + свои языки, только векторная графика.

## Быстрый старт

1. **Скачай рантайм** (Python 3.12 embeddable + Chromium 158 for Testing):
   ```
   GET_RUNTIME.cmd
   ```
   Или вручную: положи embeddable Python в `runtime\python\`, Chrome for Testing в `runtime\chromium\chrome-win64\`, а CA-бандл (https://curl.se/ca/cacert.pem) — в `runtime\cacert.pem`.

2. **Запусти:**
   ```
   START.cmd
   ```
   Сервер сам выберет свободный порт (8730+), откроет окно в портативном Chromium и создаст пустую базу `data\brain.db`.

3. **Добавь ключ провайдера** в настройках приложения. Ключи хранятся только локально, в `data\` — в репозиторий они не попадают и не попадут.

> **Перенос на другой компьютер.** Папку можно целиком скопировать на любую Windows-машину, на флешку и на другую букву диска: все пути считаются от расположения `app/`, а HTTPS-запросы доверяют встроенному `runtime\cacert.pem` (встраиваемый Python на Windows не использует системное хранилище сертификатов). Если бандла нет, `llm.py` соберёт корневые сертификаты из хранилища Windows сам.

## Структура

```
app/               # сервер и агент (чистая стандартная библиотека Python)
  server.py        # HTTP + запуск Chromium
  agent.py         # цикл агента, системный промпт
  llm.py           # провайдеры LLM, списки моделей
  tools.py         # инструменты (fs, shell, sql, web)
  skills.py        # скиллы (Hermes SKILL.md)
  memory.py        # память (FTS5)
  db.py, proc.py   # база, запуск gpt2giga
  static/          # ванильный фронт (HTML/CSS/JS + шрифты)
runtime/           # НЕ публикуется: Python, Chromium, gpt2giga, cacert.pem (ставится GET_RUNTIME.cmd)
data/              # НЕ публикуется: база, ключи, скиллы, профиль браузера
START.cmd          # точка входа
GET_RUNTIME.cmd    # скачивание портативного рантайма
```

## Провайдеры и модели

| Провайдер | Модели (вшиты) |
|---|---|
| DeepSeek | deepseek-chat, deepseek-reasoner |
| Qwen (DashScope) | qwen-max, qwen-plus, qwen-turbo, qwen-long, qwen-flash |
| GigaChat (gpt2giga) | GigaChat-2 / 2-Pro / 2-Max, GigaChat-3-Lightning / Pro / Ultra |
| OpenAI | gpt-4o, gpt-4o-mini, gpt-4.1, gpt-4.1-mini, gpt-4.1-nano, o3, o3-mini, o4-mini |
| OpenRouter | gpt-4o, claude, gemini-2.5, llama-4, deepseek и др. |

## GigaChat (опционально)

GigaChat идёт через локальный прокси [gpt2giga](https://ai-forever.github.io/gpt2giga/) (проект AI Forever). Поставь его рядом и положи `GIGACHAT_CREDENTIALS` (строка `client_id:client_secret` из личного кабинета Sber) в `runtime\gpt2giga\.env` — прокси поднимется сам при первом сообщении в чат с GigaChat, ждать и нажимать «запустить» не нужно. Без ключа GigaChat просто неактивен. Панель настроек дописывает `.env` аккуратно: остальные ключи (таймауты, ретраи) не стираются.

## Приватность

- API-ключи, история чатов, скиллы и память хранятся **только локально** в `data\` (не в репозитории).
- Агент не знает и не ищет конфигурацию внешних программ на диске — чтение чужой конфигурации заблокировано на уровне инструментов.
- Из этого репозитория ключи и личные данные исключены файлом `.gitignore`.
