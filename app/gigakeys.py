"""Ключи GigaChat: хранение, проверка, выбор основного и переключение.

Пользователь вставляет Authorization key из личного кабинета Сбера (base64)
или пару client_id:client_secret. Всё остальное — base64, scope, .env,
перезапуск локального адаптера — делает этот модуль.
"""
from __future__ import annotations

import base64
import binascii
import json
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

import db
import proc

OAUTH_URL = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
DEFAULT_SCOPE = "GIGACHAT_API_PERS"
SCOPES = {
    "GIGACHAT_API_PERS": "физлицо",
    "GIGACHAT_API_CORP": "юрлицо",
    "GIGACHAT_API_B2B": "B2B",
}
_BAD_NETWORK = "нет связи с GigaChat"


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _env_values() -> dict:
    path = proc.env_file()
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text("utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def _b64decode(value: str) -> str | None:
    raw = value.strip().replace(" ", "").replace("\n", "")
    raw += "=" * (-len(raw) % 4)
    for decoder in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            return decoder(raw).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            continue
    return None


def normalize(raw: str) -> str:
    """Приводит вставленный ключ к base64(client_id:client_secret)."""
    value = (raw or "").strip().strip("\"'")
    if value.lower().startswith("basic "):
        value = value[6:].strip()
    if not value:
        raise ValueError("вставь ключ GigaChat — Authorization key или client_id:client_secret")
    if ":" in value:
        client_id, secret = value.split(":", 1)
        client_id, secret = client_id.strip(), secret.strip()
        if not client_id or not secret:
            raise ValueError("в ключе не хватает client_id или client_secret")
        value = base64.b64encode(f"{client_id}:{secret}".encode("utf-8")).decode("ascii")
    decoded = _b64decode(value)
    if not decoded or ":" not in decoded:
        raise ValueError("это не похоже на ключ GigaChat: нужен Authorization key "
                         "(длинная строка base64) или пара client_id:client_secret")
    return value.replace("\n", "").strip()


def _client_id(credentials: str) -> str:
    decoded = _b64decode(credentials) or ""
    return decoded.split(":", 1)[0] if ":" in decoded else ""


def public(row: dict) -> dict:
    """Строка для UI: без самого ключа."""
    cid = _client_id(row.get("credentials") or "")
    return {
        "id": row["id"],
        "title": row.get("title") or "ключ",
        "scope": row.get("scope") or DEFAULT_SCOPE,
        "scope_label": SCOPES.get(row.get("scope") or "", "физлицо"),
        "enabled": bool(row.get("enabled", 1)),
        "active": bool(row.get("active")),
        "hint": (cid[:8] + "…") if cid else "ключ",
        "last_ok_at": row.get("last_ok_at") or "",
        "last_error": row.get("last_error") or "",
    }


def all_keys() -> list[dict]:
    return db.q("SELECT * FROM giga_keys ORDER BY active DESC, id")


def get(key_id: int) -> dict | None:
    return db.one("SELECT * FROM giga_keys WHERE id=?", (key_id,))


def active() -> dict | None:
    return db.one("SELECT * FROM giga_keys WHERE active=1 AND enabled=1 ORDER BY id LIMIT 1")


def _set_active(key_id: int) -> None:
    db.run("UPDATE giga_keys SET active=0")
    db.run("UPDATE giga_keys SET active=1 WHERE id=?", (key_id,))


def sync_env() -> bool:
    """Пишет основной ключ в .env адаптера. Секрет не логируется."""
    row = active()
    if not row:
        return False
    proc.write_env({
        "GIGACHAT_CREDENTIALS": row["credentials"],
        "GIGACHAT_SCOPE": row.get("scope") or DEFAULT_SCOPE,
    })
    db.set_setting("giga_creds", row["credentials"])
    db.set_setting("giga_scope", row.get("scope") or DEFAULT_SCOPE)
    return True


def _ssl_context():
    """CA-бандл стика + корневой сертификат Минцифры, которым подписан GigaChat."""
    bundle = Path(__file__).resolve().parent.parent / "runtime" / "cacert.pem"
    try:
        ctx = ssl.create_default_context(cafile=str(bundle) if bundle.exists() else None)
    except Exception:
        ctx = ssl.create_default_context()
    root = (Path(proc.proxy_python()).parent / "Lib" / "site-packages" / "gpt2giga"
            / "providers" / "gigachat" / "certs" / "russian_trusted_root_ca.pem")
    if root.exists():
        try:
            ctx.load_verify_locations(cafile=str(root))
        except Exception as exc:
            db.log("warn", "gigachat.ca_load_failed", {"error": type(exc).__name__})
    return ctx


def check(row: dict, timeout: int = 25) -> tuple[bool, str]:
    """Проверяет ключ запросом OAuth. Возвращает (ok, человеческое сообщение)."""
    scope = (row.get("scope") or DEFAULT_SCOPE).strip()
    body = urllib.parse.urlencode({"scope": scope}).encode("ascii")
    req = urllib.request.Request(
        OAUTH_URL, data=body, method="POST",
        headers={
            "Authorization": "Basic " + str(row.get("credentials") or ""),
            "RqUID": str(uuid.uuid4()),
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace") or "{}")
        if not payload.get("access_token"):
            message = "GigaChat не выдал токен — проверь тип аккаунта"
            _save_result(row["id"], False, message)
            return False, message
        _save_result(row["id"], True, "")
        label = SCOPES.get(scope, scope)
        return True, f"ключ работает ({label})"
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            message = "ключ неверный или не подходит для выбранного типа аккаунта"
        elif exc.code == 429:
            message = "GigaChat ограничил запросы — попробуй через минуту"
        else:
            message = f"GigaChat ответил HTTP {exc.code}"
        _save_result(row["id"], False, message)
        return False, message
    except (urllib.error.URLError, TimeoutError, OSError):
        _save_result(row["id"], False, _BAD_NETWORK)
        return False, _BAD_NETWORK
    except Exception as exc:
        message = f"не удалось проверить ключ: {type(exc).__name__}"
        _save_result(row["id"], False, message)
        return False, message


def _save_result(key_id: int, ok: bool, message: str) -> None:
    if ok:
        db.run("UPDATE giga_keys SET last_ok_at=?, last_error='' WHERE id=?", (_now(), key_id))
    else:
        db.run("UPDATE giga_keys SET last_error=? WHERE id=?", (message[:300], key_id))
    db.log("info" if ok else "warn", "gigachat.key_check",
           {"key_id": key_id, "ok": ok, "message": message})


def bootstrap() -> dict:
    """Импортирует старый ключ из .env/настроек и выбирает основной."""
    db.run("UPDATE providers SET label='GigaChat'"
           " WHERE name='gigachat' AND (label LIKE '%gpt2giga%' OR label LIKE '%локально%')")
    if not db.one("SELECT id FROM giga_keys LIMIT 1"):
        env = _env_values()
        credentials = (env.get("GIGACHAT_CREDENTIALS") or proc.credentials()
                       or db.setting("giga_creds", "") or "").strip()
        scope = (env.get("GIGACHAT_SCOPE") or db.setting("giga_scope", DEFAULT_SCOPE)
                 or DEFAULT_SCOPE).strip()
        if credentials:
            try:
                credentials = normalize(credentials)
            except ValueError:
                pass
            if scope not in SCOPES:
                scope = DEFAULT_SCOPE
            db.run("INSERT INTO giga_keys(title,credentials,scope,enabled,active,created_at)"
                   " VALUES(?,?,?,1,1,?)", ("Основной", credentials, scope, _now()))
            db.log("info", "gigachat.key_imported", {"title": "Основной", "scope": scope})
    row = active()
    if not row:
        first = db.one("SELECT * FROM giga_keys WHERE enabled=1 ORDER BY id LIMIT 1")
        if first:
            _set_active(first["id"])
            row = first
    if row:
        sync_env()
    return {"keys": len(all_keys()), "active": public(row) if row else None}


def add(title: str, raw_key: str, scope: str) -> dict:
    credentials = normalize(raw_key)
    scope = scope if scope in SCOPES else DEFAULT_SCOPE
    title = (title or "").strip()[:60] or "Ключ GigaChat"
    new_id = db.run("INSERT INTO giga_keys(title,credentials,scope,enabled,active,created_at)"
                    " VALUES(?,?,?,1,0,?)", (title, credentials, scope, _now()))
    assert new_id is not None
    key_id = int(new_id)
    db.log("info", "gigachat.key_added", {"key_id": key_id, "title": title, "scope": scope})
    row = get(key_id)
    assert row is not None
    if not active():
        _set_active(key_id)
        sync_env()
        row = get(key_id)
        assert row is not None
    ok, message = check(row)
    current = get(key_id)
    assert current is not None
    result = {"ok": True, "key": public(current), "check_ok": ok, "message": message,
              "active": bool(current["active"])}
    if result["active"]:
        started = ensure_running()
        result["status"] = started
        result["ok"] = bool(started.get("ok")) or ok
        if not started.get("ok"):
            result["message"] = f"ключ сохранён, но адаптер не запустился: {started.get('error')}"
    return result


def set_active_credentials(raw_key: str, scope: str) -> dict:
    """Совместимость со старым /api/gigachat/start: заменить ключ основного."""
    credentials = normalize(raw_key)
    scope = scope if scope in SCOPES else DEFAULT_SCOPE
    row = active()
    if row:
        db.run("UPDATE giga_keys SET credentials=?, scope=? WHERE id=?",
               (credentials, scope, row["id"]))
        key_id = int(row["id"])
    else:
        new_id = db.run("INSERT INTO giga_keys(title,credentials,scope,enabled,active,created_at)"
                        " VALUES(?,?,?,1,1,?)", ("Основной", credentials, scope, _now()))
        assert new_id is not None
        key_id = int(new_id)
    sync_env()
    db.log("info", "gigachat.key_replaced", {"key_id": key_id, "scope": scope})
    return {"ok": True, "status": ensure_running(restart=True)}


def use(key_id: int) -> dict:
    row = get(key_id)
    if not row:
        return {"ok": False, "error": "ключ не найден"}
    if not row.get("enabled"):
        return {"ok": False, "error": "ключ выключен"}
    _set_active(key_id)
    sync_env()
    db.log("info", "gigachat.key_activated", {"key_id": key_id, "title": row.get("title")})
    status = ensure_running(restart=True)
    updated = get(key_id)
    assert updated is not None
    return {"ok": bool(status.get("ok")), "key": public(updated), "status": status,
            "error": status.get("error") if not status.get("ok") else ""}


def remove(key_id: int) -> dict:
    row = get(key_id)
    if not row:
        return {"ok": False, "error": "ключ не найден"}
    was_active = bool(row.get("active"))
    db.run("DELETE FROM giga_keys WHERE id=?", (key_id,))
    db.log("info", "gigachat.key_deleted", {"key_id": key_id, "title": row.get("title")})
    if was_active:
        nxt = db.one("SELECT * FROM giga_keys WHERE enabled=1 ORDER BY id LIMIT 1")
        if nxt:
            _set_active(nxt["id"])
            sync_env()
            switched = get(nxt["id"])
            assert switched is not None
            return {"ok": True, "switched": public(switched),
                    "status": ensure_running(restart=True)}
        proc.stop()
        return {"ok": True, "switched": None, "status": proc.status()}
    return {"ok": True, "switched": None}


def toggle(key_id: int, enabled: bool) -> dict:
    row = get(key_id)
    if not row:
        return {"ok": False, "error": "ключ не найден"}
    if not enabled and row.get("active"):
        other = db.one("SELECT * FROM giga_keys WHERE enabled=1 AND id<>? ORDER BY id LIMIT 1", (key_id,))
        if not other:
            return {"ok": False, "error": "нельзя выключить единственный ключ"}
        db.run("UPDATE giga_keys SET enabled=0 WHERE id=?", (key_id,))
        _set_active(other["id"])
        sync_env()
        db.log("info", "gigachat.key_disabled", {"key_id": key_id, "switched_to": other["id"]})
        return {"ok": True, "status": ensure_running(restart=True)}
    db.run("UPDATE giga_keys SET enabled=? WHERE id=?", (1 if enabled else 0, key_id))
    return {"ok": True}


def failover(failed_id: int) -> dict | None:
    """Переключает на следующий рабочий ключ и перезапускает адаптер."""
    row = db.one("SELECT * FROM giga_keys WHERE enabled=1 AND id<>?"
                 " ORDER BY (last_ok_at='') ASC, last_ok_at DESC, id ASC LIMIT 1", (failed_id,))
    if not row:
        return None
    failed = get(failed_id)
    db.run("UPDATE giga_keys SET last_error=? WHERE id=?",
           ("ошибка GigaChat, ключ пропущен", failed_id))
    _set_active(row["id"])
    sync_env()
    db.log("warn", "gigachat.failover", {
        "from": failed_id, "from_title": (failed or {}).get("title", ""),
        "to": row["id"], "to_title": row.get("title", ""),
    })
    result = ensure_running(restart=True)
    if not result.get("ok"):
        db.log("error", "gigachat.failover_failed", {"error": result.get("error")})
        return None
    switched = get(row["id"])
    return public(switched) if switched else None


def ensure_running(restart: bool = False, wait: int = 60) -> dict:
    """Поднимает адаптер; restart=True — перезапускает с новым ключом из .env."""
    if restart:
        proc.stop()
    if proc.port_open():
        return {"ok": True, "note": "уже запущен", **proc.status()}
    if not active():
        return {"ok": False, "error": "нет ключа GigaChat"}
    sync_env()
    result = proc.start(wait=wait)
    db.log("info" if result.get("ok") else "error", "gigachat.adapter",
           {"ok": result.get("ok"), "note": result.get("note") or result.get("error")})
    return result
