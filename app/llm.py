"""LLM adapters. Everything speaks the OpenAI /chat/completions dialect;
GigaChat is reached through the bundled gpt2giga proxy, so it is just another base_url.
"""
import json
import os
import ssl
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import db

PRESETS = {
    "deepseek": {"kind": "openai", "label": "DeepSeek", "base_url": "https://api.deepseek.com/v1",
                 "model_default": "deepseek-chat",
                 "models": ["deepseek-chat", "deepseek-reasoner"]},
    "qwen": {"kind": "openai", "label": "Qwen (DashScope)",
             "base_url": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
             "model_default": "qwen-max",
             "models": ["qwen-max", "qwen-plus", "qwen-turbo", "qwen-long", "qwen-flash",
                        "qwen-vl-max", "qwen-vl-plus"]},
    "cloudru": {"kind": "openai", "label": "Cloud.ru",
               "base_url": "https://foundation-models.api.cloud.ru/v1",
               "model_default": "GigaChat/GigaChat-4-708B-A41",
               "extra": {"_chat_only": True},
               "models": ["GigaChat/GigaChat-4-708B-A41", "GigaChat/GigaChat-4-37B-A3"]},
    "gigachat": {"kind": "openai", "label": "GigaChat",
                 "base_url": "http://127.0.0.1:8090/v2", "model_default": "GigaChat-2-Max",
                 "extra": {"reasoning_effort": "none"},
                 "models": ["GigaChat-2", "GigaChat-2-Pro", "GigaChat-2-Max",
                            "GigaChat-3-Lightning", "GigaChat-3-Pro", "GigaChat-3-Ultra"]},
    "openai": {"kind": "openai", "label": "OpenAI", "base_url": "https://api.openai.com/v1",
               "model_default": "gpt-4o-mini",
               "models": ["gpt-4o", "gpt-4o-mini", "gpt-4.1", "gpt-4.1-mini",
                          "gpt-4.1-nano", "o3", "o3-mini", "o4-mini"]},
    "openrouter": {"kind": "openai", "label": "OpenRouter",
                   "base_url": "https://openrouter.ai/api/v1",
                   "model_default": "openai/gpt-4o-mini",
                   "models": ["openai/gpt-4o-mini", "openai/gpt-4o",
                              "anthropic/claude-haiku-4.5", "anthropic/claude-sonnet-4",
                              "google/gemini-2.5-flash", "google/gemini-2.5-pro",
                              "deepseek/deepseek-chat-v3.2", "deepseek/deepseek-r1",
                              "meta-llama/llama-4-maverick", "qwen/qwen-max"]},
}

# Сколько токенов влезает в контекст модели (по документации провайдеров).
# Нужно, чтобы показать «занято N из M» и вовремя сжать историю.
CONTEXT = {
    "deepseek-chat": 65536, "deepseek-reasoner": 65536,
    "GigaChat-2": 32768, "GigaChat-2-Pro": 65536, "GigaChat-2-Max": 131072,
    "GigaChat-3-Lightning": 32768, "GigaChat-3-Pro": 131072, "GigaChat-3-Ultra": 131072,
    "gpt-4o": 128000, "gpt-4o-mini": 128000, "gpt-4.1": 1047576, "gpt-4.1-mini": 1047576,
    "gpt-4.1-nano": 1047576, "o3": 200000, "o3-mini": 200000, "o4-mini": 200000,
    "qwen-max": 131072, "qwen-plus": 131072, "qwen-turbo": 1000000,
    "qwen-long": 1000000, "qwen-flash": 1000000,
    "qwen-vl-max": 131072, "qwen-vl-plus": 131072,
    "GigaChat/GigaChat-4-708B-A41": 1000000, "GigaChat/GigaChat-4-37B-A3": 1000000,
}
CONTEXT_DEFAULT = 65536

# Модели, которым можно отдать картинку напрямую (OpenAI-формат image_url).
# Список намеренно по подстрокам: провайдеры добавляют суффиксы и даты к именам.
VISION_HINTS = (
    "gpt-4o", "gpt-4.1", "gpt-4.5", "gpt-5", "chatgpt-4o", "o3", "o4-mini",
    "claude", "gemini", "llama-4", "llama-3.2", "qwen-vl", "vl-max", "vl-plus",
    "pixtral", "internvl", "glm-4v", "gemma-3", "mistral-small",
    "gigachat-2-max", "gigachat-4", "gigachat/gigachat-4",
)
# Явные исключения: текстовая линейка, куда картинку отправлять нельзя
NO_VISION_HINTS = ("deepseek", "o3-mini", "o1-mini", "o1-preview", "gigachat-3", "gigachat-2-pro")


def supports_vision(model: str) -> bool:
    """Умеет ли модель смотреть на изображение (а не только читать текст).

    Нужно, чтобы решить: отдать картинку провайдеру как `image_url` или прогнать
    локальный OCR и вложить текст. Ошибка здесь стоит дорого: не-vision модель
    получит блок изображения и ответит ошибкой 400.
    """
    m = (model or "").strip().lower()
    if not m or any(bad in m for bad in NO_VISION_HINTS):
        return False
    return any(hint in m for hint in VISION_HINTS)


def context_limit(model: str) -> int:
    """Лимит контекста модели; для незнакомых id — 64k (безопасно для всех)."""
    return CONTEXT.get(model or "", CONTEXT_DEFAULT)

def _ssl_context() -> ssl.SSLContext:
    """Доверять бандлу из комплекта (runtime/cacert.pem), иначе — хранилищу Windows.

    Встраиваемый Python на Windows не подхватывает системные корневые сертификаты,
    поэтому без явного cafile любой HTTPS-запрос падает с CERTIFICATE_VERIFY_FAILED —
    на другой машине «стик» выглядит нерабочим, хотя сервер отвечает.
    """
    here = Path(__file__).resolve().parent
    for path in (here.parent / "runtime" / "cacert.pem", here / "cacert.pem"):
        if path.is_file():
            try:
                ctx = ssl.create_default_context(cafile=str(path))
                # тот же бандл — дочерним процессам (прокси gpt2giga) и любым библиотекам
                os.environ.setdefault("SSL_CERT_FILE", str(path))
                return ctx
            except Exception:
                break
    ctx = ssl.create_default_context()
    try:  # резерв: собрать корневые сертификаты из хранилища Windows
        pem = []
        for store in ("ROOT", "CA"):
            for cert, encoding, trust in ssl.enum_certificates(store):
                if encoding == "x509_asn":
                    pem.append(ssl.DER_cert_to_PEM_cert(cert))
        if pem:
            ctx.load_verify_locations(cadata="".join(pem))
    except Exception:
        pass
    return ctx


_SSL = _ssl_context()


def seed_presets() -> None:
    for i, (name, p) in enumerate(PRESETS.items()):
        if not db.one("SELECT name FROM providers WHERE name=?", (name,)):
            db.run("INSERT INTO providers(name,kind,label,base_url,api_key,model_default,extra,enabled,sort)"
                   " VALUES(?,?,?,?,?,?,?,?,?)",
                   (name, p["kind"], p["label"], p["base_url"], "", p["model_default"],
                    json.dumps(p.get("extra", {})), 1, i))


def get_provider(name: str):
    row = db.one("SELECT * FROM providers WHERE name=?", (name,))
    if not row:
        raise RuntimeError(f"провайдер '{name}' не настроен")
    row["extra_obj"] = json.loads(row.get("extra") or "{}")
    return row


def _payload(provider, model, messages, tools, stream, temperature, reasoning=None):
    body = {"model": model, "messages": messages, "stream": stream}
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    if temperature is not None:
        body["temperature"] = temperature
    # extra — параметры запроса; служебные флаги UI начинаются с "_" и в тело не идут
    body.update({k: v for k, v in (provider.get("extra_obj") or {}).items() if not k.startswith("_")})
    # размышление: по умолчанию берём настройку провайдера, но чат может её переопределить
    if reasoning is not None:
        if reasoning:
            body.pop("reasoning_effort", None)
        else:
            extra = dict(provider.get("extra_obj") or {})
            if "reasoning_effort" in extra:
                body["reasoning_effort"] = "none"
    return body


def _request(provider, body, timeout=240):
    url = provider["base_url"].rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
    key = (provider.get("api_key") or "").strip()
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers)
    db.log("debug", "llm.request", {"url": url, "model": body.get("model"),
                                    "messages": len(body.get("messages", [])),
                                    "tools": len(body.get("tools", []) or [])},
           provider=provider["name"])
    return urllib.request.urlopen(req, timeout=timeout, context=_SSL)


def _retry_other_gigachat_key(provider, exc) -> bool:
    """При ошибке ключа GigaChat переключает адаптер на следующий ключ.

    400 тоже в списке: адаптер заворачивает отказ OAuth («Can't decode
    Authorization header») в 400, а не в 401. Переключение делаем один раз,
    чтобы не зациклиться.
    """
    if provider.get("name") != "gigachat" or exc.code not in (400, 401, 402, 403, 429):
        return False
    try:
        import gigakeys
        row = gigakeys.active()
        if not row:
            return False
        switched = gigakeys.failover(row["id"])
        if not switched:
            return False
        db.log("warn", "llm.key_switched", {"status": exc.code, "to": switched["title"]},
               provider="gigachat")
        return True
    except Exception as failure:
        db.log("error", "llm.key_switch_failed", {"error": repr(failure)[:300]},
               provider="gigachat")
        return False


def _request_retry(provider, body, timeout, chat_id=""):
    try:
        return _request(provider, body, timeout)
    except urllib.error.HTTPError as exc:
        if _retry_other_gigachat_key(provider, exc):
            return _request(provider, body, timeout)
        raise


def chat(provider, model, messages, tools=None, on_delta=None, temperature=None,
         chat_id="", timeout=240, reasoning=None):
    """Non-streaming fallback / tool-less path."""
    if not model:
        raise RuntimeError("модель не выбрана")
    body = _payload(provider, model, messages, tools, False, temperature, reasoning)
    t0 = time.time()
    try:
        resp = _request_retry(provider, body, timeout, chat_id)
        data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:400]
        db.log("error", "llm.http_error", {"status": exc.code, "detail": detail},
               chat_id=chat_id, provider=provider["name"])
        raise RuntimeError(f"{exc.code}: {detail}")
    except Exception as exc:
        db.log("error", "llm.error", {"error": str(exc)[:400]}, chat_id=chat_id, provider=provider["name"])
        raise
    msg = (data.get("choices") or [{}])[0].get("message") or {}
    out = {"text": msg.get("content") or "", "reasoning": msg.get("reasoning_content") or "",
           "tool_calls": msg.get("tool_calls") or [], "usage": data.get("usage") or {},
           "ms": int((time.time() - t0) * 1000)}
    db.log("info", "llm.response", {"ms": out["ms"], "usage": out["usage"]},
           chat_id=chat_id, provider=provider["name"])
    return out


def stream(provider, model, messages, tools=None, on_delta=None, temperature=None,
           chat_id="", timeout=300, should_stop=None, reasoning=None):
    """SSE streaming. on_delta(kind, text) is called with 'text' / 'reasoning'.
    should_stop() — «стоп» из интерфейса: прерываем чтение на ближайшем чанке."""
    if not model:
        raise RuntimeError("модель не выбрана")
    body = _payload(provider, model, messages, tools, True, temperature, reasoning)
    t0 = time.time()
    text_parts, reason_parts = [], []
    calls = {}
    usage = {}
    stopped = False
    try:
        resp = _request_retry(provider, body, timeout, chat_id)
        for raw in resp:
            if should_stop and should_stop():
                stopped = True
                break
            line = raw.decode("utf-8", "replace").strip()
            if not line or line.startswith(":"):
                continue
            if line.startswith("data:"):
                line = line[5:].strip()
            if line == "[DONE]":
                break
            try:
                chunk = json.loads(line)
            except json.JSONDecodeError:
                continue
            if chunk.get("usage"):
                usage = chunk["usage"]
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                msg = choice.get("message") or {}
                piece = delta.get("content") or msg.get("content")
                if piece:
                    text_parts.append(piece)
                    if on_delta:
                        on_delta("text", piece)
                rc = (delta.get("reasoning_content") or delta.get("reasoning")
                      or msg.get("reasoning_content") or msg.get("reasoning"))
                if rc:
                    reason_parts.append(rc)
                    if on_delta:
                        on_delta("reasoning", rc)
                for tc in delta.get("tool_calls") or []:
                    idx = tc.get("index", 0)
                    slot = calls.setdefault(idx, {"id": "", "type": "function",
                                                  "function": {"name": "", "arguments": ""}})
                    if tc.get("id") and not slot["id"]:
                        slot["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    name = fn.get("name")
                    if name:
                        have = slot["function"]["name"]
                        if not have:
                            slot["function"]["name"] = name
                        elif name != have and not have.endswith(name):
                            # some proxies repeat the full name in every chunk
                            slot["function"]["name"] = name if name.startswith(have) else have + name
                    piece_args = fn.get("arguments")
                    if piece_args:
                        have = slot["function"]["arguments"]
                        if not have:
                            slot["function"]["arguments"] = piece_args
                        elif piece_args == have or have.endswith(piece_args):
                            pass          # repeated cumulative chunk
                        elif piece_args.startswith(have):
                            slot["function"]["arguments"] = piece_args  # cumulative, not delta
                        else:
                            slot["function"]["arguments"] = have + piece_args
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:400]
        db.log("error", "llm.http_error", {"status": exc.code, "detail": detail},
               chat_id=chat_id, provider=provider["name"])
        raise RuntimeError(f"HTTP {exc.code}: {detail}")
    except Exception as exc:
        db.log("error", "llm.error", {"error": str(exc)[:400]}, chat_id=chat_id, provider=provider["name"])
        raise
    ms = int((time.time() - t0) * 1000)
    out_calls = []
    for k in sorted(calls):
        slot = calls[k]
        if not slot["function"]["name"]:
            continue
        if not slot["id"]:
            slot["id"] = "call_" + uuid.uuid4().hex[:16]
        out_calls.append(slot)
    db.log("info", "llm.stream_stopped" if stopped else "llm.stream_done",
           {"ms": ms, "chars": sum(len(p) for p in text_parts),
            "usage": usage, "tool_calls": len(out_calls)},
           chat_id=chat_id, provider=provider["name"])
    return {"text": "".join(text_parts), "reasoning": "".join(reason_parts),
            "tool_calls": out_calls, "usage": usage, "ms": ms,
            "stopped": stopped}


def list_models(provider):
    url = provider["base_url"].rstrip("/") + "/models"
    headers = {"Accept": "application/json"}
    if provider.get("api_key"):
        headers["Authorization"] = "Bearer " + provider["api_key"]
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30, context=_SSL) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    items = data.get("data", [])
    # Cloud.ru отдаёт вперемешку LLM, эмбеддинги, ASR и реранкеры.
    # _chat_only — служебный флаг провайдера, в тело запроса он не попадает.
    if (provider.get("extra_obj") or {}).get("_chat_only"):
        items = [m for m in items
                 if (m.get("metadata") or {}).get("type") in ("llm", "chat", None)]
    return [m.get("id") for m in items if m.get("id")]
