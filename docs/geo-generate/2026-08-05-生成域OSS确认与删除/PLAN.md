# 生成域 OSS 确认与删除 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**契约真源:** [`SPEC.md`](./SPEC.md)

**Goal:** 扩展 `OSSClient` 支持 `confirm-batch` / `delete-batch`，为生成域接入独立 `GEO_GENERATE_OSS_*` 账号配置，并将素材/图片/竞品删图路径接到真实 confirm 与删除受理；图片创建改为整批原子 `confirm_batch`。

**Architecture:** 复用监测侧 `OSSClient` 类与共用 `OSS_BASE_URL`/超时；报告与生成各建进程内单例（凭证与 token 缓存隔离）。生成域 `get_oss_confirmer` / `get_oss_deleter` 均指向生成域客户端。图片创建在同一事务 flush 全部行后一次 `confirm_batch`；删除统一走 `delete_batch`（≤50）。

**Tech Stack:** Python 3、httpx、Pydantic Settings、FastAPI Depends、SQLAlchemy 2.0、pytest、`backend/.venv`。

## Global Constraints

- 后端命令必须使用 `backend/.venv/bin/python`（或 Windows 等价路径）；pytest 加 `--timeout=60`。
- Red-Green TDD：先写失败测试，再最小实现。
- 自动化测试不得连接真实 AI 中台；geo-generate 测试继续 override OSS 依赖。
- 不记录密码、token、`Authorization`、登录体。
- 不修改前端；报告侧 `get_oss_client()` 行为与 `OSS_*` 账号键语义不变。
- Commit 步骤仅在用户明确要求提交时执行。
- 实现交付时同步 `FEATURE_CHANGES.md` 与本目录局部检查（`SPEC.md` / `PLAN.md` 齐全）。
- 涉及业务规则变化时，同步更新 `docs/geo-generate/品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理需求规格说明书_V1.0.md`（§3.0 等已先修订）。

## File Structure

| 路径 | 职责 |
| --- | --- |
| `backend/app/core/config.py` | `GEO_GENERATE_OSS_*` 字段、prod fail-fast、runtime 摘要（脱敏） |
| `.env.example` | 列出生成域 OSS 键 |
| `backend/app/geo_monitoring/reports/oss_client.py` | `confirm_batch` / `delete_batch` / `delete` / `delete_many`；`build_geo_generate_oss_client_from_settings` / `get_geo_generate_oss_client` |
| `backend/tests/geo_monitoring/reports/test_oss_client.py` | 批量 confirm/delete 客户端测试 |
| `backend/tests/test_config.py` | 生成域配置默认值与 prod 校验；更新 `_prod_required_overrides` |
| `backend/app/geo_generate/api/deps.py` | confirmer/deleter → 生成域客户端 |
| `backend/tests/geo_generate/conftest.py` | `fake_oss` 兼容 `confirm_batch` |
| `backend/app/geo_generate/schemas/assets.py` | `image_ids` 上限 50；创建结果去掉 `failed` |
| `backend/app/geo_generate/services/assets.py` | 图片创建整批 `confirm_batch`；删除上限已由 schema 保证 |
| `backend/app/geo_generate/services/competitors.py` | 竞品删图 `oss_ids` >50 → `422` |
| `backend/app/geo_generate/services/oss_confirmation.py` | 可选：批量 confirm 编排 helper（若 assets 内联更短则可不抽） |
| `backend/tests/geo_generate/test_asset_api.py` | 改写部分成功；整批失败；`image_ids`>50 |
| `backend/tests/geo_generate/test_competitor_api.py` | 竞品删图 >50 |
| `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md` | §5/§9 语义同步 |
| `docs/geo-generate/API接口文档.md` | 图片创建/删除契约 |
| `docs/geo-generate/FEATURE_CHANGES.md` | 面向用户变更 |
| `docs/geo-generate/apifox/` | 若导出脚本覆盖则重导 openapi |

---

### Task 1: 生成域 OSS 配置键

**Files:**
- Modify: `backend/app/core/config.py`
- Modify: `backend/tests/test_config.py`
- Modify: `.env.example`
- Test: `backend/tests/test_config.py`

**Interfaces:**
- Produces Settings 字段：
  - `GEO_GENERATE_OSS_CLIENT_ID: str = ""`
  - `GEO_GENERATE_OSS_USERNAME: str = ""`
  - `GEO_GENERATE_OSS_PASSWORD: SecretStr = SecretStr("")`
  - `GEO_GENERATE_OSS_RSA_PUBLIC_KEY: str = ""`
  - `GEO_GENERATE_OSS_TENANT_ID: str = "000000"`
- prod：缺 `GEO_GENERATE_OSS_CLIENT_ID` / `USERNAME` / `PASSWORD` / `RSA_PUBLIC_KEY` 任一 → `ValidationError`（`OSS_BASE_URL` 仍由既有报告校验覆盖）
- 非 prod：`GEO_GENERATE_OSS_RSA_PUBLIC_KEY` 非空时 `validate_oss_rsa_public_key`
- `runtime_summary` 增加脱敏块，例如 `geo_generate.oss.has_credentials`（布尔），不含密码明文

- [ ] **Step 1: 写失败测试**

在 `backend/tests/test_config.py` 增加（并扩展 `_prod_required_overrides` 填入生成域五项，避免其它 prod 测试被新校验打断）：

```python
def test_geo_generate_oss_settings_defaults():
    settings = make_settings()
    assert settings.GEO_GENERATE_OSS_CLIENT_ID == ""
    assert settings.GEO_GENERATE_OSS_USERNAME == ""
    assert settings.GEO_GENERATE_OSS_PASSWORD.get_secret_value() == ""
    assert settings.GEO_GENERATE_OSS_RSA_PUBLIC_KEY == ""
    assert settings.GEO_GENERATE_OSS_TENANT_ID == "000000"


def test_geo_generate_oss_prod_requires_client_id(tmp_path, monkeypatch):
    _apply_prod_baseline_env(monkeypatch)
    overrides = _prod_required_overrides()
    overrides.pop("GEO_GENERATE_OSS_CLIENT_ID")
    with pytest.raises(ValidationError, match="GEO_GENERATE_OSS_CLIENT_ID"):
        make_settings(REPORT_STORAGE_DIR=str(tmp_path), **overrides)


def test_geo_generate_oss_nonempty_rsa_must_parse_outside_prod(tmp_path):
    with pytest.raises(ValidationError, match="GEO_GENERATE_OSS_RSA_PUBLIC_KEY"):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            GEO_GENERATE_OSS_RSA_PUBLIC_KEY=(
                "-----BEGIN PUBLIC KEY-----\nbad\n-----END PUBLIC KEY-----"
            ),
        )
```

将 `_prod_required_overrides()` 追加：

```python
"GEO_GENERATE_OSS_CLIENT_ID": "geo-gen-client-id",
"GEO_GENERATE_OSS_USERNAME": "geo-gen-user",
"GEO_GENERATE_OSS_PASSWORD": "geo-gen-pass",
"GEO_GENERATE_OSS_RSA_PUBLIC_KEY": _valid_oss_rsa_public_key(),
# TENANT_ID 可省略（有默认）
```

- [ ] **Step 2: 运行确认失败**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/test_config.py \
  -k "geo_generate_oss" --timeout=60
```

Expected: FAIL（字段不存在）或 prod 用例因未纳入 overrides 大面积失败——先改 overrides 再跑定向用例。

- [ ] **Step 3: 最小实现**

在 `Settings` 中 `OSS_UPLOAD_PURPOSE_CODE` 旁增加 §Interfaces 五字段；在现有 prod OSS 校验块后增加生成域五项必填 + RSA 校验；非 prod 分支对生成域公钥非空校验；`runtime_summary` 增加脱敏 `geo_generate.oss`。

`.env.example` 在报告 OSS 段落后增加注释 + 五键空值示例。

- [ ] **Step 4: 跑通配置测试**

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/test_config.py --timeout=60
```

Expected: PASS

- [ ] **Step 5: Commit（仅当用户要求提交时执行）**

```bash
git add backend/app/core/config.py backend/tests/test_config.py .env.example
git commit -m "$(cat <<'EOF'
feat(geo-generate): add GEO_GENERATE_OSS settings for Nacos

EOF
)"
```

---

### Task 2: OSSClient `confirm_batch` / `delete_batch`

**Files:**
- Modify: `backend/app/geo_monitoring/reports/oss_client.py`
- Modify: `backend/tests/geo_monitoring/reports/test_oss_client.py`
- Test: `backend/tests/geo_monitoring/reports/test_oss_client.py`

**Interfaces:**
- Produces:
  - `OSSClient.confirm_batch(*, bindings: list[tuple[str, str]]) -> None`
    每项 `(biz_id, oss_id)`；映射为 Apifox `bindings[].bizId` / `ossId`
  - `OSSClient.delete_batch(*, oss_ids: list[str]) -> None`
  - `OSSClient.delete(*, oss_id: str) -> None` → `delete_batch(oss_ids=[oss_id])`
  - `OSSClient.delete_many(*, oss_ids: list[str]) -> None` → `delete_batch(oss_ids=oss_ids)`
- 本地校验：`bindings` / `oss_ids` 长度不在 `1..50` → `OSSUnrecoverableError`，不发 HTTP
- HTTP：`POST /resource/oss/v2/business/confirm-batch` 与 `.../delete-batch`，复用 `_do_request(..., with_auth=True)`
- `purposeCode` / `bizService` / `bizType` / `fieldCode` 取值见 SPEC §5（`purposeCode` 用 `self._purpose_code`）

- [ ] **Step 1: 写失败测试**

```python
def test_confirm_batch_body_and_headers():
    seen = {}

    def handler(request):
        if request.url.path == "/auth/login":
            return _login_resp()
        if request.url.path == "/resource/oss/v2/business/confirm-batch":
            seen["body"] = json.loads(request.content)
            seen["auth"] = request.headers.get("Authorization")
            seen["clientid"] = request.headers.get("clientid")
            return httpx.Response(200, json={"code": 200, "msg": "ok", "data": None})
        raise AssertionError(request.url.path)

    c = _client(httpx.MockTransport(handler))
    c.confirm_batch(bindings=[("101", "OSS-A"), ("102", "OSS-B")])
    assert seen["clientid"] == "cid"
    assert seen["auth"] == "Bearer tok"
    assert seen["body"] == {
        "purposeCode": "geo-document",
        "bizService": "geoService",
        "bizType": "geo-document",
        "fieldCode": "oss_id",
        "bindings": [
            {"bizId": "101", "ossId": "OSS-A"},
            {"bizId": "102", "ossId": "OSS-B"},
        ],
    }


def test_confirm_batch_rejects_empty_and_over_50():
    c = _client(httpx.MockTransport(lambda r: (_ for _ in ()).throw(AssertionError)))
    with pytest.raises(OSSUnrecoverableError):
        c.confirm_batch(bindings=[])
    with pytest.raises(OSSUnrecoverableError):
        c.confirm_batch(bindings=[(str(i), f"O-{i}") for i in range(51)])


def test_delete_batch_body_and_delete_wrappers():
    seen = {"paths": []}

    def handler(request):
        if request.url.path == "/auth/login":
            return _login_resp()
        if request.url.path == "/resource/oss/v2/business/delete-batch":
            seen["paths"].append(request.url.path)
            seen["body"] = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "code": 200,
                    "msg": "ok",
                    "data": {
                        "acceptedIds": ["OSS-1"],
                        "alreadyDeletingIds": [],
                        "alreadyDeletedIds": [],
                    },
                },
            )
        raise AssertionError(request.url.path)

    c = _client(httpx.MockTransport(handler))
    c.delete(oss_id="OSS-1")
    assert seen["body"] == {"purposeCode": "geo-document", "ossIds": ["OSS-1"]}
    c.delete_many(oss_ids=["OSS-2", "OSS-3"])
    assert seen["body"] == {
        "purposeCode": "geo-document",
        "ossIds": ["OSS-2", "OSS-3"],
    }


def test_delete_batch_rejects_empty_and_over_50():
    c = _client(httpx.MockTransport(lambda r: (_ for _ in ()).throw(AssertionError)))
    with pytest.raises(OSSUnrecoverableError):
        c.delete_batch(oss_ids=[])
    with pytest.raises(OSSUnrecoverableError):
        c.delete_batch(oss_ids=[f"O-{i}" for i in range(51)])


def test_confirm_batch_business_code_not_200_is_unrecoverable():
    def handler(request):
        if request.url.path == "/auth/login":
            return _login_resp()
        return httpx.Response(200, json={"code": 500, "msg": "nope", "data": None})

    c = _client(httpx.MockTransport(handler))
    with pytest.raises(OSSUnrecoverableError, match="confirm-batch|confirm_batch"):
        c.confirm_batch(bindings=[("1", "OSS-1")])
```

（若 `match` 文案与实现不一致，以 `OSSUnrecoverableError` + step 名包含 `confirm` 为准。）

- [ ] **Step 2: 运行确认失败**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_monitoring/reports/test_oss_client.py \
  -k "confirm_batch or delete_batch" --timeout=60
```

Expected: FAIL（方法不存在）

- [ ] **Step 3: 最小实现**

在 `OSSClient` 中、`confirm` 方法旁增加：

```python
_MAX_BATCH = 50

def confirm_batch(self, *, bindings: list[tuple[str, str]]) -> None:
    if not bindings or len(bindings) > _MAX_BATCH:
        raise OSSUnrecoverableError("confirm_batch bindings size out of range 1..50")
    payload = {
        "purposeCode": self._purpose_code,
        "bizService": "geoService",
        "bizType": "geo-document",
        "fieldCode": "oss_id",
        "bindings": [
            {"bizId": str(biz_id), "ossId": str(oss_id)}
            for biz_id, oss_id in bindings
        ],
    }
    self._do_request(
        "POST",
        "/resource/oss/v2/business/confirm-batch",
        json_body=payload,
        with_auth=True,
        step="confirm_batch",
    )

def delete_batch(self, *, oss_ids: list[str]) -> None:
    if not oss_ids or len(oss_ids) > _MAX_BATCH:
        raise OSSUnrecoverableError("delete_batch oss_ids size out of range 1..50")
    payload = {
        "purposeCode": self._purpose_code,
        "ossIds": [str(x) for x in oss_ids],
    }
    self._do_request(
        "POST",
        "/resource/oss/v2/business/delete-batch",
        json_body=payload,
        with_auth=True,
        step="delete_batch",
    )

def delete(self, *, oss_id: str) -> None:
    self.delete_batch(oss_ids=[str(oss_id)])

def delete_many(self, *, oss_ids: list[str]) -> None:
    self.delete_batch(oss_ids=[str(x) for x in oss_ids])
```

更新模块顶部 docstring，列出 confirm-batch / delete-batch。

- [ ] **Step 4: 跑通客户端测试**

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/reports/test_oss_client.py --timeout=60
```

Expected: PASS

- [ ] **Step 5: Commit（仅当用户要求提交时执行）**

```bash
git add backend/app/geo_monitoring/reports/oss_client.py \
  backend/tests/geo_monitoring/reports/test_oss_client.py
git commit -m "$(cat <<'EOF'
feat(oss): add confirm_batch and delete_batch to OSSClient

EOF
)"
```

---

### Task 3: 生成域 OSS 工厂与 deps

**Files:**
- Modify: `backend/app/geo_monitoring/reports/oss_client.py`（工厂）
- Modify: `backend/app/geo_generate/api/deps.py`
- Modify: `backend/tests/geo_generate/conftest.py`（可选：Mock 默认带 `confirm_batch`）
- Test: 可放在 `backend/tests/geo_monitoring/reports/test_oss_client.py` 或新建 `backend/tests/geo_generate/test_oss_deps.py`

**Interfaces:**
- Produces:
  - `build_geo_generate_oss_client_from_settings() -> OSSClient`
    `base_url/timeouts/purpose_code/token_safety` ← 共用 `OSS_*`；账号 ← `GEO_GENERATE_OSS_*`
  - `get_geo_generate_oss_client() -> OSSClient`（独立单例；可与报告共用 `_factory` 注入钩子或单独 `_geo_factory`——**推荐单独** `_geo_default_client` + 可选 `_geo_factory`，避免测试替换报告工厂时误伤）
  - `reset_oss_client_factory()` 同时清空生成域单例/工厂
  - `get_oss_confirmer()` / `get_oss_deleter()` → `get_geo_generate_oss_client()`
  - 删除 `_OssDeleterNotImplemented`

- [ ] **Step 1: 写失败测试**

```python
def test_geo_generate_factory_uses_geo_generate_credentials(monkeypatch):
    from tests.test_config import make_settings

    from app.geo_monitoring.reports import oss_client as oc

    # monkeypatch 模块级 get_settings（oss_client.py 内 from app.core.config import get_settings）
    monkeypatch.setattr(
        oc,
        "get_settings",
        lambda: make_settings(
            OSS_USERNAME="report-user",
            GEO_GENERATE_OSS_CLIENT_ID="geo-gen-cid",
            GEO_GENERATE_OSS_USERNAME="gen-user",
        ),
    )
    oc.reset_oss_client_factory()
    gen = oc.build_geo_generate_oss_client_from_settings()
    report = oc.build_oss_client_from_settings()
    assert gen._username == "gen-user"
    assert gen._client_id == "geo-gen-cid"
    assert report._username == "report-user"
    assert report._client_id == ""


def test_deps_deleter_is_real_client_protocol():
    from app.geo_generate.api.deps import get_oss_deleter

    deleter = get_oss_deleter()
    assert hasattr(deleter, "delete") and hasattr(deleter, "delete_many")
    assert not type(deleter).__name__.startswith("_OssDeleter")
```

（`from tests.test_config import make_settings` 为仓库既有手法；`_username` / `_client_id` 断言与 `test_oss_client.py` 现有访问内部状态风格一致。若 `build_*_from_settings` 后续改为接收 settings 参数，则改为显式传参断言，语义不变。）

- [ ] **Step 2: 运行确认失败**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_monitoring/reports/test_oss_client.py \
  -k "geo_generate_factory" --timeout=60
```

Expected: FAIL

- [ ] **Step 3: 实现工厂与 deps**

```python
# oss_client.py
def build_geo_generate_oss_client_from_settings() -> OSSClient:
    s = get_settings()
    return OSSClient(
        base_url=s.OSS_BASE_URL,
        client_id=s.GEO_GENERATE_OSS_CLIENT_ID,
        username=s.GEO_GENERATE_OSS_USERNAME,
        password=s.GEO_GENERATE_OSS_PASSWORD.get_secret_value(),
        rsa_public_key=s.GEO_GENERATE_OSS_RSA_PUBLIC_KEY,
        tenant_id=s.GEO_GENERATE_OSS_TENANT_ID,
        connect_timeout=s.OSS_CONNECT_TIMEOUT_SECONDS,
        read_timeout=s.OSS_READ_TIMEOUT_SECONDS,
        token_safety_window=s.OSS_TOKEN_SAFETY_WINDOW_SECONDS,
        purpose_code=s.OSS_UPLOAD_PURPOSE_CODE,
    )


def get_geo_generate_oss_client() -> OSSClient:
    # 独立单例 + 可选 factory，逻辑镜像 get_oss_client
    ...


# deps.py
def get_oss_confirmer():
    from app.geo_monitoring.reports.oss_client import get_geo_generate_oss_client
    return get_geo_generate_oss_client()


def get_oss_deleter():
    from app.geo_monitoring.reports.oss_client import get_geo_generate_oss_client
    return get_geo_generate_oss_client()
```

- [ ] **Step 4: 跑通**

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/reports/test_oss_client.py \
  backend/tests/geo_generate/test_material_api.py \
  backend/tests/geo_generate/test_asset_api.py \
  --timeout=60
```

Expected: 工厂相关 PASS；asset/material 若仍依赖旧部分成功语义可能 FAIL——留给 Task 4。若仅因 deleter 类型变化导致失败，在本任务内修 fake。

- [ ] **Step 5: Commit（仅当用户要求提交时执行）**

---

### Task 4: 图片创建整批原子 + Schema 收口

**Files:**
- Modify: `backend/app/geo_generate/schemas/assets.py`
- Modify: `backend/app/geo_generate/services/assets.py`
- Modify: `backend/app/geo_generate/api/images.py`（若响应模型字段变更）
- Modify: `backend/tests/geo_generate/test_asset_api.py`
- Modify: `backend/tests/geo_generate/conftest.py`（`fake_oss` 默认提供 `confirm_batch`）
- Test: `backend/tests/geo_generate/test_asset_api.py`

**Interfaces:**
- `ImageDelete.image_ids`: `Field(min_length=1, max_length=50)`
- `ImageCreateResult`: 仅 `items: list[ImageCreateSuccessItem]`；删除 `ImageCreateFailedItem`（及对 `failed` 的引用）
- `create_images(...)`：
  1. 保持请求级品牌/分组/`oss_id` 去重校验
  2. 同一事务创建全部 `KbImage` + `flush`
  3. `confirmer.confirm_batch(bindings=[(str(row.id), row.oss_id), ...])`
  4. 成功 → 一次 commit；失败 → rollback → `BusinessException(code=50220, status_code=502)`
  5. commit 失败 → 既有 `50020` 路径（可复用 `commit_after_oss_confirm` 一次，或整批 commit 后统一处理——**推荐**：confirm 成功后 `db.commit()`，失败映射 `50020`）
- 禁止调用 `confirmer.confirm`（单对象）于图片创建路径

- [ ] **Step 1: 改写/新增失败测试**

删除或改写 `test_create_images_partial_success`：

```python
def test_create_images_confirm_batch_success(client, db, image_group, fake_oss):
    response = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images",
        json={
            "brand_id": image_group.brand_id,
            "group_id": image_group.group_id,
            "fileList": [
                {"oss_id": "OSS-OK-1", "file_name": "a.webp"},
                {"oss_id": "OSS-OK-2", "file_name": "b.webp"},
            ],
        },
    ).json()
    assert response["code"] == 0
    assert len(response["data"]["items"]) == 2
    assert "failed" not in response["data"]
    fake_oss.confirm_batch.assert_called_once()
    fake_oss.confirm.assert_not_called()
    bindings = fake_oss.confirm_batch.call_args.kwargs["bindings"]
    assert len(bindings) == 2


def test_create_images_confirm_batch_failure_rolls_back_all(
    client, db, image_group, fake_oss
):
    fake_oss.confirm_batch.side_effect = RuntimeError("boom")
    response = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images",
        json={
            "brand_id": image_group.brand_id,
            "group_id": image_group.group_id,
            "fileList": [
                {"oss_id": "OSS-1", "file_name": "a.webp"},
                {"oss_id": "OSS-2", "file_name": "b.webp"},
            ],
        },
    ).json()
    assert response["code"] == 50220
    assert db.scalar(select(func.count()).select_from(KbImage)) == 0


def test_image_delete_rejects_more_than_50_ids(client, image_group):
    ids = list(range(1, 52))
    response = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images/delete",
        json={"brand_id": image_group.brand_id, "image_ids": ids},
    ).json()
    assert response["code"] == 422
```

改写依赖逐张 `confirm` / `failed` 的用例（如 `test_create_images_aborts_on_post_confirm_commit_failure`）：改为断言 `confirm_batch` 一次 + commit 失败返回 `50020`（不得误报 `50220`）、全部行已回滚，或删除若不再适用。

`fake_oss`：`Mock()` 默认 `confirm_batch` 可调用；素材路径仍用 `confirm`。

- [ ] **Step 2: 运行确认失败**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_asset_api.py \
  -k "confirm_batch or more_than_50" --timeout=60
```

Expected: FAIL

- [ ] **Step 3: 实现 Schema + `create_images`**

伪代码：

```python
def create_images(db, project_id, payload, confirmer) -> dict:
    brand = require_kb_image_brand(...)
    # 分组校验同现逻辑
    for item in payload.fileList:
        if image_repo.find_by_oss_id(...):
            raise BusinessException(..., code=422)
    rows = []
    for item in payload.fileList:
        row = KbImage(...)
        stamp_tenant_fields(row)
        db.add(row)
        rows.append(row)
    try:
        # flush 或 confirm_batch 异常 → 整批 rollback，50220
        # （flush 的 IntegrityError 沿用既有 50220 口径，与素材 confirm_oss_entity 一致）
        db.flush()
        confirmer.confirm_batch(
            bindings=[(str(r.id), r.oss_id) for r in rows]
        )
    except Exception as exc:
        db.rollback()
        raise BusinessException(
            message="OSS 业务确认失败", code=50220, status_code=502
        ) from exc
    # confirm 成功后一次 commit；commit 失败 → 50020 运维对账。
    # 复用 commit_after_oss_confirm（内部 rollback），以首行 id/oss_id 作对账标识，
    # 与现有 delete_images 传 rows[0] 的模式一致（assets.py 删除路径）。
    commit_after_oss_confirm(db, biz_id=rows[0].id, oss_id=rows[0].oss_id)
    return {
        "items": [
            {"oss_id": r.oss_id, "image_id": r.id, "file_name": r.file_name}
            for r in rows
        ]
    }
```

注意：`flush` 后 `confirm_batch` 前不要 `commit`；confirm 失败必须 `rollback` 掉全部行。commit 失败不得误映射为 `50220`——必须走 `commit_after_oss_confirm` 的 `50020`，否则对账信号丢失。

- [ ] **Step 4: 跑通 asset + material**

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_asset_api.py \
  backend/tests/geo_generate/test_material_api.py \
  backend/tests/geo_generate/test_oss_confirmation.py \
  --timeout=60
```

Expected: PASS

- [ ] **Step 5: Commit（仅当用户要求提交时执行）**

---

### Task 5: 竞品删图 >50 显式失败

**Files:**
- Modify: `backend/app/geo_generate/services/competitors.py`
- Modify: `backend/tests/geo_generate/test_competitor_api.py`
- Test: `backend/tests/geo_generate/test_competitor_api.py`

**Interfaces:**
- 在调用 `oss_deleter.delete_many` 之前：若 `len(oss_ids) > 50`，`raise BusinessException(message=..., code=422)`（或项目既有参数类错误口径；**不要**静默截断）
- `delete_many` 成功路径不变

- [ ] **Step 1: 写失败测试**

构造竞品品牌下 51 张活动图片（可直接 insert `KbImage`），调删除竞品 API：

```python
def test_delete_competitor_rejects_more_than_50_images(
    client, db, project, fake_oss
):
    # 准备 competitor + 51 张 KbImage
    # DELETE/约定删除接口
    # assert body code == 422
    # fake_oss.delete_many.assert_not_called()
```

- [ ] **Step 2: 运行确认失败 → Step 3: 实现校验 → Step 4: 跑通 competitor 删除相关测试**

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_competitor_api.py --timeout=60
```

Expected: PASS

- [ ] **Step 5: Commit（仅当用户要求提交时执行）**

---

### Task 6: 文档与变更记录

**Files:**
- Modify: `docs/geo-generate/品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理需求规格说明书_V1.0.md`（**已先更新** §3.0 / MAT-001A / MAT-024 / IMG-012 / IMG-013 / CMP-012 / §18 / §19；实现过程若契约再变须同步回写）
- Modify: `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`（§5.1 流程、§5.2 短事务、§9.2 图片创建、验收条：去掉部分成功；改为 confirm-batch 整批原子；`image_ids` 1..50；删除 TODO 指向本主题已实现）
- Modify: `docs/geo-generate/API接口文档.md`（图片创建响应、`image_ids` 上限、OSS 说明）
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`（置顶本主题变更摘要 / 影响范围 / 验证命令）
- Modify: `docs/geo-generate/apifox/geo-generate.openapi.json`（若有导出脚本则运行脚本重生成，勿手改与脚本冲突的字段）
- 本目录局部检查：`SPEC.md` + `PLAN.md` 齐全

- [ ] **Step 1: 按本主题 SPEC 与需求说明书 §3.0 核对并更新 API SPEC / API 文档 / FEATURE_CHANGES**（需求说明书主体已修订；若实现偏离须先改需求说明书再改代码）
- [ ] **Step 2: 全文检索遗留「部分成功」「逐张」「image_ids` 1–100」「deleter 仍为 TODO」并改掉本主题相关表述**

重点位置（不限于，改前先定位当前行号）：

- `docs/geo-generate/API接口文档.md` §2.8：出参表 `failed` 字段与「外层 `code=0` 表示请求已受理，不代表全部成功；前端按 `failed` 逐张提示」说明 → 删除
- `docs/geo-generate/API接口文档.md` §3.3 路由表：「批量创建图片并**逐张确认 OSS**」→「批量创建图片，一次 `confirm-batch` 整批原子」
- `docs/geo-generate/API接口文档.md` §7 图片创建/删除：`image_ids` 上限 100→50；删除响应语义
- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md` §5.2 事务边界：「一次 OSS confirm」/「单张失败不影响其它图片（部分成功，见 §9.2）」→ 整批原子
- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md` §5.4 与 §11：两处「OSS delete 客户端 TODO」→ 本主题已实现 `delete-batch`（≤50）
- `docs/geo-generate/apifox/geo-generate.openapi.json`：`ImageDelete.image_ids` `maxItems: 100 → 50`；`ImageCreateResult` 移除 `failed`（经 `export_openapi.py` 重导，勿手改与脚本冲突的字段）
- [ ] **Step 3: 回归测试**

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/reports/test_oss_client.py \
  backend/tests/test_config.py \
  backend/tests/geo_generate/test_asset_api.py \
  backend/tests/geo_generate/test_material_api.py \
  backend/tests/geo_generate/test_competitor_api.py \
  backend/tests/geo_generate/test_oss_confirmation.py \
  --timeout=60
```

Expected: PASS

- [ ] **Step 4: Commit（仅当用户要求提交时执行）**

---

## Spec Coverage Checklist

| SPEC 项 | Task |
| --- | --- |
| `GEO_GENERATE_OSS_*` + 共用 BASE_URL/超时 | Task 1 |
| prod fail-fast / RSA 校验 | Task 1 |
| `confirm` 保持 | 既有 + Task 3 素材路径 |
| `confirm_batch` | Task 2 + Task 4 |
| `delete_batch` / `delete` / `delete_many` | Task 2 + Task 3 |
| 生成域工厂与 deps | Task 3 |
| 图片整批原子、去掉部分成功 | Task 4 |
| `image_ids` ≤50 | Task 4 |
| 竞品删图 >50 → 422 | Task 5 |
| 文档 / FEATURE_CHANGES | Task 6 |
| 不测真实 OSS | Global + conftest override |

## Self-Review Notes

- 无 TBD；`confirm_batch` 签名统一为 `bindings: list[tuple[str, str]]`。
- Task 1 必须同步改 `_prod_required_overrides`，否则 prod 配置测试会连锁失败。
- 图片创建 commit 失败口径与素材一致使用 `50020`。
- 报告侧 `get_oss_client` 不被替换为生成域凭证。
