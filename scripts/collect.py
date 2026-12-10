#!/usr/bin/env python3
"""lark-req-to-dev 的确定性部分（不调用模型）。

用法：
  collect.py collect                     拉取新消息，写入 queue/ 事件文件
  collect.py ack <事件文件>               事件处理成功：标记消息已读、删除事件
  collect.py fail <事件文件> <原因>        事件处理失败：计数；超过上限移入 queue/failed 并输出 GAVE_UP
  collect.py ready                        输出状态为 ready_to_implement 的需求编号（每行一个）
  collect.py verify-confirm <R-编号>       校验 confirmation 是 owner 在机器人私聊里发的且授权开发
  collect.py set-status <R-编号> <状态> [原因]
  collect.py worktree-save <R-编号> <仓库>  记录该需求开发后留下的未提交改动
  collect.py worktree-ok <R-编号> <仓库>    工作区干净或只有该需求留下的改动时返回 0
  collect.py projects                     列出本机项目（名称、路径、流程，制表符分隔）
  collect.py allow                        重新解析并显示白名单
  collect.py send <open_id|群 chat_id> <文件> <幂等键>  机器人发消息（只能发给白名单内的人和群；模型唯一的发消息方式）
  collect.py get <R-编号> <字段>           输出需求 state.json 的某个顶层字段
  collect.py owner-chat [<chat_id>]       读取 / 写入全局 owner_chat_id
"""
import datetime as dt
import json
import os
import pathlib
import subprocess
import sys

SKILL = pathlib.Path(__file__).resolve().parent.parent
CFG = json.loads((SKILL / "config.json").read_text(encoding="utf-8"))
STATE_DIR = pathlib.Path(os.path.expanduser(CFG["state_dir"]))
GSTATE = STATE_DIR / "state.json"
QUEUE = STATE_DIR / "queue"
FAILED = QUEUE / "failed"
REQS = STATE_DIR / "reqs"
GUARD = STATE_DIR.with_name(STATE_DIR.name + "-guard")  # 白名单数据，放在模型可写目录之外
ME = CFG["owner_open_id"]
TERMINAL = {"done", "dropped"}
SEEN_KEEP_DAYS = 14


def now():
    return dt.datetime.now().astimezone()


def iso(t):
    return t.isoformat(timespec="seconds")


def read_json(path, default=None):
    try:
        return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def write_json(path, data):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def lark(*args, stdin=None):
    p = subprocess.run(["lark-cli", *args], capture_output=True, text=True, timeout=180, input=stdin)
    try:
        d = json.loads(p.stdout)
    except json.JSONDecodeError:
        raise SystemExit(f"lark-cli {' '.join(args[:2])} 输出不是 JSON：{(p.stderr or p.stdout)[:300]}")
    if not d.get("ok"):
        raise SystemExit(f"lark-cli {' '.join(args[:2])} 失败：{json.dumps(d.get('error'), ensure_ascii=False)[:400]}")
    return d.get("data") or {}


def load_g():
    return read_json(GSTATE, {}) or {}


def reqs(open_only=True):
    out = []
    for f in sorted(REQS.glob("R-*/state.json")):
        r = read_json(f, {})
        if r and (not open_only or r.get("status") not in TERMINAL):
            out.append(r)
    return out


def req_path(rid):
    return REQS / rid / "state.json"


def projects():
    out, seen = [], set()

    def add(name, path):
        path = os.path.realpath(os.path.expanduser(path))
        try:
            if path in seen or ".git" not in os.listdir(path) or not os.path.isdir(path + "/.git"):
                return
        except OSError:  # 不存在，或 macOS 不允许后台任务读取
            return
        if any(p["name"] == name for p in out):
            name = os.path.basename(os.path.dirname(path)) + "/" + name
        seen.add(path)
        own = any(os.path.exists(path + d + "/skills/dev/SKILL.md") for d in ("/.agents", "/.claude"))
        flow = "仓库 dev" if own else "全局 dev"
        out.append({"name": name, "path": path, "flow": flow})

    for p in CFG.get("projects", []):
        add(p["name"], p["path"])
    for r in CFG.get("project_roots", []):
        r = pathlib.Path(os.path.expanduser(r))
        for g in sorted([*r.glob("*/.git"), *r.glob("*/*/.git")]):
            add(g.parent.name, str(g.parent))
    return out


def norm(name):  # 比较名字时忽略空格和中英文逗号的区别
    return "".join((name or "").split()).replace("，", ",")


def allow(refresh=False):
    """把 config.allow（人名 / 群:群名 / open_id / chat_id / all）解析成 ID。owner 始终允许。"""
    entries = CFG.get("allow", [])
    entries = [entries] if isinstance(entries, str) else entries
    if "all" in entries:
        return {"all": True, "people": [], "groups": [], "problems": []}
    f = GUARD / "allow.json"
    c = read_json(f)
    if c and not refresh and c["entries"] == entries and (
            not c["problems"] or now().timestamp() - f.stat().st_mtime < 600):
        return c
    c = {"all": False, "entries": entries, "people": [], "groups": [], "problems": []}
    names = []
    for e in entries:
        if e in (ME, CFG["owner_name"]):
            continue
        (c["people"] if e.startswith("ou_") else c["groups"] if e.startswith("oc_") else names).append(e)
    chats = (lark("im", "+chat-list", "--as", "user", "--types", "p2p,group", "--page-size", "100",
                  "--page-all", "--page-limit", "50").get("chats") or []) if names else []
    for n in names:
        is_group = n.startswith(("群:", "群："))  # 直接写名字只代表人，避免和同名群混淆
        name = n[2:].strip() if is_group else n
        same = [x for x in chats if norm(x.get("name")) == norm(name)]
        hit = [x for x in same if is_group != bool(x.get("p2p_target_id"))]
        if len(hit) != 1:
            c["problems"].append(f"「{n}」" + (f"是群名，要加这个群请写成「群:{n}」" if same and not hit and not is_group
                                               else "找不到（需与飞书显示的名称完全一致，且你们有过会话）" if not hit
                                               else f"有 {len(hit)} 个同名，请改填 open_id 或 chat_id"))
        elif hit[0].get("p2p_target_id"):
            c["people"].append(hit[0]["p2p_target_id"])
        else:
            c["groups"].append(hit[0]["chat_id"])
    write_json(f, c)
    return c


def can_contact(oid):
    a = allow()
    if oid.startswith("oc_"):  # 群：在白名单里，或 24 小时内有允许的人在群里 @过机器人
        t = read_json(GUARD / "reply_groups.json", {}).get(oid)
        return a["all"] or oid in a["groups"] or bool(t and now() - dt.datetime.fromisoformat(t) < dt.timedelta(days=1))
    if a["all"] or oid == ME or oid in a["people"]:
        return True
    via = read_json(GUARD / "via_group.json", {})  # 在白名单群里 @过我的人
    return any(c in a["groups"] for c in via.get(oid, []))


def slim(m):
    s = m.get("sender") or {}
    return {
        "message_id": m.get("message_id"),
        "create_time": m.get("create_time"),
        "sender": {"id": s.get("id"), "name": s.get("name"), "type": s.get("sender_type")},
        "msg_type": m.get("msg_type"),
        "content": m.get("content"),
        "link": m.get("message_app_link"),
    }


def queued_ids():
    ids = set()
    for f in QUEUE.glob("*.json"):
        for m in (read_json(f, {}) or {}).get("messages", []):
            ids.add(m.get("message_id"))
    return ids


def search(start, chat_type, extra=()):
    data = lark("im", "+messages-search", "--as", "user", "--chat-type", chat_type,
                "--exclude-sender-type", "bot", "--start", start, "--page-size", "50",
                "--page-all", "--page-limit", "5", "--no-reactions", *extra)
    return data.get("messages") or []


def chat_messages(chat_id, start, as_):
    data = lark("im", "+chat-messages-list", "--as", as_, "--chat-id", chat_id, "--start", start,
                "--order", "asc", "--page-all", "--page-limit", "5", "--no-reactions")
    return data.get("messages") or []


def at_bot_events(start, t, al, owner_chat, fresh, via, by_source):
    """机器人所在的群里 @机器人 的消息。用户身份读取（机器人身份没有读群消息的权限）。"""
    f = GUARD / "at_bot.json"
    c = read_json(f)
    if not c:  # 首次运行：记下机器人的 open_id，只处理从现在开始的消息
        chats = lark("im", "+chat-list", "--as", "user", "--types", "p2p", "--page-size", "100",
                     "--page-all", "--page-limit", "50").get("chats") or []
        bot = next((x.get("p2p_target_id") for x in chats if x.get("chat_id") == owner_chat), None)
        if bot:
            write_json(f, {"bot": bot, "since": iso(t)})
        return []
    out, replies = {}, read_json(GUARD / "reply_groups.json", {})
    for g in lark("im", "+chat-list", "--as", "bot", "--page-size", "100", "--page-all", "--page-limit", "5").get("chats") or []:
        cid = g["chat_id"]
        try:
            ms = chat_messages(cid, max(start, c["since"]), "user")
        except SystemExit as e:
            print(f"读取群消息失败（{cid}）：{e}")
            continue
        for m in ms:
            s = m.get("sender") or {}
            if not fresh(m) or s.get("sender_type") != "user" or c["bot"] not in [x.get("id") for x in m.get("mentions") or []]:
                continue
            if not (al["all"] or cid in al["groups"] or s["id"] == ME or s["id"] in al["people"]):
                continue
            if cid in al["groups"] and cid not in via.setdefault(s["id"], []):
                via[s["id"]].append(cid)
            replies[cid] = iso(t)
            out.setdefault((cid, s["id"]), []).append(m)
    write_json(GUARD / "reply_groups.json", replies)
    write_json(GUARD / "via_group.json", via)
    return [("group_at_bot", cid, "group", by_source.get((cid, sid)), ms) for (cid, sid), ms in out.items()]


def cmd_collect():
    QUEUE.mkdir(parents=True, exist_ok=True)
    g = load_g()
    t = now()
    if not g.get("last_poll"):
        g["last_poll"] = iso(t)
        write_json(GSTATE, g)
        print("首次运行：从现在开始监听，不处理历史消息")
        return
    start = iso(dt.datetime.fromisoformat(g["last_poll"]) - dt.timedelta(minutes=CFG.get("lookback_minutes", 10)))
    seen = g.setdefault("seen", {})
    skip = set(seen) | queued_ids()
    owner_chat = g.get("owner_chat_id")
    open_reqs = reqs()
    by_source = {(r["source"]["chat_id"], (r.get("requester") or {}).get("open_id")): r["id"]
                 for r in open_reqs if (r.get("source") or {}).get("chat_id")}
    al = allow()
    events = []  # (kind, chat_id, chat_type, req_id, [msgs])

    def fresh(m):
        return m.get("message_id") not in skip and not m.get("deleted")

    # A. 白名单内的同事私聊我 / 白名单群里 @我（用户身份）；名单里没有对应的人或群时根本不读取
    sources = []
    if al["all"] or al["people"]:
        sources.append(("p2p", ()))
    if al["all"] or al["groups"]:
        sources.append(("group", ("--is-at-me",)))
    via = read_json(GUARD / "via_group.json", {})
    for chat_type, extra in sources:
        grouped = {}
        for m in search(start, chat_type, extra):
            s = m.get("sender") or {}
            if not fresh(m) or s.get("id") == ME or s.get("sender_type") != "user" or m.get("chat_id") == owner_chat:
                continue
            if not al["all"] and (s.get("id") not in al["people"] if chat_type == "p2p" else m["chat_id"] not in al["groups"]):
                continue
            if chat_type == "group" and m["chat_id"] not in via.setdefault(s["id"], []):
                via[s["id"]].append(m["chat_id"])
            grouped.setdefault((m["chat_id"], s["id"]), []).append(m)
        for (chat_id, sid), ms in grouped.items():
            ms.sort(key=lambda x: (x.get("create_time") or "", x.get("message_id")))
            events.append(("inbound", chat_id, chat_type, by_source.get((chat_id, sid)), ms))
    write_json(GUARD / "via_group.json", via)

    # B. 同事回复机器人的追问（机器人身份）
    for r in open_reqs:
        for sh in r.get("stakeholders") or []:
            cid = sh.get("chat_id")
            if not cid or cid == owner_chat or not can_contact(sh.get("open_id")):
                continue
            if cid == (r.get("source") or {}).get("chat_id"):  # 群里的回复由 D 收取
                continue
            ms = [m for m in chat_messages(cid, start, "bot")
                  if fresh(m) and (m.get("sender") or {}).get("sender_type") == "user"
                  and (m.get("sender") or {}).get("id") != ME]
            if ms:
                events.append(("clarify_reply", cid, "p2p", r["id"], ms))

    # C. 我在机器人私聊里的回复（用户身份读取）
    if owner_chat:
        ms = [m for m in chat_messages(owner_chat, start, "user")
              if fresh(m) and (m.get("sender") or {}).get("id") == ME]
        if ms:
            events.append(("owner_reply", owner_chat, "p2p", None, ms))

    # D. 群里 @机器人
    if owner_chat:
        taken = {m["message_id"] for e in events for m in e[4]}
        events += at_bot_events(start, t, al, owner_chat, lambda m: fresh(m) and m["message_id"] not in taken, via, by_source)

    stamp = t.strftime("%Y%m%dT%H%M%S")
    for i, (kind, chat_id, chat_type, rid, ms) in enumerate(events, 1):
        partner = next(((m.get("sender") or {}) for m in ms), {})
        write_json(QUEUE / f"{stamp}-{i:02d}.json", {
            "id": f"{stamp}-{i:02d}", "kind": kind, "req_id": rid, "chat_id": chat_id,
            "chat_type": chat_type,
            "partner": {"open_id": partner.get("id"), "name": partner.get("name")},
            "messages": [slim(m) for m in ms], "attempts": 0,
        })
    g["last_poll"] = iso(t)
    write_json(GSTATE, g)
    print(f"新事件 {len(events)} 个")
    if al["problems"]:
        print("白名单有问题：" + "；".join(al["problems"]))


def mark_seen(ev):
    g = load_g()
    seen = g.setdefault("seen", {})
    t = now()
    for m in ev.get("messages", []):
        seen[m["message_id"]] = iso(t)
    cutoff = t - dt.timedelta(days=SEEN_KEEP_DAYS)
    g["seen"] = {k: v for k, v in seen.items() if dt.datetime.fromisoformat(v) >= cutoff}
    write_json(GSTATE, g)


def cmd_ack(path):
    ev = read_json(path)
    if ev is None:
        return
    mark_seen(ev)
    pathlib.Path(path).unlink(missing_ok=True)


def cmd_fail(path, reason):
    ev = read_json(path)
    if ev is None:
        return
    ev["attempts"] = ev.get("attempts", 0) + 1
    ev["last_error"] = reason
    if ev["attempts"] >= CFG.get("max_attempts", 3):
        FAILED.mkdir(parents=True, exist_ok=True)
        write_json(FAILED / pathlib.Path(path).name, ev)
        pathlib.Path(path).unlink(missing_ok=True)
        mark_seen(ev)
        print("GAVE_UP")
    else:
        write_json(path, ev)
        print(f"RETRY {ev['attempts']}")


def cmd_ready():
    for r in reqs():
        if r.get("status") == "ready_to_implement":
            print(r["id"])


def cmd_verify_confirm(rid):
    r = read_json(req_path(rid))
    c = (r or {}).get("confirmation") or {}
    if not c.get("message_id") or not c.get("implement"):
        raise SystemExit("没有授权开发的确认记录")
    owner_chat = load_g().get("owner_chat_id")
    msgs = lark("im", "+messages-mget", "--as", "user", "--message-ids", c["message_id"], "--no-reactions").get("messages") or []
    m = msgs[0] if msgs else {}
    if (m.get("sender") or {}).get("id") != ME or m.get("chat_id") != owner_chat:
        raise SystemExit("确认消息不是 owner 在机器人私聊里发的")
    print("OK")


def cmd_set_status(rid, status, reason=""):
    p = req_path(rid)
    r = read_json(p)
    if r is None:
        raise SystemExit(f"找不到需求 {rid}")
    t = iso(now())
    r["status"] = status
    r["updated_at"] = t
    if status == "blocked":
        r["blocked_reason"] = reason
    r.setdefault("history", []).append({"time": t, "event": status, "note": f"poll.sh: {reason}".strip()})
    write_json(p, r)


def cmd_projects():
    for p in projects():
        print(p["name"], p["path"], p["flow"], sep="\t")


def cmd_allow():
    a = allow(refresh=True)
    print("所有人和所有群" if a["all"] else f"我 + {len(a['people'])} 人 + {len(a['groups'])} 个群")
    if a["problems"]:
        raise SystemExit("；".join(a["problems"]))


def cmd_send(oid, path, key):
    if not can_contact(oid):
        raise SystemExit("拒绝发送：对方不在白名单（config.allow）。不要换方式联系对方，改为私聊 owner 说明。")
    p = pathlib.Path(path).resolve()
    if STATE_DIR.resolve() not in p.parents:
        raise SystemExit("拒绝发送：消息文件必须在状态目录内")
    d = lark("im", "+messages-send", "--as", "bot", "--chat-id" if oid.startswith("oc_") else "--user-id", oid, "--markdown", "-",
             "--idempotency-key", key, stdin=p.read_text(encoding="utf-8"))
    mid, cid = d.get("message_id"), d.get("chat_id")
    if mid and not cid:
        ms = lark("im", "+messages-mget", "--as", "bot", "--message-ids", mid, "--no-reactions").get("messages") or [{}]
        cid = ms[0].get("chat_id")
    print(json.dumps({"message_id": mid, "chat_id": cid}))


def git(repo, *args):
    p = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=120)
    if p.returncode:
        raise SystemExit(f"git {args[0]} 失败：{p.stderr.strip()[:200]}")
    return p.stdout


def worktree(repo):
    out = git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames")
    return {"head": git(repo, "rev-parse", "HEAD").strip(), "paths": sorted(x[3:] for x in out.split("\0") if x)}


def cmd_worktree_save(rid, repo):
    write_json(REQS / rid / "worktree.json", {"repo": repo, **worktree(repo)})


def cmd_worktree_ok(rid, repo):
    cur = worktree(repo)
    if not cur["paths"]:
        return
    old = read_json(REQS / rid / "worktree.json", {})
    # HEAD 变了说明之前的改动可能已提交，剩下的改动不能再算作该需求的
    own = set(old["paths"]) if old.get("repo") == repo and old.get("head") == cur["head"] else set()
    other = [p for p in cur["paths"] if p not in own]
    if other:
        raise SystemExit("、".join(other[:5]) + (f" 等 {len(other)} 个文件" if len(other) > 5 else ""))


def cmd_get(rid, field):
    v = (read_json(req_path(rid)) or {}).get(field)
    print(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False))


def cmd_owner_chat(chat_id=None):
    g = load_g()
    if chat_id:
        g["owner_chat_id"] = chat_id
        write_json(GSTATE, g)
    print(g.get("owner_chat_id") or "")


if __name__ == "__main__":
    a = sys.argv[1:]
    cmds = {
        "collect": cmd_collect, "ack": cmd_ack, "fail": cmd_fail, "ready": cmd_ready,
        "verify-confirm": cmd_verify_confirm, "set-status": cmd_set_status,
        "worktree-save": cmd_worktree_save, "worktree-ok": cmd_worktree_ok,
        "projects": cmd_projects, "allow": cmd_allow, "send": cmd_send,
        "get": cmd_get, "owner-chat": cmd_owner_chat,
    }
    if not a or a[0] not in cmds:
        print(__doc__)
        sys.exit(2)
    cmds[a[0]](*a[1:])
