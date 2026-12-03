"""Subagent runner: read-only helper loop with its own model and live trace."""
import json
import threading
import time

import agents
import db
import llm
import tools

MAX_STEPS = 6


def _emit_tool(emit, kind, payload):
    try:
        emit(kind, payload)
    except Exception:
        pass


def run(target, task, context, project, chat_id, system, emit, stop,
        parent_message_id=0, timeout=180):
    """Run one subagent and return its final text. Never raises into the main loop."""
    run_id = db.uid("sub_")
    model = target.get("model") or ""
    try:
        provider = llm.get_provider(target.get("provider") or db.setting("default_provider", "deepseek"))
        model = model or provider["model_default"]
    except Exception as exc:
        return f"[субагент {target.get('name')}: провайдер недоступен: {exc}]"
    db.run("INSERT INTO subagent_runs(id,chat_id,message_id,agent_id,name,model,task,result,status,usage,"
           "created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
           (run_id, chat_id, parent_message_id, target["id"], target.get("name", ""), model,
            task[:4000], "", "running", "{}", db.now()))
    _emit_tool(emit, "subagent_start", {"id": run_id, "agent_id": target["id"],
                                        "name": target.get("name"), "emoji": target.get("emoji"),
                                        "model": model, "task": task[:800]})
    messages = [{"role": "system", "content": system},
                {"role": "user", "content": (context + "\n\n" if context else "") + task}]
    # subagents are read-only unless the setting explicitly allows write
    allow_write = (db.setting("subagents_write", "0") == "1" and project.get("full_access")
                   and target.get("full_access"))
    safe = {**target, "can_delegate": 0, "is_main": 0, "is_subagent": 0 if allow_write else 1,
            "full_access": 1 if allow_write else 0}
    schemas = tools._tool_defs(project, safe)
    started = time.time()
    text_parts = []
    try:
        for step in range(MAX_STEPS):
            if stop() or time.time() - started > timeout:
                raise TimeoutError("субагент остановлен по таймауту")
            current = []
            resp = llm.stream(provider, model, messages, schemas,
                              on_delta=lambda kind, piece: (
                                  current.append(piece) if kind == "text" else None,
                                  _emit_tool(emit, "subagent_delta",
                                             {"id": run_id, "kind": kind, "text": piece})),
                              temperature=target.get("temperature"), chat_id=chat_id,
                              should_stop=stop, timeout=min(90, timeout))
            if resp.get("tool_calls"):
                calls = resp["tool_calls"]
                messages.append({"role": "assistant", "content": resp["text"] or None,
                                 "tool_calls": calls})
                for call in calls:
                    if stop():
                        break
                    name = call["function"]["name"]
                    raw = call["function"]["arguments"] or "{}"
                    try:
                        args = json.loads(raw)
                        args = json.loads(args) if isinstance(args, str) else args
                    except Exception:
                        args = {}
                    if not isinstance(args, dict):
                        args = {}
                    _emit_tool(emit, "subagent_tool_start",
                               {"id": run_id, "name": name, "args": raw[:300]})
                    if name in ("fs_write", "shell") and not allow_write:
                        result = "запрещено: субагент работает только на чтение"
                    else:
                        result = tools.call(name, args, project, chat_id)
                    messages.append({"role": "tool", "tool_call_id": call["id"],
                                     "name": name, "content": result})
                    _emit_tool(emit, "subagent_tool_result",
                               {"id": run_id, "name": name, "result": result[:1200]})
                continue
            text_parts.append(resp.get("text") or "")
            break
        text = "".join(text_parts).strip() or "(субагент не дал текстового ответа)"
        db.run("UPDATE subagent_runs SET result=?, status='done', usage=?, finished_at=? WHERE id=?",
               (text[:20000], json.dumps(resp.get("usage") or {}), db.now(), run_id))
        _emit_tool(emit, "subagent_done", {"id": run_id, "text": text,
                                           "usage": resp.get("usage") or {}})
        return text
    except Exception as exc:
        text = f"[субагент {target.get('name')}: {type(exc).__name__}: {exc}]"
        db.run("UPDATE subagent_runs SET result=?, status='error', finished_at=? WHERE id=?",
               (text[:20000], db.now(), run_id))
        _emit_tool(emit, "subagent_done", {"id": run_id, "error": str(exc)})
        return text


def run_many(items, project, chat_id, emit, stop, parent_message_id=0):
    """items: [{target, task, context, system}]. Parallel up to the configured limit."""
    mode = db.setting("subagents_mode", "main")
    limit = max(1, min(8, int(db.setting("subagents_limit", "4") or 4)))
    timeout = int(db.setting("subagents_timeout", "180") or 180)
    if mode == "sequential" or len(items) <= 1:
        return [run(x["target"], x["task"], x.get("context", ""), project, chat_id,
                    x["system"], emit, stop, parent_message_id, timeout) for x in items]
    results = [""] * len(items)

    def work(index, item):
        try:
            results[index] = run(item["target"], item["task"], item.get("context", ""),
                                 project, chat_id, item["system"], emit, stop,
                                 parent_message_id, timeout)
        except Exception as exc:
            results[index] = f"[субагент: {type(exc).__name__}: {exc}]"

    for start in range(0, len(items), limit):
        batch = list(enumerate(items))[start:start + limit]
        threads = [threading.Thread(target=work, args=(index, item), daemon=True)
                   for index, item in batch]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    return results
