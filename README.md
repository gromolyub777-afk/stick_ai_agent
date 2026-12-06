# стик

**A single-user AI agent that you unpack into a folder.** It brings its own Python and Chromium, keeps memory in SQLite, and reads your project files. Copy the folder — the agent moves with its chats, memory, skills and keys. No account, no cloud, no installer.

[**Download v1.0.0**](https://github.com/gromolyub777-afk/stick_ai_agent/releases/latest) · [Русский](README.ru.md)

[![License: MIT](https://img.shields.io/badge/license-MIT-2f6f4f)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB)](https://www.python.org/downloads/)
[![Windows · Linux](https://img.shields.io/badge/platform-Windows%20%7C%20Linux-4a4a4a)](#quick-start)
[![Tests](https://img.shields.io/badge/tests-197%20passing-3f8f5f)](#development)

![стик: chat with a project-aware agent](docs/img/chat.png)

## What it is

A desktop chat that can actually work: it reads files from a project folder, writes and edits them, runs commands, searches the web, queries a SQLite database and spawns subagents for the boring parts.

It is built for one person on one machine. Everything it knows lives in `data/` — one folder you can back up with `cp`, delete without a trace, or carry to another computer on a USB stick.

## Why it is free

There is no server of mine between you and the model, so there is nothing to bill you for. You bring the key, your CPU does the work, memory is a file on your disk. Inference — the part that usually costs money — is paid directly to the provider you chose, at their price, with no markup.

So the license is MIT instead of a subscription: no trial, no pro tier, no telemetry, no sign-up, no feature held back.

## What it does

- **Memory that survives a restart.** Facts, decisions and project notes in SQLite with full-text search (FTS5/BM25). Long conversations are compressed automatically, and a counter in the composer shows how much context is left.
- **Skills.** Solve a task once, let the agent save it as a `SKILL.md` with supporting files, and it will pull that skill up next time. Subagents get skills routed by task, and their answers are checked before they reach you.
- **Project knowledge graph.** Files are indexed into entities and relations, searched with personalised PageRank, with profiles for draw.io, UML, SQL schemas and Multisim.
- **Workspace beside the chat.** File tree, PDF/DOCX/code viewer, editor, and the ability to attach a document as a source for the answer.
- **Six providers plus any OpenAI-compatible endpoint.** Model is chosen per chat. The GigaChat proxy starts and stops with the app.
- **Plugins.** Chat handlers, custom routes, config. A Telegram plugin with per-user models and access control ships in the box.
- **Sandbox and deep search.** Code runs in a separate process without access to your keys; web research runs in steps and returns sources.
- **Search without keys.** The `local-search` plugin talks to a local MCP server
  (`tools/localmcp/LocalMCP.py`): it indexes project files by keywords and vectors,
  tops results up with free Wikipedia/Bing/DuckDuckGo, and scores them
  (semantic 0.7 / keyword 0.3). Ships `GET /search?q=...` and MCP tools, works
  offline, configured by `config.json`.
- **Attachments and OCR.** Drag and drop, Tesseract for images and scans, pictures rendered inline. The `OCR` toggle above the composer decides the path: on — text is recognised locally; off — the image goes to the model itself, if it can see (GPT-4o/4.1, o3, Claude, Gemini, Qwen-VL, GigaChat-2-Max). Text-only models fall back to Tesseract automatically. Pictures stay in the chat's memory: the last two are re-attached to a new question, so "what's on the left?" works without re-uploading (toggleable in settings).

The interface is one HTML file with no build step: one stage, panels you can drag and rearrange, a command palette on `Ctrl K`, vector-only graphics, and respect for `prefers-reduced-motion`.

## Screenshots

![workspace](docs/img/workspace.png)

*The workspace panel: project tree, documents, editor.*

![command palette](docs/img/compass.png)

*`Ctrl K` — jump to a chat, a project, a file or a setting.*

## Quick start

**Windows** — nothing is installed system-wide:

1. Download the archive from [releases](https://github.com/gromolyub777-afk/stick_ai_agent/releases/latest) and unpack it anywhere, a USB stick works.
2. Run `GET_RUNTIME.cmd` — it downloads portable Python and Chromium into `runtime\`.
3. Run `start_windows.bat` — the app opens at `http://127.0.0.1:8730/`.
4. Open Settings, pick a provider, paste a key.

**Linux** — `python3-venv` and a Chromium binary in `PATH`:

```bash
./start_linux.sh
```

You need Windows 10/11 or a modern Linux, about 400 MB for the runtime, and one API key. No admin rights, no Docker, no Node.js.

## Models

| Provider | What you need | Models built in |
|---|---|---|
| DeepSeek | key from `platform.deepseek.com` | `deepseek-chat`, `deepseek-reasoner` |
| Qwen | DashScope key | `qwen-max`, `qwen-plus`, `qwen-turbo`, `qwen-long`, `qwen-flash` |
| OpenAI | OpenAI key | `gpt-4o`, `gpt-4o-mini`, `gpt-4.1`, `gpt-4.1-mini`, `o3`, `o3-mini`, `o4-mini` |
| OpenRouter | OpenRouter key | GPT, Claude, Gemini, Llama, DeepSeek and others |
| Cloud.ru | Foundation Models key | `GigaChat/GigaChat-4-708B-A41`, `GigaChat/GigaChat-4-37B-A3` |
| GigaChat | `GIGACHAT_CREDENTIALS` in `runtime/gpt2giga/.env` | GigaChat-2 / 2-Pro / 2-Max, GigaChat-3-Lightning / Pro / Ultra |
| Anything else | base URL, key, model name | yours |

Keys are stored in `data/brain.db` on your disk and are sent only to the provider you selected.

## How it works

```
main.py                 entry point, picks a free port, opens the window
app/server.py           stdlib http.server, one process, bound to 127.0.0.1
app/agent.py            the loop: model <-> tools (files, shell, SQL, web, subagents)
app/graph.py            project knowledge graph and personalised PageRank
app/workspace.py        file tree, documents, editor
app/static/agora.html   the whole interface, no framework, no build
data/                   brain.db (chats, keys, memory, skills), projects, inbox
runtime/                portable Python and Chromium, installed by GET_RUNTIME.cmd
```

The core is the standard library: `http.server`, `sqlite3`, `urllib`, `subprocess`. The only optional packages are Pillow and PyMuPDF for attachments — without them the app still runs. Roughly 8.4k lines of Python, 5.5k of JavaScript and 3.3k of HTML, covered by 197 tests.

## Updating

Settings → **updates** → "check" → "update". Stick asks GitHub for the latest release,
downloads the tag archive, replaces changed files and restarts itself — no git, no
account, no token.

`data/` (chats, keys, memory, attachments), `venv/` and `.env` are never touched: only
code, docs and static assets get updated. If GitHub is unreachable, unzip the release
archive over the folder by hand. Details in [`docs/update.md`](docs/update.md).

## Privacy and safety

- Nothing is sent to the author of this project. There is no author's server to receive it.
- Messages go only to the provider you configured, the same way their own web chat would send them.
- All state is in `data/`: chats, keys, skills, memory. Delete the folder and nothing is left.
- The local API is bound to loopback with a `Host` allowlist (anti-DNS-rebinding), `Origin` checks, JSON-only mutations, a 64 MB body cap, and CSP plus `nosniff` on served files.
- Paths listed in `STICK_DENY_PATHS` cannot be read by the agent. Put other applications' config folders there.

## Limitations

- **One user, no authentication.** It is a personal tool on a loopback port. Do not expose it to a network.
- **No sync, no mobile app, no multi-device.** That is the price of keeping everything in a folder.
- **The agent can run commands.** Full-access mode is a real permission; grant it per project.
- **Linux needs a system Chromium, OCR needs Tesseract.**
- This is not a framework. It is one person's tool, published as it is.

## Development

```bash
PYTHONPATH=app STICK_DATA="$PWD/tests/_tmp" STICK_NO_BROWSER=1 \
  python -m unittest discover -s tests -v      # 197 tests, about 50 s
```

`STICK_DATA` points the app at a throwaway profile, so the suite never touches your chats.

- [`docs/plugins.md`](docs/plugins.md) — plugin API
- [`docs/audit-2026-12-06.md`](docs/audit-2026-12-06.md) — pre-release audit
- [`CHANGELOG.md`](CHANGELOG.md) — history
- A `v*` tag runs `.github/workflows/release.yml`: tests, then a source archive, then a published GitHub release

## License

MIT. Use it, fork it, ship it inside your company — keep the copyright notice.

[Русская версия](README.ru.md)
