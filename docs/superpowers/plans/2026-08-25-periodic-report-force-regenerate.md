# 周期报告强制再生实施计划

> **给实施者：** 必须按 superpowers:executing-plans 执行本计划，并逐项验收。

**目标：** 为 POST /api/geo-monitoring/projects/{project_id}/reports/periodic 增加显式的 force_regenerate 机制。已完成且拥有完整 schema v2 冻结数据范围的周报可基于原报告冻结的当前周期、对比周期 Run 集重新生成一份新版本；旧报告和其 OSS 文件保持不变。

**架构：** 在 GeoReport 记录上引入同逻辑周期内的 generation_no 和上一版本指针 supersedes_report_id。正常请求保持当前幂等语义；强制再生请求仅从合格的已完成 V2 报告派生子版本，复制冻结数据范围及已有 LLM 审计结果。渲染层新增基于 Run ID 构建观察范围的入口，强制再生只使用该入口，禁止重新查询当前可用 Run 或重新调用 LLM。

**技术栈：** FastAPI、Pydantic、SQLAlchemy 2.0、Alembic、Dramatiq、pytest、SQLite 测试数据库。

**已确认业务约束：**

- 仅支持 competitive_periodic_v2 的 weekly PDF 报告。
- 强制再生继承原报告冻结的同一批当前周期与上一周期数据，而非当前实时数据。
- 只有 schema v2 完整冻结范围的已完成报告可以作为来源；历史 schema v1 不回填、不可再生，返回 40923。
- 重新生成新建版本记录，绝不覆盖或删除旧报告及旧 OSS 文件。
- pending 或 generating 版本仍去重合并；failed 版本沿用现有重试记录，不新建版本。
- 报告列表 API 支持 all 和 latest 两种版本范围；默认 all 以保持现有客户端的行为。
- 当前前端没有报告中心调用点，本次不修改 frontend。

## 范围和文件地图

| 范围 | 主要文件 | 说明 |
| --- | --- | --- |
| 模型与迁移 | backend/app/geo_monitoring/storage.py；backend/alembic/versions/20260825_0051_geo_monitoring_0051_periodic_report_regeneration.py | 版本字段、唯一约束与历史数据初始化 |
| 强制再生编排 | backend/app/geo_monitoring/reports/periodic_service.py | 来源校验、版本选择、创建子版本、并发保护 |
| 冻结上下文 | backend/app/geo_monitoring/reports/observation_scope.py；competitive_periodic_scope.py；competitive_periodic_context.py | 使用已冻结 Run ID 构建当前和对比范围 |
| Worker 渲染 | backend/app/geo_monitoring/reports/storage.py | 传入冻结范围、复用 LLM 结果、保持快照 |
| HTTP 契约 | backend/app/geo_monitoring/api/reports.py | force_regenerate、source_report_id、version_scope |
| 回归测试 | backend/tests/geo_monitoring/test_* | 模型、API、服务、上下文、Worker、迁移 |
| 交付记录 | docs/change-notes/periodic-report-force-regenerate.md | 接口、原型影响、测试和运行影响 |
| 已确认设计 | docs/superpowers/specs/2026-08-25-periodic-report-force-regenerate-design.md | 实施时的决策基线，不重复改写设计结论 |

不会修改 docs/API接口文档.md 和 docs/原型功能_API映射整合精简版.md：当前为功能分支，应通过 change-note 留下待集成契约。不会创建前端页面或发版脚本。

## 冻结快照目标结构

新生成的 V2 周报，在首次成功渲染后必须持久化以下完整范围。字段名称以实现中现有快照为基础，若需要兼容既有辅助字段可保留，但不得降低以下字段的完整性。

~~~json
{
  "scope_schema_version": 2,
  "template_code": "competitive_periodic_v2",
  "report_type": "weekly",
  "period_start": "2026-08-10T00:00:00",
  "period_end": "2026-08-16T23:59:59",
  "current": {
    "run_ids": [101, 102],
    "data_completeness": "complete"
  },
  "previous": {
    "run_ids": [91, 92],
    "data_completeness": "complete"
  },
  "prompt_ids": [11, 12],
  "platform_codes": ["qwen", "deepseek"],
  "comparison": {
    "comparable": true,
    "reason_code": null,
    "reason_text": null
  }
}
~~~

previous.run_ids 可以是空数组，但字段必须存在且为数组。源报告的 scope_schema_version 不等于 2、current 或 previous 缺失或 run_ids 不是数组、或者元数据与报告逻辑周期不一致时，强制再生返回 40923。

## Task 1：先用测试锁定完整范围冻结与离线重建

**文件：**

- 修改 backend/tests/geo_monitoring/test_competitive_periodic_scope.py
- 修改 backend/tests/geo_monitoring/test_competitive_periodic_context.py
- 修改 backend/tests/geo_monitoring/_competitive_periodic_seeds.py（若缺少前后周期 Run 的可复用种子）
- 修改 backend/app/geo_monitoring/reports/observation_scope.py
- 修改 backend/app/geo_monitoring/reports/competitive_periodic_scope.py
- 修改 backend/app/geo_monitoring/reports/competitive_periodic_context.py

### 1.1 先写失败测试

添加并运行针对以下行为的测试：

1. 新 V2 快照同时保存 current.run_ids 和 previous.run_ids，二者与构建上下文时实际选中的 Run 一致。
2. 基于一份 schema v2 快照构建的报告上下文只查询指定 Run ID；在插入新的合格 Run、删除原有 Run 的项目关联、或改变当前时间后，统计结果不随实时数据变化。
3. 将实时 build_competitive_scope_snapshot 或 resolve_observation_scope 替换为抛出异常时，冻结入口仍可渲染上下文，证明它不触发实时 cohort 解析。
4. 只有当前周期与上一周期都从冻结范围构建，趋势、可比性和资料范围说明均从该范围获得。
5. 空的 previous.run_ids 被处理为明确的无对比样本范围，而不是回退查找实时上一周期数据。

先执行：

~~~powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_competitive_periodic_scope.py backend\tests\geo_monitoring\test_competitive_periodic_context.py
~~~

预期：新增用例因接口或快照字段不存在而失败；已有用例保持可运行。

### 1.2 最小实现

在 observation_scope.py 增加一个公开的冻结范围解析器，例如：

~~~python
def resolve_frozen_observation_scope(
    db: Session,
    *,
    project_id: int,
    run_ids: Sequence[int],
    prompt_ids: Sequence[int],
    platform_codes: Sequence[str],
) -> ObservationScope:
    ...
~~~

实现必须从指定的 Run ID 查询，并用项目、Prompt、平台和既有 Run 资格规则进行交叉校验。不得先调用实时 resolve_observation_scope 再过滤。缺失或不归属项目的 Run 必须产生确定性领域错误，不能静默替换为当前可用 Run。

在 competitive_periodic_scope.py 新增从冻结快照构造 CompetitiveScopeSnapshot 的入口，例如：

~~~python
def build_competitive_scope_snapshot_from_frozen(
    db: Session,
    *,
    project_id: int,
    data_scope_snapshot: dict[str, Any],
) -> CompetitiveScopeSnapshot:
    ...
~~~

该入口分别调用冻结解析器构造 current_scope 和 previous_scope，并填充 current、previous、combined 或等价的下游所需范围。原实时 build_competitive_scope_snapshot 保持供首次生成使用。

调整 competitive_periodic_context.py：

- build_data_scope_snapshot 首次生成 V2 时写入 scope_schema_version 2、当前和对比周期完整 Run ID。
- build_competitive_periodic_context 接受可选 frozen_scope_snapshot 或等价参数。传入时仅使用冻结快照，未传入时沿用实时路径。
- 趋势、可比性和章节统计使用传入的周期范围；尤其 _trend_section 不得再次调用实时观察范围解析。
- 数据范围正文和结构化快照中的完整性、边界与既有内容保持兼容。

### 1.3 验收

重新运行 1.1 的命令。新增测试应通过，且既有实时首次生成测试仍通过。

## Task 2：先用模型测试锁定版本化唯一键与历史兼容

**文件：**

- 修改 backend/tests/geo_monitoring/test_report_model_migration.py
- 修改 backend/tests/geo_monitoring/conftest.py（仅扩充报告构造辅助函数）
- 修改 backend/app/geo_monitoring/storage.py
- 新增 backend/alembic/versions/20260825_0051_geo_monitoring_0051_periodic_report_regeneration.py

### 2.1 先写失败测试

在 test_report_model_migration.py 增加以下测试：

1. 相同 project_id、report_type、period_start、period_end、format、template_code 下，generation_no 为 1 和 2 可同时写入。
2. 以上六元组加相同 generation_no 仍被数据库唯一约束拒绝。
3. generation_no 小于 1 违反检查约束。
4. supersedes_report_id 能引用同表旧版本，并可从 ORM 读取其关系或 ID。
5. 既有助手 _insert_report 的默认值仍建立 generation_no 1，从而未改的回归测试不受影响。

先执行：

~~~powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_report_model_migration.py
~~~

预期：新增约束测试先失败。

### 2.2 最小实现

在 GeoReport 模型中新增：

~~~python
generation_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
supersedes_report_id: Mapped[int | None] = mapped_column(
    ForeignKey("geo_reports.id"),
    nullable=True,
)
~~~

按项目既有风格配置前驱关系；不需要引入额外的版本组表。将现有 uq_geo_report_period 调整为包含 generation_no 的唯一键，并增加 generation_no 大于或等于 1 的数据库检查约束。

编写 revision 为 geo_monitoring_0051、down_revision 为 geo_monitoring_0050 的 Alembic 迁移：

1. 添加 generation_no，服务器默认值 1，完成历史行回填，再改为非空；迁移结束后按项目迁移规范决定是否移除 server_default，但 ORM 默认值必须保留。
2. 添加 nullable 的 supersedes_report_id 和自引用外键，建议显式命名约束以方便 downgrade。
3. 删除旧 uq_geo_report_period，创建包含 generation_no 的同名或迁移约定名称的唯一约束。
4. 添加命名检查约束。
5. downgrade 完整逆转本迁移新增的约束、外键和列，不触碰报告文件。

SQLite batch 模式和生产数据库方言均须符合当前 Alembic 环境的迁移写法。

### 2.3 验收

运行模型测试以及迁移结构验证：

~~~powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_report_model_migration.py
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
~~~

预期：只有一个头；离线 SQL 能生成、未包含硬编码 DATABASE_URL。

## Task 3：先用服务测试锁定强制再生状态机

**文件：**

- 修改 backend/tests/geo_monitoring/test_api.py
- 新增或修改 backend/tests/geo_monitoring/test_periodic_report_regeneration.py
- 修改 backend/app/geo_monitoring/reports/periodic_service.py
- 必要时修改 backend/app/geo_monitoring/reports/periodic_service.py 的导入和返回类型

### 3.1 先写失败测试

使用 ORM 和现有任务派发替身覆盖下表。测试必须检查数据库记录数、generation_no、supersedes_report_id、action、派发次数以及原报告未被修改。

| 源状态或请求 | 期望 |
| --- | --- |
| 无逻辑周期记录，force_regenerate 为 false 或 true | 新建 generation_no 1，当前创建行为不变 |
| generation_no 1 已 completed，force 为 false | 返回原记录，action completed，不派发 |
| 合格的 V2 已 completed，force 为 true | 新建 generation_no 2，parent 为旧 ID，action regenerated，只派发新 ID |
| force 新生成一次后再次 force | 从最新 completed 版本创建 generation_no 3 |
| 存在 pending 或 generating 最新版本，force 为 true | 合并为该记录，不再新建或重复派发 |
| 存在 failed 最新版本，force 为 true | 复用失败记录并按 enqueue 决定重试，不创建 generation_no 加一 |
| schema v1、current/previous 缺字段、Run ID 类型错误、元数据不一致 | HTTP 映射前抛出业务错误 40923 |
| 模板、报告类型或格式非 V2 周报 | 返回现有不支持错误或新增明确的领域错误；不能创建错误版本 |
| 删除的同逻辑周期版本 | 延续现有软删除屏障或显式删除语义；不得意外覆盖/复活旧记录 |
| 两次并发 force 请求 | 最终最多一个目标 generation_no；唯一键冲突后重新读取并合并 |

先执行：

~~~powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_periodic_report_regeneration.py backend\tests\geo_monitoring\test_api.py -k periodic
~~~

预期：新增用例先失败，现有 completed 幂等测试保持通过。

### 3.2 最小实现

扩展 PeriodicReportCreateRequest 或服务入参，默认：

~~~python
force_regenerate: bool = False
~~~

扩展 PeriodicReportTriggerResult，或通过同等显式字段返回 source_report_id；保留 report、action、enqueue 和 error 的既有语义。

在 periodic_service.py 提取纯粹、可单测的辅助逻辑：

1. 定义可版本化的报告身份：项目、报告类型、周期起止、格式、模板代码。
2. 在该身份下按 generation_no 降序（必要时 id 降序）读取最新报告；并为创建路径使用事务、行锁或数据库唯一约束回退，避免并发下产生两个同 generation_no。
3. 普通请求沿用既有 _find_existing_report 和状态处理，确保没有 force_regenerate 时可观察行为不变。
4. force 请求中：
   - 没有历史记录：走普通首次创建；
   - 最新 pending/generating：走现有合并与任务修复逻辑；
   - 最新 failed：走现有失败记录重试逻辑；
   - 最新 completed：先校验模板、类型、格式和完整 schema v2，再创建 generation_no 加一的新记录；
   - 不合格来源抛出业务错误，错误码为 40923。
5. 创建子版本时设置 supersedes_report_id，复制 period、格式、模板代码及所有冻结 data_scope_snapshot 字段。复制 report_input_snapshot、llm_fact_snapshot、llm_result_json、llm_model、llm_prompt_version、llm_generated_at 等已有 LLM 审计字段（实际字段名以模型为准），均采用深拷贝 JSON，禁止共享可变对象。
6. 用新的 report_id、generation_no 创建与旧文件不同的 storage_key / filename；不要删除、移动或覆盖前驱文件。
7. 复用现有派发入口，新增成功时 action 为 regenerated，source_report_id 为前驱 ID。不是新建时保持 completed、generating、reused 等原动作名称。

不要把来源报告 ID 作为客户端可自由指定参数；来源总是服务端按照逻辑身份选择的最新版本，避免跨项目、跨周期或过期来源被任意引用。

### 3.3 错误契约

新增并集中定义可复用错误码：

~~~text
40923  frozen_data_scope_unavailable
~~~

message 应指出该历史报告没有可用于强制再生的完整冻结数据范围；details 至少包括 report_id、scope_schema_version（若有）以及缺失或不合法的字段。不得把 Run ID、LLM 审计或敏感内容泄露到错误信息。

### 3.4 验收

重新运行 3.1 命令，随后运行相关服务和报告回归：

~~~powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_api.py backend\tests\geo_monitoring\test_report_model_migration.py backend\tests\geo_monitoring\test_periodic_report_regeneration.py
~~~

## Task 4：先用 Worker 测试锁定离线渲染与 LLM 复用

**文件：**

- 修改 backend/tests/geo_monitoring/test_report_generation_oss.py
- 修改 backend/tests/geo_monitoring/test_periodic_report_regeneration.py
- 修改 backend/app/geo_monitoring/reports/storage.py
- 必要时修改 backend/app/geo_monitoring/reports/competitive_periodic_context.py

### 4.1 先写失败测试

增加至少两条集成级测试：

1. 为已完成的 schema v2 报告创建再生子版本，随后新增一个属于项目和周期的实时 Run。运行 process_report_generation 后子版本的摘要、范围和统计仍来自原 current / previous Run ID，且 context 实时构建函数未被调用。
2. 给来源报告设置非空 llm_result_json 和审计快照，将 LLM 客户端替换为抛出异常。再生子版本仍成功生成文件，未触发 LLM，并持久化复制的审计结果。
3. 原报告 status、storage_key、file_path、data_scope_snapshot 和 LLM 审计字段在子版本处理后逐项不变。
4. 来源快照不合格时服务层已拒绝，Worker 无需通过回退实时范围补偿；如不可信任务意外进入 Worker，应明确失败并记录安全错误，而非生成采用实时数据的报告。

先执行：

~~~powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_report_generation_oss.py backend\tests\geo_monitoring\test_periodic_report_regeneration.py -k "regener or frozen"
~~~

预期：新增用例因 Worker 仍实时构建范围或尝试 LLM 而失败。

### 4.2 最小实现

调整 storage.py 的 V2 周报渲染路径：

1. 判断报告是否有 supersedes_report_id 或等价的内部再生标记。
2. 对再生版本，校验其 data_scope_snapshot 为合格 schema v2，调用 build_competitive_scope_snapshot_from_frozen，并将该对象传入 build_competitive_periodic_context。
3. 不允许 V2 再生路径把 context 重新生成的 data_scope 写回覆盖复制的冻结快照；若为了渲染补充展示字段，必须只在内存中扩展或以明确定义、不可改变 Run ID 的方式保存。
4. _ensure_competitive_report_llm_result 在 llm_result_json 已存在时继续直接返回；确认没有其它路径清空或强制再调用它。
5. 失败处理保持现有 status、error_message 和文件清理规范。前驱的对象和文件不能参与清理。

保留首次生成使用实时 build_competitive_periodic_context 的既有逻辑；不得把所有旧报告迁移为 schema v2，也不得在重新生成时回写前驱。

### 4.3 验收

重新运行 4.1 命令，并加跑 V2 相关渲染回归：

~~~powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_report_generation_oss.py backend\tests\geo_monitoring\test_competitive_periodic_context.py
~~~

## Task 5：先用 API 测试锁定请求、响应与版本列表契约

**文件：**

- 修改 backend/tests/geo_monitoring/test_api.py
- 修改 backend/tests/geo_monitoring/test_report_center_api.py
- 修改 backend/app/geo_monitoring/api/reports.py
- 必要时修改 backend/app/geo_monitoring/reports/storage.py 的 list_project_reports

### 5.1 先写失败测试

扩展 API 测试以验证：

1. POST body 未给 force_regenerate 时与当前返回保持兼容。
2. force_regenerate 为 true 且合格来源完成时，成功响应 data.action 为 regenerated，data.source_report_id 为旧记录 ID，data.report 含 generation_no 2 和 supersedes_report_id。
3. 不合格来源返回 HTTP 409，code 为 40923，并带安全的 details。
4. report 对象在列表和创建响应都含 generation_no、supersedes_report_id、is_latest 或等价显式版本信息；不存在父版本时前驱字段为 null。
5. GET reports?version_scope=all 返回所有未删除版本，默认也等价 all。
6. GET reports?version_scope=latest 对每个逻辑周期只返回 generation_no 最大的未删除版本；应用 status、type、period 与关键词筛选后再选最新版本，分页 total 与 items 相匹配。
7. version_scope 不是 all 或 latest 时获得项目既有 Pydantic 参数校验格式。
8. 响应仍不输出 llm_fact_snapshot、llm_result_json 和其它内部审计字段。

先执行：

~~~powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_api.py backend\tests\geo_monitoring\test_report_center_api.py
~~~

预期：新字段和 latest 过滤测试先失败。

### 5.2 最小实现

在 api/reports.py：

~~~python
class PeriodicReportCreateRequest(BaseModel):
    ...
    force_regenerate: bool = False
~~~

将 force_regenerate 传入服务。创建响应保留既有键，同时增加：

~~~json
{
  "action": "regenerated",
  "source_report_id": 123,
  "report": {
    "generation_no": 2,
    "supersedes_report_id": 123,
    "is_latest": true
  }
}
~~~

source_report_id 无前驱时为 null 或按现有 response_model 省略，选择一种并以测试锁定；建议显式 null 以简化客户端判定。报告序列化函数集中维护版本字段，确保单项、创建和列表不会各自漂移。LLM 内部审计字段继续排除。

GET reports 新增：

~~~python
version_scope: Literal["all", "latest"] = "all"
~~~

在 storage.py 为 latest 增加可组合查询：先应用项目、删除状态和调用方已有筛选条件，再使用窗口函数或方言兼容的子查询按逻辑身份分区、generation_no 逆序选择第一条。逻辑身份至少包括 project_id、report_type、period_start、period_end、format、template_code。单次 report_id 查询保持精确记录语义，除非现有 API 已另有版本过滤约定。

### 5.3 验收

重新运行 5.1 命令。确认默认列表断言保持原总数语义，latest 只改变显式指定该参数的结果。

## Task 6：交付文档、全链验证与变更检查

**文件：**

- 新增 docs/change-notes/periodic-report-force-regenerate.md
- 检查 docs/superpowers/specs/2026-08-25-periodic-report-force-regenerate-design.md
- 检查本计划文件

### 6.1 编写 change-note

按 AGENTS.md 的监测侧规则新增变更记录，至少包括：

- 新增 force_regenerate 请求字段、action regenerated、source_report_id、报告版本字段与 40923 错误契约。
- 冻结范围 schema v2 的双周期 Run ID 语义，以及 legacy schema v1 的限制和不回填决定。
- OSS 保留、LLM 审计复用、并发与失败重试语义。
- version_scope=all|latest 及默认 all。
- 原型影响：当前前端没有报告中心调用点，本次无前端代码变更；后续新客户端可按 latest 读取。
- 生命周期、README、配置和部署影响评估：无需新增配置、无需 worker 队列变更、数据库升级前备份数据库与报告目录。
- 实际执行过的测试、迁移验证和可能的环境限制。

不得在功能分支修改两份监测侧总文档。

### 6.2 分阶段与最终验证

每个 Task 完成后运行其验证命令。最终执行：

~~~powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_api.py backend\tests\geo_monitoring\test_report_center_api.py backend\tests\geo_monitoring\test_report_model_migration.py backend\tests\geo_monitoring\test_report_generation_oss.py backend\tests\geo_monitoring\test_competitive_periodic_scope.py backend\tests\geo_monitoring\test_competitive_periodic_context.py backend\tests\geo_monitoring\test_periodic_report_regeneration.py
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
git diff --check
git status --short
~~~

测试文件名如实施时合并到现有测试模块，应将命令调整为实际文件，但必须覆盖同等行为。若 Windows 沙箱阻止 pytest 临时目录删除，使用工作区 --basetemp .pytest-tmp 后重试，并仅在工具规则要求时申请权限。

仓库当前没有 .codegraph 目录，因此本任务不运行 CodeGraph 同步；若实施前出现该目录，则按 AGENTS.md 在源码验证后运行 codegraph status、sync、status 并报告结果。

### 6.3 完成标准

- force_regenerate 缺省时原接口的完成报告命中、pending/generating 合并、failed 重试均无行为回归。
- 合格 V2 completed 报告可生成有独立文件的新版本，旧版本记录与对象存储不变。
- 强制再生全程只使用来源 frozen snapshot 的 current 和 previous Run ID，且没有 LLM 调用。
- legacy 或损坏快照可预测地得到 40923，绝不回退到实时数据。
- 数据库唯一约束、迁移 upgrade/downgrade、并发重试和 latest 列表均经测试。
- change-note、最终测试、迁移 SQL、diff 检查和工作树状态均已如实记录。
- 不创建提交、不推送、不合并分支；由用户另行决定集成。
