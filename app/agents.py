"""Per-project agents: CRUD, main 'стик', proposals, delegation targets."""
import json

import db

FIELDS = ("name", "emoji", "system_prompt", "provider", "model", "temperature",
          "tools", "full_access", "can_delegate", "can_be_delegated")
BOOL_FIELDS = {"full_access", "can_delegate", "can_be_delegated"}


def _now():
    return db.now()


def _tools(raw):
    try:
        value = json.loads(raw or "[]")
        return value if isinstance(value, list) else ["*"]
    except Exception:
        return ["*"]


def public(row):
    if not row:
        return None
    out = dict(row)
    out["tools"] = _tools(out.get("tools"))
    out["is_main"] = int(out.get("is_main") or 0)
    out["is_builtin"] = int(out.get("is_builtin") or 0)
    out["full_access"] = int(out.get("full_access") or 0)
    out["can_delegate"] = int(out.get("can_delegate") or 0)
    out["can_be_delegated"] = int(out.get("can_be_delegated") or 0)
    return out


def ensure_main(project_id):
    main = main_agent(project_id)
    if main:
        return main
    aid = "a_stik_" + project_id[2:]
    db.run("INSERT INTO agents(id,project_id,name,emoji,system_prompt,provider,model,temperature,"
           "tools,full_access,can_delegate,can_be_delegated,is_main,is_builtin,sort,created_at,updated_at)"
           " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
           (aid, project_id, "стик", "✦", "", "", "", 0.4, '["*"]', 1, 1, 0, 1, 1, 0,
            _now(), _now()))
    return get(aid)


def all_agents(project_id):
    return [public(r) for r in db.q(
        "SELECT * FROM agents WHERE project_id=? ORDER BY is_main DESC, sort, name",
        (project_id,))]


def get(agent_id):
    return public(db.one("SELECT * FROM agents WHERE id=?", (agent_id,)))


def main_agent(project_id):
    return public(db.one("SELECT * FROM agents WHERE project_id=? AND is_main=1", (project_id,)))


def resolve(chat):
    """Agent for a chat; missing/deleted agent falls back to the project's стик."""
    agent = get((chat or {}).get("agent_id") or "")
    if agent and agent["project_id"] == (chat or {}).get("project_id"):
        return agent
    return main_agent((chat or {}).get("project_id") or "")


def clean(data, base=None):
    """Validate a create/update payload. Unknown keys are ignored."""
    out = {}
    for key in FIELDS:
        if key not in data:
            continue
        value = data[key]
        if key in BOOL_FIELDS:
            value = 1 if value in (1, True, "1", "true", "on") else 0
        elif key == "temperature":
            try:
                value = max(0.0, min(2.0, float(value)))
            except (TypeError, ValueError):
                value = 0.4
        elif key == "tools":
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except Exception:
                    value = [x.strip() for x in value.split(",") if x.strip()]
            if not isinstance(value, list):
                value = ["*"]
            value = json.dumps([str(x) for x in value], ensure_ascii=False)
        elif key in ("name", "emoji", "system_prompt", "provider", "model"):
            value = str(value or "").strip()
        out[key] = value
    if "name" in out and not out["name"]:
        out["name"] = (base or {}).get("name") or "агент"
    return out


def create(project_id, data):
    values = clean(data)
    aid = db.uid("a_")
    row = {
        "id": aid, "project_id": project_id, "name": values.get("name") or "агент",
        "emoji": values.get("emoji") or "🤖", "system_prompt": values.get("system_prompt", ""),
        "provider": values.get("provider", ""), "model": values.get("model", ""),
        "temperature": values.get("temperature", 0.4), "tools": values.get("tools", '["*"]'),
        "full_access": values.get("full_access", 0),
        "can_delegate": values.get("can_delegate", 0),
        "can_be_delegated": values.get("can_be_delegated", 1),
        "is_main": 0, "is_builtin": 0, "sort": 50,
        "created_at": _now(), "updated_at": _now(),
    }
    db.run("INSERT INTO agents(id,project_id,name,emoji,system_prompt,provider,model,temperature,"
           "tools,full_access,can_delegate,can_be_delegated,is_main,is_builtin,sort,created_at,updated_at)"
           " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
           tuple(row[k] for k in ("id", "project_id", "name", "emoji", "system_prompt", "provider",
                                  "model", "temperature", "tools", "full_access", "can_delegate",
                                  "can_be_delegated", "is_main", "is_builtin", "sort",
                                  "created_at", "updated_at")))
    return get(aid)


def update(agent_id, data):
    agent = get(agent_id)
    if not agent:
        return None
    values = clean(data, agent)
    if agent["is_main"]:
        # main can be edited, but never turned into a normal/delegated agent
        values.pop("is_main", None)
        values["can_be_delegated"] = 0
    if not values:
        return agent
    values["updated_at"] = _now()
    sets = ", ".join(f"{k}=?" for k in values)
    db.run(f"UPDATE agents SET {sets} WHERE id=?", tuple(values.values()) + (agent_id,))
    return get(agent_id)


def remove(agent_id):
    agent = get(agent_id)
    if not agent:
        return {"ok": True}
    if agent["is_main"] or agent["is_builtin"]:
        return {"error": "главного агента удалить нельзя"}
    main = main_agent(agent["project_id"])
    db.run("UPDATE chats SET agent_id=? WHERE agent_id=?", ((main or {}).get("id", ""), agent_id))
    db.run("UPDATE agents SET can_be_delegated=0 WHERE id=?", (agent_id,))
    db.run("DELETE FROM agents WHERE id=?", (agent_id,))
    return {"ok": True}


def targets(project_id, exclude_id=""):
    return [a for a in all_agents(project_id)
            if a["can_be_delegated"] and a["id"] != exclude_id]


# ---------- proposals ----------

def proposal_public(row):
    if not row:
        return None
    out = dict(row)
    try:
        out["payload"] = json.loads(out.get("payload") or "{}")
    except Exception:
        out["payload"] = {}
    return out


def propose(project_id, chat_id, action, payload, agent_id=""):
    pid = db.uid("apr_")
    db.run("INSERT INTO agent_proposals(id,project_id,chat_id,agent_id,action,payload,status,created_at)"
           " VALUES(?,?,?,?,?,?,?,?)",
           (pid, project_id, chat_id, agent_id, action, json.dumps(payload, ensure_ascii=False),
            "new", _now()))
    return proposal_public(db.one("SELECT * FROM agent_proposals WHERE id=?", (pid,)))


def proposals(project_id, status="new"):
    rows = db.q("SELECT * FROM agent_proposals WHERE project_id=? AND status=? ORDER BY created_at DESC",
                (project_id, status))
    return [proposal_public(r) for r in rows]


def get_proposal(prop_id):
    return proposal_public(db.one("SELECT * FROM agent_proposals WHERE id=?", (prop_id,)))


def edit_proposal(prop_id, payload):
    prop = get_proposal(prop_id)
    if not prop or prop["status"] != "new":
        return None
    merged = {**(prop.get("payload") or {}), **(payload or {})}
    db.run("UPDATE agent_proposals SET payload=? WHERE id=?",
           (json.dumps(merged, ensure_ascii=False), prop_id))
    return get_proposal(prop_id)


def accept_proposal(prop_id):
    prop = get_proposal(prop_id)
    if not prop or prop["status"] != "new":
        return {"error": "черновик уже обработан"}
    payload = prop.get("payload") or {}
    if prop["action"] == "update" and prop.get("agent_id"):
        agent = update(prop["agent_id"], payload)
    else:
        agent = create(prop["project_id"], payload)
    db.run("UPDATE agent_proposals SET status='accepted' WHERE id=?", (prop_id,))
    return {"ok": True, "agent": agent}


def reject_proposal(prop_id):
    db.run("UPDATE agent_proposals SET status='rejected' WHERE id=?", (prop_id,))
    return {"ok": True}
