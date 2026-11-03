# 骨架周配置推送中台 SPEC

> 日期：2026-10-17
> 状态：已实施；2026-11-03 字数档位扩为 6 档并支持 guide_json v9（见 D6 / §4）；2026-10-28 新增字数档位透传（guide_json v8，见 D6 / §4）；2026-10-22 新增手动触发推送接口（按 run_id 强制重推，见 D12 / §5.1）；2026-10-22 新增标题骨架 `title`（guide_json v7）；2026-10-20 修订 `weekStart` 触发日口径（见 D2 / §4）
> 修订：2026-10-19 联调确认请求体只接受 `weekStart` / `writingSnapshot` / `analysisReason`，`generationConfigs` 已移除，`analysisReason` 位于顶层；2026-10-20 起周日自动触发取次日周一，其他触发取当周周一；2026-10-20 起 `structures` 新增 `maxDestinationCount`（v5 guide 产出，历史 v4 不含该键）；2026-10-20 起 `structures` 再新增 `perspective` / `emotion` / `emoji`（v6 guide 产出，历史 v4/v5 不含这三个键）；2026-10-28 起 `structures[].wordCountLevel` 由固定 `5` 改为透传 v8 guide 字段（历史 v4–v7 与异常值回退 `5`）；2026-11-03 起档位扩为 `1–6`（guide_json v9），透传合法档位、历史 v4–v8 与异常值仍回退 `5`
> 关联文档：
>
> - [信源文章骨架分析 SPEC](../2026-08-09-信源文章骨架分析/SPEC.md)（run / guide 事实源）
> - [骨架二级分类 SPEC](../2026-08-20-骨架二级分类/SPEC.md)（一级 / 二级分类体系）
> - [发布配置候选骨架接入 SPEC](../2026-08-10-发布配置候选骨架接入/SPEC.md)（guide 读取口径参考）
> - [骨架分析字数档位 SPEC](../2026-10-28-骨架分析字数档位/SPEC.md)（`wordCountLevel` 契约与码表）

## 1. 文档目标

骨架分析 run 完成后，自动把产出组装为中台（文案生成系统）「同步周配置」接口要求的
`writingSnapshot` 周快照并推送：加密登录拿 token → `PUT /copywriting/internal/geoGeneration/projects/{projectId}/weeks`。
中台据此获得「平台 × 一级大类 × 二级分类 → 写作大纲 / 网感词」的周度写作配置。

契约来源：中台方提供的 `文案生成联调接口.openapi.json` 与 Apifox 登录加密前后置脚本。

## 2. 已确认决策

| # | 决策 |
| --- | --- |
| D1 | 触发：run 经 `try_finalize_run` CAS 转终态（`succeeded` / `partial_success`，即 `combo_succeeded > 0`）后自动触发；`failed` 不推 |
| D2 | `weekStart` 在 run 创建时冻结：**仅周日自动触发取次日周一；手动触发及非周日自动触发取当周周一**（`YYYY-MM-DD`，上海时区、周一为一周之始）。冻结值用于本次 run 的所有推送尝试，不依赖分析完成或补推时刻（**2026-10-20 修订**）；`projectId` = **run 的本平台监测项目 ID（`SkeletonAnalysisRun.project_id`）**，不再作为配置项（**2026-10-19 修订**，原 D2 为「配置项，默认 `1`」） |
| D3 | ~~不调用客群接口、请求不含客群字段~~ → ~~`generationConfigs.customerSegmentId` 恒传 `[""]`（2026-10-17）~~ → **2026-10-19 联调修订：请求体不传 `generationConfigs`**。真实中台返回 code=400「请求参数格式错误：周配置仅支持 weekStart、writingSnapshot 和 analysisReason，请移除其他字段」。不调用客群查询接口不变 |
| D4 | `platforms[].domain` = run 内 guide 归属的 `normalized_domain`（即信源白名单 6 域名：`tw.trip.com` / `m.toutiao.com` / `m.dianping.com` / `iesdouyin.com` / `m.ctrip.com` / `zhuanlan.zhihu.com`） |
| D5 | `genres` = 一级大类（`article_types.py` 的 name / description）；`structures` = 二级分类（二级 name / desc）；无二级的一级（游玩体验评价、景区与服务问答）用一级自身充当唯一 structure，genre 与 structure 同名同描述 |
| D6 | `writingOutline` = `guide_json` v4–v9 `sections` 原文透传；`buzzwords` = v4–v9 `buzzwords` 列表以「、」拼接，空列表传 `""`；`wordCountLevel` = v9 `guide_json.wordCountLevel`（`1` = 100–200 字 … `6` = 1400–1800 字，见[字数档位 SPEC](../2026-10-28-骨架分析字数档位/SPEC.md) D1 码表；历史 v4–v8 与异常值回退 `5`）；`maxDestinationCount` = v5/v6/v7 `guide_json.maxDestinationCount` 整数（按景区计，0 = 单一景区，≥2 = 多景区最大数量），历史 v4 无该字段时不传该键；`perspective` / `emotion` / `emoji` = v6 枚举值原样透传，历史 v4/v5 缺省时不传对应键 |
| D7 | 组装口径：仅 `status = 'succeeded'` 且 `guide_json.schema_version` 为 `4`、`5`、`6`、`7`、`8` 或 `9` 的 guide；某域名本轮无任何可推数据则不进 `platforms`；请求体顶层只保留中台允许的字段（2026-10-19 联调修订，见 D3） |
| D8 | 登录加密复用 `app/core/oss_login_crypto.encrypt_oss_login_request`（协议与中台加密脚本同源）；不重构、不复用 `OSSClient`，在生成域新建轻量客户端 |
| D9 | 失败隔离：推送任何异常不影响 run 终态；不做重试队列 |
| D10 | 配置未配齐（`base_url` / `client_id` / `username` / `password` / `rsa_public_key` 任一为空）→ 跳过推送并记 info 日志，不报错 |
| D11 | 可追溯：每次推送尝试落一行 `geo_skeleton_week_config_push` 记录（完整 payload + 结果），同时记结构化日志；同一 run 已有 `succeeded` 推送记录则跳过（防 reconciliation 等多路径重复触发重复推送）。手动触发接口例外，见 D12 |
| D12 | 手动补推（2026-10-22 新增）：`POST /api/geo-generate/projects/{project_id}/skeleton-analysis-runs/{run_id}/week-config-push`。按 run_id 指定 run，固定绕过 D11 成功幂等直接重推；每次调用落新推送记录。同步执行（一次登录 + 一次 PUT），返回本次推送记录摘要。仅接受终态 run，且必须存在可推 payload；不重算分析、不回填历史、不改自动链路 |

## 3. 中台契约（自 openapi + 加密脚本复原）

### 3.1 登录 `POST /auth/login`

- 请求头：`Content-Type: application/json;charset=UTF-8`、`clientid`、`encrypt-key`。
- 请求体：AES 密文 Base64 裸文本（非 JSON）。
- 加密协议（与监测侧 OSS 网关同家族，复用 `oss_login_crypto`）：
  1. 明文 JSON：`clientId` / `grantType: "password"` / `tenantId` / `username` / `password`；
  2. 随机 16 位字母数字 AES 密钥；
  3. `encrypt-key` 头 = Base64(RSA-PKCS1v15(Base64(AES 密钥)))——先 Base64 再 RSA，顺序不可颠倒；
  4. body = Base64(AES-128-ECB-PKCS7(明文))，裸密文，无 OpenSSL 包装。
- 成功判定：HTTP 2xx 且业务 `code == 200`（注意不是 0），`data.access_token` 非空。

### 3.2 同步周配置 `PUT /copywriting/internal/geoGeneration/projects/{projectId}/weeks`

- 请求头：`Authorization: Bearer <access_token>`、`clientid`。
- 路径参数：`projectId` = run 的本平台监测项目 ID（`SkeletonAnalysisRun.project_id`，2026-10-19 修订；原为配置项 `GEO_GENERATE_COPYWRITING_PROJECT_ID`，已删除）。
- 请求体：见 §4 示例。
- 请求体顶层只允许 `weekStart` / `writingSnapshot` / `analysisReason`；其他字段返回 code=400。
- 成功判定：HTTP 2xx 且业务 `code == 200`（`msg` = `操作成功`）。**2026-10-19 真实联调已验证**。

## 4. 请求体字段映射

| 中台字段 | 来源 |
| --- | --- |
| `weekStart` | run 创建时冻结（`params.week_start`）：周日自动触发取次日周一；其他触发取当周周一（`YYYY-MM-DD`，上海时区；2026-10-20 起） |
| `writingSnapshot.platforms[].domain` | guide 归属 `normalized_domain`（经 task 关联），限白名单 6 域名 |
| `platforms[].genres[].name` / `description` | 一级大类 name / description |
| `genres[].structures[].name` / `description` | 二级分类 name / description；无二级的一级用自身 |
| `structures[].title`（2026-10-22 新增） | v7 `guide_json.title` 标题骨架文本，原文透传，与 `emotion` / `emoji` 同层。历史 v4/v5/v6 缺少有效文本时省略，不补空值；不混入正文大纲 |
| `structures[].writingOutline` | `guide_json.sections`（v4/v5/v6/v7 原文） |
| `structures[].buzzwords` | `guide_json.buzzwords` 以「、」拼接；空列表传 `""` |
| `structures[].wordCountLevel`（2026-11-03 修订） | v9 `guide_json.wordCountLevel`：`1` = 100–200 字 … `6` = 1400–1800 字（6 档码表见字数档位 SPEC D1），合法 `1–6` 原样透传；历史 v4–v8 缺失或异常值回退 `5`（改造前固定值）。平台最高档位只写入提示词，推送侧不校验档位是否超过平台上限 |
| `structures[].maxDestinationCount`（2026-10-20 新增） | v5/v6/v7 `guide_json.maxDestinationCount` 整数，目的地按景区计：`0` = 单一景区，`≥2` = 多景区最大数量。历史 v4 guide 无该字段时省略该键，不补 `0` |
| `structures[].perspective`（2026-10-20 新增） | v6/v7 `guide_json.perspective`：`first` 第一人称、`second` 第二人称、`third` 客观视角。历史 v4/v5 guide 省略该键 |
| `structures[].emotion`（2026-10-20 新增） | v6/v7 `guide_json.emotion`：`low` 低、`medium` 中、`high` 高。历史 v4/v5 guide 省略该键 |
| `structures[].emoji`（2026-10-20 新增） | v6/v7 `guide_json.emoji`：`none` 无、`medium` 中、`many` 多。历史 v4/v5 guide 省略该键 |
| `analysisReason`（2026-10-19 新增，**顶层字段**） | 新版 run（`params.run_analysis_version=1`）的 run 级整体分析理由 `geo_skeleton_analysis_run.analysis_reason`，Markdown 原文透传，整个请求只出现一次，不写入 `structures`；理由未生成时本次不推送（由 `run_analysis` task 在理由落库后触发）。**2026-10-19 真实联调确认：字段位于请求体顶层（不在 `writingSnapshot` 内）**；468 字符 Markdown 实测通过（HTTP 200 / code 200）。长度上限、是否接受来源链接、旧版缺该字段时中台行为仍未验证；历史 run 旧 payload 不含该字段 |
| ~~`generationConfigs.customerSegmentId`~~ | **2026-10-19 删除**：中台只接受 `weekStart` / `writingSnapshot` / `analysisReason`，其他顶层字段直接 400。2026-10-17 的「客群 ID 必填」结论已被本次实测推翻 |

### 4.1 示例 payload

```json
{
  "weekStart": "2026-10-19",
  "writingSnapshot": {
    "platforms": [
      {
        "domain": "tw.trip.com",
        "genres": [
          {
            "name": "攻略类",
            "description": "面向「怎么玩 / 怎么安排」的实操指引……",
            "structures": [
              {
                "name": "单日游攻略",
                "description": "以一天为周期的行程安排……",
                "title": "交代阅读场景与核心体验，突出读者收益。",
                "writingOutline": "## 行前准备\n要点：……\n## 路线玩法\n要点：……",
                "buzzwords": "抄作业、避雷、闭眼冲",
                "wordCountLevel": 5,
                "maxDestinationCount": 0,
                "perspective": "first",
                "emotion": "medium",
                "emoji": "medium"
              }
            ]
          },
          {
            "name": "游玩体验评价",
            "description": "基于亲身游玩经历对景区、项目或服务的评价与体验分享……",
            "structures": [
              {
                "name": "游玩体验评价",
                "description": "基于亲身游玩经历对景区、项目或服务的评价与体验分享……",
                "title": "以体验切入，说明评价对象与判断重点。",
                "writingOutline": "……",
                "buzzwords": "",
                "wordCountLevel": 5,
                "maxDestinationCount": 3,
                "perspective": "third",
                "emotion": "low",
                "emoji": "none"
              }
            ]
          }
        ]
      }
    ]
  },
  "analysisReason": "### 1. 情绪定调\n样本普遍以……（Markdown 原文；仅新版 run 携带，历史 run 无此键）"
}
```

## 5. 触发与执行流程

```text
骨架 run 收尾（combo / classification / reconciliation 各执行入口）
  → try_finalize_run 返回终态（succeeded | partial_success）
  → 数据库事务提交
  → 事务提交后同步执行推送（try/except 全包裹）：
      1. 检查中台配置是否配齐；未配齐 → info 日志 + 返回（不落记录）
      2. 幂等检查：该 run 已有 status='succeeded' 的推送记录 → info 日志 + 返回
      3. 查询本 run 全部 status='succeeded' 且 guide_json.schema_version ∈ (4, 5, 6, 7, 8, 9) 的 guide
      4. join task 取 normalized_domain，按 域名 → 一级 → 叶子 组装 payload
      5. encrypt_oss_login_request 现场加密登录 → POST /auth/login 拿 token
      6. PUT /projects/{projectId}/weeks 推送快照
      7. 无论成败，写一行推送记录（§7）：完整 payload、HTTP 状态、业务码、脱敏响应摘要 / 错误
      8. 记结构化日志（run_id、记录 id、step、结果）；异常只进记录与日志，run 终态不受影响
```

约束：

- 外部 HTTP 调用必须在数据库事务提交之后，不得进入长事务；推送记录写入是独立的短事务。
- 推送为旁路增强：`failed` 的 run 不推；零成功 guide 的 `partial_success` 不推。
- `try_finalize_run` 有多个调用点（combo_execution、classification_execution、reconciliation），
  具体收敛为单一服务层收尾钩子的接线方式在 PLAN 中确定；多路径重复触发由步骤 2 的幂等检查兜底。

### 5.1 手动触发推送（2026-10-22 新增）

`POST /api/geo-generate/projects/{project_id}/skeleton-analysis-runs/{run_id}/week-config-push`

- 无请求体。`project_id` 用于租户与归属校验：run 不属于该项目按不存在处理（`40400`）。
- 同步执行：复用自动链路同一编排（配置检查 → payload 组装 → 加密登录 → PUT → 落记录）。请求最坏耗时 = 登录超时 + PUT 超时（各 30 秒）。
- 固定 `force=True`：同 run 已有 `succeeded` 记录仍重推。中台 PUT 按 `weekStart` 覆盖同一周配置，重复推送是覆盖，不新增周配置。
- 推送内容使用 run 冻结的 `weekStart` 与已落库 guide / `analysisReason`，不重算分析、不触发新 run、不回填历史。
- 每次调用落新推送记录，与自动路径同表；日志额外标注 `manual`，可按记录时间与接口日志区分来源。
- 失败映射：`40400` run 不存在或不属于该项目；`40946` run 非终态或无可推 payload（含新版 run 整体分析理由未生成）；`50346` 中台配置未配齐，`data.missing_keys` 列出缺失键名；`50347` 登录或 PUT 失败，`data` 带本次推送记录摘要。
- 出参 `data`：本次推送记录摘要（`record_id` / `run_id` / `project_id` / `week_start` / `status` / `http_status` / `business_code` / `response_summary` / `error_message`）。
- 手动触发失败不回滚自动链路已产生的记录，也不改变 run 状态；重试语义由调用方决定（再次调用即再次推送）。

## 6. 配置项

| 配置 | 默认值 | 说明 |
| --- | --- | --- |
| `GEO_GENERATE_COPYWRITING_BASE_URL` | 空 | 中台网关地址；空 = 不启用推送 |
| `GEO_GENERATE_COPYWRITING_CLIENT_ID` | 空 | 请求头 `clientid` + 登录明文 |
| `GEO_GENERATE_COPYWRITING_USERNAME` | 空 | 登录账号 |
| `GEO_GENERATE_COPYWRITING_PASSWORD` | 空 | 登录密码（SecretStr） |
| `GEO_GENERATE_COPYWRITING_RSA_PUBLIC_KEY` | 空 | 中台 RSA 公钥（PEM / Base64 DER / 字面量 `\n` 均兼容） |
| `GEO_GENERATE_COPYWRITING_TENANT_ID` | `000000` | 租户 |
| `GEO_GENERATE_COPYWRITING_TIMEOUT_SECONDS` | `30` | 登录与推送的 HTTP 超时 |

PUT 路径参数 `projectId` 不在配置表中：取 run 的 `project_id`（2026-10-19 修订，原 `GEO_GENERATE_COPYWRITING_PROJECT_ID` 已删除）。线上残留该键会被 `extra="ignore"` 忽略，不影响启动。

同步更新 `.env.example`（占位值，不写真实凭据）。

## 7. 推送记录（可追溯）

新表 `geo_skeleton_week_config_push`，一次推送尝试一行，Alembic 迁移随本主题提供：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | 基类主键 | |
| `run_id` | BigInteger，索引 | 逻辑关联骨架 run（沿用 guide 对 task 的无外键冗余模式，run 软删不丢归属） |
| `week_start` | Date | 本次 `weekStart` |
| `project_id` | Integer | 推送目标的本平台监测项目 ID（取自 `run.project_id`，与 PUT 路径参数一致） |
| `status` | String(16) | `succeeded` / `failed`；`failed` 含真实推送失败与跳过两类 |
| `request_payload` | JSON | 实际发出的完整 payload（追溯与对账的事实源）；跳过时为组装结果或 `{}` |
| `http_status` | Integer，可空 | PUT 响应 HTTP 状态码 |
| `business_code` | Integer，可空 | PUT 响应业务 `code` |
| `response_summary` | Text，可空 | 脱敏后的上游 `msg`（不截断）；**成功与业务失败路径都落**（失败经 `CopywritingPushError.upstream_message` 传递，2026-10-17 补） |
| `error_message` | Text，可空 | 脱敏后的异常摘要（网络错误 / 登录失败 / 非 2xx / 业务失败）；业务失败追加完整 `upstream_response`。跳过分支固定以 `skipped:` 开头并写明原因与细节（2026-10-19 补） |
| 基类时间戳 | | `created_at` 即推送时间 |

- 存**完整 payload** 而非摘要：与中台对账时能复现当时发出的每个字段的原文，成本是每周每项目一行的 JSONB，可接受。
- 登录阶段失败、HTTP 非 2xx、非 JSON、业务码非 200 同样落一行（`status='failed'`，`error_message` 保留完整异常与响应原文，`request_payload` 仍存组装结果），保证「组装了但没送出去」也有痕。
- 跳过分支（凭据未配齐 / 无可用 payload）也落 `failed` 行，`error_message` = `skipped: <reason>; <detail>`：配置缺失列键名，无 payload 列 run 状态 / `run_analysis_version` / 理由是否已生成。同 run 最近一条 `failed` 记录 `error_message` 完全相同时去重，不重复落行。已成功推送的幂等跳过只记日志，日志带原记录 `id` 与上游 msg。
- 无清理策略：每周每项目一行，量级可忽略（YAGNI）。手动触发每次调用各落一行，次数由人工操作决定。
- 追溯入口为数据库查询与结构化日志；不提供查询 API / 页面（后续有需要另立主题）。

## 8. 安全

- 真实账号、密码、公钥只进 `.env` / Nacos；不写入仓库、日志、测试夹具或文档示例。
- 日志输出经 `redact_sensitive_text` 脱敏；不记录登录体、token、Authorization。
- 推送记录只存业务 payload 与结果，不含凭据、token、`encrypt-key`；`response_summary` / `error_message` 落库前同样脱敏。
- AES-ECB 为中台协议既定，本主题只对齐不评判。

## 9. 测试与验证

| 类别 | 覆盖点 |
| --- | --- |
| 组装单测 | v7 `title` 文本透传（含换行与引号）、缺失或异常文本省略、历史 v4/v5/v6 兼容；一级/二级映射；无二级一级兜底（同名同描述）；buzzwords 拼接与空值；`maxDestinationCount` 透传（0 / ≥2）与历史 v4 缺键省略；`perspective` / `emotion` / `emoji` 枚举透传与历史 v4/v5 缺键省略；`wordCountLevel` v9 透传（1–6）与历史 v4–v8、异常值回退 5；v3 历史 guide 跳过；无数据域名剔除；顶层字段集合只含中台允许项；weekStart 使用 run 冻结值（周日自动触发次日周一，手动周日 / 自动非周日 / 手动周一取当周周一；延迟补推不改变） |
| 客户端单测 | mock httpx：登录头（clientid / encrypt-key）、code 判定（200 / 非 200）、token 提取、超时异常 |
| 推送记录单测 | 成功落 `succeeded` 行且 `request_payload` 与实际请求一致；登录失败 / PUT 失败落 `failed` 行（`error_message` 脱敏且含完整上游响应原文）；同一 run 已有 `succeeded` 记录时跳过且不落新行；凭据未配齐落 `failed` 行并写明缺失键名（同原因去重）；无可用 payload 落 `failed` 行并写明 run 状态与理由就绪情况 |
| 触发集成测试 | finalize 转终态后调用推送；推送抛异常不影响 run 终态；未配置跳过；failed 不推；多路径重复 finalize 幂等（至多一次成功推送） |
| 手动触发接口测试 | 已成功 run 在 `force=True` 下重推并落新记录；自动路径仍幂等跳过；run 不存在 / 跨项目 → `40400`；非终态 / 无 payload / 理由未生成 → `40946`；配置未配齐 → `50346`；客户端失败 → `50347` 且 `data` 带记录摘要；API 成功响应字段与落库一致 |
| 迁移验证 | `alembic heads` 单头、`upgrade head --sql` 可生成（按仓库最小验证命令） |
| 联调验证 | 2026-10-19 已完成：run 41 真实数据（14 套 v4 骨架、3 域名、468 字符 run 级理由）→ HTTP 200 / code 200 / `操作成功`；同次联调确认 `generationConfigs` 必须移除、`analysisReason` 为顶层字段 |

## 10. 明确不做

- 不调用客群接口、不传客群字段（早期方案的 `customerSegmentIds=[""]`、`customerSegmentId=["<亲子客群id>",""]` 已删）。
- 不修改监测侧 `OSSClient` 与报告上传链路。
- 不做重试队列、推送记录查询 API / 页面。手动补推使用 §5.1 接口（2026-10-22 新增）；失败不再依赖重跑骨架。
- 推送记录 `geo_skeleton_week_config_push` 为本主题唯一新增表，除它之外不新增数据库表。
- 不改前端。
