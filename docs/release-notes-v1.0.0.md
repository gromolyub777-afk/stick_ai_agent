# стик v1.0.0 — an AI agent in a folder

**English** · [Русский ниже](#стик-v100--ии-агент-в-папке)

![стик](https://raw.githubusercontent.com/gromolyub777-afk/stick_ai_agent/main/docs/img/chat.png)

## What it is

A single-user agent shell that lives in one folder — USB stick included. Its own Python, its
own Chromium, its own SQLite memory. Copy the folder and the agent moves with you: chats,
memory, skills and keys.

No account, no cloud, no installer, no server bill — which is exactly why it is free.

## Highlights

- **Memory that survives** — SQLite + FTS5/BM25, facts and project context, self-compression
  of long history with a live context meter in the composer.
- **Skills instead of repeating yourself** — the agent saves a solved task as `SKILL.md` with
  `references/`, then routes skills to subagents by task and validates what they return.
- **Knowledge graph** — project files indexed into entities and relations, searched with
  personalised PageRank, with domain profiles for draw.io, UML, schemas and Multisim.
- **Workspace next to the chat** — file tree, PDF/DOCX/code viewer, editor, documents as chat
  sources.
- **Six providers out of the box** — DeepSeek, Qwen, OpenAI, OpenRouter, Cloud.ru, GigaChat
  (local `gpt2giga` proxy that boots and dies with the app) plus any OpenAI-compatible endpoint.
- **Plugins** — chat handlers, custom routes, config; a Telegram plugin with per-user models.
- **Sandbox and deep search** — code in a separate process without the server's keys; web
  research in steps with citations.
- **A UI that is not a website** — one stage, draggable panels, `Ctrl K` compass, vector mascot.

## Install

```text
1. Download stick-v1.0.0.zip and unpack it anywhere — a USB stick works.
2. Windows: run GET_RUNTIME.cmd, then start_windows.bat
   Linux:   ./start_linux.sh   (needs python3-venv and Chromium in PATH)
3. Open http://127.0.0.1:8730/ and paste a provider key in Settings.
```

Windows 10/11 or modern Linux, ~400 MB for the runtime, one API key. No admin rights, no Docker,
no Node.js, no Python preinstalled on Windows.

## Why free

There is no backend of mine that your messages travel through — so there is nothing to bill you
for. You bring the key, your CPU does the work, storage is a file in a folder. MIT license, no
trial, no telemetry, no "pro" tier.

## Updating from 0.1.0

Unpack over the existing folder keeping `data/` and `runtime/`:

```bash
# Windows
xcopy /E /Y stick-v1.0.0\* .
# Linux
rsync -a --exclude data --exclude runtime stick-v1.0.0/ ./
```

The schema migrates on first start; chats, keys and old-format skills keep working.

Full list — [CHANGELOG.md](https://github.com/gromolyub777-afk/stick_ai_agent/blob/main/CHANGELOG.md).

## Known limits

Single user without auth (loopback only — never expose the port), no cloud sync, Linux needs a
system Chromium, OCR needs Tesseract, and full-access mode really does let the agent run
commands. It is a personal tool, not a framework.

---

# стик v1.0.0 — ИИ-агент в папке

## Что это

Однопользовательская агентная оболочка, которая живёт в одной папке — флешка подойдёт. Свой
Python, свой Chromium, своя память в SQLite. Скопировал папку — агент переехал вместе с чатами,
памятью, скиллами и ключами.

Без аккаунта, без облака, без установщика и без счетов за сервер — поэтому и бесплатно.

## Главное

- **Память, которая остаётся** — SQLite + FTS5/BM25, факты и контекст проектов, автосжатие
  длинной истории и живой счётчик контекста в композере.
- **Скиллы вместо повторных объяснений** — решённая задача сохраняется как `SKILL.md`
  с `references/`, субагентам скиллы раздаются по задаче, ответы проверяются.
- **Граф знаний** — файлы проекта индексируются в сущности и связи, поиск персонализированным
  PageRank, доменные профили draw.io, UML, схем и Multisim.
- **Рабочее пространство** — дерево папок, просмотр PDF/DOCX/кода, редактор, документы как
  источники чата.
- **Шесть провайдеров из коробки** — DeepSeek, Qwen, OpenAI, OpenRouter, Cloud.ru, GigaChat
  (локальный прокси `gpt2giga`, поднимается и гаснет вместе с приложением) плюс любой
  OpenAI-совместимый эндпоинт.
- **Плагины** — обработчики чата, свои роуты, конфиг; Telegram-плагин с моделями на пользователя.
- **Песочница и deep search** — код отдельным процессом без ключей сервера; исследование в вебе
  шагами с цитатами.
- **Интерфейс, а не сайт** — одна сцена, перетаскиваемые панели, компас по `Ctrl K`, векторный
  маскот.

## Установка

```text
1. Скачай stick-v1.0.0.zip и распакуй куда угодно — флешка подойдёт.
2. Windows: GET_RUNTIME.cmd, затем start_windows.bat
   Linux:   ./start_linux.sh   (нужны python3-venv и Chromium в PATH)
3. Открой http://127.0.0.1:8730/ и вставь ключ провайдера в настройках.
```

Windows 10/11 или современный Linux, ~400 МБ на рантайм, один ключ. Без прав администратора,
без Docker, без Node.js и без заранее установленного Python.

## Почему бесплатно

Нет моего сервера, через который идут сообщения, — значит и брать за него нечего. Ключ твой,
считает твой процессор, память — файл в папке. Лицензия MIT, без триала, телеметрии и «pro».

## Обновление с 0.1.0

Распакуй архив поверх папки, сохранив `data/` и `runtime/`:

```bash
# Windows
xcopy /E /Y stick-v1.0.0\* .
# Linux
rsync -a --exclude data --exclude runtime stick-v1.0.0/ ./
```

Схема обновится при первом запуске; чаты, ключи и скиллы старого формата продолжают работать.

Полный список — [CHANGELOG.md](https://github.com/gromolyub777-afk/stick_ai_agent/blob/main/CHANGELOG.md).

## Известные ограничения

Один пользователь без авторизации (только петля — не выставляй порт наружу), нет облачной
синхронизации, Linux требует системный Chromium, OCR — Tesseract, а «полный доступ» действительно
разрешает агенту запускать команды. Это личный инструмент, а не фреймворк.
