# 作品批量状态查询与 URL 修改

## 变更摘要

- 新增 `POST /projects/{project_id}/citation-tracking/works/status/batch`，按请求
  顺序返回 `work_id/title/url/link_status` 四个字段。
- 新增 `PATCH /projects/{project_id}/citation-tracking/works/urls/batch`，按
  `work_id` 升序加锁并整批原子替换 1–100 件作品的主 URL。
- URL 匹配键变化时同步替换有效别名、重置链接检查状态，并创建 P2
  `url_updated/rebuild` 投影请求；匹配键未变化时只更新展示 URL 并重新检查链接，
  不推进投影代际。
- 无数据库结构变化、无 Alembic migration。
- 顺带修复两处既有的注解未定义（`ruff F821`），仅影响静态检查、无运行时行为变化
  （两个模块都使用 `from __future__ import annotations`，注解不在运行时求值）：
  - `work_citation_tracking.py` 的 `ResolvedCitationQueryScope` 补 `TYPE_CHECKING`
    类型导入，不新增模块级依赖（该模块的运行时函数仍在调用点延迟导入）；
  - `work_citation_files.py` 的 `build_export_workbook` 参数注解缺 `datetime`，
    补 `from datetime import datetime`（stdlib，无依赖图影响）。

## 契约变化

- 标准前缀 `/api/geo-monitoring`，兼容前缀 `/api/v1/geo-monitoring`；旧生成域
  前缀 `/api/geo-generate/.../citation-tracking` 仍为 404。
- 两个接口均受 `WORK_CITATION_TRACKING_ENABLED` 保护，关闭时统一 `40400`。
- 批量上限 100；空数组、超限、结构或类型错误返回 `422`。
- 批量状态查询：任一 `work_id` 不存在、已软删除、跨项目或跨租户时整批 `40400`，
  不返回部分结果；成功项只含 `work_id/title/url/link_status`，顺序与请求一致。
- 批量 URL 修改：任一项失败整批回滚；项目内 URL 占用或并发唯一冲突返回 HTTP
  409 + `40944`；同一批次内两件作品直接交换 URL 同样被拒绝。
- URL 修改复用 `build_citation_url_match_key`（版本化 `normalized_url`/哈希），
  同步更新 `normalized_domain`；域名变化时重置 `source_name` 并用
  `resolve_source_types_for_domains` 做确定性分类（官方域名→缓存→规则→other），
  不在请求内同步调用 LLM。
- 修改成功后链接检查元数据全部重置为 `checking`，并清空
  `last_http_status`/`last_checked_at`/`next_check_at`/`link_check_dispatch_token`/
  `consecutive_failures`/`check_error_code`/`resolved_url`/`canonical_url`。
- 响应语义：`updated_count` 为本次处理项数（含同规范化 URL 的幂等项）；
  `link_check_queued=false` 表示链接检查消息未投递成功且由恢复扫描补派，不表示
  链接有效；`projection_pending_count` 为本次因匹配集合变化而推进的投影请求数。

### 错误码

| 场景 | HTTP | 业务码 | `data.errors[0].reason` |
| --- | --- | --- | --- |
| 结构、数量或类型校验失败 | 200 | `422` | — |
| URL 非法 | 200 | `42215` | `invalid_url` |
| 批次内 `work_id` 重复 | 200 | `42215` | `duplicate_work_id` |
| 批次内新 URL 重复 | 200 | `42215` | `duplicate_url_in_batch` |
| 项目/作品不可见（含跨租户、已删除） | 200 | `40400` | — |
| 新 URL 已被项目内另一有效作品占用 | 409 | `40944` | `duplicate_in_project` |
| 并发唯一约束冲突（整批回滚） | 409 | `40944` | `duplicate_concurrent` |
| 功能开关关闭 | 200 | `40400` | — |

行级错误 `data.errors[]` 含 `row_no`、`field`、`reason`、`message`；错误消息不回显
URL 的 query、fragment 或凭证。

## 原型影响

- 原型无需新增页面：批量状态查询用于「仅取指定作品标题/URL/链接状态」的轻量
  刷新，替代拉取带引用统计的完整列表。
- URL 修改入口建议置于作品列表行内或详情页；成功后立即用响应中的 `checking`
  刷新对应作品，后续用批量状态接口轮询检查结果。

## 测试

`backend/tests/geo_monitoring/test_work_citation_tracking_api.py` 新增 27 个用例：

- 状态查询：请求顺序返回、四字段严格约束、部分缺失整批 `40400`；空数组/超限/
  重复 ID/非法 URL/批次内重复 URL 的 `422`/`42215` 契约；跨项目、软删除与跨租户
  隔离；标准前缀与 v1 前缀可用且旧生成域前缀 404；OpenAPI 使用显式 Schema；
  功能开关关闭时两个新接口均 `40400`。
- URL 修改：主表与有效别名一致替换、旧别名全部软删除且新 `submitted` 唯一；
  域名变化重新分类且断言不调用 LLM；匹配键变化才推进投影代际（同键重复修改
  代际不变）；Broker 投递失败不回滚已提交数据；交换 URL 与别名占用整批回滚；
  并发唯一冲突映射 `40944` 并回滚；升序锁与同事务行为由既有投影/删除回归覆盖。

## 生命周期 / README / 配置 / 部署影响

- 无新增配置项、无新 Actor、无调度变更，`.env.example`、Docker 与部署说明无需改动。
- 数据库事务内不执行公网请求、Broker 调用或 LLM 调用；链接检查与投影派发均在
  事务提交后执行，失败只记日志并由既有恢复扫描 / Dispatcher 兜底。
- 无 migration，生产无需升级数据库结构。

## 验证

实际执行结果（`backend/.venv` 解释器，2026-09-10）：

| 命令 | 结果 |
| --- | --- |
| `ruff check`（五个改动 Python 文件） | `All checks passed!`（`work_citation_tracking.py` 原有 3 处 `F821 ResolvedCitationQueryScope`、`work_citation_files.py` 原有 2 处 `F821 datetime` 均已随本次改动修复） |
| `pytest` `test_work_citation_tracking_api.py` | 117 passed |
| `pytest` 作品引用追踪 + 投影 + 链接检查四文件 | 270 passed |
| `pytest backend/tests/geo_monitoring --basetemp .pytest-tmp` | 2559 passed, 259 skipped, 0 failed |
| `git diff --check` | 无输出 |
| CodeGraph `status/sync/status` | 跳过：仓库当前不存在 `.codegraph/` 目录 |

Red-Green TDD 证据：

- 批量状态查询两个用例在实现前因路由未注册失败（HTTP 404），实现后 `2 passed`。
- URL 修改两个核心用例在实现前因 `PATCH` 路由不存在失败，实现后 `2 passed`。
- 投影代际用例在实现前 `assert 0 == 1`（`projection_pending_count`），实现后 `2 passed`。
- Task 4 的边界用例因 Task 2/3 已按设计实现对应契约分支而首次运行即通过；为确认
  其非空断言，临时移除 `IntegrityError → 40944 duplicate_concurrent` 映射后该用例
  转为失败，恢复实现后重新通过。
