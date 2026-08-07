# 竞品别名智能生成 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**契约真源:** [`SPEC.md`](./SPEC.md)

**Goal:** 交付 `POST /api/geo-generate/projects/{project_id}/competitors/generate-aliases`：按表单草稿同步调用生成域 LLM，返回规范化别名建议列表；不写库、不建任务。

**Architecture:** 在既有 `competitors` Schema/Service/API 上增量增加预览接口；提示词进 `prompts.py`；依赖注入复用 `get_generate_llm`；租户校验后结束 DB 事务再调 LLM；JSON 数组解析 + 确定性后处理。

**Tech Stack:** Python 3、FastAPI、Pydantic v2、pytest、`backend/.venv`、现有 `GenerateLlm`。

## Global Constraints

- 后端命令必须使用 `backend/.venv/bin/python`（macOS/Linux）或 Windows 等价 `backend\.venv\Scripts\python.exe`。
- Red-Green TDD：先写失败测试，再最小实现。
- 不修改前端；不写 `geo_competitor_kb` / `geo_brand` / `geo_brand_alias`；不创建 `geo_brand_kb_task`。
- LLM 失败禁止静默降级为规则生成。
- 敏感信息不入库、不入文档示例、不回传密钥。
- 路由 `generate-aliases` 必须注册在 `/{competitor_brand_id}` 之前（与 `sync` 相同）。
- GEO 文档变更在实现交付时同步 `FEATURE_CHANGES.md` 与主 API 文档。

## File Structure

| 路径 | 职责 |
| --- | --- |
| `backend/app/geo_generate/schemas/competitors.py` | `CompetitorAliasGenerateRequest` / `CompetitorAliasGenerateResult` |
| `backend/app/geo_generate/services/prompts.py` | 别名生成 system 常量 + `build_competitor_alias_user_prompt` |
| `backend/app/geo_generate/services/competitors.py` | `parse_alias_json_list` / `normalize_generated_aliases` / `generate_competitor_aliases` |
| `backend/app/geo_generate/api/competitors.py` | `POST .../generate-aliases`（注入 `get_generate_llm`） |
| `backend/tests/geo_generate/test_competitor_api.py` | 接口与规范化行为测试（或同目录新增 `test_competitor_alias_generate.py` 若单文件过大） |
| `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md` | 移出排除项、登记路由 |
| `docs/geo-generate/API接口文档.md` | 竞品章补充 + 接口计数 |
| `docs/geo-generate/FEATURE_CHANGES.md` | 面向用户变更 |
| 可选 `docs/geo-generate/apifox/geo-generate.openapi.json` | 重导 |

---

### Task 1: Schema + 规范化纯函数失败测试

**Files:**
- Modify: `backend/app/geo_generate/schemas/competitors.py`
- Modify: `backend/app/geo_generate/services/competitors.py`（先可只加将测的函数签名占位，或直接在测试中 import 期望符号）
- Test: `backend/tests/geo_generate/test_competitor_api.py`（或新建 `test_competitor_alias_generate.py`）

**Interfaces:**
- Produces:
  - `CompetitorAliasGenerateRequest(brand_name: str, description: str | None = None, url: AnyHttpUrl | None = None)`
  - `CompetitorAliasGenerateResult(aliases: list[str])`
  - `parse_alias_json_list(raw: str) -> list[str]`（解析失败抛受控异常，由 service 映射 `50341`）
  - `normalize_generated_aliases(*, brand_name: str, values: list[str]) -> list[str]`（空则返回 `[]`，由上层判空抛错）

- [ ] **Step 1: 增加 Schema**

```python
class CompetitorAliasGenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    brand_name: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=500)
    url: AnyHttpUrl | None = None

    # brand_name / description：与 CompetitorCreate 相同的 strip 校验器


class CompetitorAliasGenerateResult(BaseModel):
    aliases: list[str]
```

- [ ] **Step 2: 写纯函数失败测试**

```python
from app.geo_generate.services.competitors import (
    normalize_generated_aliases,
    parse_alias_json_list,
)


def test_parse_alias_json_list_plain_and_fenced():
    assert parse_alias_json_list('["西湖","杭州西湖"]') == ["西湖", "杭州西湖"]
    assert parse_alias_json_list('```json\n["西湖"]\n```') == ["西湖"]


def test_normalize_generated_aliases_filters_and_caps():
    out = normalize_generated_aliases(
        brand_name="杭州西湖风景名胜区",
        values=[
            "杭州西湖风景名胜区",  # 与名称全等 → 丢
            "西湖",
            "西湖",  # 去重
            "坏,别名",  # 含逗号 → 丢
            "x" * 65,  # >64 → 丢
            "杭州西湖",
            "西湖景区",
            "西子湖",
            "湖滨",
            "雷峰塔景区",  # 第 5 个有效后继续；最终最多 8
            "断桥",
            "白堤",
            "苏堤",
            "多余第九",  # 若前 8 已满则截断
        ],
    )
    assert "杭州西湖风景名胜区" not in out
    assert "," not in "".join(out)
    assert all(len(x) <= 64 for x in out)
    assert len(out) <= 8
    assert out[0] == "西湖"
```

- [ ] **Step 3: 运行确认失败**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_competitor_api.py \
  -k "parse_alias_json_list or normalize_generated_aliases" \
  --timeout=60
```

Expected: FAIL（符号不存在）

- [ ] **Step 4: 实现 `parse_alias_json_list` 与 `normalize_generated_aliases`**

规则严格按 [`SPEC.md`](./SPEC.md) §5.2–§5.3。`parse_alias_json_list` 在根非 list / JSON 非法时抛 `ValueError`（或模块内专用异常），由 API service 捕获映射。

常量建议：

```python
GENERATED_ALIAS_MAX_COUNT = 8
GENERATED_ALIAS_MAX_LEN = 64
```

- [ ] **Step 5: 再跑 Step 3 测试**

Expected: PASS

- [ ] **Step 6: Commit（仅当用户要求提交时执行；默认跳过）**

```bash
git add backend/app/geo_generate/schemas/competitors.py \
  backend/app/geo_generate/services/competitors.py \
  backend/tests/geo_generate/test_competitor_api.py
git commit -m "$(cat <<'EOF'
feat(geo-generate): add competitor alias generate parse helpers

EOF
)"
```

---

### Task 2: Service 编排 + API 路由（Fake LLM）

**Files:**
- Modify: `backend/app/geo_generate/services/prompts.py`
- Modify: `backend/app/geo_generate/services/competitors.py`
- Modify: `backend/app/geo_generate/api/competitors.py`
- Test: 同 Task 1 测试文件

**Interfaces:**
- Consumes: Task 1 Schema/纯函数；`get_generate_llm`；`ensure_project_tenant_access`；`GenerateLlm` / `GenerateLlmError` / `GenerateLlmNotConfiguredError`
- Produces:
  - `COMPETITOR_ALIAS_SYSTEM_PROMPT: str`
  - `build_competitor_alias_user_prompt(*, brand_name: str, description: str | None, url: str | None) -> str`
  - `generate_competitor_aliases(db, *, project_id: int, payload: CompetitorAliasGenerateRequest, llm) -> CompetitorAliasGenerateResult`
  - `POST /projects/{project_id}/competitors/generate-aliases`

- [ ] **Step 1: 写 API 失败测试（路由尚不存在或 service 未接）**

复用模块 `project` fixture 与 `fake_llm`（`conftest.py`）。

```python
def test_generate_aliases_returns_normalized_list(client, db, project, fake_llm):
    fake_llm.generate_text.return_value = '["西湖","杭州西湖","西湖景区"]'
    body = client.post(
        f"/api/geo-generate/projects/{project.id}/competitors/generate-aliases",
        json={"brand_name": "杭州西湖风景名胜区"},
    ).json()
    assert body["code"] == 0
    assert body["data"]["aliases"] == ["西湖", "杭州西湖", "西湖景区"]
    # 不写库：无新 CompetitorKb / BrandKbTask
    kwargs = fake_llm.generate_text.call_args.kwargs
    assert "杭州西湖风景名胜区" in kwargs["user_prompt"]


def test_generate_aliases_includes_optional_fields_in_prompt(
    client, db, project, fake_llm
):
    fake_llm.generate_text.return_value = '["西湖"]'
    client.post(
        f"/api/geo-generate/projects/{project.id}/competitors/generate-aliases",
        json={
            "brand_name": "杭州西湖风景名胜区",
            "description": "世界文化遗产",
            "url": "https://westlake.hangzhou.gov.cn/",
        },
    )
    user_prompt = fake_llm.generate_text.call_args.kwargs["user_prompt"]
    assert "世界文化遗产" in user_prompt
    assert "westlake.hangzhou.gov.cn" in user_prompt


def test_generate_aliases_llm_error_50341(client, db, project, fake_llm):
    from app.geo_generate.services.llm import GenerateLlmError

    fake_llm.generate_text.side_effect = GenerateLlmError("boom")
    body = client.post(
        f"/api/geo-generate/projects/{project.id}/competitors/generate-aliases",
        json={"brand_name": "乌镇景区"},
    ).json()
    assert body["code"] == 50341


def test_generate_aliases_empty_after_normalize_50341(client, db, project, fake_llm):
    fake_llm.generate_text.return_value = '["乌镇景区"]'  # 仅全等名称
    body = client.post(
        f"/api/geo-generate/projects/{project.id}/competitors/generate-aliases",
        json={"brand_name": "乌镇景区"},
    ).json()
    assert body["code"] == 50341


def test_generate_aliases_rejects_cross_tenant(db, auth_context, project):
    # 与现有 competitor 跨租户测试同模式 → 40400
```

另补：未配置 LLM 的单测——覆盖 `get_generate_llm` 抛 `GenerateLlmNotConfiguredError`，或在 service 单测中直接断言映射为 `50340`。

- [ ] **Step 2: 运行确认失败**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_competitor_api.py \
  -k generate_aliases --timeout=60
```

Expected: FAIL（404 路由或未实现）

- [ ] **Step 3: 实现 prompts**

```python
COMPETITOR_ALIAS_SYSTEM_PROMPT = """你是竞品别名生成助手。

任务：根据竞品名称及可选的描述、官网 URL，生成该竞品的常用别名/简称列表。

输出规则：
1. 只输出一个 JSON 字符串数组，例如 ["别名1","别名2"]。
2. 不要输出解释、前言、后记；不要使用 Markdown 代码围栏。
3. 生成 3 到 8 个互不重复的短别名；单项不得包含英文逗号。
4. 不要输出与竞品名称完全相同的项。
5. 不得编造与输入明显无关的其他实体名称。
"""


def build_competitor_alias_user_prompt(
    *,
    brand_name: str,
    description: str | None,
    url: str | None,
) -> str:
    lines = [
        "请为下列竞品生成别名 JSON 数组。",
        f"竞品名称：{brand_name}",
    ]
    if description:
        lines.append(f"竞品描述：{description}")
    if url:
        lines.append(f"竞品URL：{url}")
    lines.append("只输出 JSON 字符串数组。")
    return "\n".join(lines)
```

- [ ] **Step 4: 实现 `generate_competitor_aliases`**

```python
def generate_competitor_aliases(
    db: Session,
    *,
    project_id: int,
    payload: CompetitorAliasGenerateRequest,
    llm: GenerateLlm,
) -> CompetitorAliasGenerateResult:
    ensure_project_tenant_access(db, project_id)
    db.commit()  # 结束读事务；无写操作。若项目惯例用 db.close/rollback，与 AI 归纳对齐选最短安全写法。

    url_str = str(payload.url) if payload.url is not None else None
    try:
        raw = llm.generate_text(
            system_prompt=COMPETITOR_ALIAS_SYSTEM_PROMPT,
            user_prompt=build_competitor_alias_user_prompt(
                brand_name=payload.brand_name,
                description=payload.description,
                url=url_str,
            ),
        )
        values = parse_alias_json_list(raw)
    except GenerateLlmNotConfiguredError as exc:
        raise BusinessException(message="生成服务未配置", code=50340, status_code=503) from exc
    except (GenerateLlmError, ValueError) as exc:
        raise BusinessException(message="别名生成失败", code=50341, status_code=503) from exc

    aliases = normalize_generated_aliases(
        brand_name=payload.brand_name, values=values
    )
    if not aliases:
        raise BusinessException(message="别名生成失败", code=50341, status_code=503)
    return CompetitorAliasGenerateResult(aliases=aliases)
```

注意：`get_generate_llm()` 在依赖注入阶段即可能抛 `GenerateLlmNotConfiguredError`——API 层或 deps 包装需保证最终响应为 `50340`（与 service 内映射一致）。优先在 API 路由用 try/except 或自定义依赖包装，避免未处理异常变成 500。

- [ ] **Step 5: 注册路由**

在 `api/competitors.py` 中，**紧挨 `sync` 路由之后、`/{competitor_brand_id}` 之前**增加：

```python
@router.post(
    "/projects/{project_id}/competitors/generate-aliases",
    summary="智能生成竞品别名",
)
def generate_competitor_aliases(
    project_id: int = Path(..., ge=1),
    payload: CompetitorAliasGenerateRequest = Body(...),
    db: Session = Depends(get_db),
    llm=Depends(get_generate_llm),
) -> dict:
    result = competitor_service.generate_competitor_aliases(
        db, project_id=project_id, payload=payload, llm=llm
    )
    return success(result.model_dump(mode="json"))
```

- [ ] **Step 6: 再跑 generate_aliases 测试**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_competitor_api.py \
  -k generate_aliases --timeout=60
```

Expected: PASS

同时跑既有竞品回归，防止路由顺序破坏 sync/详情：

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_competitor_api.py --timeout=60
```

Expected: PASS

- [ ] **Step 7: Commit（仅当用户要求提交时执行；默认跳过）**

```bash
git add backend/app/geo_generate/services/prompts.py \
  backend/app/geo_generate/services/competitors.py \
  backend/app/geo_generate/api/competitors.py \
  backend/tests/geo_generate/test_competitor_api.py
git commit -m "$(cat <<'EOF'
feat(geo-generate): add competitor alias smart-generate API

EOF
)"
```

---

### Task 3: 文档收口

**Files:**
- Modify: `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`
- Modify: `docs/geo-generate/API接口文档.md`
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`
- Optional: `docs/geo-generate/品牌知识库/目标品牌素材与知识库管理/品牌知识库页面功能说明.md`（§9.4 / §12.11 链到本 SPEC）
- Optional: 重导 `docs/geo-generate/apifox/geo-generate.openapi.json`

- [ ] **Step 1: 主 SPEC**

- §2.2 删除「竞品智能生成」排除项
- 竞品路由表增加 `POST .../competitors/generate-aliases`

- [ ] **Step 2: API 接口文档**

- 接口计数 +1
- 竞品章增加本接口：路径、Body、`data.aliases`、错误码 `50340`/`50341`、不落库说明
- 总览表登记

- [ ] **Step 3: FEATURE_CHANGES**

按现有条目格式追加：变更摘要（竞品别名智能生成预览接口）、影响范围（geo-generate 竞品 API）、验证方式（pytest `-k generate_aliases`）。

- [ ] **Step 4: 局部目录检查**

- 目录名 `YYYY-MM-DD-竞品别名智能生成`
- 本目录 `SPEC.md` / `PLAN.md` 齐全
- `FEATURE_CHANGES.md` 已同步
- 内部相对链接有效

- [ ] **Step 5: Commit（仅当用户要求提交时执行；默认跳过）**

```bash
git add docs/geo-generate
git commit -m "$(cat <<'EOF'
docs(geo-generate): document competitor alias smart-generate API

EOF
)"
```

---

## Spec Coverage Checklist

| SPEC 要求 | Task |
| --- | --- |
| 预览接口路径与 Body | Task 2 |
| JSON 数组 + 围栏容错 | Task 1–2 |
| 规范化规则（去等名/逗号/超长/去重/上限 8） | Task 1 |
| 空结果 / LLM 失败 → 50341 | Task 2 |
| 未配置 → 50340 | Task 2 |
| 不写库、不建任务 | Task 2 断言 |
| 租户 40400 | Task 2 |
| 文档与 FEATURE_CHANGES | Task 3 |

## Plan Self-Review

1. **Placeholder scan:** 无 TBD；commit 步骤标注「仅当用户要求」。
2. **Type consistency:** Request/Result 命名在 Task 1/2 一致；错误码与 SPEC §4.2 一致。
3. **事务边界:** 与 AI 归纳一致——租户校验后结束读事务再调 LLM；实现时对照 `execute_ai_summary` 的最短安全写法，避免长事务持锁。
