#!/bin/bash
# lark-req-to-dev 一次性设置。
#   setup.sh check       只检查依赖、登录与权限（不发消息、不改系统）
#   setup.sh hello       机器人给我发一条“已就绪”，记录机器人私聊会话 id，并验证机器人能读该会话
#   setup.sh install     安装并启动 launchd 定时任务（每 2 分钟一次）
#   setup.sh uninstall   停止并移除 launchd 定时任务
set -u
SKILL="$(cd "$(dirname "$0")/.." && pwd -P)"
COLLECT="$SKILL/scripts/collect.py"
LABEL="com.lark-req-to-dev.poll"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
APP="$HOME/Applications/需求助手.app"
APP_ID="com.lark-req-to-dev.runner"
export PATH="$HOME/.local/bin:$HOME/.local/share/nvm/versions/node/v24.22.0/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
ME=$(python3 -c "import json;print(json.load(open('$SKILL/config.json'))['owner_open_id'])")
STATE=$(python3 -c "import json,os;print(os.path.expanduser(json.load(open('$SKILL/config.json'))['state_dir']))")

ok()   { echo "  ✅ $*"; }
bad()  { echo "  ❌ $*"; FAIL=1; }

check() {
  FAIL=0
  echo "依赖"
  command -v lark-cli >/dev/null && ok "lark-cli $(lark-cli --version 2>/dev/null)" || bad "缺少 lark-cli"
  CL=$(python3 -c "import json,os;print(os.path.expanduser(json.load(open('$SKILL/config.json'))['claude']['bin']))")
  [ -x "$CL" ] && ok "claude：$CL" || bad "缺少 claude：$CL"
  PJ=$(python3 "$COLLECT" projects)
  [ -n "$PJ" ] && while IFS=$'\t' read -r N P _; do ok "项目：${N}（${P}）"; done <<<"$PJ" || bad "没有找到本地项目（config.project_roots）"
  echo "飞书登录与权限"
  lark-cli auth status 2>/dev/null | python3 -c '
import json,sys
d=json.load(sys.stdin)["identities"]; me=sys.argv[1]
u=d.get("user",{}); b=d.get("bot",{})
print("  ✅ 用户身份" if u.get("status") in ("ready","needs_refresh") else "  ❌ 用户身份不可用")
print("  ✅ owner open_id 与登录用户一致" if u.get("openId")==me else "  ❌ config.owner_open_id 与登录用户不一致")
print("  ✅ 机器人身份" if b.get("status")=="ready" else "  ❌ 机器人身份不可用")
need=["im:message.p2p_msg:get_as_user","search:message","im:message:readonly"]
have=set((u.get("scope") or "").split())
for s in need: print(("  ✅ " if s in have else "  ❌ 缺少用户权限 ")+s)
' "$ME"
  AL=$(python3 "$COLLECT" allow 2>&1) && ok "白名单：$AL" || bad "白名单：$AL"
  OC=$(python3 "$COLLECT" owner-chat)
  [ -n "$OC" ] && ok "机器人私聊会话：$OC" || echo "  ⏳ 尚未记录机器人私聊会话（运行 setup.sh hello）"
  launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1 && ok "定时任务已运行" || echo "  ⏳ 定时任务未安装（运行 setup.sh install）"
  return $FAIL
}

hello() {
  R=$(lark-cli im +messages-send --as bot --user-id "$ME" \
      --markdown "**需求助手已就绪** 🤖"$'\n'"你可以直接在这里提开发需求；白名单内同事的需求，我也会整理、追问、出方案后发到这里。你在这里回复「确认 / 修改意见 / 验收通过」即可。" \
      --idempotency-key "lrd-hello-$(date +%s)")
  CID=$(printf '%s' "$R" | python3 -c 'import json,sys;d=json.load(sys.stdin);print((d.get("data") or {}).get("chat_id",""))')
  if [ -z "$CID" ]; then
    MID=$(printf '%s' "$R" | python3 -c 'import json,sys;d=json.load(sys.stdin);print((d.get("data") or {}).get("message_id",""))')
    [ -n "$MID" ] || { echo "发送失败：$R"; exit 1; }
    CID=$(lark-cli im +messages-mget --as bot --message-ids "$MID" --no-reactions | python3 -c 'import json,sys;print(json.load(sys.stdin)["data"]["messages"][0]["chat_id"])')
  fi
  python3 "$COLLECT" owner-chat "$CID" >/dev/null
  echo "已记录机器人私聊会话：$CID"
  if lark-cli im +chat-messages-list --as bot --chat-id "$CID" --page-size 1 --no-reactions >/dev/null 2>&1; then
    echo "✅ 机器人可以读取私聊消息（收得到同事对追问的回复）"
  else
    echo "❌ 机器人读取私聊消息失败：需在开放平台给应用开通 im:message.p2p_msg:readonly / im:message:readonly 并发布版本"
  fi
  python3 "$COLLECT" collect   # 首次运行：只记录起点，不处理历史消息
}

build_app() {  # 已存在且指向同一个 poll.sh 时不重建：重建后系统会要求重新授权
  local bin="$APP/Contents/MacOS/runner"
  [ -x "$bin" ] && grep -aqF "$SKILL/scripts/poll.sh" "$bin" && return 0
  mkdir -p "$APP/Contents/MacOS"
  cat >"$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleIdentifier</key><string>$APP_ID</string>
  <key>CFBundleName</key><string>需求助手</string>
  <key>CFBundleExecutable</key><string>runner</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSUIElement</key><true/>
  <key>NSDesktopFolderUsageDescription</key><string>需要读取桌面上的项目代码，用来分析和开发需求。</string>
</dict>
</plist>
EOF
  clang -O2 -Wall -DPOLL="\"$SKILL/scripts/poll.sh\"" -o "$bin" "$SKILL/scripts/runner.c" \
    && codesign --force --sign - --identifier "$APP_ID" "$APP"
}

install() {
  check >/dev/null || { echo "检查未通过，先运行 setup.sh check 查看原因"; exit 1; }
  [ -n "$(python3 "$COLLECT" owner-chat)" ] || { echo "先运行 setup.sh hello"; exit 1; }
  mkdir -p "$HOME/Library/LaunchAgents" "$STATE/logs"
  chmod +x "$SKILL/scripts/poll.sh"
  build_app || { echo "小程序制作失败"; exit 1; }
  cat >"$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>$APP/Contents/MacOS/runner</string></array>
  <key>AssociatedBundleIdentifiers</key><string>$APP_ID</string>
  <key>StartInterval</key><integer>120</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>$STATE/logs/launchd.out</string>
  <key>StandardErrorPath</key><string>$STATE/logs/launchd.err</string>
</dict>
</plist>
EOF
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null
  launchctl bootstrap "gui/$(id -u)" "$PLIST" && echo "已安装定时任务：${PLIST}（每 2 分钟一次）"
}

uninstall() {
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null
  rm -f "$PLIST"
  tccutil reset SystemPolicyDesktopFolder "$APP_ID" >/dev/null 2>&1  # 收回桌面访问权限
  rm -rf "$APP"
  echo "已移除定时任务"
}

case "${1:-}" in
  check) check ;;
  hello) hello ;;
  install) install ;;
  uninstall) uninstall ;;
  *) sed -n '2,6p' "$0"; exit 2 ;;
esac
