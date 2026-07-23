# 异步报告生成与 Chromium 僵尸进程回收

## 背景

生产 API 容器中出现 `chrome-headless <defunct>`，父进程为 uvicorn。根因是 PDF 默认通过 Playwright/Chromium 渲染，旧版 `POST /runs/{run_id}/reports` 在 API 请求内同步调用报告渲染，导致 Chromium 子进程由 uvicorn 所在容器进程链拉起；容器未启用 init/reaper 时，退出后的 Chromium 进程可能无法被业务进程回收。

## 契约变化

- `POST /api/geo-monitoring/runs/{run_id}/reports` 改为创建报告元数据后投递 `generate_report_task` 到 `report` 队列。
- 创建接口返回的报告通常保持 `status=pending`，不再保证响应返回时文件已经写入。
- 调用方应继续使用既有 `GET /api/geo-monitoring/reports/{report_id}` 或 `GET /api/geo-monitoring/runs/{run_id}/reports` 轮询状态，待 `status=completed` 后调用 `GET /api/geo-monitoring/reports/{report_id}/download`。
- 下载接口契约不变：未完成报告仍返回 `40921`。
- 若多格式报告入队过程中某个 `send` 失败，失败点及其后续尚未入队的报告会标记为 `failed` 并记录 `error_message`；已经成功入队的报告继续由 worker 消费。

## 部署变化

- `docker-compose.yml` 为 `api`、`worker-collection`、`worker-analysis`、`worker-report`、`scheduler` 启用 `init: true`。
- `worker-report` 必须运行并消费 `report` 队列；PDF/Chromium 渲染只应发生在报告 worker 中。
- `backend/scripts/run_production_smoke_test.py`、`run_e2e_pipeline_test.py`、`run_api_full_test.py` 已按异步契约改为创建后轮询 `status=completed` 再下载。
- 生产发布后建议重启既有 API 容器，清理已存在的 `chrome-headless <defunct>`。

## 原型影响

- 下载报告按钮需要按“创建报告 → 轮询报告状态 → 完成后下载”的流程处理。
- 已有报告列表、报告详情和下载入口继续复用现有接口。

## 验证

- 新增 API 测试覆盖创建报告只入队、不在 API 请求内调用 `generate_report_content`。
- 新增 PDF 创建测试覆盖 `formats=["pdf"]` 不触发 Chromium 渲染。
- 新增/更新 e2e 与报告 API 测试覆盖“创建 → worker 生成 → 完成后下载”闭环，以及入队失败补偿。
- 新增部署合约测试覆盖后端服务启用 `init: true`。
