# LocalMCP — гибридный поиск

Локальный MCP-сервер: индексирует текстовые файлы на диске, ищет по ним
(ключевые слова + семантические векторы) и дополняет выдачу бесплатным
веб-поиском. Один файл, без установки пакетов и без API-ключей.

```
tools/localmcp/
├── LocalMCP.py     весь сервер: индекс, BM25, эмбеддинги, веб, HTTP, MCP
├── config.json     настройки (пути, веса, движки, офлайн)
└── data/           index.json + vectors.json (появляются после индексации)
```

Плагин `plugins/local-search/` подключается к этому серверу как MCP-клиент и
отдаёт его в интерфейс стика.

## Запуск

```bash
./venv/Scripts/python.exe tools/localmcp/LocalMCP.py serve      # HTTP + MCP, 127.0.0.1:8766
./venv/Scripts/python.exe tools/localmcp/LocalMCP.py index      # перестроить индекс и выйти
./venv/Scripts/python.exe tools/localmcp/LocalMCP.py search "запрос" -k 5
./venv/Scripts/python.exe tools/localmcp/LocalMCP.py --offline search "запрос"   # без сети
./venv/Scripts/python.exe tools/localmcp/LocalMCP.py stdio      # JSON-RPC в stdin/stdout
```

Стик поднимает сервер сам: плагин `local-search` запускает его при первом
поиске, если `autostart` включён в настройках плагина.

Порт по умолчанию — **8766**, не 8765: Windows резервирует 8765 под Hyper-V
(`netsh int ipv4 show excludedportrange protocol=tcp`), и `bind` падает с
`WinError 10013`.

## HTTP

| Метод | Путь | Что делает |
|---|---|---|
| GET | `/search?q=...&k=8&sources=all\|local\|web` | гибридная выдача, JSON |
| GET | `/search?q=...&format=text` | та же выдача строкой для терминала |
| GET | `/health` | `{"ok": true, "chunks": N, "offline": false}` |
| GET | `/stats` | индекс, размерность, backend, корни, время сборки |
| GET | `/chunk/<id>` | полный текст чанка |
| POST | `/index` | `{"paths": ["F:/DEV/docs"]}` — переиндексация |
| POST | `/mcp` | JSON-RPC 2.0 (MCP) |

Ответ `/search`:

```json
{
  "query": "как включить плагин",
  "count": 3,
  "elapsed_ms": 12.4,
  "results": [
    {"rank": 1, "score": 0.54, "source": "local", "kind": "hybrid",
     "path": "F:/DEV/docs/plugins.md", "title": "plugins.md",
     "url": "file:///F:/DEV/docs/plugins.md", "snippet": "…",
     "semantic": 1.0, "keyword": 0.33, "chunk_id": 412, "char_start": 10240}
  ],
  "stats": {"local": 3, "web": 0, "offline": false,
            "semantic_weight": 0.7, "keyword_weight": 0.3,
            "chunks": 919, "files": 41, "embedder": "hashing",
            "web_errors": ["duckduckgo: DuckDuckGo просит капчу…"]}
}
```

`web_errors` — честная диагностика: если движок заблокировал запрос, это
видно в ответе, а не превращается в молчаливую пустоту.

## MCP

`POST /mcp` принимает JSON-RPC 2.0. Инструменты: `search`, `reindex`, `stats`.

```bash
curl -s http://127.0.0.1:8766/mcp \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call",
       "params":{"name":"search","arguments":{"query":"BM25","k":3}}}'
```

Поддерживаются `initialize` (protocolVersion `2024-11-05`, capabilities.tools),
`tools/list`, `tools/call`, `notifications/initialized`. Ошибки — обычный
JSON-RPC `error` с кодом (`-32601` метод не найден, `-32602` плохие аргументы).

## Оценка

```
score = 0.7 * semantic + 0.3 * keyword        # веса в config.json → search
```

* `semantic` — косинус между вектором запроса и вектором чанка, приведён к
  0…1 по лучшему совпадению в выдаче;
* `keyword` — BM25 (Okapi) по словам с русской нормализацией (регистр, ё→е,
  обрезка окончаний);
* веб-результаты получают `0.55 … 0.15`, умноженные на `web.weight` (0.75),
  поэтому локальные совпадения стоят выше при равной релевантности, но
  слабое локальное совпадение веб обгоняет.

Семантика по умолчанию — собственный hashing-эмбеддер (`hashlib`): слова и
триграммы → 512-мерный вектор, косинус. Он не требует загрузки моделей, но
это «мешок слов», а не нейросеть. Три уровня, включаются автоматически:

| Уровень | Когда работает | Что даёт |
|---|---|---|
| `ollama` | в `127.0.0.1:11434` есть `nomic-embed-text` | настоящие эмбеддинги, RU+EN |
| `sentence-transformers` | пакет установлен и модель скачана | лучшее качество, нужен numpy |
| `hashing` | всегда (stdlib) | лексическая близость, стабильно |

В `/stats` поле `embedder` показывает, какой уровень реально используется.

## Индексация

* обход `index.roots` с исключением `exclude_dirs` (`venv`, `data`, `.git`,
  `node_modules` …) и `exclude_globs`;
* только текстовые расширения из `extensions`; файлы больше
  `max_file_bytes` (1 МБ) и бинарные пропускаются;
* кодировка: `utf-8`, затем `utf-8-sig`, затем `cp1251`;
* чанки по абзацам до `chunk_chars` (900) с перекрытием `chunk_overlap` (160),
  длинные абзацы режутся по предложениям.

## Веб без ключей

| Движок | Что это | Реальное поведение |
|---|---|---|
| `wikipedia` | публичный API `ru`/`en` | работает стабильно, нужен UA с контактом (без него 429) |
| `bing` | HTML `bing.com/search` | отдаёт результаты; без cookies иногда подсовывает спам — отсекается фильтром релевантности |
| `duckduckgo` | HTML `html.duckduckgo.com` | часто отдаёт капчу (202) при автоматических запросах — тогда в `web_errors` |
| `searx` | свой SearXNG, `web.searx_url` | метапоиск Google/Bing/DDG без ключей, если поднять инстанс |

Фильтр релевантности выбрасывает веб-результаты, в которых нет ни одного
слова из запроса: без него поисковики, отвечающие бот-заглушкой, приносят
постороннюю выдачу.

Полный офлайн: `"offline": true` в `config.json` или флаг `--offline`.
Тогда работает только локальный индекс, веб-часть не вызывается вообще.

## config.json

```json
{
  "server": {"host": "127.0.0.1", "port": 8766},
  "index": {"roots": ["../.."], "extensions": [".md", ".txt", ".py"],
            "exclude_dirs": ["venv", "data"], "chunk_chars": 900,
            "chunk_overlap": 160, "max_file_bytes": 1048576, "data_dir": "data"},
  "embeddings": {"backend": "auto", "dim": 512,
                 "ollama_url": "http://127.0.0.1:11434",
                 "ollama_model": "nomic-embed-text"},
  "search": {"semantic_weight": 0.7, "keyword_weight": 0.3, "top_k": 8,
             "min_score": 0.0, "min_semantic": 0.05},
  "web": {"enabled": true, "offline": false,
          "engines": ["wikipedia", "bing", "duckduckgo"],
          "weight": 0.75, "searx_url": "", "timeout": 6, "max_results": 5,
          "wikipedia_langs": ["ru", "en"], "cache_ttl": 600, "ddg_region": ""}
}
```

Пути в `roots` и `data_dir` считаются от каталога конфига. Другой файл:
`--config путь.json`. Значения можно переопределить переменными
`LOCALMCP_*` (см. `Config._apply_env`).

## Плагин local-search

Маршруты стика (префикс `/api/plugin/local-search`):

| Метод | Путь | Что делает |
|---|---|---|
| GET | `/search?q=...&k=6&sources=all` | поиск через MCP |
| GET | `/health` | жив ли движок, сколько чанков |
| GET | `/stats` | индекс и backend |
| POST | `/reindex` | `{"paths": [...]}` или `{}` |
| POST | `/ask` | `{"q": "..."}` — поиск + ответ агента стика по источникам |
| POST | `/check` | кнопка «Проверить» в настройках |

Настройки плагина: адрес движка (с кнопкой проверки), автозапуск, `top_k`,
источники по умолчанию, путь к `LocalMCP.py`.

Плагин ходит к движку **в обход системного прокси**: `urllib` в процессе
стика уводит `http://127.0.0.1:8766` в прокси и получает `WinError 10061`.
Поэтому в `MCPClient` используется opener с пустым `ProxyHandler`.

![настройки плагина](img/local-search.png)

*Настройки `local-search`: адрес движка с кнопкой проверки, автозапуск,
сколько результатов отдавать, источники по умолчанию.*

## Ограничения

* hashing-эмбеддер не понимает синонимы: «машина» и «автомобиль» для него
  разные слова (для этого нужен ollama или sentence-transformers);
* индекс перестраивается целиком, инкрементальной досборки нет — 900 чанков
  ≈ 10–30 с;
* качество веб-выдачи зависит от IP: из «серверных» сетей DuckDuckGo и Bing
  часто отвечают заглушкой. Wikipedia и локальный индекс работают всегда.
