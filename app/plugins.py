"""Плагины стика: манифесты, загрузка, хуки. stdlib only.

Два корня: `plugins/` (примеры в репозитории) и `data/plugins/` (пользовательские).
Одноимённый плагин из data/plugins перекрывает репозиторный. Битый манифест или
модуль не роняет сервер: плагин остаётся в списке выключенным с текстом ошибки.
"""
import importlib.util
import json
import re
import sys
import threading
import traceback
from pathlib import Path

import db

API_VERSION = 1
# shortcut: плагины выполняются в процессе сервера без песочницы — ставить только
# доверенные; выносить в subprocess, когда появятся сторонние плагины.
# name — ключ в БД и часть URL, поэтому только безопасный алфавит
NAME_RE = re.compile(r"^[a-z0-9_-]{1,64}$")
PREFIX = "/api/plugin/"
MANIFEST_FIELDS = ("name", "version", "api_version", "entry", "description", "author")


def _short(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}"
    return text[:500]


def _fallback_name(folder: Path) -> str:
    """Имя для битого манифеста: каталог, приведённый к допустимому виду."""
    name = re.sub(r"[^a-z0-9_-]+", "_", folder.name.lower()).strip("_")[:64]
    return name or "plugin"


class PluginAPI:
    """То, что плагин получает в on_load(api)."""

    def __init__(self, name: str, folder: Path, config: dict, services=None):
        self.name = name
        self.dir = folder
        self.config = config
        self.services = dict(services or {})

    def get(self, key: str, default=None):
        return self.config.get(key, default)

    def log(self, event: str, payload=None) -> None:
        db.log("info", f"plugin.{self.name}.{event}", payload)

    def chat(self, text: str, *, model=None, provider=None) -> str:
        """Блокирующий один ход агента (тот же конвейер, что /api/chat)."""
        fn = self.services.get("chat")
        if not callable(fn):
            return "агент недоступен: сервис чата не подключён"
        try:
            return str(fn(text, model=model, provider=provider) or "")
        except Exception as exc:
            return f"ошибка агента: {type(exc).__name__}: {exc}"


class Plugin:
    def __init__(self, folder: Path):
        self.folder = folder
        self.name = _fallback_name(folder)
        self.manifest = {}
        self.enabled = False
        self.error = ""
        self.module = None
        self.module_name = ""
        self.api = None
        self.routes = []  # [(method, path_relative, handler)]


class PluginManager:
    def __init__(self, roots=None, services=None):
        if roots is None:
            roots = [db.ROOT / "plugins", db.DATA / "plugins"]
        self.roots = [Path(r) for r in roots]
        self.plugins = {}
        self.lock = threading.RLock()
        self.services = dict(services or {})
        self._seq = 0

    # ---------- discovery ----------
    def scan(self):
        """Перечитать оба корня и загрузить включённые плагины."""
        # shortcut: нет watcher'а — правки файлов подхватываются при enable/disable
        # или перезапуске; watcher добавить, если понадобится живая разработка.
        with self.lock:
            found = {}
            for root in self.roots:
                try:
                    folders = sorted(p for p in root.iterdir() if p.is_dir())
                except Exception:
                    continue
                for folder in folders:
                    plugin = self._read(folder)
                    if plugin is not None:
                        found[plugin.name] = plugin  # data/plugins идёт вторым и перекрывает
            self.plugins = found
            for plugin in self.plugins.values():
                if plugin.error:
                    plugin.enabled = False
                    self._save_state(plugin, 0, plugin.error)
                elif plugin.enabled:
                    self._load(plugin)
        db.log("info", "plugins.scan", {"count": len(self.plugins)})
        return self.listing()

    def _read(self, folder: Path):
        manifest_path = folder / "plugin.json"
        if not manifest_path.is_file():
            return None
        plugin = Plugin(folder)
        errors = []
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("манифест должен быть объектом JSON")
        except Exception as exc:
            raw = {}
            errors.append("plugin.json: " + _short(exc))

        name = raw.get("name") if isinstance(raw, dict) else None
        if not isinstance(name, str) or not NAME_RE.match(name):
            errors.append("name: нужно [a-z0-9_-]{1,64}")
        else:
            plugin.name = name
        version = raw.get("version")
        if not isinstance(version, (str, int, float)) or not str(version).strip():
            errors.append("version: обязательное поле")
        try:
            api_version = int(raw.get("api_version"))
        except Exception:
            api_version = None
        if api_version != API_VERSION:
            errors.append(f"api_version: нужен {API_VERSION}")
        entry = raw.get("entry")
        entry_path = None
        if not isinstance(entry, str) or not entry.strip():
            errors.append("entry: обязательное поле")
        else:
            entry_path = (folder / entry).resolve()
            try:
                inside = folder.resolve() == entry_path or folder.resolve() in entry_path.parents
            except Exception:
                inside = False
            if not inside:
                errors.append("entry: путь вне каталога плагина")
            elif not entry_path.is_file():
                errors.append(f"entry: файл не найден ({entry})")

        plugin.manifest = {
            "name": plugin.name,
            "version": str(version or ""),
            "api_version": API_VERSION,
            "entry": entry if isinstance(entry, str) else "",
            "description": str(raw.get("description") or ""),
            "author": str(raw.get("author") or ""),
        }
        plugin.error = "; ".join(errors)

        row = db.one("SELECT enabled FROM plugins WHERE name=?", (plugin.name,))
        if row is None:
            enabled = 0 if plugin.error else 1
            db.run("INSERT OR IGNORE INTO plugins(name,enabled,config,error,created_at)"
                   " VALUES(?,?,?,?,?)",
                   (plugin.name, enabled, "{}", plugin.error or None, db.now()))
        else:
            enabled = bool(row["enabled"])
        plugin.enabled = enabled and not plugin.error
        return plugin

    # ---------- lifecycle ----------
    def _load(self, plugin: Plugin):
        """Загрузить модуль. Возвращает текст ошибки или None."""
        if plugin.error:
            plugin.enabled = False
            return plugin.error
        folder = plugin.folder.resolve()
        entry = (folder / plugin.manifest["entry"]).resolve()
        self._seq += 1
        module_name = f"stick_plugin_{plugin.name}_{self._seq}"
        old_path = None
        try:
            spec = importlib.util.spec_from_file_location(module_name, entry)
            if spec is None or spec.loader is None:
                raise ImportError(f"не удалось загрузить {entry.name}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            # плагин может импортировать соседние файлы: каталог на время импорта
            old_path = list(sys.path)
            sys.path.insert(0, str(folder))
            try:
                spec.loader.exec_module(module)
            finally:
                sys.path[:] = old_path

            api = PluginAPI(plugin.name, folder, self._config_raw(plugin.name), self.services)
            on_load = getattr(module, "on_load", None)
            if callable(on_load):
                on_load(api)
            routes = []
            routes_fn = getattr(module, "routes", None)
            if callable(routes_fn):
                routes = self._validate_routes(plugin.name, routes_fn())
            plugin.module = module
            plugin.module_name = module_name
            plugin.api = api
            plugin.routes = routes
            plugin.enabled = True
            plugin.error = ""
            self._save_state(plugin, 1, None)
            db.log("info", "plugin.loaded", {"plugin": plugin.name, "routes": len(routes)})
            return None
        except Exception as exc:
            sys.modules.pop(module_name, None)
            if old_path is not None:
                sys.path[:] = old_path
            plugin.module = None
            plugin.module_name = ""
            plugin.api = None
            plugin.routes = []
            plugin.enabled = False
            plugin.error = _short(exc)
            self._save_state(plugin, 0, plugin.error)
            db.log("error", "plugin.load_failed",
                   {"plugin": plugin.name, "error": plugin.error,
                    "tb": traceback.format_exc()[-1200:]})
            return plugin.error

    def _unload(self, plugin: Plugin) -> None:
        module = plugin.module
        if module is not None:
            try:
                on_unload = getattr(module, "on_unload", None)
                if callable(on_unload):
                    on_unload()
            except Exception as exc:
                db.log("warn", "plugin.unload_failed", {"plugin": plugin.name, "error": _short(exc)})
            sys.modules.pop(plugin.module_name, None)
        plugin.module = None
        plugin.module_name = ""
        plugin.api = None
        plugin.routes = []

    def _validate_routes(self, name: str, routes):
        if not isinstance(routes, (list, tuple)):
            raise ValueError("routes() должен вернуть список (method, path, handler)")
        prefix = PREFIX + name
        result = []
        seen = set()
        for item in routes:
            if not isinstance(item, (tuple, list)) or len(item) != 3:
                raise ValueError("маршрут должен быть (method, path, handler)")
            method, path, handler = item
            if not isinstance(method, str) or not method.strip():
                raise ValueError("маршрут: пустой method")
            method = method.upper()
            if not callable(handler):
                raise ValueError("маршрут: handler не функция")
            if not isinstance(path, str) or not path.startswith("/"):
                raise ValueError("маршрут: path должен начинаться с /")
            # полный префикс разрешён, но выйти за /api/plugin/<name> нельзя
            if path == prefix or path.startswith(prefix + "/"):
                path = path[len(prefix):] or "/"
            if path.startswith("/api/") or path.startswith("/static/"):
                raise ValueError(f"маршрут: только под {prefix}/")
            if "\\" in path or "//" in path or ".." in path or "?" in path or "#" in path:
                raise ValueError(f"маршрут: недопустимый путь {path!r}")
            if "%2e" in path.lower():
                raise ValueError("маршрут: percent-encoded точки запрещены")
            key = (method, path.rstrip("/") or "/")
            if key in seen:
                raise ValueError(f"маршрут: дубликат {method} {path}")
            seen.add(key)
            result.append((method, path, handler))
        return result

    def _save_state(self, plugin: Plugin, enabled: int, error) -> None:
        db.run("INSERT INTO plugins(name,enabled,config,error,created_at) VALUES(?,?,?,?,?)"
               " ON CONFLICT(name) DO UPDATE SET enabled=excluded.enabled, error=excluded.error",
               (plugin.name, enabled, "{}", error, db.now()))

    # ---------- runtime enable/disable ----------
    def enable(self, name: str):
        with self.lock:
            plugin = self.plugins.get(name)
            if plugin is None:
                self.scan()
                plugin = self.plugins.get(name)
            if plugin is None:
                return {"ok": False, "error": "плагин не найден"}
            if plugin.module is not None:
                self._save_state(plugin, 1, plugin.error or None)
                plugin.enabled = True
                return {"ok": True}
            # перечитать манифест: пользователь мог починить plugin.json без перезапуска
            fresh = self._read(plugin.folder)
            if fresh is None:
                return {"ok": False, "error": "plugin.json исчез"}
            self.plugins[fresh.name] = fresh
            if fresh.error:
                self._save_state(fresh, 0, fresh.error)
                return {"ok": False, "error": fresh.error}
            error = self._load(fresh)
            if error:
                return {"ok": False, "error": error}
            return {"ok": True}

    def disable(self, name: str):
        with self.lock:
            plugin = self.plugins.get(name)
            if plugin is None:
                return {"ok": False, "error": "плагин не найден"}
            self._unload(plugin)
            plugin.enabled = False
            self._save_state(plugin, 0, plugin.error or None)
            db.log("info", "plugin.disabled", {"plugin": name})
            return {"ok": True}

    def unload_all(self) -> None:
        with self.lock:
            for plugin in self.plugins.values():
                self._unload(plugin)

    # ---------- hooks ----------
    def user_message(self, text: str, ctx=None) -> None:
        """Хук перед запуском агента; возврат плагина игнорируется."""
        with self.lock:
            loaded = [p for p in self.plugins.values() if p.module is not None]
        for plugin in loaded:
            hook = getattr(plugin.module, "on_user_message", None)
            if not callable(hook):
                continue
            try:
                hook(text, dict(ctx or {}))
            except Exception as exc:
                db.log("warn", "plugin.user_message_failed",
                       {"plugin": plugin.name, "error": _short(exc)})

    # ---------- settings ----------
    def _config_raw(self, name: str) -> dict:
        row = db.one("SELECT config FROM plugins WHERE name=?", (name,))
        try:
            value = json.loads((row or {}).get("config") or "{}")
            return value if isinstance(value, dict) else {}
        except Exception:
            return {}

    def settings_schema(self, name: str):
        """Поля формы: поддерживаем и список полей, и плоскую JSON-схему."""
        plugin = self.plugins.get(name)
        if plugin is None or plugin.module is None:
            return []
        fn = getattr(plugin.module, "settings_schema", None)
        if not callable(fn):
            return []
        try:
            raw = fn()
        except Exception as exc:
            db.log("warn", "plugin.settings_schema_failed",
                   {"plugin": name, "error": _short(exc)})
            return []
        if isinstance(raw, dict):
            props = raw.get("properties") if isinstance(raw.get("properties"), dict) else {}
            raw = [{"key": key, "type": (spec if isinstance(spec, dict) else {}).get("type", "text"),
                    "label": (spec if isinstance(spec, dict) else {}).get("title") or key,
                    "default": (spec if isinstance(spec, dict) else {}).get("default")}
                   for key, spec in props.items()]
        if not isinstance(raw, (list, tuple)):
            return []
        fields = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            key = item.get("key")
            if not isinstance(key, str) or not key.strip():
                continue
            ftype = str(item.get("type") or "text").lower()
            if ftype not in ("text", "string", "number", "integer", "flag", "boolean", "bool",
                             "secret", "select", "ids"):
                ftype = "text"
            field = {"key": key, "type": ftype,
                     "label": str(item.get("label") or item.get("title") or key),
                     "default": item.get("default")}
            options = item.get("options")
            if ftype == "select" and isinstance(options, (list, tuple)):
                cleaned = []
                for option in options[:500]:
                    if isinstance(option, dict):
                        value = str(option.get("value") or "")
                        label = str(option.get("label") or value)
                    else:
                        value = str(option or "")
                        label = value
                    cleaned.append({"value": value, "label": label})
                field["options"] = cleaned
            # необязательная кнопка-действие рядом с полем: UI зовёт
            # POST /api/plugin/<name><path> с {"value": <значение поля>}
            check = item.get("check")
            if isinstance(check, dict):
                path = str(check.get("path") or "").strip()
                if (path.startswith("/") and ".." not in path and "\\" not in path
                        and "//" not in path and "?" not in path and "#" not in path):
                    field["check"] = {"label": str(check.get("label") or "Проверить"),
                                      "path": path}
            hint = item.get("hint")
            if isinstance(hint, str) and hint.strip():
                field["hint"] = hint.strip()
            fields.append(field)
        return fields

    def get_config(self, name: str):
        if name not in self.plugins:
            return None
        fields = self.settings_schema(name)
        config = self._config_raw(name)
        for field in fields:
            if field["key"] not in config and field.get("default") is not None:
                config[field["key"]] = field["default"]
        return {"config": config, "schema": fields}

    def set_config(self, name: str, values):
        if name not in self.plugins:
            return {"ok": False, "error": "плагин не найден"}
        if not isinstance(values, dict):
            return {"ok": False, "error": "config должен быть объектом"}
        config = self._config_raw(name)
        config.update(values)
        # shortcut: значения проверяются только на JSON-сериализуемость, не по
        # settings_schema; добавить проверку типов, когда настроек станет больше.
        try:
            body = json.dumps(config, ensure_ascii=False)
        except Exception as exc:
            return {"ok": False, "error": "config не сериализуется: " + _short(exc)}
        db.run("INSERT OR IGNORE INTO plugins(name,enabled,config,error,created_at)"
               " VALUES(?,?,?,?,?)", (name, 1, body, None, db.now()))
        # config меняется, enabled — нет: настройка выключенного плагина не включает его
        db.run("UPDATE plugins SET config=? WHERE name=?", (body, name))
        plugin = self.plugins.get(name)
        if plugin is not None and plugin.api is not None:
            plugin.api.config = config
        return {"ok": True, "config": config}

    # ---------- HTTP ----------
    def listing(self):
        with self.lock:
            rows = []
            for name in sorted(self.plugins):
                plugin = self.plugins[name]
                folder = plugin.folder
                try:
                    folder_text = str(folder.resolve().relative_to(db.ROOT))
                except Exception:
                    folder_text = str(folder)
                rows.append({
                    "name": name,
                    "version": plugin.manifest.get("version", ""),
                    "description": plugin.manifest.get("description", ""),
                    "enabled": bool(plugin.enabled and plugin.module is not None),
                    "error": plugin.error or "",
                    "dir": folder_text,
                })
            return rows

    def dispatch(self, method: str, path: str, body=None, query=None):
        """Вызвать роут плагина. None — маршрута нет (сервер отдаёт 404)."""
        if not isinstance(path, str) or not path.startswith(PREFIX):
            return None
        rest = path[len(PREFIX):]
        name, _, sub = rest.partition("/")
        if not NAME_RE.match(name) or ".." in rest or "\\" in rest:
            return None
        sub = "/" + sub
        with self.lock:
            plugin = self.plugins.get(name)
            if plugin is None or plugin.module is None or not plugin.enabled:
                return None
            routes = list(plugin.routes)
            config = dict(plugin.api.config) if plugin.api is not None else self._config_raw(name)
        want = sub.rstrip("/") or "/"
        for route_method, route_path, handler in routes:
            if route_method != method.upper():
                continue
            if (route_path.rstrip("/") or "/") != want:
                continue
            ctx = {"method": method.upper(), "path": sub, "query": query or {},
                   "body": body if isinstance(body, dict) else {}, "config": config,
                   "plugin": name, "dir": str(plugin.folder)}
            try:
                out = handler(ctx)
            except Exception as exc:
                db.log("error", "plugin.route_failed",
                       {"plugin": name, "path": sub, "error": repr(exc),
                        "tb": traceback.format_exc()[-1200:]})
                return 500, {"error": _short(exc)}
            if isinstance(out, tuple) and len(out) == 2 and isinstance(out[0], int):
                return out[0], out[1]
            if out is None:
                return 200, {}
            if isinstance(out, (dict, list, str)):
                return 200, out
            return 200, {"result": out}
        return None
