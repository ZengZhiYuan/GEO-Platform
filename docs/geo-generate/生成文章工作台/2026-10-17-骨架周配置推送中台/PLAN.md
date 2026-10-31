# 骨架周配置推送中台 Implementation Plan

> 对应 SPEC：`docs/geo-generate/生成文章工作台/2026-10-17-骨架周配置推送中台/SPEC.md`
> 日期：2026-10-17
> 状态：已实施；2026-10-22 追加手动触发推送接口（Task 8）

## Global Constraints

- 分支：当前分支 `dev-feat/wzx-skeleton-analysis-modes`（未指定时不切分支）。
- 方法论：行为变更全部 Red-Green TDD；无 prompt 文案改动。
- 事务边界：外部 HTTP（登录 + PUT）必须在数据库事务提交之后；推送记录写入是独立短事务、立即 commit。推送全程 try/except 自吞，不影响 run 终态与调用方返回值。
- 复用边界：登录加密复用 `app/core/oss_login_crypto.encrypt_oss_login_request`；时区用 `app/core/timezone` 现有工具；类型树只读 `app/geo_generate/article_types.py`。不修改监测侧 `OSSClient` / `oss_login_crypto`。
- 重试策略：客户端**不做重试**（一次推送尝试 = 一次登录 + 一次 PUT）。幂等规则：同 run 已有 `succeeded` 推送记录则跳过；`failed` 记录不阻断——reconciliation 等后续路径再触发时自然重试，这是兜底机制而非缺陷。
- 迁移：revision `geo_generate_0012`，down_revision `geo_generate_0011`（当前单头，2026-10-17 实测）；文件名 `20261017_0065-geo_generate_0012_geo_skeleton_week_config_push.py`（序号顺延 versions 目录最大 0064）。本地跑 alembic 需 `APP_TIMEZONE=UTC`。
- 测试环境：SQLite + mock httpx（`httpx.MockTransport`）+ 注入 fake 客户端工厂，不触真实中台；真实联调需用户显式授权。
- 验证命令（macOS 实际路径）：
  - 专项：`backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/skeleton`
  - 全量：`backend/.venv/bin/python -m pytest -q backend/tests/geo_generate`
  - 迁移：`APP_TIMEZONE=UTC backend/.venv/bin/alembic -c backend/alembic.ini heads` 与 `... upgrade head --sql`
- 每个 Task 完成跑对应专项；全部完成后跑 geo_generate 全量并核对无新增基线失败。

## Task 1: 配置项与 .env.example

**目标**：SPEC §6 的 8 个 `GEO_GENERATE_COPYWRITING_*` 配置落地。

**改动**（`backend/app/core/config.py` + `.env.example`）：
- `GEO_GENERATE_COPYWRITING_BASE_URL: str = ""`、`..._CLIENT_ID: str = ""`、`..._USERNAME: str = ""`、`..._PASSWORD: SecretStr = SecretStr("")`、`..._RSA_PUBLIC_KEY: str = ""`（均为空串默认 = 功能关闭）；
- `..._TENANT_ID: str = "000000"`、`..._PROJECT_ID: int = Field(default=1, gt=0)`、`..._TIMEOUT_SECONDS: int = Field(default=30, gt=0)`；
- 注释注明：前 5 项任一为空 → 推送整体跳过（SPEC D10）；`.env.example` 同步占位（不写真实凭据）。

**验证**：跟随 `backend/tests/test_config.py` 既有模式补默认值断言；`git grep COPYWRITING .env.example` 确认同步。

## Task 2: ORM 模型与 Alembic 迁移 geo_generate_0012

**目标**：SPEC §7 推送记录表落地。

**改动**（`backend/app/geo_generate/models.py`）：
- 新建 `SkeletonWeekConfigPush`（表 `geo_skeleton_week_config_push`），继承项目既有基类（与 `SkeletonArticleGuide` 同款）：
  - `run_id: BigInteger, nullable=False` + `Index("ix_geo_skeleton_week_config_push_run", "run_id", "status")`（幂等查询走此索引）；逻辑关联，无外键（沿用 guide↔task 冗余模式，run 软删不丢归属）；
  - `week_start: Date, nullable=False`；`project_id: Integer, nullable=False`（中台 projectId）；
  - `status: String(16), nullable=False` + CheckConstraint `IN ('succeeded','failed')`；
  - `request_payload: JSON, nullable=False`（发出的完整 payload）；`http_status: Integer, nullable=True`；`business_code: Integer, nullable=True`；`response_summary: Text, nullable=True`；`error_message: Text, nullable=True`。

**迁移**（`backend/alembic/versions/20261017_0065-geo_generate_0012_geo_skeleton_week_config_push.py`）：仅 CREATE TABLE + 索引 + ck，无数据回填；downgrade DROP TABLE。

**验证**：
- 模型测试（新文件 `backend/tests/geo_generate/skeleton/test_week_config_push_model.py` 或并入既有模型测试）：ck 正反例、索引存在；
- `APP_TIMEZONE=UTC alembic heads` 单头；`upgrade head --sql` 人工核对 DDL。

## Task 3: 中台客户端 copywriting_client.py

**目标**：生成域轻量 HTTP 客户端：加密登录 + PUT 周配置。无 token 缓存、无重试（SPEC D8 / Global Constraints）。

**新文件**（`backend/app/geo_generate/services/skeleton/copywriting_client.py`）：
- `CopywritingPushError(Exception)`：携带 `http_status: int | None`、`business_code: int | None`、`message`；登录失败、网络/超时、非 2xx、业务 `code != 200` 均包装为它（登录失败 http_status 按实际响应，网络异常为 None）。
- `CopywritingClient`：构造参数 `base_url / client_id / username / password / rsa_public_key / tenant_id / timeout_seconds / http_client(可选注入)`；
  - `put_week_config(*, project_id: int, payload: dict) -> dict`：现场登录 → `PUT /copywriting/internal/geoGeneration/projects/{project_id}/weeks`；成功返回响应 body dict（供 response_summary 用）；
  - `_login() -> str`：`encrypt_oss_login_request(...)` → `POST /auth/login`，headers `Content-Type: application/json;charset=UTF-8` / `clientid` / `encrypt-key`，body 为密文裸文本（`content=`，非 JSON）；HTTP 2xx 且 `code == 200` 且 `data.access_token` 非空，否则 `CopywritingPushError`；
  - PUT headers：`Authorization: Bearer` + `clientid`；成功判定同 OSS 网关口径（HTTP 2xx 且 code==200，SPEC §3.2 推定，联调验证）。
- `build_copywriting_client_from_settings() -> CopywritingClient | None`：5 项必配任一为空返回 None（D10 的判定集中在此，单测覆盖）。
- 日志口径对齐 `OSSClient`：只记 step / http 状态 / 业务码 / 脱敏 msg，不记登录体、token、Authorization。

**TDD 测试**（`backend/tests/geo_generate/skeleton/test_copywriting_client.py`，`httpx.MockTransport`）：
- 登录请求头三件套与密文 body 形态（非 JSON、可被 `encrypt_oss_login_request` 口径解出）；
- 登录 code!=200 / 缺 access_token → `CopywritingPushError`；
- PUT 成功（code==200）返回 body；PUT code!=200、HTTP 4xx/5xx、超时 → `CopywritingPushError` 且字段正确；
- `build_..._from_settings`：全空 → None；配齐 → 客户端且参数透传。

**验收**：专项测试通过。

## Task 4: payload 组装 build_week_config_payload

**目标**：SPEC §4 字段映射的唯一实现，纯只读。

**新文件**（`backend/app/geo_generate/services/skeleton/week_push.py`）：
- `build_week_config_payload(db, *, run_id: int, now: datetime) -> dict | None`：
  1. 加载 run；不存在或非终态 → None；
  2. 查询该 run 全部 `status='succeeded'` 的 `SkeletonArticleGuide`（join `SkeletonTask` 取 `normalized_domain`；guide 自带冗余 `article_type_code` / `article_subtype_code`，类型不必再查 task）；
  3. 仅保留 `guide_json` 解析成功且 `schema_version == 4` 的行（v3 历史 / NULL 跳过）；
  4. 分组：域名 → 一级（`get_skeleton_article_type`）→ structure（叶子 `get_skeleton_leaf_type`；`article_subtype_code == ''` 且一级无 children → 一级自身充当 structure，同名同描述）；
  5. `writingOutline = guide_json["sections"]` 原文；`buzzwords = "、".join(guide_json["buzzwords"])`，空列表 → `""`；`wordCountLevel = 5`；
  6. 排序稳定可复现：domains 按白名单序、genres 按一级声明序、structures 按叶子声明序（均来自 `article_types.py` / 配置白名单顺序）；
  7. `weekStart` 优先使用 run 创建时冻结的 `params.week_start`（周日自动触发为次日周一，其他触发为当周周一；2026-10-20 修订）；历史 run 无冻结值时回退创建时刻所在周周一；请求体只保留 `weekStart` / `writingSnapshot` / `analysisReason`；
  8. 零可推 structure → 返回 None。

**TDD 测试**（`backend/tests/geo_generate/skeleton/test_week_push_payload.py`，conftest 既有 fixture 扩展造 run/task/guide 数据）：
- 完整映射断言（含嵌套结构与排序）；
- 无二级一级兜底（同名同描述）；
- buzzwords 拼接与空 → `""`；
- v3 / NULL guide_json 跳过；skipped guide 不进；
- 某域名零可推 → 不进 platforms，generationConfigs 仍全 6；
- 全空 → None；run 不存在 → None。

## Task 5: 推送执行与落库 push_week_config_for_run

**目标**：幂等检查 → 组装 → 推送 → 落记录的编排层，全异常自吞。

**改动**（同文件 `week_push.py`）：
- `push_week_config_for_run(db, *, run_id: int, now: datetime) -> None`：
  1. `build_copywriting_client_from_settings()` 为 None → info 日志返回（不落记录）；
  2. 幂等：`repositories` 新增查询——该 run 已有 `status='succeeded'` 推送记录 → info 日志返回；
  3. `build_week_config_payload` 为 None → info 日志返回（不落记录）；
  4. 调 `client.put_week_config`；成功 → INSERT 记录（`status='succeeded'`，payload / http_status / business_code / response_summary）；`CopywritingPushError` → INSERT `failed` 记录（error_message = `redact_sensitive_text(message)` 截断）；
  5. 落库为独立短事务：写后立即 `db.commit()`；
  6. 步骤 4-5 任何未预期异常同样捕获落 failed 记录；落记录本身失败只 warning 日志，绝不向上抛。
- 仓库函数放 `backend/app/geo_generate/repositories/skeleton.py` 或新 `repositories/week_push.py`（以既有仓储组织惯例定）：`has_successful_push(db, run_id)` / `insert_push_record(...)`。

**TDD 测试**（`backend/tests/geo_generate/skeleton/test_week_push_execution.py`，fake 客户端注入）：
- 成功：落 succeeded 行，payload 与传给客户端的一致；
- `CopywritingPushError`：落 failed 行，error_message 脱敏、http_status/business_code 正确；
- 幂等：已有 succeeded 记录 → 不调客户端、不落新行；
- 未配凭据 / payload None → 不落行；
- 客户端抛非预期异常：不向上抛，落 failed 行；落库再失败：不向上抛。

## Task 6: finalize 后触发接线

**目标**：`try_finalize_run` 转终态且事务已提交后触发推送；`failed` 不推（SPEC D1）。

**改动**（`combo_execution.py` 3 处、`classification_execution.py` 2 处、`reconciliation.py` 1 处）：
- 统一接线模式：接住 `try_finalize_run` 返回值（现为丢弃）→ `db.commit()` 之后 → `if terminal in ("succeeded", "partial_success"): week_push.push_week_config_for_run(db, run_id=..., now=now)`；
- `classification_execution.py:551` 所在函数自身不 commit（事务由调用方提交）：把 terminal 经返回值上移，在调用方既有 commit 点之后接线；以实际调用链最小侵入为准；
- 推送调用点不得位于任何 open transaction 内（接线位置物理保证：紧跟 commit 之后）。

**TDD 测试**（`backend/tests/geo_generate/skeleton/test_week_push_trigger.py`，注入 fake 推送函数）：
- combo 成功路径转 `succeeded` → 推送恰好调用一次；
- combo 全 skip 转 `partial_success` → 调用；
- combo 全 failed 转 `failed` → 不调用；
- 推送函数抛异常 → run 终态与调用方返回值不受影响；
- reconciliation 兜底路径转终态 → 调用；
- 同 run 双路径（先失败落 failed 记录后 reconciliation 再触发）→ 第二次仍会尝试（failed 不阻断）。

**验收**：skeleton 专项全绿；手动核对 6 个调用点均有接线或经调用方覆盖。

## Task 7: 文档与全量回归

**改动**：
- `docs/geo-generate/FEATURE_CHANGES.md` 新增条目：变更摘要（骨架 run 完成自动推送周配置到中台）、影响范围（新表 + 迁移 + 8 配置 + finalize 接线）、验证方式（专项 + 联调待办）；
- `.env.example`、`docs/geo-generate/` 局部目录检查（主题目录命名、SPEC/PLAN 齐全、内部引用有效）；
- 不改监测侧两份总文档、不改前端。

**验证**：
- `backend/.venv/bin/python -m pytest -q backend/tests/geo_generate`（无新增基线失败）；
- `APP_TIMEZONE=UTC backend/.venv/bin/alembic -c backend/alembic.ini heads` 单头；
- `git status` / diff 无无关改动、无敏感信息。

## Task 8: 手动触发推送接口（2026-10-22 追加）

**目标**：SPEC D12 / §5.1。按 run_id 手动补推骨架分析结果到中台，固定强制重推并同步返回推送结果。

**改动**：

- `backend/app/geo_generate/services/skeleton/week_push.py`
  - `push_week_config_for_run` 新增 `force: bool = False` 参数并返回本次推送记录（`SkeletonWeekConfigPush | None`）；自动路径不传 force，行为与返回值无关，保持原幂等与异常自吞。
  - `_record_skip` 返回落库记录（去重与落库失败返回 None），供编排层返回。
  - 新增 `push_week_config_manually(db, *, run_id, now, project_id=None, client=None)`：run 存在性与归属校验 → `ensure_project_tenant_access` → 终态校验 → 客户端构建 / 配置检查 → payload 可推性检查 → `force=True` 推送 → 失败映射为 `BusinessException`（`40400` / `40946` / `50346` / `50347`）。
  - 新增 `build_push_record_summary(record | None) -> dict`：推送记录摘要，异常 data 与成功响应共用；`week_start` 输出 ISO 字符串，保证 `JSONResponse` 可序列化。
- `backend/app/geo_generate/api/skeleton_analysis.py`：新增 `POST /projects/{project_id}/skeleton-analysis-runs/{run_id}/week-config-push`，同步调用编排并返回 `success(...)`。
- `backend/app/geo_generate/schemas/articles.py`：新增 `SkeletonWeekConfigPushResponse`。

**约束**：

- 手动触发不改变自动链路幂等语义；`force=True` 仅由手动接口传入。
- 无数据库迁移、无新配置项、不改前端。
- 外部 HTTP 不在数据库事务内：编排只读校验后调用现有推送函数，推送函数自身在提交后独立落记录。

**TDD 测试**（新增 `backend/tests/geo_generate/skeleton/test_week_push_manual_api.py`）：

- 服务层：已成功 run 强制重推并新增 succeeded 记录；缺 run / 跨项目 `40400`；非终态 `40946`；无 payload / 理由未生成 `40946`；配置未配齐 `50346` 且列缺失键名；客户端失败 `50347` 且 data 带记录摘要。
- API：成功响应字段与落库一致；`40400` / `40946` / `50346` / `50347` HTTP 与业务码符合契约。
- 回归：`test_week_push_execution.py`、`test_week_push_trigger.py`、`test_skeleton_manual_trigger_api.py`。

**验证**：`backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/skeleton`（单轮 60 秒超时）；Ruff；`git diff --check`；CodeGraph sync。

**执行记录（2026-10-22）**：

- Red：新增 `test_week_push_manual_api.py` 13 项，先确认导入 `push_week_config_manually` 失败；最小实现后 13 passed。
- 回归：推送 execution / trigger / payload / 人工触发 API 4 文件 49 passed；skeleton 专项 688 passed / 11 failed。
- 既有失败定向复现：用 `git worktree` 在 HEAD（`6afac044`）跑同 11 条用例，结果同为 11 failed，确认与本次改动无关。其中 4 条 synthesize prompt 失败为此前已记录既有失败；另 4 条 `test_article_types.py`、3 条 `test_skeleton_classification_execution.py` 亦在 HEAD 稳定复现。
- 静态与结构：Ruff 通过；`git diff --check` 通过；API 文档 §2.28 锚点引用检查通过；CodeGraph status / sync / status 完成。
- 未执行真实中台推送与真实 LLM 调用。

## 联调待办（不阻塞开发）

1. 用户从中台方获取 `baseUrl / clientId / username / password / rsaPublicKey` 5 项，写入测试环境 Nacos；
2. 测试环境跑一次真实骨架 run，验证登录 + PUT 成功响应契约（SPEC §3.2 推定 code==200）与推送记录内容；
3. 若 PUT 成功契约与推定不符，仅调整 `copywriting_client.py` 判定并补测试。
