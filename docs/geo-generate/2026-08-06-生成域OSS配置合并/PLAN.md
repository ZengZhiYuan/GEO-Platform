# 生成域 OSS 配置合并 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**契约真源:** [`SPEC.md`](./SPEC.md)

**Goal:** 删除 `GEO_GENERATE_OSS_*`，生成域 confirm/delete 与报告侧共用 `OSS_*` 与同一 `get_oss_client()`。

**Architecture:** Settings 只保留一套 OSS 账号；移除生成域独立工厂/单例；`deps.get_oss_confirmer` / `get_oss_deleter` 直接返回 `get_oss_client()`。文档与测试同步收口，不保留 env 回退。

**Tech Stack:** Python 3、Pydantic Settings、pytest、`backend/.venv`。

## Global Constraints

- 后端命令必须使用 `backend/.venv/bin/python`。
- Red-Green TDD：先改测试证明失败，再最小实现。
- 不改 OSS HTTP 契约与素材/图片业务逻辑。
- 不保留 `GEO_GENERATE_OSS_*` 读取回退或警告。
- 完成时同步 `FEATURE_CHANGES.md` 与局部目录检查。
- 未获用户明确要求时不 `git commit`。

## File Structure

| 路径 | 职责 |
| --- | --- |
| `backend/app/core/config.py` | 删除 `GEO_GENERATE_OSS_*` 字段、校验、runtime 摘要 |
| `backend/app/geo_monitoring/reports/oss_client.py` | 删除生成域工厂/单例 |
| `backend/app/geo_generate/api/deps.py` | confirmer/deleter → `get_oss_client()` |
| `backend/tests/test_config.py` | 去掉独立账号用例；prod fixture 不再注入 `GEO_GENERATE_OSS_*` |
| `backend/tests/geo_monitoring/reports/test_oss_client.py` | 改为断言 deps 与 `get_oss_client()` 同实例 |
| `.env.example` / `README.md` | 去掉生成域独立 OSS 段 |
| `docs/geo-generate/...` | SPEC/FEATURE_CHANGES/交叉引用 |

---

### Task 1: 配置测试 Red → 删除 Settings 字段（Green）

**Files:**
- Modify: `backend/tests/test_config.py`
- Modify: `backend/app/core/config.py`

- [ ] **Step 1: 改写/删除生成域 OSS 配置测试**

删除：
- `KNOWN_SETTINGS_KEYS` 中 5 个 `GEO_GENERATE_OSS_*`
- `_prod_required_overrides` / `test_prod_accepts_bearer_tokens...` 中的 `GEO_GENERATE_OSS_*`
- `test_geo_generate_oss_settings_defaults`
- `test_geo_generate_oss_prod_requires_client_id`
- `test_geo_generate_oss_nonempty_rsa_must_parse_outside_prod`

新增：

```python
def test_prod_without_geo_generate_oss_keys_still_loads(tmp_path, monkeypatch):
    """生成域不再要求独立 OSS 账号；仅 OSS_* 即可。"""
    _apply_prod_baseline_env(monkeypatch)
    overrides = _prod_required_overrides()
    assert "GEO_GENERATE_OSS_CLIENT_ID" not in overrides
    settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path), **overrides)
    assert settings.OSS_CLIENT_ID == "prod-client-id"
    assert not hasattr(settings, "GEO_GENERATE_OSS_CLIENT_ID")


def test_runtime_summary_geo_generate_oss_reuses_report_credentials():
    settings = make_settings(
        OSS_CLIENT_ID="cid",
        OSS_USERNAME="u",
        OSS_PASSWORD="p",
        OSS_RSA_PUBLIC_KEY=_valid_oss_rsa_public_key(),
    )
    summary = settings.runtime_summary()
    assert summary["geo_generate"]["oss"]["has_credentials"] is True
    assert summary["report"]["oss"]["has_credentials"] is True
```

- [ ] **Step 2: 跑测试确认 Red**

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/test_config.py::test_prod_without_geo_generate_oss_keys_still_loads \
  backend/tests/test_config.py::test_runtime_summary_geo_generate_oss_reuses_report_credentials \
  backend/tests/test_config.py::test_settings_known_keys_cover_all_fields
```

Expected: 失败（字段仍存在 / summary 仍读 `GEO_GENERATE_OSS_*` / known keys 不一致）。

- [ ] **Step 3: 最小实现 config**

- 删除 `GEO_GENERATE_OSS_*` 五个字段
- 删除 prod / 非 prod 对它们的校验块
- `runtime_summary()["geo_generate"]["oss"]["has_credentials"]` 改为与 `report.oss.has_credentials` 相同判定（读 `OSS_*`）

- [ ] **Step 4: 跑测试 Green**

```bash
backend/.venv/bin/python -m pytest -q backend/tests/test_config.py -k "oss or geo_generate_oss or known_keys or prod_without"
```

---

### Task 2: 客户端/deps 测试 Red → 共用 `get_oss_client()`（Green）

**Files:**
- Modify: `backend/tests/geo_monitoring/reports/test_oss_client.py`
- Modify: `backend/app/geo_monitoring/reports/oss_client.py`
- Modify: `backend/app/geo_generate/api/deps.py`

- [ ] **Step 1: 替换工厂隔离测试**

删除 `test_geo_generate_factory_uses_geo_generate_credentials`。

改写：

```python
def test_deps_confirmer_and_deleter_share_report_oss_client(monkeypatch):
    from tests.test_config import make_settings

    from app.geo_generate.api.deps import get_oss_confirmer, get_oss_deleter
    from app.geo_monitoring.reports import oss_client as oc

    monkeypatch.setattr(
        oc,
        "get_settings",
        lambda: make_settings(OSS_CLIENT_ID="shared-cid", OSS_USERNAME="shared-user"),
    )
    oc.reset_oss_client_factory()
    confirmer = get_oss_confirmer()
    deleter = get_oss_deleter()
    report = oc.get_oss_client()
    assert confirmer is report
    assert deleter is report
    assert confirmer._username == "shared-user"
    assert confirmer._client_id == "shared-cid"


def test_deps_deleter_is_real_client_protocol(monkeypatch):
    from tests.test_config import make_settings

    from app.geo_generate.api.deps import get_oss_deleter
    from app.geo_monitoring.reports import oss_client as oc

    monkeypatch.setattr(
        oc,
        "get_settings",
        lambda: make_settings(OSS_CLIENT_ID="cid", OSS_USERNAME="u"),
    )
    oc.reset_oss_client_factory()
    deleter = get_oss_deleter()
    assert hasattr(deleter, "delete") and hasattr(deleter, "delete_many")
    assert not type(deleter).__name__.startswith("_OssDeleter")
```

- [ ] **Step 2: 跑测试确认 Red**

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/reports/test_oss_client.py::test_deps_confirmer_and_deleter_share_report_oss_client \
  backend/tests/geo_monitoring/reports/test_oss_client.py::test_deps_deleter_is_real_client_protocol
```

Expected: 仍走独立客户端或属性不匹配而失败。

- [ ] **Step 3: 最小实现**

`oss_client.py`：删除 `_geo_factory`、`_geo_default_client`、`configure_geo_generate_oss_client_factory`、`build_geo_generate_oss_client_from_settings`、`get_geo_generate_oss_client`；`reset_oss_client_factory` 只重置报告侧。

`deps.py`：

```python
def get_oss_confirmer():
    from app.geo_monitoring.reports.oss_client import get_oss_client
    return get_oss_client()

def get_oss_deleter():
    from app.geo_monitoring.reports.oss_client import get_oss_client
    return get_oss_client()
```

- [ ] **Step 4: 跑相关测试 Green**

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/reports/test_oss_client.py \
  backend/tests/geo_generate/test_material_api.py \
  backend/tests/geo_generate/test_image_api.py \
  --timeout=60
```

---

### Task 3: 文档与环境模板

**Files:**
- Modify: `.env.example`
- Modify: `README.md`（OSS 配置段）
- Modify: `docs/geo-generate/2026-08-05-生成域OSS确认与删除/SPEC.md`
- Modify: `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`（`get_oss_deleter` 说明）
- Modify: `docs/geo-generate/品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理需求规格说明书_V1.0.md`（配置段）
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`
- 历史 `PLAN.md` 可不改；当前事实以本主题 SPEC + FEATURE_CHANGES 为准

- [ ] **Step 1: `.env.example` 删除生成域 OSS 段（约 180–186 行），注释改为共用 `OSS_*`**
- [ ] **Step 2: README / 既有 SPEC / 需求说明书配置表述改为共用账号**
- [ ] **Step 3: `FEATURE_CHANGES.md` 顶部追加本变更**
- [ ] **Step 4: 局部检查 + 回归**

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/test_config.py \
  backend/tests/geo_monitoring/reports/test_oss_client.py \
  backend/tests/geo_generate \
  --timeout=60
git diff --check
```

Expected: 全绿；无 `GEO_GENERATE_OSS` 作为当前配置键残留于代码与 `.env.example`。
