# 状态、目录与事件文件

## 目录约定

`<state_dir>` 来自 `config.json.state_dir`（默认 `~/.lark-req-to-dev`）。

```
<state_dir>/
├── state.json              # 全局状态：由脚本维护，模型只读
├── queue/                  # 待处理事件（脚本写入；处理成功后脚本删除）
│   └── failed/             # 重试超过上限的事件
├── logs/                   # 每次运行的日志
└── reqs/<R-编号>/           # 每个需求一个目录（模型维护）
    ├── state.json          # 需求状态（见下）
    ├── worktree.json      # 上次开发留下的未提交改动（脚本维护，模型不要改）
    ├── context.md          # 同事原始需求原文、聊天上下文、追问问答记录（只追加）
    ├── requirement.md      # 需求分析文档的本地源稿
    └── work/               # 文档草稿、下载的附件等临时文件
```

需求编号：`R-<YYYYMMDD>-<两位序号>`，序号按当天已有目录数 +1。

## 全局 `state.json`（只读）

```json
{
  "owner_chat_id": "oc_...",   // 机器人与我的私聊会话，setup.sh 写入
  "last_poll": "2026-12-04T15:00:00+08:00",
  "seen": { "om_xxx": "2026-12-04T15:00:00+08:00" }
}
```

## 需求 `reqs/<R-编号>/state.json`

```json
{
  "id": "R-20261204-01",
  "status": "clarifying",
  "project": "tripo-studio",
  "title": "一句话需求标题",
  "requester": { "open_id": "ou_...", "name": "周某" },
  "source": {
    "chat_id": "oc_...",            // 同事与我的私聊（或群）会话
    "chat_type": "p2p",
    "message_ids": ["om_..."]       // 构成需求的原始消息
  },
  "stakeholders": [                 // 机器人私聊过的人（含提需求的同事）
    { "open_id": "ou_...", "name": "周某", "chat_id": "oc_...", "reason": "需求提出人" }
  ],
  "task_dir": "<repo>/.scratch/tasks/R-20261204-01-xxx",
  "docs": { "requirement": "https://...", "tech": "https://..." },
  "design_version": "design.md v1",
  "confirmation": null,             // 见下
  "blocked_reason": null,
  "history": [ { "time": "...", "event": "created", "note": "..." } ],
  "updated_at": "..."
}
```

`confirmation`（只有我真的在机器人私聊里确认过才能写）：

```json
{ "message_id": "om_...", "text": "确认 R-20261204-01", "time": "...",
  "design_version": "design.md v1", "implement": true }
```

`stakeholders[].chat_id` 取自 `collect.py send` 返回 JSON 的 `chat_id`；返回里没有时，用
`lark-cli im +messages-mget --as bot --message-ids <返回的 message_id>` 查出。**脚本靠这个字段去拉同事的回复，漏写就收不到回复。**

## 状态机

| 状态 | 含义 | 谁推进 |
|---|---|---|
| `clarifying` | 已向同事追问，等回复 | clarify_reply 事件 |
| `designing` | 正在出方案 / 写文档（运行中的瞬时状态） | 同一次运行 |
| `awaiting_confirm` | 文档已发给我，等确认 | owner_reply |
| `ready_to_implement` | 我已确认并授权开发，等 poll.sh 调起 | poll.sh |
| `implementing` | 开发中（poll.sh 调起时写入） | 开发运行 |
| `awaiting_acceptance` | 已通知我验收 | owner_reply |
| `blocked` | 需要我处理，`blocked_reason` 写原因 | owner_reply（「继续」） |
| `done` / `dropped` | 结束 | — |

每次改状态：更新 `status`、`updated_at`，并在 `history` 追加一条。

## 事件文件

`<state_dir>/queue/<时间>-<序号>.json`，由 `scripts/collect.py` 生成：

```json
{
  "id": "20261204T150000-01",
  "kind": "inbound | clarify_reply | owner_reply | group_at_bot",
  "req_id": "R-... 或 null",
  "chat_id": "oc_...",
  "chat_type": "p2p | group",
  "partner": { "open_id": "ou_...", "name": "..." },
  "messages": [
    { "message_id": "om_...", "create_time": "2026-12-04 15:00",
      "sender": { "id": "ou_...", "name": "..." }, "msg_type": "text",
      "content": "...", "link": "https://applink..." }
  ],
  "attempts": 0
}
```

事件文件由脚本在运行成功后删除，模型不要改动或删除它。
