#!/bin/bash
# lark-req-to-dev 定时入口：launchd 每 2 分钟调用一次（见 setup.sh --install）。
#   1. collect.py 拉取新消息 → queue/ 事件文件（不调模型）
#   2. 逐个事件调 claude -p（前台权限：只读代码 + 机器人发消息 + 写飞书文档 + 写状态目录 / 仓库 .scratch）
#   3. 对 ready_to_implement 的需求：校验确认消息 + 工作区干净 → 调 claude -p（开发权限）
# 手动：DRY=1 poll.sh 只采集不调模型。
set -u
SKILL="$(cd "$(dirname "$0")/.." && pwd -P)"
COLLECT="$SKILL/scripts/collect.py"
export PATH="$HOME/.local/bin:$HOME/.local/share/nvm/versions/node/v24.22.0/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

cfg() {  # cfg <点分路径>，字符串自动展开 ~
  python3 - "$SKILL/config.json" "$1" <<'PY'
import json, os, sys
v = json.load(open(sys.argv[1], encoding="utf-8"))
for k in sys.argv[2].split("."):
    v = v[int(k)] if k.isdigit() else v[k]
print(os.path.expanduser(v) if isinstance(v, str) else json.dumps(v, ensure_ascii=False))
PY
}
project_path() {  # project_path <项目名>
  python3 "$COLLECT" projects | awk -F'\t' -v n="$1" '$1==n{print $2}'
}

STATE="$(cfg state_dir)"
ME="$(cfg owner_open_id)"
CLAUDE="$(cfg claude.bin)"
MODEL="$(cfg claude.model)"
FRONT_TIMEOUT="$(cfg claude.front_timeout_sec)"
DEV_TIMEOUT="$(cfg claude.dev_timeout_sec)"
mkdir -p "$STATE/queue" "$STATE/logs" "$STATE/reqs" "$STATE/runs"
LOG="$STATE/logs/$(date +%F).log"
log() { echo "$(date '+%F %T') $*" >>"$LOG"; }

# ---------- 互斥锁：同一时间只跑一个 poll ----------
LOCK="$STATE/run.lock"
if ! mkdir "$LOCK" 2>/dev/null; then
  OLD=$(cat "$LOCK/pid" 2>/dev/null)
  if [ -n "$OLD" ] && kill -0 "$OLD" 2>/dev/null; then exit 0; fi
  rm -rf "$LOCK"; mkdir "$LOCK" 2>/dev/null || exit 0
fi
echo $$ >"$LOCK/pid"
trap 'rm -rf "$LOCK"' EXIT
caffeinate -i -w $$ &

push() {  # push <markdown>：机器人私聊 owner；失败回退 macOS 通知
  if lark-cli im +messages-send --as bot --user-id "$ME" --markdown "$1" \
       --idempotency-key "lrd-$(date +%s)-$RANDOM" >>"$LOG" 2>&1; then :
  else
    log "feishu push failed"
    osascript -e "display notification \"飞书推送失败，详见 $LOG\" with title \"需求助手\"" >/dev/null 2>&1 || true
  fi
}
alert_once() {  # 同一原因每天只提醒一次，避免每 2 分钟刷屏
  local key; key="$STATE/runs/alert.$(date +%F).$(printf '%s' "$1" | shasum | cut -c1-12)"
  [ -e "$key" ] && return 0
  touch "$key"; push "**【需求助手异常】** $1"$'\n\n'"日志：\`$LOG\`"
}

# ---------- 预检 ----------
[ -x "$CLAUDE" ] || { log "缺少 claude：$CLAUDE"; alert_once "缺少 claude CLI（${CLAUDE}）"; exit 1; }
AUTH=$(lark-cli auth status 2>/dev/null | python3 -c '
import json,sys
d=json.load(sys.stdin)["identities"]
# needs_refresh：下一次用户身份调用会自动刷新，不算失败
bad=[k for k in ("user","bot") if d.get(k,{}).get("status") not in ("ready","needs_refresh")]
print(",".join(bad))' 2>/dev/null) || AUTH="unknown"
[ -z "$AUTH" ] || { log "lark-cli 身份不可用：$AUTH"; alert_once "lark-cli 身份不可用（${AUTH}），请运行 lark-cli auth login"; exit 1; }
PROXY=$(python3 -c "import json;print(json.load(open('$SKILL/config.json'))['claude'].get('proxy_check',''))")
if [ -n "$PROXY" ] && ! curl -s -o /dev/null --max-time 5 "$PROXY"; then
  log "模型代理不可用：$PROXY"; alert_once "模型代理 $PROXY 不可用"; exit 1
fi

# ---------- 1. 采集 ----------
if ! OUT=$(python3 "$COLLECT" collect 2>&1); then
  log "collect failed: $OUT"; alert_once "消息采集失败：${OUT:0:300}"; exit 1
fi
log "collect: $OUT"
case "$OUT" in *白名单有问题*) alert_once "白名单有问题：${OUT#*白名单有问题：}" ;; esac
[ "${DRY:-0}" = 1 ] && exit 0

# ---------- 本机项目 ----------
PROJECTS="$(python3 "$COLLECT" projects)"
[ -n "$PROJECTS" ] || { log "没有可读的本地项目"; alert_once "读不到任何本地项目。请检查 config.json 的 project_roots，以及“系统设置 → 隐私与安全性 → 文件与文件夹”里是否允许“需求助手”访问桌面"; exit 1; }
REPO_ALLOW=(); REPO_DENY=(); REPO_DIRS=()
while IFS=$'\t' read -r _ R _; do
  REPO_ALLOW+=("Edit(/$R/.scratch/**)" "Write(/$R/.scratch/**)")
  REPO_DENY+=("Edit(/$R/.git/**)" "Write(/$R/.git/**)")
  REPO_DIRS+=("$R")
done <<<"$PROJECTS"

# ---------- 权限白名单 ----------
FRONT_ALLOW=(
  Skill Read Glob Grep Agent TodoWrite
  "Edit(/$STATE/**)" "Write(/$STATE/**)" "${REPO_ALLOW[@]}"
  "Bash(cd:*)" "Bash(ls:*)" "Bash(cat:*)" "Bash(head:*)" "Bash(tail:*)" "Bash(wc:*)" "Bash(jq:*)"
  "Bash(grep:*)" "Bash(date:*)" "Bash(mkdir:*)" "Bash(echo:*)" "Bash(sort:*)"
  "Bash(git status:*)" "Bash(git log:*)" "Bash(git diff:*)" "Bash(git show:*)" "Bash(git rev-parse:*)"
  "Bash(git branch --show-current)" "Bash(git ls-files:*)"
  "Bash(python3 $COLLECT send:*)"
  "Bash(lark-cli im +chat-messages-list:*)" "Bash(lark-cli im +messages-search:*)"
  "Bash(lark-cli im +messages-mget:*)" "Bash(lark-cli im +threads-messages-list:*)"
  "Bash(lark-cli im +messages-resources-download:*)"
  "Bash(lark-cli contact +get-user:*)" "Bash(lark-cli contact +search-user:*)"
  "Bash(lark-cli docs:*)" "Bash(lark-cli whiteboard:*)"
  "Bash(lark-cli skills read:*)" "Bash(lark-cli skills list:*)" "Bash(lark-cli schema:*)"
  "Bash(lark-cli auth status:*)" "Bash(lark-cli * --help)"
)
COMMON_DENY=(
  NotebookEdit WebFetch WebSearch
  "Bash(lark-cli im +messages-send:*)" "Bash(lark-cli im +messages-reply:*)"
  "Bash(lark-cli api:*)" "Bash(lark-cli drive:*)"
  "Bash(lark-cli docs +history-revert:*)" "Bash(lark-cli docs +resource-delete:*)"
  "Bash(git commit:*)" "Bash(git push:*)" "Bash(git checkout:*)" "Bash(git switch:*)" "Bash(git reset:*)"
  "Bash(git stash:*)" "Bash(git restore:*)" "Bash(git clean:*)" "Bash(git worktree:*)" "Bash(git rebase:*)"
  "Bash(git merge:*)" "Bash(gh:*)" "${REPO_DENY[@]}"
)
DEV_ALLOW=(
  "${FRONT_ALLOW[@]}"
  "Bash(pnpm test:unit:*)" "Bash(pnpm lint:*)" "Bash(pnpm typecheck:*)" "Bash(pnpm context:check:*)"
  "Bash(pnpm exec vitest:*)" "Bash(pnpm exec eslint:*)" "Bash(pnpm exec vue-tsc:*)"
  "Bash(npx vitest:*)" "Bash(npx eslint:*)"
  "Bash(go test:*)" "Bash(go vet:*)" "Bash(go build:*)" "Bash(gofmt:*)"
)

SYS="你在后台无人值守运行，没有人能实时回答你；需要人决定的事按 lark-req-to-dev skill 用机器人私聊相关的人后结束本次运行。
lark-req-to-dev skill 位于 $SKILL/SKILL.md，配置 $SKILL/config.json，状态目录 ${STATE}。
本机项目（名称、路径、流程）：
$PROJECTS
发消息只能用：python3 $COLLECT send <open_id> <消息文件> <幂等键>
owner（我）open_id：${ME}。所有消息用机器人身份发送；飞书文档用用户身份创建。"

run_claude() {  # run_claude <dev|front> <cwd> <prompt> <timeout>；成功返回 0，错误原因写入 $ERR
  local mode="$1" cwd="$2" prompt="$3" timeout="$4" out allow
  out="$STATE/runs/$(date +%Y%m%dT%H%M%S)-$mode.json"
  if [ "$mode" = dev ]; then allow=("${DEV_ALLOW[@]}" "Edit(/$cwd/**)" "Write(/$cwd/**)" "Bash(rm $cwd/:*)"); else allow=("${FRONT_ALLOW[@]}"); fi
  log "claude[$mode] start cwd=$cwd prompt=$prompt"
  (cd "$cwd" && perl -e 'alarm shift; exec @ARGV' "$timeout" \
    "$CLAUDE" -p "$prompt" \
      --model "$MODEL" \
      --append-system-prompt "$SYS" \
      --permission-mode dontAsk \
      --allowedTools "${allow[@]}" \
      --disallowedTools "${COMMON_DENY[@]}" \
      --add-dir "$SKILL" "$STATE" "${REPO_DIRS[@]}" \
      --output-format json \
      --no-session-persistence) >"$out" 2>>"$LOG"
  local rc=$?
  log "claude[$mode] rc=$rc out=$out"
  if [ $rc -eq 142 ]; then ERR="运行超时（${timeout}s）"; return 1; fi
  if [ $rc -ne 0 ]; then ERR="claude 退出码 $rc"; return 1; fi
  ERR=$(python3 - "$out" <<'PY'
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
for x in d.get("permission_denials") or []:
    print("DENIED:", json.dumps(x.get("tool_input"), ensure_ascii=False)[:300], file=sys.stderr)
if d.get("is_error"):
    print((d.get("result") or "模型返回错误")[:300])
PY
  ) 2>>"$LOG"
  [ -z "$ERR" ]
}

# ---------- 2. 处理事件 ----------
for f in $(ls "$STATE"/queue/*.json 2>/dev/null | sort); do
  if run_claude front "$STATE" "使用 lark-req-to-dev skill 处理事件文件 $f 。" "$FRONT_TIMEOUT"; then
    python3 "$COLLECT" ack "$f"
  else
    R=$(python3 "$COLLECT" fail "$f" "$ERR")
    log "event $f failed: $ERR ($R)"
    [ "$R" = GAVE_UP ] && push "**【需求助手】事件处理失败已放弃**（重试 $(cfg max_attempts) 次）：$ERR"$'\n\n'"事件：\`$STATE/queue/failed/$(basename "$f")\`"$'\n'"日志：\`$LOG\`"
  fi
done

# ---------- 3. 开发阶段（每次最多一个需求） ----------
for RID in $(python3 "$COLLECT" ready); do
  if ! V=$(python3 "$COLLECT" verify-confirm "$RID" 2>&1); then
    python3 "$COLLECT" set-status "$RID" blocked "确认校验失败：$V"
    push "**【需要你处理】$RID**"$'\n'"原因：开发前校验确认消息失败（${V}）。"$'\n'"如确认开发，请在这里回复「确认 ${RID}」。"
    continue
  fi
  P=$(project_path "$(python3 "$COLLECT" get "$RID" project)")
  if [ -z "$P" ] || [ ! -d "$P/.git" ]; then
    python3 "$COLLECT" set-status "$RID" blocked "找不到项目目录"
    push "**【需要你处理】$RID**"$'\n'"原因：本机找不到该需求对应的项目目录。"; continue
  fi
  # 允许返修 / 重试：工作区干净，或只有该需求上次开发留下的改动
  if ! V=$(python3 "$COLLECT" worktree-ok "$RID" "$P" 2>&1); then
    log "worktree $RID: $V"
    python3 "$COLLECT" set-status "$RID" blocked "工作区检查未通过：${V}"
    push "**【需要你处理】$RID**"$'\n'"原因：\`$P\` 工作区有不属于该需求的未提交改动（${V}），为避免混在一起，暂不开始开发。"$'\n'"需要你：提交或清理这些改动后，回复「继续 ${RID}」。"
    continue
  fi
  python3 "$COLLECT" set-status "$RID" implementing "开始开发"
  run_claude dev "$P" "使用 lark-req-to-dev skill，对需求 $RID 执行开发阶段（implement）。" "$DEV_TIMEOUT"; DEV_RC=$?
  # 无论成败都记录本次留下的改动，供返修 / 重试时识别
  python3 "$COLLECT" worktree-save "$RID" "$P" >>"$LOG" 2>&1 || log "worktree-save $RID failed"
  if [ $DEV_RC -ne 0 ]; then
    if [ "$(python3 "$COLLECT" get "$RID" status)" = implementing ]; then
      python3 "$COLLECT" set-status "$RID" blocked "开发运行失败：$ERR"
      push "**【需要你处理】$RID**"$'\n'"原因：开发运行失败（${ERR}），工作区可能有部分改动。"$'\n'"日志：\`$LOG\`"$'\n'"检查后回复「继续 ${RID}」重试。"
    fi
  fi
  break
done
exit 0
