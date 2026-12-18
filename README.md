# Super Todo

一个本地运行的个人任务看板。你可以先收集任务、补充说明和附件，再决定是否让 Codex 参与讨论或执行。每个任务都有独立的会话和工作目录，能从看板查看进度、补充信息和验收结果。

前端使用 React、TypeScript 和 Vite，后端使用 FastAPI、SQLAlchemy 和 SQLite。基础看板无需第三方账号。

## 快速开始

准备 Python 3.12、uv、Node.js 22、pnpm 10、Git、Make 和 Bash。SQLite 需要支持 FTS5 和 trigram。

在项目根目录运行以下命令。首次运行会安装锁定版本的依赖并初始化数据库。

```sh
make dev
```

打开 [本地看板](http://127.0.0.1:5178)，点击「添加收集任务」，创建一条任务并打开详情。后端的 [API 文档](http://127.0.0.1:8018/docs) 可用于调试。按 Ctrl+C 结束服务。

默认无需配置。需要调整时，将 `.env.example` 复制为 `.env`，修改后重启。请使用空数据库体验，不要将其他实例的数据库、备份或配置复制到仓库。

## 按需接入

- **Codex**　安装并登录支持 app-server 的 Codex CLI，在设置中指定工作目录。讨论模式只读，执行模式可以写入工作区并使用自动审批。开始前请检查目录、可用工具和账号权限。
- **Slack**　连接 Codex 的 Slack 工具，在本地环境变量 `SUPER_TODO_SLACK_USER_ID` 中填写成员 ID。扫描会读取私聊和频道提及。
- **ClickUp**　在设置中填写个人访问令牌和数字工作区 ID。保存后输入框留空会保留原值。内置示例匹配 Product 下的「实现中」及 QA 下的「缺陷列表」。默认查询指派给自己的任务，可选填写两个自定义字段 ID。按需调整 [匹配规则](backend/app/connectors/clickup.py)。
- **缺陷工作流**　默认关闭。示例需要含 `.super-todo-managed` 标记、`worktrees/` 目录及 `backend/`、`admin_ui/` 两个完整 Git 仓库的独立目录。需要自行适配关联字段、分支、测试环境与部署工具。启用会授权自动提交、推送、部署和工单回写，请先在隔离项目中检查 [工作流实现](backend/app/bug_workflow.py)。
- **Alpha123 与微信**　可选日历同步和定时提醒。微信需要另行提供兼容的本机通知服务，接口见 [微信适配器](backend/app/connectors/weixin.py)。服务可能发送真实消息或发起语音呼叫。

## 数据与权限

仅适合可信的单用户本机环境。请保持回环地址绑定，不要公开端口或配置公网转发。管理 API 没有登录保护，本机客户端可以读取任务、接入密钥和文件信息。通用接入令牌只保护相应写入接口。

任务、会话、附件及连接器凭据保存在本机，默认位于 `data/`，SQLite 未加密。备份仍可能包含敏感内容。启用外部接入或使用 AI 时，任务内容可能发往相应服务。通过接入导入的任务可能自动进入执行队列，并触发对外回复。只接入可信来源。

## 开发与检查

```sh
make test
make build
(cd backend && uv run ruff check .)
(cd frontend && pnpm test:e2e)
python3 scripts/check_public.py
```

浏览器测试使用已安装的 Google Chrome、独立端口和 `data/e2e.db`。最后一条命令扫描 Git 暂存区中的文件类型、常见凭据格式和个人路径。它不检查历史提交，也无法识别所有业务信息。提交前请人工检查变更和 Git 作者信息。报告问题时只提供最小可复现示例，避免附上真实日志、截图、任务或私有链接。

## 许可

[MIT](LICENSE)
