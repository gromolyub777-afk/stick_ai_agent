# стик (stick)

**A single-user AI agent that lives in a folder — on a USB stick, if you like.**
Its own Python, its own Chromium, its own SQLite memory. Copy the folder and the agent moves
with you: chats, memory, skills and API keys included. No account, no cloud, no installer.

[Русская версия →](README.ru.md)

[![License: MIT](https://img.shields.io/badge/license-MIT-2f6f4f)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB)](https://www.python.org/downloads/)
[![Windows · Linux](https://img.shields.io/badge/platform-Windows%20·%20Linux-4a4a4a)](#quick-start)
[![Core dependencies: none](https://img.shields.io/badge/core%20dependencies-none-b5892f)](#how-it-works)
[![Tests: 143](https://img.shields.io/badge/tests-143%20passing-3f8f5f)](#development)

![стик — a project-aware agent in a folder](docs/img/chat.png)

---

## Why is this free?

Because it costs nothing to run, and there is nothing to sell.

There is no backend of mine that your messages travel through, no GPU bill, no per-seat
licensing. You bring your own model key, the agent runs on your own CPU, and its memory is a
file in a folder you can hold in your hand. The part that makes AI tools expensive — servers
and inference — is exactly the part you already pay for.

So instead of a subscription there is MIT: no trial, no "pro" tier, no telemetry, no email
harvesting, no locked features. If it saves you an evening, the only thing to give back is a
bug report.

## What it does

| | |
|---|---|
| 🧠 **Memory that survives** | Facts, decisions and project context in SQLite with full-text search (FTS5/BM25). The agent compresses long history itself; a counter in the composer shows how much context is used. |
| 🛠 **Skills instead of repeating yourself** | Explain a task once — the agent offers to save it as a `SKILL.md` with `references/`, and pulls the right skill next time. Subagents get skills routed by task, and their answers are checked for emptiness and self-reported failures. |
| 🕸 **Knowledge graph of your project** | Files are indexed into a graph of entities and relations, searched with personalised PageRank, with domain profiles (draw.io, UML, schemas, Multisim). |
| 🗂 **Workspace next to the chat** | File tree of the project: open a PDF/DOCX/code file, edit it, attach a document as a chat source. |
| 🔌 **Any model, six providers ready** | DeepSeek, Qwen, OpenAI, OpenRouter, Cloud.ru and GigaChat through a local `gpt2giga` proxy — plus any OpenAI-compatible endpoint. Model is chosen per chat; the GigaChat proxy boots and shuts down with the app. |
| 🧩 **Plugins** | A small API for chat handlers, custom routes and config; a Telegram plugin with per-user models and access moderation ships in the box. |
| 🧪 **Sandbox and deep search** | Code runs in a separate process, without the server's keys, under a timeout. Web research runs in steps and returns citations. |
| 📎 **Attachments and OCR** | Drag & drop files, OCR images and scans with Tesseract, show pictures inline. |
| 🎛 **A UI that is not a website** | One stage, draggable panels it remembers, a keyboard compass (Ctrl K), the agent's moods drawn as vector shapes, `prefers-reduced-motion` respected. |

![workspace](docs/img/workspace.png)
![command palette](docs/img/compass.png)

## Quick start

**Windows — portable, nothing installed system-wide**

```text
1. Download the release archive and unpack it anywhere — a USB stick works.
2. Run GET_RUNTIME.cmd    — fetches portable Python and Chromium into runtime\
3. Run start_windows.bat  — the app opens at http://127.0.0.1:8730/
4. Settings → Providers → paste a key. Done.
```

**Linux**

```bash
./start_linux.sh      # needs python3-venv and a Chromium binary in PATH
```

Windows 10/11 or a modern Linux, ~400 MB for the runtime, one API key.
No admin rights, no Docker, no Node.js.

## Connect a model

| Provider | What you need |
|---|---|
| DeepSeek | key from platform.deepseek.com |
| Qwen (DashScope) | a DashScope key |
| OpenAI / OpenRouter | a key; any base URL works |
| Cloud.ru | Foundation Models key |
| GigaChat | `GIGACHAT_CREDENTIALS` in `runtime/gpt2giga/.env` — the proxy is started by the app |
| Anything OpenAI-compatible | base URL + key + model name |

Keys live in `data/brain.db` on your disk and are sent only to the provider you picked.

## How it works

```
main.py                → app/server.py       stdlib http.server, one process, 127.0.0.1 only
app/agent.py           → the loop: model ↔ tools (files, shell, SQL, web, subagents)
app/graph.py           → project knowledge graph + personalised PageRank
app/workspace.py       → file tree, documents, editor
app/static/agora.html  → the whole UI in one file: no build step, no framework
data/                  → brain.db (chats, keys, memory, skills), projects, inbox
runtime/               → portable Python + Chromium, installed by GET_RUNTIME.cmd
```

The core is the standard library: `http.server`, `sqlite3`, `urllib`, `subprocess`. The only
optional packages are Pillow and PyMuPDF for attachments — without them the app still runs.
Roughly 8.4k lines of Python, 5.5k of JavaScript, 3.3k of HTML, covered by 143 tests.

The local API is guarded: `Host` allowlist (anti-DNS-rebinding), `Origin` checks, JSON-only
mutating requests, a 64 MB body cap, CSP and `nosniff` on served files, loopback-only bind.

## Privacy

- Nothing is sent to the author of this project — there is no author's server to send it to.
- Your messages go only to the provider you configured, exactly like that provider's own web UI.
- `data/` holds chats, keys and skills: one folder, easy to back up, easy to delete.
- Paths matching `STICK_DENY_PATHS` are unreadable to the agent (put other tools' config
  folders there).

## Honest limitations

- **Single user, no auth.** It is a personal tool and the port is loopback-only. Do not expose it.
- **No cloud sync, no mobile app, no multi-device.** That is the price of portability.
- **Linux needs a system Chromium**; OCR needs a Tesseract binary.
- **The agent can run commands.** Full-access mode is a real permission — grant it per project.
- Not a framework and not a startup. One person's tool, published as is.

## Development

```bash
PYTHONPATH=app STICK_DATA="$PWD/tests/_tmp" STICK_NO_BROWSER=1 \
  python -m unittest discover -s tests -v      # 143 tests, ~30 s
```

`STICK_DATA` points the app at a throwaway profile, so tests never touch your chats.

- `docs/plugins.md` — plugin API
- `docs/audit-2026-12-06.md` — pre-release audit (security, code, UI)
- `CHANGELOG.md` — history
- A `v*` tag triggers `.github/workflows/release.yml`: tests → source archive → GitHub release

## License

MIT. Take it, fork it, ship it inside your company — just keep the copyright notice.

Made by one person who wanted an agent in a folder instead of a website.
[Русская версия →](README.ru.md)
