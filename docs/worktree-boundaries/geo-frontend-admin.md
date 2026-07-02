# geo-frontend-admin 开发边界

**Worktree:** `.worktrees/geo-frontend-admin`  
**Branch:** `feat/geo-frontend-admin`  
**Base:** 本地 `main`（创建时为 `e907dda9dab9b814db260a88a7c6c4948b45a95f`）  
**目标:** 前端管理端从占位页升级为可用工作台，接入项目、配置、运行、分析和报告核心流程。

## 任务入口分支守卫

- 本 worktree 只允许在 `feat/geo-frontend-admin` 上执行开发任务；Agent 接到任务后必须先执行 `git branch --show-current`。
- 若当前分支不是 `feat/geo-frontend-admin`，或者需求主责不属于前端管理端，立即停止任务并提示正确分支。
- 典型命中词：前端页面、React、Ant Design、路由、前端 API client、Vite、管理端、工作台。
- 判断顺序：用户明确指定分支 > 需求关键词 > 主要修改路径 > 本文件“可修改路径”。
- 不匹配回复格式：`当前分支 <current> 不匹配该需求；请切换到 <target_branch>（<target_worktree>）后执行。判断依据：<关键词或主要修改路径>。`

## 主责范围

- React/Vite/Ant Design 管理端页面、路由、API client、状态和错误展示。
- 项目列表、创建向导、配置编辑、Run 详情、任务列表、报告下载入口。
- 前端鉴权 token 注入、统一错误处理、空态/加载态。

## 可修改路径

- `frontend/src/*`
- `frontend/scripts/*`
- `frontend/package.json`
- `frontend/package-lock.json`
- `frontend/.env.example`
- `docs/原型功能_API映射整合精简版.md` 中前端调用说明
- 必要时新增 `docs/frontend-api-contracts/*` 记录后端缺口契约

## 共享文件规则

- 默认不改 `backend/`。如果发现缺接口，先写 `docs/frontend-api-contracts/<feature>.md`，由对应后端 worktree 接手。
- `docs/API接口文档.md` 只在后端接口已经合并或明确确认时更新。
- 若必须临时 mock 前端数据，mock 必须位于 `frontend` 内，并清楚标注只用于开发环境。

## 禁止范围

- 不改后端业务逻辑、数据库模型、Alembic migration。
- 不把真实 API token、账号、密钥写入前端源码或 `.env.example`。
- 不创建营销落地页；第一屏应是实际管理端工作台。

## 测试与验收

- `cd frontend`
- `npm test`
- `npm run build`
- 如启动本地 dev server，使用未被占用端口并在交付时说明 URL。

## 合并前检查

- 与项目配置、页面聚合、采集和报告模块确认接口字段名。
- 确认长文本、按钮和表格在常见桌面/移动宽度不重叠。
- 确认前端不会依赖未合并的后端分支私有接口。
