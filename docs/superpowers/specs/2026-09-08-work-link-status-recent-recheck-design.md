# 作品链接状态与近 30 天周期复查设计

**状态：** 已实施

**日期：** 2026-09-08

**领域归属：** GEO 监测（`geo_monitoring`）

**关联设计：** [作品引用链接验活受控代理开发设计](./作品引用链接验活受控代理开发设计.md)

## 1. 背景

作品 URL 的下架风险主要集中在发布后的前 30 天。平台审核、内容合规或发布方主动调整可能导致新作品在这一阶段不可达；作品持续存在超过 30 天后，被迫下架的概率已足够低，不再需要持续消耗代理与 Worker 容量进行每日复查。

当前实现存在两处与上述业务事实不一致的行为：

1. 手工新增和批量导入在持久化时显式写入 `link_status="normal"`，即使 URL 尚未完成首次检查，接口也会提前展示为“正常”；
2. 每日 04:00 周期复查按 `next_check_at` 选择全部到期作品，没有限制作品创建时间。默认每天复查一次时，执行效果接近全部存量作品每日复查。

受控链接检查代理和独立 `work_link_check` Worker 已部署，新增作品可以先表达真实的“尚未检查”状态，再由异步检查结果确定链接状态。因此本设计同时调整新增状态语义和每日周期复查范围。

## 2. 目标与非目标

### 2.1 目标

- 手工新增与批量导入的作品统一以 `checking` 作为初始链接状态；
- 首次检查完成前不得把尚未验证的 URL 表示为 `normal`；
- 每日周期复查只检查维护边界前滚动 30 天内创建且已经完成过至少一次检查的到期作品；
- 保持首次检查、消息补偿、租约、幂等认领和确定性抖动机制不变；
- 保持历史引用事实与链接健康状态解耦，链接失效不得删除或改写引用证据。

### 2.2 非目标

- 不改变作品 URL 的标准化、去重、redirect/canonical 别名和网页元数据提取规则；
- 不改变新增作品的首次检查覆盖范围，所有新增作品仍需检查；
- 不扩展列表筛选枚举，`checking` 与 `unknown` 仍只在“全部”结果中出现；
- 不批量重写已经完成过检查的存量作品状态；
- 不增加数据库字段，不引入新的调度任务或队列；
- 不修改链接检查代理、防火墙和 deadline 签名协议。

## 3. 当前实现事实

### 3.1 新增作品

`backend/app/geo_monitoring/services/work_citation_tracking.py::create_works` 是手工新增和批量导入的共享创建入口。当前业务代码显式写入 `link_status="normal"`，覆盖了 `TrackedWork.link_status` 已有的 ORM 与数据库默认值 `checking`。

事务提交后，在作品追踪和链接检查开关均开启时，创建路径逐个向 `work_link_check` 队列投递首次检查。直接投递失败不会回滚作品；恢复任务会根据 `last_checked_at`、`next_check_at` 和 `link_check_dispatch_token` 补派从未完成的首次检查。

### 3.2 首次检查恢复

`work_link_check_scan_callback` 只处理 `last_checked_at IS NULL` 的作品。其候选条件不依赖 `link_status`，因此将新增默认值从 `normal` 改为 `checking` 不会改变补派范围：

- 从未预订：`link_check_dispatch_token IS NULL AND next_check_at IS NULL`；
- 租约过期：`next_check_at <= now`；
- 有效租约仍在未来：不重复派发。

### 3.3 每日周期复查

`dispatch_periodic_link_rechecks` 当前选择：

```text
is_deleted = false
AND last_checked_at IS NOT NULL
AND next_check_at IS NOT NULL
AND next_check_at <= maintenance_boundary
```

候选按 `next_check_at, id` 排序，最多选择 `WORK_CITATION_MAINTENANCE_MAX_CANDIDATES` 条，并使用确定性抖动分散到维护窗口内执行。当前条件没有 `created_at` 限制。

## 4. 设计决策

### 4.1 新增作品初始状态改为 `checking`

`create_works` 创建 `TrackedWork` 时显式写入：

```python
link_status="checking"
```

手工新增与批量导入继续复用同一入口，不允许分别维护默认状态。创建响应中的 `items[].link_status` 为 `checking`，`items[].link_status_label` 为“待检查”。

初始状态不根据 `check_tracked_work_link.send()` 是否成功而变化。消息发送发生在数据库提交之后，发送失败只影响响应中的 `link_check_queued`，作品继续保持 `checking`，等待恢复扫描补派。这可以避免在 Broker 或 Worker 异常时产生未经验证的 `normal` 数据。

如果链接检查能力被关闭，新作品会保持“待检查”。这是“尚未取得检查结论”的真实表达，不允许以 `normal` 作为功能关闭时的回退值。生产环境启用此能力时仍须满足既有代理、Worker 和防火墙启动门禁。

### 4.2 链接状态转换

链接检查写回继续使用当前四个状态：

| 前置或结果 | 写回状态 | 说明 |
| --- | --- | --- |
| 新增或导入，尚未检查 | `checking` | 不提前假定链接正常 |
| HTTP 2xx、401、403、405、429 | `normal` | URL 可访问或服务端明确响应，连续失败数清零 |
| URL 违反公网 HTTP(S) 安全边界 | `invalid` | 确定性非法，立即失效 |
| 当前 HTTP 404/410，且连续失败数为 1 | 保持原状态 | 新作品保持 `checking`，历史正常作品保持 `normal`，避免单次短暂响应造成误判 |
| 当前 HTTP 404/410，且连续失败数达到 2 | `invalid` | 沿用现有“失败计数达到二次后判定失效”的口径 |
| 第一次或第二次瞬时请求失败 | 保持原状态 | 包括超时、连接错误、代理异常等 |
| 连续第三次瞬时请求失败 | `unknown` | 无法形成可达性结论，页面仍显示“待检查” |
| 后续检查重新成功 | `normal` | 允许从 `checking`、`unknown`、`invalid` 恢复 |

现有 404/410 判断依赖 `previous_status == "normal"` 才保留第一次失败。初始状态改为 `checking` 后，这会导致新作品第一次 404/410 立即进入 `invalid`。实施时必须将判断改为以通用 `consecutive_failures` 为阈值，不能再用前一状态决定是否允许第一次确认：

```text
consecutive_failures += 1
if consecutive_failures >= 2:
    link_status = invalid
else:
    link_status = previous_status
```

瞬时失败继续沿用三次阈值。每次显式检查无论成功或失败都记录 `last_checked_at`、`check_error_code` 和下一次维护边界；Worker 在外部 HTTP 请求期间不持有数据库事务。

### 4.3 新增周期复查窗口配置

新增配置：

```env
WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS=30
```

建议配置定义为正整数，默认 30，允许范围 1～365。它与已有配置职责不同：

| 配置 | 职责 |
| --- | --- |
| `WORK_TRACKING_LINK_CHECK_RECHECK_DAYS` | 同一作品两次周期复查之间相隔多少个维护业务日 |
| `WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS` | 每日周期复查允许覆盖创建后多少天内的作品 |

不得使用 `WORK_TRACKING_LINK_CHECK_RECHECK_DAYS=30` 替代新配置；该设置表示“所有作品每 30 天复查一次”，不表示“每天只复查近 30 天作品”。

### 4.4 30 天窗口口径

窗口以每日维护任务的计划执行边界 `maintenance_boundary` 为唯一时间基准：

```text
window_start = maintenance_boundary - timedelta(
    days=WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS
)
```

候选增加以下条件：

```text
created_at >= window_start
```

边界采用左闭区间：精确创建满 30 天的作品仍纳入当次维护；下一次维护时自然退出。`maintenance_boundary` 与数据库时间比较均使用 aware UTC，避免应用当前时间、服务器本地时区或消息实际消费时间改变候选集合。

完整周期复查候选谓词为：

```text
is_deleted = false
AND last_checked_at IS NOT NULL
AND next_check_at IS NOT NULL
AND next_check_at <= maintenance_boundary
AND created_at >= window_start
```

候选 SELECT 与预订 token 的 UPDATE/CAS 必须复用完全相同的完整条件，防止作品在查询和预订之间因删除、复查时间或租约并发变化而被错误认领。30 天截止时间在一轮维护中固定使用同一个 `window_start`。已经在维护边界被合法预订的消息，即使因抖动延迟到稍后执行，也允许完成；Actor 不再次按消费时间检查 30 天窗口。

### 4.5 退出窗口后的状态

作品超过周期复查窗口后：

- 保留最后一次 `link_status`、`last_http_status`、`last_checked_at`、`check_error_code`、`resolved_url`、`canonical_url` 和连续失败次数；
- 不把状态自动改为 `normal`、`unknown` 或其他值；
- 不取消发布前已合法预订或已在执行的检查；
- 不修改历史引用事实和别名；
- 不清空 `next_check_at`。

保留 `next_check_at` 可以在未来扩大窗口配置时让到期作品自然重新进入候选，也避免为本次修改增加数据迁移或额外批量写入。此后 `next_check_at` 只表示链接检查器计算出的下一维护边界；是否实际具备周期复查资格，还必须结合 `created_at` 窗口判断。

## 5. 数据流

### 5.1 新增与首次检查

```text
新增/导入请求
  → 事务内创建 TrackedWork(link_status=checking)
  → 提交作品与 submitted alias
  → 逐个投递首次检查
      → 成功投递：Worker 认领并检查
      → 投递失败：保持 checking，由首次检查恢复扫描补派
  → Worker 按检查结果写回 link_status 和网页元数据
```

### 5.2 每日周期复查

```text
每日维护计划边界
  → 计算 window_start = maintenance_boundary - 30 days
  → 查询“已检查 + 已到期 + 创建时间在窗口内”的作品
  → token CAS 预订
  → 按 work_id + maintenance_date 计算确定性抖动
  → 投递 work_link_check 队列
  → Worker 检查并写回状态与下一维护边界
```

## 6. 并发、补偿与失败处理

### 6.1 幂等与租约

- 首次直接投递继续使用 `dispatch_token=None` 的既有认领条件；
- 首次检查恢复扫描继续以 `last_checked_at IS NULL` 和租约状态为准；
- 周期复查继续先写入 `link_check_dispatch_token` 与交付租约，再发送消息；
- Actor 继续使用 token CAS，仅当前 token 能执行有效写回；
- 30 天条件只参与每日候选选择和预订，不改变 Actor 的消息幂等协议。

### 6.2 投递失败

周期复查消息发送失败时，继续按 token CAS 将未发送预订恢复为：

```text
next_check_at = now
link_check_dispatch_token = NULL
```

如果作品在下一维护日已经超过 30 天窗口，它将不再重新投递；这符合“只复查近 30 天作品”的业务规则。已经完成首次检查的作品不进入 60 秒首次检查恢复扫描。

### 6.3 容量与排序

- 保持 `WORK_CITATION_MAINTENANCE_MAX_CANDIDATES` 单次上限；
- 保持 `next_check_at ASC, id ASC` 排序，优先处理最早到期作品；
- 保持 `WORK_TRACKING_LINK_CHECK_JITTER_SECONDS` 抖动窗口；
- 本次不新增索引。实施后使用生产同量级数据执行 PostgreSQL `EXPLAIN (ANALYZE, BUFFERS)`；只有现有 `next_check_at` 索引无法满足候选查询时，再单独设计局部复合索引及 Alembic migration。

## 7. 兼容性与数据处理

### 7.1 API 与前端

API 字段和枚举不变，但新增响应行为发生变化：

- 新增/导入响应由 `normal` / “正常”改为 `checking` / “待检查”；
- 列表与详情在首次检查完成前同样展示“待检查”；
- 状态筛选仍只接受 `normal`、`invalid`；“全部”结果可以包含 `checking`、`unknown`；
- `link_check_queued` 保持现有含义，仅表示创建请求中的直接投递是否成功，不代表最终检查结论。

### 7.2 存量数据

- 已完成检查（`last_checked_at IS NOT NULL`）且创建超过 30 天的作品，从新版本首次每日维护开始自然排除；
- 已完成检查且仍在 30 天窗口内的作品继续按 `next_check_at` 复查；
- 从未完成首次检查（`last_checked_at IS NULL`）的存量作品仍由首次检查恢复扫描处理，不受创建时间限制；
- 不批量把存量 `normal` 改为 `checking`，避免无依据覆盖已有状态；如需纠正历史上从未检查却为 `normal` 的记录，应另行制定可审计的数据修复操作。

### 7.3 数据库

`geo_tracked_work.link_status` 的检查约束和默认值已经包含 `checking`，30 天窗口使用现有 `created_at` 字段。本次基线不需要数据库结构迁移或数据迁移。

## 8. 实施范围

| 文件 | 修改内容 |
| --- | --- |
| `backend/app/core/config.py` | 新增并校验 `WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS` |
| `backend/app/geo_monitoring/services/work_citation_tracking.py` | 新增/导入统一默认 `link_status="checking"`；修正相关注释 |
| `backend/app/geo_monitoring/services/work_link_checker.py` | 周期候选和 CAS 增加创建窗口；404/410 改为按连续失败次数判定 |
| `backend/tests/geo_monitoring/test_work_citation_tracking_api.py` | 更新新增/导入默认状态测试 |
| `backend/tests/geo_monitoring/test_work_link_checker.py` | 增加状态转换、窗口边界、排除与补偿测试 |
| `.env.example` | 增加新配置及与 `RECHECK_DAYS` 的区别说明 |
| `README.md` | 更新链接周期复查范围与配置说明 |
| `docs/geo-monitor/作品引用追踪前端对接接口文档.md` | 更新新增状态展示与状态机说明 |
| `docs/geo-monitor/AI应用监测平台操作手册.md` | 更新新增待检查和仅近 30 天周期复查规则 |
| `docs/change-notes/<实现主题>.md` | 实施时记录接口行为、配置、前端和生命周期影响 |

实际实施合入 `test` 或指定文档集成分支后，应依据代码和 change-note 同步监测侧总 API 文档与原型映射，并在 `_integration-log.md` 记录同步结果。

## 9. 测试设计

所有链接抓取使用 mock HTTP 或 fake fetch，不连接真实平台或公网。

### 9.1 创建状态

- 手工新增返回 `link_status=checking`、`link_status_label=待检查`；
- 批量导入返回相同状态；
- 链接检查关闭时仍为 `checking`，不得回退 `normal`；
- 直接投递异常时作品已提交、状态保持 `checking`、`link_check_queued=false`；
- 首次恢复扫描能够选中上述作品，证明补派不依赖 `link_status`。

### 9.2 状态转换

- 初始 `checking` 收到可达响应后变为 `normal`；
- 初始 `checking` 在连续失败数为 1 的 404/410 后保持 `checking`，达到 2 时变为 `invalid`；
- 历史 `normal` 在连续失败数为 1 的 404/410 后保持 `normal`，达到 2 时变为 `invalid`；
- 瞬时失败前两次保持原状态，第三次变为 `unknown`；
- `unsafe_url` 立即变为 `invalid`；
- 后续成功可以把 `invalid` 或 `unknown` 恢复为 `normal`。

### 9.3 30 天周期窗口

固定 `maintenance_boundary`，分别构造：

- `created_at = window_start + 1 second`：纳入；
- `created_at = window_start`：纳入，验证左闭边界；
- `created_at = window_start - 1 second`：排除；
- 创建时间在窗口内但 `next_check_at > maintenance_boundary`：排除；
- 创建时间在窗口内但 `last_checked_at IS NULL`：不进入周期复查，仍由首次检查扫描负责；
- 已删除作品：排除；
- SELECT 后、CAS 前条件不再满足：CAS 失败且不投递；
- 合法预订后因抖动跨出窗口：Actor 仍执行一次；
- 配置值小于 1 或大于 365：启动配置校验失败。

### 9.4 回归范围

- 周期消息仍携带维护日期和维护时区；
- 确定性抖动和单次候选上限不变；
- 消息发送失败仍恢复租约；
- 60 秒首次检查恢复不增加创建时间过滤；
- 每日投影维护的其他分支不受影响；
- 链接状态变化不修改引用事实、确定性统计和报告引用证据。

## 10. 发布与回滚

### 10.1 发布顺序

1. 先确认受控代理健康、宿主防火墙就绪契约有效、`worker-work-link-check` 正常消费；
2. 发布配置与应用代码，保持新配置默认值 30；
3. 观察新增作品从 `checking` 到最终状态的延迟、首次检查恢复派发数和队列积压；
4. 在一次每日维护后核对：窗口内到期作品被投递，窗口外作品未投递；
5. 对比发布前后的每日检查量、失败率和代理请求量。

配置和代码必须同时发布。旧版本不认识新配置但会忽略额外环境变量；新版本缺少配置时使用默认 30，不应因遗漏显式配置改变为无限窗口。

### 10.2 回滚

回滚应用代码即可恢复新增作品默认 `normal` 和全到期作品周期复查；不需要数据库 downgrade。回滚不会恢复发布期间未执行的窗口外检查，也不得删除已经写回的链接状态和元数据。

## 11. 验收标准

- 新增和导入作品在首次检查前只显示“待检查”，不存在未经验证的 `normal`；
- 首次检查投递失败可以由既有恢复扫描补派；
- 第一次 404/410 不会因初始状态改为 `checking` 而提前判定失效；
- 每日任务只投递 `created_at >= maintenance_boundary - 30 days` 的到期作品；
- 精确 30 天边界、窗口外排除和 token CAS 均有自动化测试；
- 新增首次检查不受 30 天窗口限制；
- 窗口外作品保留最后状态与历史引用证据；
- 配置、README、前端对接文档、操作手册和 change-note 与实现一致；
- 专项测试通过，最终 diff 无无关改动、敏感信息或乱码。
