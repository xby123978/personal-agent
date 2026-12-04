# personal-agent

飞书需求助手：在飞书里给机器人发需求，它会追问清楚、写需求文档和技术方案，等你确认后在本地项目里开发和测试，最后请你验收。

运行环境：macOS、[Claude Code](https://claude.com/claude-code)、已登录的 `lark-cli`。

## 使用

```bash
cp config.example.json config.json   # 填入自己的信息
./scripts/setup.sh check             # 检查依赖和登录
./scripts/setup.sh hello             # 机器人给你发一条消息
./scripts/setup.sh install           # 启动后台任务，每 2 分钟检查一次
```

停用：`./scripts/setup.sh uninstall`

`allow` 是白名单：写人名、`群:群名`，或用 `all` 放开给所有人。

仓库不含个人配置、项目索引（`references/projects.md`）和公司内部的开发流程（`references/tripo-studio-dev/`），需要时自行补充。
