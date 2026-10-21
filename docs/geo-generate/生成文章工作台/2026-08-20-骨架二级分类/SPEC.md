# 骨架二级分类 SPEC

> 状态：已实施（2026-08-21）
> 日期：2026-08-20
> 前置文档：`2026-08-09-信源文章骨架分析`（原始链路）、`2026-08-10-骨架URL分类复用`、`2026-08-13-骨架组合程序提取与结构化合成`、`2026-08-17-骨架任务与指南业务主键关联`；一级分类体系（5 类）切换见 `FEATURE_CHANGES.md` 2026-08-20 条目。

## 1. 文档目标

在现有骨架分析链路上落地产品两级分类体系：

- 阶段 B 分类输入从 `url / title / quoted_text` 升级为「**抓取正文** + 既有信号」，单次 LLM 调用输出一级 + 二级类型；
- combo 按**叶子类型**（有二级取二级，否则取一级）聚合，每类二级输出独立骨架；
- 正文只抓一次，经正文缓存表供分类与合成两端消费，阶段 C 不再抓取；
- 生成端按二级粒度选文章属后续主题，本 SPEC 只覆盖骨架产出侧。

## 2. 交付边界

### 2.1 纳入

- 类型常量树形化：5 个一级 + 9 个二级，二级挂在对应一级下；
- 阶段 B classification task 改造：抓取（含缓存）→ 单次两级分类 → 落库；
- 新建正文缓存表与跨 run 复用规则；
- combo 建组按键 `(域名, 一级, 二级)`；阶段 C combo 改为读缓存正文合成；
- task / guide / run 表结构与计数器适配，Alembic 迁移 0011（历史 run 仅做 fetch 计数口径兼容回填，不迁移其他业务数据）；
- 发布候选（publication_candidates）改按 guide 叶子类型取最优；
- 分类 prompt 重写与 prompt version 升级；
- token 预算配置化与动态分批。

### 2.2 明确不做

- 发布配置 / 文章生成按二级粒度消费骨架（后续独立主题）；
- 前端改动、API 契约变更（骨架查询接口若暴露类型字段仅做影响排查，不改契约）；
- 监测域改动；
- 历史数据迁移、回填、清理（迁移只 alter 结构；旧 code 行由 prompt version 隔离自然失效）；
- 二级分组的样本量阈值（不设，1 个 URL 也照常出骨架）。

## 3. 关键决策（与用户收敛结论）

| # | 决策 | 结论 |
| --- | --- | --- |
| D1 | 二级分类时机 | 阶段 B 内、抓取正文之后判；`quoted_text` 信号不足，单日/多日等判别必须依赖正文 |
| D2 | 一级/二级输出方式 | 单次 LLM 调用同时输出；同一上下文先定一级再定二级，层级一致性自洽，省一次调用 |
| D3 | combo 键 | 叶子类型 = 有二级取二级，否则取一级；「无子类一级」与「二级判不出」统一为一级粒度组（`article_subtype_code = ''`） |
| D4 | 稀疏组 | 不设阈值，照常出骨架 |
| D5 | 二级「无法判断」 | schema 允许输出 null（显式出口），与调用/校验失败同入一级粒度组 |
| D6 | 正文缓存 | 新建缓存表，project 维度，TTL 默认 7 天可配，命中即续期；**不做物理删除与逻辑删除**——过期仅在读取复用时按 `fetched_at + TTL` 判定为未命中，过期行由下次重抓 upsert 覆盖 |
| D7 | 抓取失败 | URL 不进分类、不进合成，明细行记 `fetch_status='failed'`；理由：合成同样无内容可用 |
| D8 | 分类复用 | 与正文缓存绑定：正文缓存命中才允许复用分类结果；正文重抓必重分类（分类依据含正文，内容可能已变） |
| D9 | token 预算 | 单次分类 LLM 调用总预算配置化，默认 256000；按 1 字符 ≈ 1.5 token 估算，动态分批 |
| D10 | 迁移 | 方案 A：新增 0011 alter，线上数据不迁移 |
| D11 | 命名 | 列名统一 `article_subtype_code`；二级 code 独立命名空间（见附录 A） |

## 4. 总体架构与数据流

```
Stage A（不变）：引用聚合 → SourceGroup(域名, urls[url/title/quoted_text])
        ↓ 按域名建 classification task
Stage B（改造）：classification task 内逐 URL：
        1. 查正文缓存（project × url_hash，TTL 7 天，命中续期）
           ├─ 命中 → fetch_method='cache'，免抓
           └─ 未中 → 真实抓取；成功写缓存，失败记 fetch_status='failed' 收尾
        2. 抓取成功的 URL 进入分类：url + title + 抓取正文（不采样 quoted_text；抓取层最多保留 20000 字符，分类层不再截断）
           动态分批（token 预算）→ 单次 LLM 输出 (一级, 二级|null)
           ├─ 二级 null 或判不出 → 叶子 = 一级
           └─ 校验失败走一次修正重试（沿用现有模式）
        3. 落库明细 + 回写/新建正文缓存行
        ↓ 按 (域名, 一级, 二级) 建 combo task（'' 表示一级粒度组）
Stage C（改造）：combo task 执行：
        1. 按 input_snapshot 的 url_hash 读正文缓存（不再抓取）
        2. 两阶段合成（不变）→ guide（冗余叶子类型列）
        3. 抓取台账改为聚合阶段 B 明细行
        ↓
发布候选：按 guide 的 (一级, 二级) 取最优（分组键变更，逻辑不变）
```

## 5. 类型常量设计

`article_types.py` 树形化：`SkeletonArticleType` 增加 `children: tuple[SkeletonArticleType, ...]`（一级持有二级，二级 children 为空）。`get_skeleton_article_type` 同时解析一级与二级 code；新增 `get_skeleton_article_subtype(parent_code, subtype_code)` 之类按层级解析的辅助。一级 5 类的 code/name 已于 2026-08-20 落地（form_howto / form_review / form_ranked_list / form_faq / form_news），本主题新增 9 个二级，完整清单见附录 A。

约束：code 一经使用不得改名（骨架表业务键）；无子类的一级（form_review / form_faq）children 为空元组，阶段 B 对其跳过二级判定。

## 6. 阶段 B 契约

### 6.1 抓取

- 复用 combo 现有抓取设施（fetch_tool、浏览器 UA、并发信号量、DNS/SSRF 校验），默认并发沿用现值（3）。浏览器 UA 按域名分流移动/桌面（2026-10-17 起 `toutiao.com` 加入移动名单：m 站移动 UA 直取 SSR 全文，桌面 UA 被 302 跳 PC 端 JS 空壳）；正文候选选择含引文命中救援（评分最优候选零命中而存在命中候选时改选命中最优，2026-10-17，详见 FEATURE_CHANGES）。知乎 `zhuanlan.zhihu.com` 实测受登录墙风控（40362），按抓取失败降级，属已知接受项。
- 每个 URL 先查正文缓存：命中且未过期 → 直接使用，`fetch_method='cache'`，并续期（更新 `fetched_at` 与 `source_run_id`）；未命中或过期 → 真实抓取，成功后 upsert 缓存行。
- 抓取失败：明细行 `fetch_status='failed'` + `fetch_error`，两类型列 NULL，`content_id` NULL；该 URL 不进分类批次、不进任何 combo。
- 全部 URL 抓取失败的域名：classification task 不失败，按 0 分类成功收尾（沿用全链路 partial_success 容错哲学），combo 数相应为 0。

### 6.2 两级分类 LLM 调用

- **输入块**：每个 URL 一块：`[index]` + url + title + 抓取正文。**不做 quoted_text 采样；抓取层最多保留 20000 字符，分类层不再追加截断**（quoted_text 仍随明细行落库，仅不再作为分类输入）。
- **输出 schema**：`classifications: [{index, article_type_code, article_subtype_code}]`；`article_subtype_code` 允许 null（显式「无法判断」出口，D5）。
- **校验**（沿用现有「修正一次再放弃」模式）：
  - index 恰好覆盖本批 0..n-1 不重复；
  - 一级 code 必须在一级白名单；
  - 二级 code 非 null 时必须挂在该 URL 所选一级的 children 下，挂错视为校验失败；
  - 一级无子类时二级必须为 null。
- **动态分批（D9）**：逐 URL 估算 `token ≈ 1.5 × (抓取正文字符数 + 固定块开销)`，累加不超预算即入批，超预算封批发调用。边界口径：单篇正文估算即超预算时独占一批直接调用；若 LLM 因上下文长度拒绝，该 URL 记分类失败，分类层不做强行截断。
- **model 与温度**：沿用生成域 LLM 装配与 `temperature=0`。
- **prompt version**：`CLASSIFICATION_PROMPT_VERSION` 升为 **3**（version 2 的一级 5 类 prompt 未上线即被本重构覆盖，跳号避免与任何环境已产生的 version 2 行歧义）。

### 6.3 落库与计数

- 明细行每 URL 一行（现状不变），新增 `article_subtype_code`、`content_id`；`classification_prompt_version = 3`。
- run 计数器：`url_fetch_succeeded` / `url_fetch_failed`（含缓存命中计入 succeeded）；`url_classified` / `url_classification_failed`（仅统计抓取成功且进入分类的 URL）。
- combo 建组：取本 run 明细中 `article_type_code IS NOT NULL` 的行，按 `(域名, 一级, coalesce(二级, ''))` 分组建 combo task；`input_snapshot` 保持 URL 清单快照模式。

## 7. 阶段 C 契约

- combo 执行不再实例化 fetcher：按快照中 url_hash 读正文缓存，组装合成输入（正文、body_chars、quoted_texts、title 均取自缓存行与明细行）。
- 缓存行可用性：缓存行永不删除，TTL 只约束「下次 run 是否复用」，不约束「本次 run 内可读」——Stage C 读取不做 TTL 判定。防御兜底仅剩一种：缓存行不存在（理论不发生，combo 的 URL 全部来自抓取成功的明细行），按该 URL 未参与合成计，全部缺失则 combo `failed`（错误码新增，见 §13 开放项）。
- guide 落库：新增冗余 `article_type_code` / `article_subtype_code`（写入时从 task 推导，与 run_id 冗余同模式）；`fetch_total` / `fetch_succeeded` / `fetch_method_counts` 改为聚合阶段 B 明细行口径。
- combo 状态语义不变：succeeded / skipped / failed；skip 原因枚举沿用。
- combo 时限：卸载抓取后剩余合成耗时，现行 2400/2700 时限下调，具体值实施时按实测定（§13）。

## 8. 数据库设计（迁移 0011，结构变更与计数兼容回填）

### 8.1 `geo_skeleton_analysis_run`（计数器重排）

| 列 | 变更 |
| --- | --- |
| url_fetch_succeeded | 新增，Integer NOT NULL DEFAULT 0 |
| url_fetch_failed | 新增，Integer NOT NULL DEFAULT 0 |
| url_classified / url_classification_failed | 保留，语义改为仅统计进入分类的 URL |
| 计数器 ck | 改为 `url_fetch_succeeded + url_fetch_failed <= url_total` 且 `url_classified + url_classification_failed <= url_fetch_succeeded`，combo 约束不变 |

历史 run 由旧链路产生，不记录正文抓取结果；升级时先兼容回填
`url_fetch_succeeded=url_total`、`url_fetch_failed=0`，再创建新计数约束，避免把旧的
分类失败误记为抓取失败。online 升级若存在未删除的 `pending/running` 骨架 run，
必须在任何 DDL 前拒绝，待旧消费者停止且 run 进入终态后再升级。

### 8.2 `geo_skeleton_url_classification`（明细兼复用依据）

| 列 | 变更 |
| --- | --- |
| article_subtype_code | 新增，String(64) NULL；NULL = 无子类 / 未判出 / 未分类 |
| content_id | 新增，BigInteger NULL，逻辑关联正文缓存行（无外键） |
| fetch_status | ck 枚举扩为 `not_attempted / succeeded / failed / skipped` |
| fetch_method | 允许值增加 `cache` |
| 索引 | 新增 `ix(project_id, url_hash, classification_prompt_version)` 支撑复用查询 |

### 8.3 `geo_skeleton_url_content`（新建）

| 列 | 类型 | 说明 |
| --- | --- | --- |
| project_id | BigInteger NOT NULL | 复用作用域 |
| url_hash | String(64) NOT NULL | |
| url / normalized_url | Text NOT NULL | 展示与排查 |
| content | Text NOT NULL | 正文全文（大字段垂直拆分至此表） |
| content_chars | Integer NOT NULL | 正文字数，供 token 预算与 body_chars |
| fetch_method | String(20) NOT NULL | 首次成功抓取方式 |
| source_run_id | BigInteger NOT NULL | 最后写入/续期的 run |
| fetched_at | DateTime NOT NULL | TTL 与续期判定 |

约束与索引：`uk(project_id, url_hash)`。基类公共字段全带；**不做物理删除与逻辑删除**（`is_deleted` 恒为 false，不设清理任务）——TTL 只是复用新鲜度闸门：读取复用时按 `fetched_at + TTL` 判定，过期视为未命中，行由下次重抓 upsert 覆盖。

### 8.4 `geo_skeleton_task`（二级进唯一索引）

| 列 | 变更 |
| --- | --- |
| article_type_code | combo 时存一级 code，语义明确为一级 |
| article_subtype_code | 新增，String(64) **NOT NULL DEFAULT ''**；二级 code，`''` = 一级粒度组（无子类或兜底） |
| article_type_name | 快照叶子类型名（有二级存二级名） |
| ck | 改写为 `(kind='classification' AND article_type_code IS NULL AND article_subtype_code='') OR (kind='combo' AND article_type_code IS NOT NULL)` |
| combo 唯一索引 | 改为 `uk(run_id, normalized_domain, article_type_code, article_subtype_code)`（部分索引 where kind=combo 且未删除；空串默认值规避 NULL 不参与唯一索引的陷阱） |

### 8.5 `geo_skeleton_article_guide`（冗余叶子类型）

| 列 | 变更 |
| --- | --- |
| article_type_code | 新增，String(64) NOT NULL，写入时从 task 推导（与 run_id 冗余同模式） |
| article_subtype_code | 新增，String(64) NOT NULL DEFAULT '' |
| 索引 | 新增 `ix(run_id, article_type_code, article_subtype_code)` |

`uq(skeleton_task_id)` 不动，task↔guide 1:1 保持。

### 8.6 量级预判

明细表为增长主力：按每项目每日 1 run、1000 URL 估，单项目年增约 36 万行，远低于分表水位线，后续可按 run 归档；缓存表行数为项目内去重 URL 量级（只增不减、随时间累积，过期行由 upsert 覆盖复用）。

## 9. 复用规则（缓存命中矩阵）

分类复用与正文缓存**绑定**（D8）：

| 正文缓存 | 分类缓存（version 3） | 行为 |
| --- | --- | --- |
| 未命中/过期 | 任意 | 真实抓取 → 用新正文分类（不读分类缓存）→ 双写 |
| 命中（续期） | 命中 | 免抓免分类，直接采用缓存的 (一级, 二级) |
| 命中（续期） | 未命中 | 免抓，用缓存正文走 LLM 分类 |

复用查询在现有 `lookup_latest_successful_classifications` 基础上扩展：返回增加 `article_subtype_code`，并要求对应正文缓存行命中。

## 10. 配置项

| 配置 | 默认 | 说明 |
| --- | --- | --- |
| `GEO_GENERATE_SKELETON_CLASSIFY_TOKEN_BUDGET` | 256000 | 单次分类 LLM 调用总 token 预算（1 字符 ≈ 1.5 token 折算，动态分批依据） |
| `GEO_GENERATE_SKELETON_CONTENT_CACHE_TTL_DAYS` | 7 | 正文缓存复用新鲜度（天），仅读取复用时判定 |

均支持 run params 覆盖（沿用 `_params_int` 模式）；classification task 时限实施时重估（含抓取耗时）。

## 11. 模块布局

| 文件 | 变更 |
| --- | --- |
| `geo_generate/article_types.py` | 常量树形化 + 9 个二级 code |
| `services/skeleton/classification.py` | prompt 重写（正文块、两级树、动态批）、schema 与校验扩展、version 3 |
| `services/skeleton/classification_execution.py` | 抓取段（含缓存读写）、复用绑定、combo 按叶子建组、计数器 |
| `services/skeleton/combo_execution.py` | 移除抓取段，改读正文缓存；台账口径改 |
| `services/skeleton/synthesize.py` / `prompts.py` | 输入装配来源切换（正文取自缓存行），prompt 契约不变 |
| `services/skeleton/combo_types.py` | ComboInput 增加叶子类型字段 |
| `repositories/skeleton.py` | 正文缓存 CRUD / 续期 / TTL 清理、复用查询扩展 |
| `services/publication_candidates.py` | 分组键改读 guide 叶子类型 |
| `geo_generate/models.py` | §8 五表结构 |
| `alembic` 迁移 0011 | 仅结构变更 |
| `core/config` | §10 三个配置项 |

## 12. 测试与验证

- Red-Green TDD：两级校验（挂错一级 / 无子类一级输出二级 / null 出口）、动态分批（预算边界）、抓取失败路径、缓存命中/续期/过期、复用绑定矩阵、combo 叶子建组与唯一索引、guide 冗余列、发布候选分组键。
- 既有 skeleton 测试适配：combo task fixture 增加 `article_subtype_code`；复用相关 fixture 适配绑定规则。
- prompt 文案不加断言测试（既有规则），靠回归测试 + probe 实证兜底。
- 实证：复用 `skeleton_pipeline_probe.py --stage ABC` 模式离线跑真实域名，人工核对二级准确率（重点：单日/多日、区域/主题榜单）。
- 回归：`backend/tests/geo_generate` 全量；既有 9 个基线失败（preparation 7 + manual_trigger_api 2）不属本主题。

## 13. 待办与开放项

| 项 | 说明 |
| --- | --- |
| combo / classification task 时限重估 | 已定值：combo Actor 由 2400s 下调为 1800s、lease 由 2700s 下调为 2100s（纯合成不再含抓取）；classification Actor 保持 900s / lease 1200s（已含抓取与分类，实测无超时案例） |
| 阶段 C 缓存缺失错误码 | 已定：`combo_content_missing`（combo task failed，error_summary.message 落该值） |
| 二级描述文案 | 附录 A 描述已随 prompt v3 定稿（见 `classification.py` 类型清单渲染） |
| 发布配置按二级选骨架 | 后续独立主题（API 契约变更） |

## 附录 A：两级分类清单

| 一级 code | 一级名 | 二级 code | 二级名 | 二级描述（判定依据） |
| --- | --- | --- | --- | --- |
| form_howto | 攻略类 | guide_single_day | 单日游攻略 | 以一天为周期的行程安排，当天往返，如「一日游路线」「一天怎么玩」 |
| | | guide_multi_day | 多日游攻略 | 2-5 日行程，按天分块的多日路线与住宿衔接 |
| | | guide_single_spot | 单点攻略 | 围绕单个景区/景点的深度游玩指南：怎么玩、值不值、避坑 |
| | | guide_destination | 目的地综合攻略 | 以城市/目的地为单位的综合指引，吃住行游购全覆盖 |
| | | guide_theme | 特色主题攻略 | 围绕特定主题玩法的攻略，如亲子、夜游、徒步、美食 |
| form_review | 游玩体验评价 | （无二级） | | |
| form_ranked_list | 榜单排名类 | ranking_region | 区域属地榜单 | 按行政区域/地理范围组织的榜单，如「杭州十大景点」 |
| | | ranking_theme | 特色主题榜单 | 按主题/玩法组织的榜单，如「亲子游 Top10」「最佳赏秋地」 |
| form_faq | 景区与服务问答 | （无二级） | | |
| form_news | 资讯类 | news_city | 城市文旅新闻 | 城市文旅动态、政策、节庆活动新闻 |
| | | news_brand | 景区与品牌信息介绍 | 景区/品牌的官方信息、公告、介绍页 |
