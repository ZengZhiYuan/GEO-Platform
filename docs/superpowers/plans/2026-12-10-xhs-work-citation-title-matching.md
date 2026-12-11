# 指定项目小红书作品引用标题匹配 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** 为配置项目的小红书作品启用标题精确匹配，统一查询、投影、导出和报告，并正确处理同名作品与历史统计切换。

**Architecture:** 扩展现有 `work_citation_matching.py`，输出唯一的作品与引用来源匹配关系；原 URL 条件作为互斥分支继续复用。使用已有项目控制表、Dispatcher、Run/Work 投影和维护任务完成匹配代次隔离、历史重建与对账，不新建平行追踪流程。

**Tech Stack:** Python、Pydantic Settings、SQLAlchemy 2.0、Alembic、pytest；SQLite 自动化测试和隔离 PostgreSQL 并发/查询计划验证。

**Spec:** [指定项目小红书作品引用标题匹配开发设计](../specs/2026-12-10-xhs-work-citation-title-matching-design.md)。执行前同时阅读设计与本文。

**日期与状态：** 2026-12-10；待实施。新增配置、字段、函数、CLI 参数及测试均是实施目标，当前尚未提供。本次只生成实施文档，未执行下述开发、测试、迁移或回填命令。

## Global Constraints

- 用户指令与仓库 `AGENTS.md` 优先。保护当前未提交文档；未获明确要求时不创建/切换/提交/推送分支，不创建 PR，不启动子 Agent。
- 标题分支必须同时满足：项目在配置列表中、作品来源确认为小红书、采集引用来源确认为小红书。
- `quoted_text` 不参与匹配。进入标题分支后，空标题、不相等或同名歧义均不命中，也不回落 URL。
- 来源只认可 `xiaohongshu.com`、`xhslink.com` 及带点边界的子域名；AI 平台代码和 `content_social` 不等同于小红书。
- 标题按设计 §3.3 整理；不截断、不模糊匹配、不用 LLM；作品标题仍无新增长度上限。
- 同名候选先按完整项目、NULL 安全租户和未删除的小红书作品集合确定，再应用分页及 work_id 筛选。
- 事件唯一键保持 `(work_id, observation_id)`；原 `is_citation`、总/实际双口径、URL 入库去重和项目鉴权不变。
- 规则代号固定为 `url_v1`、`xhs_title_v1`；通用投影版本保持 **2**。项目匹配代次不冒充事实版本或投影请求代次。
- 配置不一致返回 `matching_policy_mismatch`；未发布重建返回 `matching_rebuild_pending`；统一 unavailable/null，不伪造零值。
- 后端命令全部使用 `backend/.venv` 显式可执行文件；自动化测试不连接真实采集平台。PostgreSQL 测试只使用既有 `MIGRATION_TEST_DATABASE_URL` 门控。
- 复用现有投影、维护与回填脚本。监测总文档在集成阶段同步；功能开发记录写监测侧 change-note，不写生成域。

## Review Focus

1. **缺失派生值与空标题：** 不能让标题分支因 NULL 值落回 URL，也不能把未回填误当作空标题；由任务 2、3、5 的测试覆盖。
2. **同名组与筛选：** 分页、仅重建一个作品、多条别名和空租户不能改变唯一性；由任务 3、6 覆盖。
3. **零结果与历史范围：** 新增同名作品、零行暂存和超过 30/180 天的旧事件必须能清理，旧任务不能重新写回；由任务 4、5、6 覆盖。
4. **多进程规则变化：** 配置热更新、多查询请求和发布前代次变化不能混合结果，也不能由旧进程反复切回规则；由任务 4、5、6 覆盖。
5. **冻结报告兼容：** 新快照记录规则时不得改变旧 V1/V2 快照的解码结果与规范 hash；由任务 7 覆盖。

---

## 0. 开工检查与文件分工

- [x] 在当前工作树执行 `git branch --show-current`、`git status --short`，记录原始改动；本计划形成时已有同主题设计文档未提交，应保留。
- [x] 检查根目录 `.codegraph/`。本次工作树没有索引；实施时若存在，按 `AGENTS.md` 优先查询，并在源码验收后同步索引；不存在则不初始化。
- [x] 局部阅读 `docs/API接口文档.md` 的“作品引用追踪”、专项前端对接文档及对应测试 fixture；确认事实、接口和迁移 head 未发生变化。
- [x] 使用 `backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads` 检查 head。本次定位到 `geo_monitoring_0069`；若已前移，先调整本计划的拟定迁移父版本和文件编号，避免制造平行 head。

| 文件 | 职责与所属任务 |
| --- | --- |
| `backend/app/core/config.py`、`.env.example` | 配置校验及默认关闭，任务 1 |
| `backend/app/geo_monitoring/services/work_citation_matching.py` | 纯函数、规则快照、来源条件、统一匹配 SELECT，任务 1、3 |
| `backend/app/geo_monitoring/models.py`、`observation_models.py`、新增 Alembic revision | 派生字段、项目匹配控制字段、索引与约束，任务 2 |
| `services/fact_normalization.py`、`services/work_citation_tracking.py` | 引用及作品写入、实时查询、证据、导出，任务 2、4、6 |
| `services/work_citation_projection.py`、`work_citation_projection_state.py` | 快照冻结、请求、交换前复核、项目切换，任务 4、5、6 |
| `services/work_citation_projection_read.py` | 两种读取模式的统一切换门禁，任务 4 |
| `services/work_citation_projection_maintenance.py`、按需修改既有 dispatch | 共用重建对账、未发布项目恢复与完成判定，任务 5、6 |
| `services/work_link_checker.py` | 来源域名变化时处理旧/新同名组，任务 6 |
| `backend/scripts/backfill_work_citation_projection.py` | 派生值回填、规则切换及重算 CLI，任务 5 |
| `backend/app/geo_monitoring/work_citation_schemas.py` | `matched_alias_type=title` 与 reason 契约注释，任务 4 |
| `backend/app/geo_monitoring/reports/` 下受影响模块 | 新报告审计元数据与旧快照兼容，任务 7 |
| 既有专项测试、专项文档、README、change-note | 对应任务回归及交付记录，任务 1～8 |

表中 `services/` 均指 `backend/app/geo_monitoring/services/`。除明确的新规则单测和本主题迁移测试外，优先扩展既有测试与 fixture；不拆分大型业务文件，不做无关重构。

## 任务 1：配置、标题整理和来源边界

**Files:** 修改 `backend/app/core/config.py`、`.env.example`、`backend/app/geo_monitoring/services/work_citation_matching.py`；扩展 `backend/tests/test_config.py`、`backend/tests/test_nacos_config.py`；新增 `backend/tests/geo_monitoring/test_work_citation_matching.py`。

**Interfaces:**

- `Settings.WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS: str = ""`。
- `Settings.parsed_work_citation_xhs_title_match_project_ids() -> frozenset[int]`。
- `normalize_work_citation_title(value: str | None) -> str | None`。
- `is_xhs_domain(domain: str | None) -> bool`；`build_xhs_domain_condition(domain_column) -> ColumnElement[bool]`。

- [x] **1.1 写失败测试。** 配置测试复用 `test_config.py` 的 `make_settings`，至少包含：

```python
def test_xhs_title_project_ids_are_strict_and_deduplicated():
    cfg = make_settings(WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS=" 101,205,101 ")
    assert cfg.parsed_work_citation_xhs_title_match_project_ids() == frozenset({101, 205})

@pytest.mark.parametrize("raw", ["0", "-1", "x", "101,,205", "101,", "9223372036854775808"])
def test_xhs_title_project_ids_reject_invalid_input(raw):
    with pytest.raises(ValidationError):
        make_settings(WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS=raw)
```

纯函数参数化断言：`None`、全空白返回 None；`" 宋城（杭州）\n攻略 "` 得到 `"宋城(杭州) 攻略"`；`"A/a 😀"` 原样保留；不将 `"杭州 宋城"` 与 `"杭州宋城"` 合并。域名覆盖主域、子域、末尾点、大小写、短链和两个伪造后缀；SQL 条件与纯函数对相同样本一致。

- [x] **1.2 运行失败验证。** 执行 `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_config.py backend\tests\geo_monitoring\test_work_citation_matching.py -k xhs`；确认失败来自新增能力缺失，而非环境或 fixture 错误。
- [x] **1.3 最小实现。** 配置在 Settings 构造阶段校验，正整数范围为 `1..9223372036854775807`；空/全空白关闭，非空列表中的空项报错。现有逗号解析器会忽略空项，不直接用于本字段。来源复用现有域名规范化，标题只转换设计指定的全角字符及空白。
- [x] **1.4 回归。** 重跑上述测试并补跑 `backend/tests/test_nacos_config.py`：非法重载保持旧配置，合法重载只更新配置，不自动发布匹配状态；在 `.env.example` 增加空默认值及切换说明。

## 任务 2：新增字段、迁移及新数据写入

**Files:** 修改 `backend/app/geo_monitoring/models.py`、`observation_models.py`、`services/fact_normalization.py`、`services/work_citation_tracking.py`；拟新增 `backend/alembic/versions/20261210_0073-geo_monitoring_0070_xhs_title_matching.py` 和 `backend/tests/geo_monitoring/test_work_citation_xhs_title_migration.py`；扩展既有模型、URL 事实与追踪 API 测试。

**Interfaces:** 消费任务 1 的标题整理函数。新增两表 `title_match_value: TEXT NULL`；项目控制表新增 `matching_policy_code='url_v1'`、`matching_generation=0`、`matching_published_generation=0`。原始 title、URL、quoted_text 及事件/日桶字段不变。

- [x] **2.1 写结构与写入测试。** 迁移测试参照 `test_work_citation_total_actual_migration.py` 的本地 MigrationContext 用法：升级后旧标题/引用/事件逐值不变，派生值为 NULL，控制状态为 `url_v1/0/0`，`published > generation` 和非法规则代号被约束拒绝。业务测试断言 `row.title_match_value == normalize_work_citation_title(row.title)`，覆盖手工创建、文件导入及 `build_citation_rows`；创建长标题仍成功，空引用标题派生为 None。
- [x] **2.2 验证失败。** 执行新增迁移测试、`test_work_citation_models.py`、`test_work_citation_urls.py` 和本任务新增的 API 用例，确认结构/派生值断言失败。迁移脚本无需人为制造执行异常。
- [x] **2.3 实现迁移及写入。** 如果父 head 仍为 0069，使用上述拟定文件及 revision 0070；否则按开工检查重新分配。新增约束 `0 <= matching_published_generation <= matching_generation` 和规则枚举约束。
- [x] **2.4 实现索引。** 引用索引命名 `ix_geo_observation_citation_title_match_observation`，键为标题前 128 字符及 observation_id；作品索引命名 `ix_geo_tracked_work_project_title_match`，键为 project_id、标题前 128 字符及 id。条件与设计 §6.1 一致，ORM 与两数据库迁移一致；PostgreSQL 按既有习惯并发建索引，支持中断重入。迁移不做大表数据回填。
- [ ] **2.5 验证。** 运行本任务用例及 `backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads`、`backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql`。在隔离数据库验证升级、索引及可回退结构；生产不自动 downgrade。保留通过输出，检查唯一 head。

## 任务 3：实现唯一的作品与来源匹配关系

**Files:** 修改 `backend/app/geo_monitoring/services/work_citation_matching.py`；扩展 `backend/tests/geo_monitoring/test_work_citation_matching.py`、`test_work_citation_projection_service.py`。

**Interfaces:**

```python
@dataclass(frozen=True)
class WorkCitationMatchPolicy:
    project_id: int
    code: Literal["url_v1", "xhs_title_v1"]
    expected_code: Literal["url_v1", "xhs_title_v1"]
    generation: int
    published_generation: int
    # unavailable_reason 属性：先判断规则不一致，再判断尚未发布。

def load_work_citation_match_policy(db: Session, project_id: int) -> WorkCitationMatchPolicy: ...

def build_work_citation_matches(
    project_id: int, *, policy: WorkCitationMatchPolicy,
    work_ids: Sequence[int] | None = None,
    observation_ids: Sequence[int] | None = None,
) -> Select: ...
```

输出列固定为 `work_id`、`citation_id`、`matched_alias_type`，每对 work/citation 一行；任务 4～7 均消费此关系。控制行缺失时按已有 `url_v1/0/0` 解释，不因读取而写数据库。未发布状态下构建关系仅供重建与审计，普通接口先经过任务 4 的门禁。

- [x] **3.1 准备原有 fixture。** 在 `test_work_citation_projection_service.py` 的 `_seed_scenario` 上增加默认关闭的 `xhs=False`、`citation_urls_differ=False` 参数，沿用原两个回答、三个来源的结构。启用时作品与三条来源均为小红书，整理后标题均为“测试文章”；第二个参数使三条来源 URL 均不等于任何作品别名。原测试保持原结果，先确认 fixture 扩展不改变默认行为。
- [x] **3.2 写失败测试。** 使用该 fixture 构造 `code=expected_code='xhs_title_v1'`、两代次均为 0 的快照，查询新关系并断言 `len(rows) == 3`、`{r.matched_alias_type for r in rows} == {'title'}`。相同数据改成 url_v1 后断言无命中。新增 `test_xhs_same_url_with_empty_or_different_title_does_not_fallback`，即使 URL 相等也断言 `rows == []`。
- [x] **3.3 补齐边界失败用例。** `test_xhs_duplicate_title_ignores_work_id_filter` 只选 A 但完整库存含 A/B 时断言无命中；覆盖空租户与另一租户同名、多别名、软删除、非小红书同名、标题前 128 字符相同但后缀不同，以及 quoted_text 改动不影响结果。
- [x] **3.4 运行失败验证。** 执行 `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_matching.py backend\tests\geo_monitoring\test_work_citation_projection_service.py -k xhs`；确认新匹配行为失败。
- [x] **3.5 最小实现并回归。** SQL 先从完整库存按项目、NULL 安全租户、完整整理标题分组；标题前缀用于索引，完整值用于判等。URL 分支明确排除“项目启用且双方小红书”的组合；标题分支不连接 URL 别名表。保留旧 URL helper，URL 多别名命中方式沿用原选择规则，统一去重。重跑新增及原 URL/legacy 用例。

## 任务 4：统一读写入口与项目匹配代次隔离

**Files:** 修改 `services/work_citation_tracking.py`、`work_citation_projection.py`、`work_citation_projection_state.py`、`work_citation_projection_read.py`、`backend/app/geo_monitoring/work_citation_schemas.py`；扩展 `test_work_citation_projection_state.py`、`test_work_citation_projection_service.py`、`test_work_citation_projection_api.py`、`test_work_citation_tracking_api.py` 和 worker 相关测试。

**Interfaces:** 消费任务 3 的快照及关系。在现有状态模块增加：

```python
def begin_work_citation_matching_change(
    db: Session, project_id: int, *, policy_code: str,
    expected_generation: int, force_new_generation: bool = False,
) -> WorkCitationMatchPolicy: ...

def publish_work_citation_matching(
    db: Session, snapshot: WorkCitationMatchPolicy, *, expected_source_generation: int,
) -> bool: ...
```

两个写函数只登记/条件更新控制状态，不 commit、不发消息。begin 先以冲突不覆盖方式确保项目控制行存在，再锁定该行；对规则变化或 force 增代，未 force 且相同目标未发布时恢复原代，同目标已发布且未 force 时保持幂等。发布函数仅由完成任务 5 审计的流程调用，按目标规则、匹配代次和审计冻结的 source_generation 做条件更新。普通请求、配置重载和 Actor 不调用 begin。

- [x] **4.1 写状态及门禁失败测试。** 数据库 url_v1、配置启用时断言 reason 为 `matching_policy_mismatch`；规则相同且 `generation=2,published=1` 时断言 `matching_rebuild_pending`。过期快照调用 publish 返回 False，发布代次不变；未配置的既有项目不被要求重算。
- [x] **4.2 写跨接口失败测试。** 相同时间/平台范围下覆盖概览、列表、详情、证据、趋势与导出；对不可用分支断言 `calculated_period is None`、引用计数为 None、趋势/证据为空、库存数仍为整数。两种读取模式均执行，保留趋势接口原有能力开关契约，不因本需求新增接口可用性。
- [x] **4.3 写旧任务失败测试。** 暂存后更换规则或匹配代次，Run/Work Actor 都必须丢弃暂存且不修改事件/日桶；另加暂存为零行时的复现。使用已有快照断言旧事件逐值未被失败交换覆盖。
- [x] **4.4 运行本任务新增用例确认失败。** 使用对应测试文件的 `-k 'xhs or matching'`；新用例统一包含其中一个词，避免筛选实际未收集用例。
- [x] **4.5 接入全部入口。** 按设计 §5.2 修改四个投影构建入口、实时事件关系、证据和两种导出；一次业务请求只冻结一次快照。输出标题命中的 `matched_alias_type='title'`，数据库 URL 别名仍只保留原三种类型。
- [x] **4.6 实现代次复核。** 扩展 `WorkProjectionClaim` 和 Run 内部冻结输入以携带 matching policy/generation；现有 `_load_alias_fingerprint` 保留入口名但纳入作品标题、来源和相关同名组信息，回填 finalize 使用同一入口。交换阶段按既有 token/作品锁协议核对匹配输入；匹配代次变化复用 `projection_generation_superseded`，配置与目标不符复用 `projection_scope_mismatch`，不随意新增错误码。
- [x] **4.7 实现统一读门禁并回归。** 多查询返回前复核快照，变代则丢弃本次结果；原 source_generation 检查继续保留。项目暂停只用于规则/同名组重建，不扩展普通新作品的回看暂停范围。重跑本任务测试文件、`backend/tests/worker/test_work_citation_projection_actor.py` 及原总/实际五接口用例。

## 任务 5：历史派生值、规则切换及共用对账

**Files:** 修改 `backend/scripts/backfill_work_citation_projection.py`、`services/work_citation_projection_maintenance.py`、按需扩展任务 4 状态入口；扩展 `backend/tests/scripts/test_work_citation_projection_backfill.py`、`backend/tests/geo_monitoring/test_work_citation_projection_maintenance.py`。

**Interfaces:** 在原 `run(...)` 末尾增加可选参数 `backfill_title_values: bool=False`、`switch_matching_policy: str|None=None`、`expected_matching_generation: int|None=None`，原调用保持可用。CLI 新增：

| 参数 | 约束 |
| --- | --- |
| `--backfill-title-values` | 派生值操作；必须指定项目和起止范围；与 switch、bootstrap、finalize 模式互斥 |
| `--switch-matching-policy {url_v1,xhs_title_v1}` | 明确目标规则，必须与当前进程配置一致；必须指定项目和起止范围；与 run-id、派生值独立模式及 bootstrap/finalize 模式互斥 |
| `--expected-matching-generation N` | switch 的 apply 模式必填；N 为 dry-run 读取的当前匹配代次；仅用于 switch，不复用原 resume_cursor |

两种新模式均默认 dry-run，只有 `--apply` 写库；新模式要求 `start_at < end_at <= 本轮冻结的当前时刻` 且两端有时区，旧模式时间处理保持不变。switch 在成功重建和对账后自动尝试发布；失败保留未发布状态，重跑相同目标恢复同一代。原 `--resume-cursor` 仍只服务原引导模式。

在维护模块增加 `audit_matching_rebuild(db, *, policy, start_at, end_at) -> dict[str, int]`，供脚本和任务 6 的后台完成判定共用；与原 `_check_reconcile_batch` 复用集合查询和日桶比较，避免复制第二套匹配算法。

- [x] **5.1 写 CLI 与只读测试。** 新增 `test_xhs_title_values_dry_run_writes_nothing` 和 `test_xhs_policy_switch_dry_run_writes_nothing`：对比调用前后标题、派生值、控制状态、事件及日桶。测试缺项目、缺一端时间、未来结束时间越界、错误代次、目标与配置不符和冲突参数，均拒绝写入。空标题与未回填分别统计。
- [x] **5.2 写重建失败测试。** 同 URL 不同标题的旧事件应清零并删除旧日桶；超过 180 天的同标题新来源也能新增事件。覆盖零事件有效快照、跨日部分范围保留其他事件、无旧事件但有原始来源的 Run、批次中断、重复执行，以及审计后发布前代次变化不发布。
- [x] **5.3 验证失败。** 执行 `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scripts\test_work_citation_projection_backfill.py -k 'xhs or matching'`；检查失败来自参数或行为缺失。
- [x] **5.4 实现派生值批处理。** 作品侧覆盖项目完整有效库存，不能仅按作品创建时间裁剪；引用侧通过合格 Run 的业务时间范围连接 Observation。对比整理函数的预期结果与派生值，补齐缺失并修正不一致的派生值；整理后为空的标题保持 None，归为空标题而非未回填。来源缺失仅使用既有本地规范化入口可确定的信息，未知来源单独报告，不猜测或联网。
- [x] **5.5 实现切换与恢复。** 开始前核对 expected 代次并冻结上界；登记目标后重建相关 Run/Work，匹配由有变无也替换旧事件。原 `_raw_expected_event_count`、`_expected_event_values` 改用任务 3 关系，保留既有总/actual 对账输出键。新输出仅增加 `matching` 对象，包含 `policy_before`、`policy_target`、`generation`、`target_generation`、`published`、`title_values_missing`、`empty_titles`、`unknown_sources`、`duplicate_groups`、`duplicate_works`、`expected_events_before/after`、`expected_actual_events_before/after`、`coverage_start_at/end_at`；其中 generation 为操作开始时数据库的当前代次，target_generation 为预计或实际登记的目标代次，dry-run 不提前增加 generation。
- [x] **5.6 实现审计与发布。** 从原始合格来源与旧事件并集确定必要历史，验证 work/citation 派生值和完整事件集合、每事件来源数、actual 数、日桶、Prompt 去重、时间和覆盖。审计开始/结束核对 source_generation 和匹配快照，将确认的 source_generation 返回调用方。范围外仍有会对外提供的旧数据时拒绝发布；30/180 天默认值不能替代完整范围。未完成/失败请求、任一代次变化或任一差异非零，均不得推进发布代次；审计通过后调用任务 4 的条件发布，测试事实代次变化同样拒绝发布。
- [ ] **5.7 回归。** 运行完整脚本与维护测试文件，确认旧命令参数、原输出键及原 finalize 行为保留。新增模式的重复执行、单批回滚和崩溃后恢复有验证结果。

## 任务 6：同名组变化与后台自动恢复

**Files:** 修改 `services/work_citation_tracking.py`、`work_link_checker.py`、`work_citation_projection_state.py`、`work_citation_projection_maintenance.py`、按需修改既有 recovery/dispatch；扩展 `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`、`test_work_link_checker.py`、`test_work_citation_projection_state.py`、`test_work_citation_projection_maintenance.py`、`test_work_citation_projection_dispatch.py` 和 `test_work_citation_projection_postgres.py`。

**Interfaces:** 在状态模块定义 `XhsTitleGroupKey = tuple[int | None, str]`，表示租户和完整整理标题；新增 `request_xhs_title_group_rebuild(db, *, project_id: int, group_keys: Sequence[XhsTitleGroupKey], expected_generation: int) -> int`，返回登记后的匹配代次。不 commit，不发消息。为现有 `request_work_projection` 增加可选 `window_start_at: datetime | None=None`，None 保持原默认窗口，匹配组重建传入必要历史起点。

- [x] **6.1 写生命周期失败测试。** `test_xhs_adding_duplicate_clears_existing_history`：先让 A 获得两个回答的引用，再新增同名 B；断言匹配代次增加、读取进入 pending，后台重建后 A/B 引用事件均为 0。`test_xhs_deleting_duplicate_restores_unique_work` 删除 B 后断言 A 恢复两个事件，且其 180 天之前的有效历史也恢复。
- [ ] **6.2 补来源和恢复失败测试。** 批量 URL 修改、小红书域名进入/退出、链接检查回写域名均处理旧/新组；新唯一作品仍走原 new_work 流程。包含原来无事件的候选 Run、删除作品 purge、重复提交、消息投递失败后恢复扫描、重建失败保持未发布，以及进程重启后从数据库状态恢复。
- [x] **6.3 验证失败。** 在对应文件运行新增 `-k xhs` 用例；生命周期测试先用 SQLite 验证确定性结果，锁行为留到下一步的 PostgreSQL 用例。
- [x] **6.4 实现事务内登记。** 仅已登记为 xhs_title_v1 且与配置一致的项目触发标题组失效；url_v1 项目保留原写入行为，配置不一致由统一门禁处理。库存变更先确保项目控制行存在并锁行判断组成员，再按 ID 升序锁受影响的既有作品。比较完整旧/新组，只在既有归属发生变化时 force 增代；每事务对同一项目合并一次。写入/删除、匹配代次和重建请求同事务提交，失败整体回滚。
- [x] **6.5 实现历史请求与自动发布。** 成员查询包含原链接状态不佳作品，不受页面/单作品筛选影响。Run 候选取旧事件与原始来源并集，失效旧 token；Work 请求原因用 `matching_changed`、优先级 2，窗口覆盖必要历史。复用现有任务状态持久记录待处理工作；既有恢复/维护任务在发现未发布项目且请求完成时调用任务 5 的完整审计与条件发布，不新建调度任务、不要求正常用户写入后手工跑脚本。
- [x] **6.6 验证持久恢复。** 若新变化打断旧轮重建，合并旧待处理范围，不能用新请求的 30 天默认窗口缩短旧任务范围。后台发布前重新核对配置、代次、候选 Run、事件和日桶；有缺口继续排期，不将“队列为空”等同于审计通过。
- [ ] **6.7 PostgreSQL 并发验收。** 在 `test_work_citation_projection_postgres.py` 增加并发导入同名作品、零行暂存后删除同名成员、配置切换时旧任务提交等复现；保留 `test_pg_different_work_ids_commit_in_parallel`、已有升序锁和超时用例。Actor 不因新增项目写锁而持锁等待全部计算；任何锁顺序调整必须同时通过旧并发用例。
- [x] **6.8 回归。** 运行本任务涉及的 API、链接检查、状态、维护和 dispatch 测试；数据库并发与查询计划测试无连接时单列 SKIP，不宣称通过。

## 任务 7：报告冻结兼容与跨入口验收

**Files:** 修改 `backend/app/geo_monitoring/reports/competitive_periodic_work_citation_history.py`、`competitive_periodic_work_citations.py`、`weekly_operations_facts.py` 及实际冻结它们的入口；扩展 `backend/tests/geo_monitoring/reports/test_competitive_periodic_work_citation_history.py`、`test_competitive_periodic_work_citations.py`、`test_periodic_report_regeneration.py`、`test_weekly_operations_facts.py`；扩展投影 API/性能测试。

**Interfaces:** 新报告内部元数据采用 `matching_policy={"code": "url_v1" | "xhs_title_v1", "generation": int}`，只记录已发布代次；定义 `WorkCitationMatchingPolicyMetadata` 模型约束两个规则代号与非负 generation。2.6 历史快照新增 `WorkCitationHistorySnapshotV3`，`schema_version='3.0'`，章节结构复用 V2 并增加此根元数据；该字段必须出现，仅当章节状态不可用时允许为 None。V1/V2 模型与解码结果保持原样。周报运营事实包新增根字段 matching_policy，采用同一元数据结构，并将 `WEEKLY_OPERATIONS_FACTS_SCHEMA_VERSION` 从 2 升为 3；范围及外层冻结容器版本不随之升级，旧事实包读取不补写该字段。这里的事实包/快照 schema 版本与通用投影版本 2 不同。

- [x] **7.1 写冻结失败测试。** 可用的新快照必须带已发布的 matching_policy，不可用时明确为 None；规则切换后读取新事实的新报告使用新代，已有 V1/V2 快照仍输出原字典，规范 hash 与输入旧基线相同。强制再生复用父快照的路径不访问实时匹配，不把配置改动误当作旧快照损坏。
- [x] **7.2 写跨入口失败测试。** 标题命中的证据返回 `matched_alias_type='title'`；概览、全部分页作品、趋势、XLSX 和新报告在同范围下可对账；true/false 混合只产生一个总事件，actual 由 true 决定。重建不可用时 XLSX 统计格为空，新报告沿用既有不可用处理，不显示假 0。
- [x] **7.3 运行失败验证。** 运行上述新报告用例及投影 API 中新增 xhs 用例，保留失败输出。
- [x] **7.4 实现兼容。** V3 加入快照解码映射，V1/V2 不增加会出现在 model_dump 的默认字段；构建新快照时冻结 policy，结束前复核代次。报告事实构建先检查任务 4 门禁；技术元数据不进入正文，历史冻结文件不回填。事实包 V3 在构建函数根对象写入 matching_policy，消费旧 V1/V2 的入口保留原内容，不以当前配置补猜旧规则；快照或新事实包表达 unavailable 时元数据为 None，不能把目标代次冒充已发布代次。
- [ ] **7.5 回归与性能。** 执行本任务测试文件和 `test_work_citation_projection_performance_contract.py`。分页从 10 到 50 件不产生逐作品新增 SELECT，长公共前缀仍比较完整标题；在隔离 PostgreSQL 上用既有 EXPLAIN 模式核对标题前缀索引、时间/租户条件，不以强制关闭顺序扫描代替实际计划判断。

## 任务 8：文档、部署步骤与最终交付

**Files:** 新增 `docs/change-notes/work-citation-xhs-title-matching.md`；更新 `README.md`、`docs/geo-monitor/作品引用追踪前端对接接口文档.md`、`docs/geo-monitor/作品引用追踪生产环境实施说明.md` 和 `.env.example`。设计和本文只按实施事实修正，不宣称未执行的结果。

**Interfaces:** 消费任务 1～7 的实际配置、CLI、数据库迁移、API 枚举及验证输出；不新增 API 路径，不另建回填脚本。

- [x] **8.1 核对契约。** change-note 写明 `matched_alias_type=title`、两个 query_scope reason、配置范围、歧义时暂不归属、历史重建及报告影响。检索实际调用方是否穷尽枚举；仅对证实受影响的消费者做必要联动，前端改动才运行其现有检查。
- [x] **8.2 写发布流程。** 顺序固定为备份/核对项目范围 → 空配置部署兼容版本与迁移 → dry-run/回填标题派生值 → 排空旧任务并统一进程配置 → dry-run 目标规则 → apply 切换重建 → 零差异后发布 → 跨接口核查。Nacos 配置变化也遵守此顺序。
- [x] **8.3 写回滚流程。** 所有进程配置改回 url_v1 目标，使用新版本重建和对账，发布成功后才回退旧应用；保留新增数据库结构。失败时保持不可用并恢复重建，不删除原事实或运行 `docker compose down -v`。
- [x] **8.4 完成最终验证。** 先确认各任务专项通过，再运行下节必要的整体验证。记录实际通过数、失败、SKIP 和未执行项，不将建议命令当作已执行证据。
- [x] **8.5 检查文档与范围。** 检查本地引用、标题结构、UTF-8、敏感信息及 `git diff --check`；查看最终 status/diff，确认只包含本主题及原有未提交文档。源码改动按仓库要求同步已有 CodeGraph；无索引则跳过。
- [x] **8.6 交付。** 提供文件清单、测试结果、迁移/回填 dry-run 结果和剩余发布条件。没有用户明确授权，不自动提交、合并、推送或执行生产变更。

## 验证命令与部署调用模板

以下全部是**实施后执行的命令**，本次文档交付没有运行。工作目录为仓库根目录。

```powershell
# 配置、匹配、查询与投影专项；先确保新增测试已落地。
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_config.py backend\tests\test_nacos_config.py backend\tests\geo_monitoring\test_work_citation_matching.py backend\tests\geo_monitoring\test_work_citation_xhs_title_migration.py backend\tests\geo_monitoring\test_work_citation_tracking_api.py backend\tests\geo_monitoring\test_work_citation_projection_state.py backend\tests\geo_monitoring\test_work_citation_projection_service.py backend\tests\geo_monitoring\test_work_citation_projection_api.py backend\tests\scripts\test_work_citation_projection_backfill.py --basetemp .pytest-tmp-xhs-title

# 根据任务 6、7 的实际影响补跑链接检查、维护、dispatch、worker 和报告专项。
# 隔离 PostgreSQL：只有 MIGRATION_TEST_DATABASE_URL 配置正确时才执行数据库用例。
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_projection_postgres.py backend\tests\geo_monitoring\test_work_citation_projection_performance_contract.py --basetemp .pytest-tmp-xhs-title-pg

backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
git diff --check
```

以下 CLI 模板的参数由任务 5 新增，**当前版本不能直接使用**。调用前设置真实的 `$xhsProjectId`、`$xhsHistoryStart`、`$xhsHistoryEnd`；时间为带时区 ISO 8601，范围覆盖全部要保留的历史。`$xhsObservedGeneration` 必须来自目标环境最新 dry-run 的当前代次。模板不填入实际数据库地址或凭证。

```powershell
# 派生值预览；追加 --apply 才写入派生值，不切换规则。
backend\.venv\Scripts\python.exe backend\scripts\backfill_work_citation_projection.py --project-id $xhsProjectId --start-at $xhsHistoryStart --end-at $xhsHistoryEnd --backfill-title-values

# 所有相关进程配置一致后，预览目标规则与历史差异。
backend\.venv\Scripts\python.exe backend\scripts\backfill_work_citation_projection.py --project-id $xhsProjectId --start-at $xhsHistoryStart --end-at $xhsHistoryEnd --switch-matching-policy xhs_title_v1

# 确认输入代次后受控执行；仅对账通过才发布。
backend\.venv\Scripts\python.exe backend\scripts\backfill_work_citation_projection.py --project-id $xhsProjectId --start-at $xhsHistoryStart --end-at $xhsHistoryEnd --switch-matching-policy xhs_title_v1 --expected-matching-generation $xhsObservedGeneration --apply
```

回切时统一移出项目配置，再将 switch 目标改为 `url_v1`，重新 dry-run 读取代次并执行完整重算。任何模式不得通过手工修改 published_generation 跳过对账。

## 设计覆盖与交付检查

| 设计章节 | 实施任务 | 必须留下的证据 |
| --- | --- | --- |
| §1～4 业务、隔离、配置 | 1、3、6 | 严格配置及来源/标题/同名样本断言 |
| §5 统一匹配与接入 | 3、4、7 | URL/标题互斥、跨入口来源集合一致 |
| §6 字段、索引、匹配状态 | 2、4 | 迁移与旧值不变、约束、查询计划 |
| §7 切换、组变化、并发 | 4、5、6 | 旧任务拒绝发布、同名生命周期、持久恢复、PG 并发 |
| §8 API、导出、报告 | 4、7、8 | 新枚举、不可用契约、V1/V2 hash 与新 V3 元数据 |
| §9 历史与回滚 | 5、8 | dry-run 零写入、完整历史对账、幂等恢复与回切步骤 |
| §10～12 实施、验收、边界 | 1～8 | 已运行检查、SKIP/未执行项、风险和文档齐全 |

只有任务与证据均完成后才把功能标为已实现。标题同名的外部误匹配和标题改写的漏匹配仍属于设计已说明的边界，不以测试通过承诺消除。
