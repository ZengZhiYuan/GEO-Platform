# 周期报告 + OSS-only 存储 + 报告中心 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在保留现有报告渲染能力的前提下，新增周/月/季/年四类固定周期报告，将所有新报告统一改为 OSS-only 存储（登录/上传/确认），并提供项目级报告中心查询接口。

**Architecture:** 四个固定 APScheduler Cron → 周期批次 Dramatiq Actor（扫描有效项目、按页面 daily_latest scope 检查数据、幂等建档）→ 单报告 Actor（渲染 PDF → OSS 上传 → 业务确认 → completed）。周期数据口径复用 `analysis_scope.resolve_metric_scope`（daily_latest）与 dashboard 的跨 Run 聚合助手，不另写选 Run 逻辑。`geo_report` 增加 `report_type/period_start/period_end/oss_id`，`run_id/relative_storage_path` 改可空。

**Tech Stack:** FastAPI, SQLAlchemy 2.0, Alembic, APScheduler (BlockingScheduler), Dramatiq (Redis/Stub broker), httpx, SQLite(测试)/PostgreSQL(生产)。

## Global Constraints

- API 前缀 `/api/geo-monitoring`；统一响应 `{code,message,data}`；分页 `items/total/page/page_size`。
- 时区统一 `Asia/Shanghai`；DB 存 naive 本地时间（`now_store()`），scope 归一化用项目 `timezone`。
- 所有外部 OSS 调用不得位于数据库长事务内；登录体、token、Authorization、完整响应不进日志/DB/错误消息。
- 自动化测试使用 SQLite、Stub broker、mock HTTP（注入 fake OSSClient 或 httpx MockTransport），不连真实 OSS。
- 后端命令一律使用 `backend/.venv`；功能分支不修改 `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`、`frontend/`。
- 周期报告 `run_id=NULL`、`format='pdf'`、周期字段非空；`single_run` `run_id` 非空、周期字段为空。
- 凭证 `OSS_LOGIN_ENCRYPTED_BODY`、`OSS_LOGIN_ENCRYPT_KEY` 用 `SecretStr`；生产 `APP_ENV=prod` 缺失必填 OSS 配置时 fail-fast。
- OSS confirm body 固定：`{bizId, bizService:"geoService", bizType:"geo-document", fieldCode:"oss_id", ossIds:[oss_id], purposeCode:"geo-document"}`。
- 新 OSS-only 报告下载返回业务错误 `40922`「OSS 报告下载暂未支持」；历史本地报告继续可下载。

### 外部契约澄清（依据 postman `oss联调接口.postman_collection.json`）

设计规范 §8.2 的登录请求头只列了 `Content-Type` 与 `clientid`，但 postman 原始契约的登录还需要 `encrypt-key` 请求头（与加密登录体成对生成：同一把 AES 密钥，RSA 加密后 base64 进 `encrypt-key`，AES 加密登录 JSON 后 base64 进 body）。设计 §8.1 配置项用词为「至少提供以下运行时配置」，故新增成对配置 `OSS_LOGIN_ENCRYPT_KEY`。系统不做 RSA/AES 加密，由运维离线生成 (encrypt-key, encrypted_body) 对后写入 `.env`/Nacos。登录 body 为裸 base64 文本（非 JSON），以 `content=` 发送、`Content-Type: application/json`。

---

## File Structure

新增：
- `backend/app/geo_monitoring/reports/oss_client.py` — OSS 客户端（登录/上传/确认、token 缓存、401 刷新、重试）与进程级工厂。
- `backend/app/geo_monitoring/reports/period.py` — 纯函数周期边界计算 + 报告类型常量。
- `backend/app/alembic/versions/20260729_0028-geo_monitoring_0028_report_period_oss.py` — 迁移。
- 测试：`backend/tests/geo_monitoring/reports/test_oss_client.py`、`test_period_bounds.py`、`test_periodic_context.py`、`test_report_center_api.py`、`test_periodic_batch_actor.py`；`backend/tests/scheduler/test_periodic_report_jobs.py`。

修改：
- `backend/app/geo_monitoring/reports/storage.py` — `GeoReport` 模型字段/约束；OSS-only 生成管线 `process_report_generation`；`create_run_reports`(single_run/无本地路径)；`list_project_reports`；下载/删除边界。
- `backend/app/geo_monitoring/reports/renderer.py` — 新增 `build_periodic_report_context`（复用 dashboard 聚合）。
- `backend/app/geo_monitoring/reports/__init__.py` — 导出新符号。
- `backend/app/worker/actors/report.py` — 单报告 Actor 走 OSS 管线 + 新增 `run_periodic_report_batch` 批次 Actor。
- `backend/app/scheduler/main.py` — 注册四个固定周期 Cron。
- `backend/app/scheduler/jobs.py` — 周期 job 定义与触发回调（投递批次 Actor）。
- `backend/app/geo_monitoring/api/reports.py` — 报告中心接口、payload 新字段、下载 40922。
- `backend/app/core/config.py` — OSS 配置项 + 生产 fail-fast。
- `backend/.env.example`、`README.md`、新增 `docs/change-notes/periodic-report-oss-storage.md`。
- 受影响测试：`backend/tests/geo_monitoring/reports/conftest.py`（`_insert_report` 支持新字段）、`test_api.py`、`test_storage.py`（适配 OSS-only）。

---

## Task 1: `geo_report` 模型字段、约束与迁移

**Files:**
- Modify: `backend/app/geo_monitoring/reports/storage.py`（`GeoReport` 类）
- Create: `backend/alembic/versions/20260729_0028-geo_monitoring_0028_report_period_oss.py`
- Test: `backend/tests/geo_monitoring/reports/test_report_model_migration.py`

**Interfaces:**
- Produces: `GeoReport` 新增 `report_type:str`、`period_start:datetime|None`、`period_end:datetime|None`、`oss_id:str|None`；`run_id`、`relative_storage_path` 改可空；新约束 `uq_geo_report_period`、`ck_geo_report_report_type`。迁移 revision `geo_monitoring_0028`，down_revision `geo_monitoring_0027`。

- [ ] **Step 1: 写失败测试（模型字段 + 约束 + 默认值）**

`backend/tests/geo_monitoring/reports/test_report_model_migration.py`：
```python
from datetime import datetime

from app.geo_monitoring.reports.storage import GeoReport


def test_geo_report_has_period_and_oss_fields(db):
    project_id = 1
    report = GeoReport(
        project_id=project_id,
        run_id=None,                       # 周期报告 run_id 可空
        status="pending",
        format="pdf",
        file_name="report-weekly.pdf",
        relative_storage_path=None,        # OSS-only 无本地路径
        report_type="weekly",
        period_start=datetime(2026, 7, 20, 0, 0, 0),
        period_end=datetime(2026, 7, 27, 0, 0, 0),
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    assert report.report_type == "weekly"
    assert report.run_id is None
    assert report.relative_storage_path is None
    assert report.oss_id is None
    assert report.period_start == datetime(2026, 7, 20, 0, 0, 0)


def test_single_run_report_type_default(db):
    report = GeoReport(
        project_id=1,
        run_id=1,
        format="md",
        file_name="r.md",
        relative_storage_path="1/1/1.md",
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    assert report.report_type == "single_run"


def test_periodic_unique_constraint_blocks_duplicate(db):
    from datetime import datetime
    from sqlalchemy.exc import IntegrityError
    bounds = dict(period_start=datetime(2026, 7, 20), period_end=datetime(2026, 7, 27))
    db.add(GeoReport(project_id=1, run_id=None, format="pdf", file_name="a.pdf",
                     report_type="weekly", **bounds))
    db.commit()
    db.add(GeoReport(project_id=1, run_id=None, format="pdf", file_name="b.pdf",
                     report_type="weekly", **bounds))
    try:
        db.commit()
        assert False, "expected unique violation"
    except IntegrityError:
        db.rollback()
```

- [ ] **Step 2: 运行测试确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/reports/test_report_model_migration.py`
Expected: FAIL（`report_type` 等字段不存在 / `run_id` 不可空）。

- [ ] **Step 3: 修改 `GeoReport` 模型**

在 `storage.py` 的 `GeoReport` 中：`run_id` 改 `nullable=True`；`relative_storage_path` 改 `nullable=True, default=None`；新增字段；`__table_args__` 增加 `UniqueConstraint` 与 `CheckConstraint`。需 `from sqlalchemy import UniqueConstraint`（已可用）。最终类体（字段部分）：
```python
    run_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("geo_monitor_run.id", ondelete="CASCADE"),
        nullable=True,
    )
    report_type: Mapped[str] = mapped_column(
        String(20), default="single_run", server_default="single_run", nullable=False
    )
    period_start: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    period_end: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    oss_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(
        String(20), default="pending", server_default="pending", nullable=False
    )
    format: Mapped[str] = mapped_column(String(20), nullable=False)
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    relative_storage_path: Mapped[str | None] = mapped_column(
        String(500), nullable=True, default=None
    )
```
`__table_args__` 增加：
```python
        CheckConstraint(
            "report_type IN ('single_run','weekly','monthly','quarterly','yearly')",
            name="ck_geo_report_report_type",
        ),
        UniqueConstraint(
            "project_id",
            "report_type",
            "period_start",
            "period_end",
            "format",
            name="uq_geo_report_period",
        ),
```
（保留既有 `ck_geo_report_status`、`ck_geo_report_format`、`uq_geo_report_relative_storage_path`、`ix_*` 索引。）

- [ ] **Step 4: 写迁移 0028**

`backend/alembic/versions/20260729_0028-geo_monitoring_0028_report_period_oss.py`：
```python
"""geo_report: periodic report types + OSS-only storage columns."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0028"
down_revision = "geo_monitoring_0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "geo_report",
        sa.Column(
            "report_type",
            sa.String(length=20),
            server_default="single_run",
            nullable=False,
        ),
    )
    op.add_column("geo_report", sa.Column("period_start", sa.DateTime(), nullable=True))
    op.add_column("geo_report", sa.Column("period_end", sa.DateTime(), nullable=True))
    op.add_column("geo_report", sa.Column("oss_id", sa.String(length=128), nullable=True))

    # 显式回填历史数据（server_default 已覆盖，双保险）
    op.execute("UPDATE geo_report SET report_type = 'single_run' WHERE report_type IS NULL")

    # 放宽可空：周期报告 run_id 为空，OSS-only 报告无本地路径
    op.alter_column(
        "geo_report",
        "run_id",
        existing_type=sa.BigInteger(),
        nullable=True,
    )
    op.alter_column(
        "geo_report",
        "relative_storage_path",
        existing_type=sa.String(length=500),
        nullable=True,
    )

    op.create_check_constraint(
        "ck_geo_report_report_type",
        "geo_report",
        "report_type IN ('single_run','weekly','monthly','quarterly','yearly')",
    )
    # 周期唯一键：single_run 周期字段为 NULL，在 PG/SQLite 中均不参与唯一（NULL 不冲突），
    # 故该约束只对周期报告生效；软删除行仍占用此键（不排除 is_deleted）。
    op.create_unique_constraint(
        "uq_geo_report_period",
        "geo_report",
        ["project_id", "report_type", "period_start", "period_end", "format"],
    )


def downgrade() -> None:
    op.drop_constraint("uq_geo_report_period", "geo_report", type_="unique")
    op.drop_constraint("ck_geo_report_report_type", "geo_report", type_="check")
    op.alter_column(
        "geo_report",
        "relative_storage_path",
        existing_type=sa.String(length=500),
        nullable=False,
    )
    op.alter_column(
        "geo_report",
        "run_id",
        existing_type=sa.BigInteger(),
        nullable=False,
    )
    op.drop_column("geo_report", "oss_id")
    op.drop_column("geo_report", "period_end")
    op.drop_column("geo_report", "period_start")
    op.drop_column("geo_report", "report_type")
```

> SQLite `--sql` 兼容性：`op.alter_column(..., nullable=True)` 在 PostgreSQL 在线升级正确。`alembic upgrade head --sql`（离线）若以 SQLite 方言报错，将两处 `alter_column` 包入 `with op.batch_alter_table("geo_report") as batch_op:` 并在 `env.py` 的 `run_migrations_offline` 的 `context.configure(...)` 增加 `render_as_batch=True`（仅离线路径，附注释说明用途）。实现时先按上方直写运行验证命令，按需切换。

- [ ] **Step 5: 运行测试与迁移校验**

Run:
```
backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/reports/test_report_model_migration.py
backend\.venv\Scripts\alembic.exe -c backend/alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend/alembic.ini upgrade head --sql
```
Expected: 测试 PASS；`heads` 仅一个 head `geo_monitoring_0028`；`--sql` 生成无异常。

- [ ] **Step 6: 提交**
```bash
git add backend/app/geo_monitoring/reports/storage.py backend/alembic/versions/20260729_0028-geo_monitoring_0028_report_period_oss.py backend/tests/geo_monitoring/reports/test_report_model_migration.py
git commit -m "feat(report): add geo_report periodic/oss columns and migration 0028"
```

---

## Task 2: 周期边界计算（纯函数）

**Files:**
- Create: `backend/app/geo_monitoring/reports/period.py`
- Test: `backend/tests/geo_monitoring/reports/test_period_bounds.py`

**Interfaces:**
- Produces:
  - `PERIODIC_REPORT_TYPES = ("weekly","monthly","quarterly","yearly")`
  - `PERIODIC_REPORT_JOB_SPECS: tuple[PeriodicJobSpec, ...]`（`report_type`、`job_id`、`cron` 字段：day_of_week/day/month/hour/minute）
  - `compute_previous_period(report_type: str, moment: datetime) -> tuple[datetime, datetime]`：`moment` 为 naive store 时间（Asia/Shanghai）；返回 `(period_start, period_end)` naive store 时间，左闭右开。
  - `is_natural_period(report_type: str, period_start: datetime, period_end: datetime) -> bool`：校验是否为该类型的合法自然周期边界。

- [ ] **Step 1: 写失败测试（周/月/季/年、跨年、季度、闰年）**

`backend/tests/geo_monitoring/reports/test_period_bounds.py`：
```python
from datetime import datetime

from app.geo_monitoring.reports.period import (
    PERIODIC_REPORT_JOB_SPECS,
    compute_previous_period,
    is_natural_period,
)


def test_weekly_monday_boundary():
    # 2026-07-27 是周一 02:00 触发 → 上一周 [7-20 周一, 7-27 周一)
    start, end = compute_previous_period("weekly", datetime(2026, 7, 27, 2, 0, 0))
    assert (start, end) == (datetime(2026, 7, 20, 0, 0, 0), datetime(2026, 7, 27, 0, 0, 0))


def test_monthly_cross_year():
    start, end = compute_previous_period("monthly", datetime(2026, 1, 1, 3, 0, 0))
    assert (start, end) == (datetime(2025, 12, 1, 0, 0, 0), datetime(2026, 1, 1, 0, 0, 0))


def test_quarterly_q2_boundary():
    start, end = compute_previous_period("quarterly", datetime(2026, 4, 1, 4, 0, 0))
    assert (start, end) == (datetime(2026, 1, 1, 0, 0, 0), datetime(2026, 4, 1, 0, 0, 0))


def test_quarterly_cross_year():
    start, end = compute_previous_period("quarterly", datetime(2026, 1, 1, 4, 0, 0))
    assert (start, end) == (datetime(2025, 10, 1, 0, 0, 0), datetime(2026, 1, 1, 0, 0, 0))


def test_yearly_boundary():
    start, end = compute_previous_period("yearly", datetime(2026, 1, 1, 5, 0, 0))
    assert (start, end) == (datetime(2025, 1, 1, 0, 0, 0), datetime(2026, 1, 1, 0, 0, 0))


def test_monthly_leap_year_february():
    # 2024 为闰年，3 月触发 → 上月 [2-1, 3-1)
    start, end = compute_previous_period("monthly", datetime(2024, 3, 1, 3, 0, 0))
    assert (start, end) == (datetime(2024, 2, 1, 0, 0, 0), datetime(2024, 3, 1, 0, 0, 0))


def test_is_natural_period_validates_bounds():
    s, e = compute_previous_period("monthly", datetime(2026, 3, 1, 3, 0, 0))
    assert is_natural_period("monthly", s, e) is True
    # 任意截断的区间不算自然月
    assert is_natural_period("monthly", datetime(2026, 2, 15), datetime(2026, 3, 1)) is False


def test_job_specs_cover_four_types_with_staggered_hours():
    by_type = {spec.report_type: spec for spec in PERIODIC_REPORT_JOB_SPECS}
    assert set(by_type) == {"weekly", "monthly", "quarterly", "yearly"}
    assert by_type["weekly"].hour == 2 and by_type["weekly"].day_of_week == "mon"
    assert by_type["monthly"].hour == 3 and by_type["monthly"].day == 1
    assert by_type["quarterly"].hour == 4 and by_type["quarterly"].month == "1,4,7,10"
    assert by_type["yearly"].hour == 5 and by_type["yearly"].month == 1
```

- [ ] **Step 2: 运行确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/reports/test_period_bounds.py`
Expected: FAIL（模块不存在）。

- [ ] **Step 3: 实现 `period.py`**

```python
"""周期报告类型、固定 Cron 规范与自然周期边界计算。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from app.core.timezone import from_store, to_store

PERIODIC_REPORT_TYPES = ("weekly", "monthly", "quarterly", "yearly")
PERIODIC_REPORT_TIMEZONE = "Asia/Shanghai"


@dataclass(frozen=True)
class PeriodicJobSpec:
    report_type: str
    job_id: str
    hour: int
    minute: int
    day_of_week: str | None = None
    day: str | int | None = None
    month: str | int | None = None


PERIODIC_REPORT_JOB_SPECS: tuple[PeriodicJobSpec, ...] = (
    PeriodicJobSpec("weekly", "periodic_report:weekly", hour=2, minute=0, day_of_week="mon"),
    PeriodicJobSpec("monthly", "periodic_report:monthly", hour=3, minute=0, day=1),
    PeriodicJobSpec("quarterly", "periodic_report:quarterly", hour=4, minute=0, day=1, month="1,4,7,10"),
    PeriodicJobSpec("yearly", "periodic_report:yearly", hour=5, minute=0, day=1, month=1),
)


def _quarter_start_month(month: int) -> int:
    return ((month - 1) // 3) * 3 + 1


# 计算上一个自然周期左闭右开边界（Asia/Shanghai naive store 时间）。
def compute_previous_period(report_type: str, moment: datetime) -> tuple[datetime, datetime]:
    if report_type not in PERIODIC_REPORT_TYPES:
        raise ValueError(f"unsupported periodic report_type: {report_type}")
    aware = from_store(moment)  # 解释为上海时区 aware

    if report_type == "weekly":
        end = (aware - timedelta(days=aware.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        start = end - timedelta(weeks=1)
    elif report_type == "monthly":
        end = aware.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        start = (end - timedelta(days=1)).replace(day=1)
    elif report_type == "quarterly":
        qsm = _quarter_start_month(aware.month)
        end = aware.replace(month=qsm, day=1, hour=0, minute=0, second=0, microsecond=0)
        prev_qsm = qsm - 3
        if prev_qsm <= 0:
            start = aware.replace(
                year=aware.year - 1, month=prev_qsm + 12, day=1,
                hour=0, minute=0, second=0, microsecond=0,
            )
        else:
            start = aware.replace(month=prev_qsm, day=1, hour=0, minute=0, second=0, microsecond=0)
    else:  # yearly
        end = aware.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
        start = end.replace(year=aware.year - 1)

    return to_store(start), to_store(end)


# 校验 (period_start, period_end) 是否为 report_type 的合法自然周期。
def is_natural_period(
    report_type: str, period_start: datetime, period_end: datetime
) -> bool:
    expected_start, expected_end = compute_previous_period(report_type, period_end)
    return expected_start == period_start and expected_end == period_end
```

- [ ] **Step 4: 运行测试确认通过**

Run: `backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/reports/test_period_bounds.py`
Expected: PASS。

- [ ] **Step 5: 提交**
```bash
git add backend/app/geo_monitoring/reports/period.py backend/tests/geo_monitoring/reports/test_period_bounds.py
git commit -m "feat(report): add periodic report period boundary computation"
```

---

## Task 3: 配置项与生产 fail-fast

**Files:**
- Modify: `backend/app/core/config.py`
- Test: `backend/tests/test_config.py`（追加）

**Interfaces:**
- Produces Settings 字段：`OSS_BASE_URL`、`OSS_CLIENT_ID`、`OSS_LOGIN_ENCRYPTED_BODY: SecretStr`、`OSS_LOGIN_ENCRYPT_KEY: SecretStr`、`OSS_CONNECT_TIMEOUT_SECONDS=5`、`OSS_READ_TIMEOUT_SECONDS=30`、`OSS_TOKEN_SAFETY_WINDOW_SECONDS=60`、`OSS_UPLOAD_PURPOSE_CODE="geo-document"`。生产 `APP_ENV=prod` 必填前四项。

- [ ] **Step 1: 写失败测试**

在 `backend/tests/test_config.py` 追加（复用其 `make_settings` 助手，参考既有写法）：
```python
def test_oss_settings_default_optional(make_settings):
    s = make_settings()
    assert s.OSS_BASE_URL == ""
    assert s.OSS_UPLOAD_PURPOSE_CODE == "geo-document"
    assert s.OSS_TOKEN_SAFETY_WINDOW_SECONDS == 60


def test_oss_prod_requires_credentials(make_settings):
    import pytest
    with pytest.raises(ValueError):
        make_settings(APP_ENV="prod")
```
（若 `make_settings` 不接受 `APP_ENV`，按现有定义传 `APP_ENV="prod"` 并补齐其它 prod 必填默认，断言 ValueError——`make_settings` 默认未给 OSS 凭证，应触发 fail-fast。）

- [ ] **Step 2: 运行确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -v backend/tests/test_config.py -k oss`
Expected: FAIL（字段不存在）。

- [ ] **Step 3: 修改 `config.py`**

在 `Settings` 报告相关字段后增加 OSS 配置块：
```python
    # OSS 报告存储（新报告统一 OSS-only；登录体与 encrypt-key 成对，由运维离线加密生成）
    OSS_BASE_URL: str = ""
    OSS_CLIENT_ID: str = ""
    OSS_LOGIN_ENCRYPTED_BODY: SecretStr = SecretStr("")
    OSS_LOGIN_ENCRYPT_KEY: SecretStr = SecretStr("")
    OSS_CONNECT_TIMEOUT_SECONDS: int = Field(default=5, gt=0)
    OSS_READ_TIMEOUT_SECONDS: int = Field(default=30, gt=0)
    OSS_TOKEN_SAFETY_WINDOW_SECONDS: int = Field(default=60, ge=0)
    OSS_UPLOAD_PURPOSE_CODE: str = "geo-document"
```
将 `OSS_CONNECT_TIMEOUT_SECONDS`、`OSS_READ_TIMEOUT_SECONDS`、`OSS_TOKEN_SAFETY_WINDOW_SECONDS` 加入现有 `validate_positive_int` 的 `@field_validator` 列表（`OSS_TOKEN_SAFETY_WINDOW_SECONDS` 允许 0，故只把前两个加进 `gt 0` 校验；safety window 单独不强制）。

在 `validate_runtime_contract` 的 `if _is_production_env(self.APP_ENV):` 块末尾追加：
```python
            if not self.OSS_BASE_URL.strip():
                raise ValueError("OSS_BASE_URL is required when APP_ENV=prod")
            if not self.OSS_CLIENT_ID.strip():
                raise ValueError("OSS_CLIENT_ID is required when APP_ENV=prod")
            if not self.OSS_LOGIN_ENCRYPTED_BODY.get_secret_value().strip():
                raise ValueError("OSS_LOGIN_ENCRYPTED_BODY is required when APP_ENV=prod")
            if not self.OSS_LOGIN_ENCRYPT_KEY.get_secret_value().strip():
                raise ValueError("OSS_LOGIN_ENCRYPT_KEY is required when APP_ENV=prod")
```
并在 `runtime_summary` 的 `"report"` 段追加脱敏 OSS 摘要（`"oss": {"base_url": ..., "has_credentials": bool, "purpose_code": ...}`），不含密钥明文。

- [ ] **Step 4: 运行确认通过**

Run: `backend\.venv\Scripts\python.exe -m pytest -v backend/tests/test_config.py -k oss`
Expected: PASS。

- [ ] **Step 5: 提交**
```bash
git add backend/app/core/config.py backend/tests/test_config.py
git commit -m "feat(config): add OSS report storage settings with prod fail-fast"
```

---

## Task 4: OSS 客户端

**Files:**
- Create: `backend/app/geo_monitoring/reports/oss_client.py`
- Test: `backend/tests/geo_monitoring/reports/test_oss_client.py`

**Interfaces:**
- Produces：
  - 异常 `OSSRetryExhausted`、`OSSUnrecoverableError`。
  - `OSSClient(*, base_url, client_id, encrypted_body, encrypt_key, connect_timeout, read_timeout, token_safety_window, purpose_code, http_client=None, sleep=time.sleep, time_monotonic=time.monotonic)`。
  - `OSSClient.upload(*, file_name, content, content_type) -> str`（返回 ossId）。
  - `OSSClient.confirm(*, biz_id, oss_id) -> None`。
  - `build_oss_client_from_settings() -> OSSClient`、`get_oss_client()`、`configure_oss_client_factory(factory)`、`reset_oss_client_factory()`。
- Consumes：`app.core.config.get_settings`。

- [ ] **Step 1: 写失败测试（登录/缓存/401/重试/上传/确认）**

`backend/tests/geo_monitoring/reports/test_oss_client.py` 使用 `httpx.MockTransport` 注入，覆盖：
- 登录成功缓存 token（第二次 upload 不再调 `/auth/login`）。
- `expire_in` 过期安全窗口后重新登录。
- 401 → 清 token + 重新登录 + 当前请求重试一次成功。
- 5xx 重试 3 次（第 3 次成功）；4xx（非 401）/业务 `code != 200` 不重试直接抛 `OSSUnrecoverableError`。
- upload 返回 ossId 且 multipart 含 `file` 与 `Authorization`、`clientid`、`purposeCode`。
- confirm 请求体字段完整（`bizService/bizType/fieldCode/ossIds/purposeCode`）。
- 日志/错误不含 token、Authorization、encrypted_body（用 `caplog` 断言）。

测试骨架（关键用例）：
```python
import httpx
from app.geo_monitoring.reports.oss_client import (
    OSSClient, OSSUnrecoverableError, OSSRetryExhausted,
)


def _client(transport, **kw):
    return OSSClient(
        base_url="https://oss.example.test", client_id="cid",
        encrypted_body="ENC_BODY", encrypt_key="ENC_KEY",
        connect_timeout=1, read_timeout=1, token_safety_window=60,
        purpose_code="geo-document",
        http_client=httpx.Client(transport=transport),
        sleep=lambda *_: None,
    )


def _login_resp(token="tok", expire_in=3600, code=200, status=200):
    return httpx.Response(status, json={"code": code, "msg": "ok",
        "data": {"access_token": token, "expire_in": expire_in}})


def test_login_caches_token_within_expiry():
    calls = {"login": 0}
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/auth/login":
            calls["login"] += 1
            return _login_resp()
        if request.url.path == "/resource/oss/v2/business/upload":
            return httpx.Response(200, json={"code": 200, "data": {"ossId": "OSS-1"}})
        raise AssertionError(request.url.path)
    c = _client(httpx.MockTransport(handler))
    assert c.upload(file_name="a.pdf", content=b"x", content_type="application/pdf") == "OSS-1"
    assert c.upload(file_name="b.pdf", content=b"y", content_type="application/pdf") == "OSS-1"
    assert calls["login"] == 1


def test_401_refreshes_token_and_retries_once():
    state = {"token": "tok", "refreshed": False}
    def handler(request):
        auth = request.headers.get("Authorization")
        if request.url.path == "/auth/login":
            return _login_resp(token="tok2")
        if request.url.path == "/resource/oss/v2/business/upload":
            if auth == "Bearer tok":           # 旧 token → 401
                return httpx.Response(401, text="unauth")
            assert auth == "Bearer tok2"       # 刷新后重试
            return httpx.Response(200, json={"code": 200, "data": {"ossId": "OSS-9"}})
        raise AssertionError
    c = _client(httpx.MockTransport(handler))
    assert c.upload(file_name="a.pdf", content=b"x", content_type="application/pdf") == "OSS-9"


def test_5xx_retries_three_times_then_success():
    tries = {"n": 0}
    def handler(request):
        if request.url.path == "/auth/login":
            return _login_resp()
        tries["n"] += 1
        if tries["n"] < 3:
            return httpx.Response(503, text="busy")
        return httpx.Response(200, json={"code": 200, "data": {"ossId": "OSS-7"}})
    c = _client(httpx.MockTransport(handler))
    assert c.upload(file_name="a.pdf", content=b"x", content_type="application/pdf") == "OSS-7"
    assert tries["n"] == 3


def test_business_code_not_200_is_unrecoverable():
    def handler(request):
        if request.url.path == "/auth/login":
            return _login_resp()
        return httpx.Response(200, json={"code": 6487, "msg": "bad"})
    c = _client(httpx.MockTransport(handler))
    try:
        c.upload(file_name="a.pdf", content=b"x", content_type="application/pdf")
        assert False
    except OSSUnrecoverableError:
        pass


def test_confirm_body_fields():
    seen = {}
    def handler(request):
        if request.url.path == "/auth/login":
            return _login_resp()
        import json
        seen["body"] = json.loads(request.content)
        seen["auth"] = request.headers.get("Authorization")
        return httpx.Response(200, json={"code": 200, "data": ""})
    c = _client(httpx.MockTransport(handler))
    c.confirm(biz_id="123", oss_id="OSS-1")
    assert seen["body"] == {
        "bizId": "123", "bizService": "geoService", "bizType": "geo-document",
        "fieldCode": "oss_id", "ossIds": ["OSS-1"], "purposeCode": "geo-document",
    }
    assert seen["auth"] == "Bearer tok"


def test_no_credentials_in_logs(caplog):
    def handler(request):
        if request.url.path == "/auth/login":
            return _login_resp(token="SECRET-TOKEN")
        return httpx.Response(400, text="nope")
    c = _client(httpx.MockTransport(handler))
    caplog.set_level("DEBUG")
    try:
        c.upload(file_name="a.pdf", content=b"x", content_type="application/pdf")
    except OSSUnrecoverableError:
        pass
    text = caplog.text
    assert "SECRET-TOKEN" not in text
    assert "ENC_BODY" not in text
    assert "Bearer " not in text
```

- [ ] **Step 2: 运行确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/reports/test_oss_client.py`
Expected: FAIL（模块不存在）。

- [ ] **Step 3: 实现 `oss_client.py`**

```python
"""OSS 业务客户端：登录 / 上传 / 业务确认。

- 三个接口均要求 HTTP 2xx 且响应体 code==200。
- token 按 expire_in 在进程内缓存并预留安全窗口；并发刷新加锁。
- 401：清缓存、重新登录、当前请求重试一次。
- 网络/超时/5xx 最多重试 3 次（指数退避）；其它 4xx 与业务 code!=200 不重试。
- 不记录登录体、token、Authorization 或完整响应。
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

import httpx

from app.core.config import get_settings

logger = logging.getLogger(__name__)

_MAX_RETRIES = 3
_BACKOFF_BASE = 0.5
_RETRYABLE_NETWORK = (
    httpx.TimeoutException,
    httpx.NetworkError,
    httpx.RemoteProtocolError,
)


class OSSUnrecoverableError(Exception):
    """不可恢复错误：4xx（非 401）、业务 code!=200、或登录失败。"""


class OSSRetryExhausted(Exception):
    """临时错误重试耗尽。"""


class OSSClient:
    def __init__(
        self,
        *,
        base_url: str,
        client_id: str,
        encrypted_body: str,
        encrypt_key: str,
        connect_timeout: int,
        read_timeout: int,
        token_safety_window: int,
        purpose_code: str,
        http_client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        time_monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._client_id = client_id
        self._encrypted_body = encrypted_body
        self._encrypt_key = encrypt_key
        self._purpose_code = purpose_code
        self._safety_window = token_safety_window
        self._sleep = sleep
        self._now = time_monotonic
        self._http = http_client or httpx.Client(
            timeout=httpx.Timeout(connect_timeout, read=read_timeout, write=read_timeout)
        )
        self._lock = threading.Lock()
        self._token: str | None = None
        self._expires_at: float = 0.0

    # ---- token ----------------------------------------------------------
    def _ensure_token(self, *, force: bool = False) -> str:
        now = self._now()
        with self._lock:
            if not force and self._token and now < self._expires_at:
                return self._token
            token, expire_in = self._login()
            self._token = token
            ttl = max(1, expire_in - self._safety_window)
            self._expires_at = now + ttl
            return token

    def _clear_token(self) -> None:
        with self._lock:
            self._token = None
            self._expires_at = 0.0

    # ---- 公共接口 -------------------------------------------------------
    def upload(self, *, file_name: str, content: bytes, content_type: str) -> str:
        body = self._do_request(
            "POST",
            "/resource/oss/v2/business/upload",
            params={"purposeCode": self._purpose_code},
            files={"file": (file_name, content, content_type)},
            with_auth=True,
            step="upload",
        )
        oss_id = ((body.get("data") or {}).get("ossId"))
        if not oss_id:
            raise OSSUnrecoverableError("upload response missing ossId")
        return str(oss_id)

    def confirm(self, *, biz_id: str, oss_id: str) -> None:
        payload = {
            "bizId": str(biz_id),
            "bizService": "geoService",
            "bizType": "geo-document",
            "fieldCode": "oss_id",
            "ossIds": [str(oss_id)],
            "purposeCode": self._purpose_code,
        }
        self._do_request(
            "POST",
            "/resource/oss/v2/business/confirm",
            json_body=payload,
            with_auth=True,
            step="confirm",
        )

    # ---- 内部 HTTP ------------------------------------------------------
    def _login(self) -> tuple[str, int]:
        body = self._do_request(
            "POST",
            "/auth/login",
            content=self._encrypted_body,
            extra_headers={
                "Content-Type": "application/json",
                "encrypt-key": self._encrypt_key,
            },
            with_auth=False,
            step="login",
        )
        data = body.get("data") or {}
        token = data.get("access_token")
        expire_in = data.get("expire_in") or 0
        if not token:
            raise OSSUnrecoverableError("login response missing access_token")
        return str(token), int(expire_in)

    def _do_request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        content: str | bytes | None = None,
        json_body: Any | None = None,
        files: Any | None = None,
        extra_headers: dict | None = None,
        with_auth: bool = True,
        step: str,
    ) -> dict:
        refreshed = False
        last_exc: Exception | None = None
        for attempt in range(_MAX_RETRIES + 1):
            token = self._ensure_token() if with_auth else None
            headers: dict[str, str] = {"clientid": self._client_id}
            if with_auth and token:
                headers["Authorization"] = f"Bearer {token}"
            if extra_headers:
                headers.update(extra_headers)
            try:
                resp = self._http.request(
                    method,
                    self._base_url + path,
                    params=params,
                    content=content,
                    json=json_body,
                    files=files,
                    headers=headers,
                )
            except _RETRYABLE_NETWORK as exc:
                last_exc = exc
                logger.info(
                    "oss step=%s retryable_error attempt=%s/%s",
                    step, attempt + 1, _MAX_RETRIES,
                )
                self._sleep(_BACKOFF_BASE * (2 ** attempt))
                continue

            if resp.status_code == 401:
                if with_auth and not refreshed:
                    refreshed = True
                    self._clear_token()
                    self._ensure_token(force=True)
                    logger.info("oss step=%s token_refreshed", step)
                    continue
                raise OSSUnrecoverableError(f"oss step={step} http=401 after refresh")

            if resp.status_code >= 500:
                last_exc = OSSUnrecoverableError(f"oss step={step} http={resp.status_code}")
                logger.info(
                    "oss step=%s server_error attempt=%s/%s http=%s",
                    step, attempt + 1, _MAX_RETRIES, resp.status_code,
                )
                self._sleep(_BACKOFF_BASE * (2 ** attempt))
                continue

            if not (200 <= resp.status_code < 300):
                raise OSSUnrecoverableError(f"oss step={step} http={resp.status_code}")

            body = self._parse_json(resp, step)
            if body.get("code") != 200:
                raise OSSUnrecoverableError(
                    f"oss step={step} business_code={body.get('code')}"
                )
            return body

        raise OSSRetryExhausted(f"oss step={step} retries_exhausted") from last_exc

    def _parse_json(self, resp: httpx.Response, step: str) -> dict:
        try:
            parsed = resp.json()
        except Exception as exc:
            raise OSSUnrecoverableError(f"oss step={step} non_json http={resp.status_code}") from exc
        if not isinstance(parsed, dict):
            raise OSSUnrecoverableError(f"oss step={step} malformed_body")
        return parsed


# ---- 进程级工厂（测试可替换）-------------------------------------------
_factory: Callable[[], OSSClient] | None = None
_default_client: OSSClient | None = None


def configure_oss_client_factory(factory: Callable[[], OSSClient] | None) -> None:
    global _factory
    _factory = factory


def reset_oss_client_factory() -> None:
    global _factory, _default_client
    _factory = None
    _default_client = None


def build_oss_client_from_settings() -> OSSClient:
    s = get_settings()
    return OSSClient(
        base_url=s.OSS_BASE_URL,
        client_id=s.OSS_CLIENT_ID,
        encrypted_body=s.OSS_LOGIN_ENCRYPTED_BODY.get_secret_value(),
        encrypt_key=s.OSS_LOGIN_ENCRYPT_KEY.get_secret_value(),
        connect_timeout=s.OSS_CONNECT_TIMEOUT_SECONDS,
        read_timeout=s.OSS_READ_TIMEOUT_SECONDS,
        token_safety_window=s.OSS_TOKEN_SAFETY_WINDOW_SECONDS,
        purpose_code=s.OSS_UPLOAD_PURPOSE_CODE,
    )


def get_oss_client() -> OSSClient:
    global _default_client
    if _factory is not None:
        return _factory()
    if _default_client is None:
        _default_client = build_oss_client_from_settings()
    return _default_client
```

- [ ] **Step 4: 运行测试确认通过**

Run: `backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/reports/test_oss_client.py`
Expected: PASS。

- [ ] **Step 5: 提交**
```bash
git add backend/app/geo_monitoring/reports/oss_client.py backend/tests/geo_monitoring/reports/test_oss_client.py
git commit -m "feat(report): add OSS client with token cache, 401 refresh and retries"
```

---

## Task 5: 周期报告上下文构建（复用 daily_latest scope + dashboard 聚合）

**Files:**
- Modify: `backend/app/geo_monitoring/reports/renderer.py`
- Test: `backend/tests/geo_monitoring/reports/test_periodic_context.py`

**Interfaces:**
- Produces：
  - 异常 `PeriodicReportNoData`（renderer 内定义）。
  - `build_periodic_report_context(db, project_id, period_start, period_end) -> dict[str, Any]`：返回与 `build_report_context` 相同 top-level key 的上下文，供 `render_pdf` / `build_structured_report` 复用。
- Consumes：`analysis_scope.resolve_metric_scope`；dashboard 的 `_load_platform_analyses_for_runs`、`_aggregated_platform_analysis_payload`（复用既有私有助手，与 renderer 已复用 template_builder 私有助手一致）；`load_run_context` 的品牌解析。

- [ ] **Step 1: 写失败测试（scope 一致 + 跨 Run 聚合 + anchor 洞察 + 无数据）**

`backend/tests/geo_monitoring/reports/test_periodic_context.py`：用 `analyzed_run` 夹具建立单 Run（period 内 completed_at），断言：
- `build_periodic_report_context` 的 `run_ids` 与 `resolve_metric_scope(... run_id=None, start_at=period_start, end_at=period_end)` 一致。
- 多 Run（构造两个同 period 不同日的 completed Run）时确定性指标 = dashboard `build_dashboard_overview` 同口径。
- agent_insights 取 anchor run。
- period 外的 Run 不被纳入。
- 无数据时抛 `PeriodicReportNoData`。

骨架（关键断言）：
```python
from app.geo_monitoring.services.analysis_scope import resolve_metric_scope
from app.geo_monitoring.reports.renderer import (
    build_periodic_report_context, PeriodicReportNoData,
)


def test_periodic_context_uses_daily_latest_scope(db, analyzed_run):
    from datetime import datetime, timedelta
    from app.core.timezone import now_store
    # analyzed_run 的 completed_at 在分析流程写入；取其所在区间
    scope = resolve_metric_scope(
        db, analyzed_run["project_id"], run_id=None,
        start_at=datetime(2020, 1, 1), end_at=datetime(2099, 1, 1),
    )
    ctx = build_periodic_report_context(
        db, analyzed_run["project_id"],
        scope.requested_start_at, scope.requested_end_at,
    )
    assert ctx["project"]["id"] == analyzed_run["project_id"]
    # 平台聚合行与 scope 选中 run 一致
    assert {p["platform_code"] for p in ctx["platforms"]} == set(scope.run_ids and ["qwen"])


def test_periodic_context_no_data_raises(db, analyzed_run):
    from datetime import datetime
    try:
        build_periodic_report_context(
            db, analyzed_run["project_id"],
            datetime(2099, 1, 1), datetime(2099, 2, 1),
        )
        assert False
    except PeriodicReportNoData:
        pass
```
（多 Run 聚合对齐测试：构造两个 Run 后，对比 `ctx` 平台 `brand_mention_rate` 与 `build_dashboard_overview(...).platforms[0].analysis["brand_mention_rate"]`。）

- [ ] **Step 2: 运行确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/reports/test_periodic_context.py`
Expected: FAIL（函数不存在）。

- [ ] **Step 3: 在 `renderer.py` 增加周期上下文构建**

在文件顶部 import 增加：
```python
from app.geo_monitoring.services.analysis_scope import resolve_metric_scope
from app.geo_monitoring.services.dashboard import (
    _aggregated_platform_analysis_payload,
    _load_platform_analyses_for_runs,
)
```
并新增异常与函数（复用既有 `_decimal/_build_*`/`compute_overall_kpis` 等本模块助手；SourceStat 跨 Run 加总；answers/agent_insights 取 anchor run）：
```python
class PeriodicReportNoData(Exception):
    """周期范围内无可用分析数据。"""


def _aggregate_source_stats_for_runs(db, run_ids: list[int]) -> list[dict]:
    if not run_ids:
        return []
    rows = list(
        db.execute(
            select(SourceStat).where(
                SourceStat.run_id.in_(tuple(run_ids)),
                SourceStat.is_deleted.is_(False),
            )
        ).scalars().all()
    )
    bucket: dict[tuple[str, str], dict] = {}
    for row in rows:
        key = (row.platform_code, row.domain)
        b = bucket.setdefault(
            key,
            {
                "platform_code": row.platform_code,
                "domain": row.domain,
                "source_name": row.source_name,
                "source_type": row.source_type,
                "citation_count": 0,
                "brand_related_count": 0,
                "share_rate": Decimal("0"),
                "rank_no": None,
            },
        )
        b["citation_count"] += int(row.citation_count or 0)
        b["brand_related_count"] += int(row.brand_related_count or 0)
    total = sum(b["citation_count"] for b in bucket.values()) or 1
    ordered = sorted(
        bucket.values(), key=lambda b: (-b["citation_count"], b["domain"])
    )
    for index, b in enumerate(ordered, start=1):
        b["share_rate"] = _decimal(Decimal(b["citation_count"]) / Decimal(total))
        b["rank_no"] = index
    return ordered


def build_periodic_report_context(
    db: Session, project_id: int, period_start: datetime, period_end: datetime
) -> dict[str, Any]:
    from app.geo_monitoring.services.analysis import load_run_context

    scope = resolve_metric_scope(
        db, project_id, run_id=None, start_at=period_start, end_at=period_end
    )
    if not scope.run_ids or scope.anchor_run_id is None:
        raise PeriodicReportNoData(
            f"project_id={project_id} no eligible runs in period"
        )

    anchor_base = load_run_context(db, scope.anchor_run_id)
    project: MonitorProject = anchor_base["project"]
    anchor_run: MonitorRun = anchor_base["run"]
    target_brand_id = anchor_base["target_brand_id"]
    target_brand_name = anchor_base["target_brand_name"]

    platform_name_map = _load_platform_name_map(db)
    site_name_map = _load_domain_site_name_map(db, scope.anchor_run_id)

    # 确定性指标跨 Run 聚合（复用 dashboard 口径）
    analysis_rows = _load_platform_analyses_for_runs(
        db, run_ids=list(scope.run_ids), platform_codes=None
    )
    rows_by_code: dict[str, list] = defaultdict(list)
    for row in analysis_rows:
        rows_by_code[row.platform_code].append(row)

    platforms: list[dict[str, Any]] = []
    for code, rows in rows_by_code.items():
        agg = _aggregated_platform_analysis_payload(
            rows, anchor_run_id=scope.anchor_run_id, target_brand_id=target_brand_id
        )
        if agg is None:
            continue
        summary_json = agg.get("summary_json") or {}
        platforms.append(
            {
                "platform_code": code,
                "platform_name": platform_name_map.get(
                    code, _display_platform_name(code, None)
                ),
                "status": agg.get("status"),
                "valid_answer_count": agg.get("valid_answer_count") or 0,
                "data_completeness_rate": _decimal(agg.get("data_completeness_rate")),
                "brand_mention_rate": _decimal(agg.get("brand_mention_rate")),
                "brand_first_rate": _decimal(agg.get("brand_top1_mention_rate")),
                "brand_first_among_mentions_rate": _decimal(
                    agg.get("brand_first_among_mentions_rate")
                ),
                "brand_top1_mention_rate": _decimal(agg.get("brand_top1_mention_rate")),
                "brand_top3_mention_rate": _decimal(agg.get("brand_top3_mention_rate")),
                "top_competitors": agg.get("top_competitors") or [],
                "top_sources": agg.get("top_sources") or [],
                "prompt_competitiveness_summary": agg.get(
                    "prompt_competitiveness_summary"
                )
                or [],
                "improvement_json": agg.get("improvement_json") or {},
                "summary_json": summary_json,
            }
        )

    sources = _aggregate_source_stats_for_runs(db, list(scope.run_ids))
    # answers / agent_insights / 摘录取 anchor run（不可加总洞察）
    answers = _build_answer_payload(db, anchor_base, platform_name_map)
    agent_rows = list(
        db.execute(
            select(AgentExecution).where(
                AgentExecution.run_id == scope.anchor_run_id,
                AgentExecution.is_deleted.is_(False),
                AgentExecution.status == "success",
            )
        ).scalars().all()
    )
    agent_insights = [
        {
            "platform_code": row.platform_code,
            "platform_name": platform_name_map.get(
                row.platform_code, _display_platform_name(row.platform_code, None)
            ),
            "agent_code": row.agent_code,
            "output_json": row.output_json or {},
            "model_name": row.model_name,
        }
        for row in agent_rows
    ]

    prompt_map = {p.id: p.prompt_text for p in db.execute(select(Prompt)).scalars().all()}
    platform_scoreboard = _build_platform_scoreboard(platforms)
    prompt_scene_cards = _build_prompt_cards_compat(platforms, prompt_map)
    source_type_distribution = _build_source_type_distribution(sources)
    top_source_cards = _build_top_source_cards(sources, answers)
    action_recommendations = _build_recommendations(
        platforms, prompt_scene_cards, top_source_cards
    )
    diagnosis = _build_diagnosis(
        target_brand_name=target_brand_name,
        platforms=platforms,
        scoreboard=platform_scoreboard,
        prompt_cards=prompt_scene_cards,
        source_cards=top_source_cards,
        recommendations=action_recommendations,
    )
    pooled_sample_counts = _pooled_brand_metric_counts(platforms)

    context = {
        "project": {
            "id": project.id,
            "name": project.project_name,
            "industry": project.industry,
            "report_title": project.report_title or project.project_name,
            "report_subtitle": project.report_subtitle or "",
            "official_domain": project.official_domain or "",
        },
        "run": {
            "id": anchor_run.id,
            "run_no": anchor_run.run_no,
            "status": anchor_run.status,
            "analysis_status": anchor_run.analysis_status,
            "prompt_set_version": scope.prompt_set_version,
            "valid_answer_count": sum(
                int(p["valid_answer_count"] or 0) for p in platforms
            ),
            "brand_metric_answer_count": pooled_sample_counts[
                "brand_metric_answer_count"
            ],
            "excluded_brand_answer_count": pooled_sample_counts[
                "excluded_brand_answer_count"
            ],
            "data_completeness_rate": _decimal(
                _weighted_completeness(platforms)
            ),
            "completed_at": anchor_run.completed_at.isoformat()
            if anchor_run.completed_at
            else None,
            "period_start": period_start.isoformat(),
            "period_end": period_end.isoformat(),
            "report_type": "periodic",
        },
        "target_brand_name": target_brand_name,
        "platforms": platforms,
        "sources": sources,
        "answers": answers,
        "agent_insights": agent_insights,
        "diagnosis": diagnosis,
        "platform_scoreboard": platform_scoreboard,
        "prompt_scene_cards": prompt_scene_cards,
        "source_type_distribution": source_type_distribution,
        "top_source_cards": top_source_cards,
        "action_recommendations": action_recommendations,
    }
    context["overall_kpi_items"] = compute_overall_kpis(context)
    context["tier_note"] = tier_explanation()
    context["appendix_rows"] = build_appendix_rows(answers)
    context["platform_source_top5_tables"] = build_platform_source_top_tables(sources)
    context["brand_id_by_brand_name"] = {}
    context["comprehensive_rank_by_brand_id"] = {}
    context["brand_ranking_rows"] = _extract_brand_metrics(
        platforms, target_brand_name,
        comprehensive_rank_by_brand_id={},
        brand_id_by_brand_name={},
    )
    return context
```
配套抽取出 `build_report_context` 中「组装 answer payload」逻辑为模块私有 `_build_answer_payload(db, base, platform_name_map)`（原 inline 循环原样搬移，保持单 Run 行为不变），以及 `_build_prompt_cards_compat`（即现有 `_build_prompt_scene_cards`，若签名一致直接复用，避免重命名）、`_weighted_completeness(platforms)`（按 valid_answer_count 加权 `data_completeness_rate`，无平台返回 `"0"`）。若 `_build_prompt_scene_cards` 可直接使用则不新增兼容函数。

> 复用说明：周期确定性指标经 `_aggregated_platform_analysis_payload` 聚合，与 dashboard `build_dashboard_overview` 同源同口径；`resolve_metric_scope(run_id=None,...)` 即页面 daily_latest。不另写选 Run 逻辑。

- [ ] **Step 4: 运行测试确认通过**

Run: `backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/reports/test_periodic_context.py`
Expected: PASS。

- [ ] **Step 5: 提交**
```bash
git add backend/app/geo_monitoring/reports/renderer.py backend/tests/geo_monitoring/reports/test_periodic_context.py
git commit -m "feat(report): build periodic report context reusing daily_latest scope"
```

---

## Task 6: OSS-only 报告生成管线（render → upload → confirm）

**Files:**
- Modify: `backend/app/geo_monitoring/reports/storage.py`、`backend/app/worker/actors/report.py`、`backend/app/geo_monitoring/reports/__init__.py`
- Modify tests: `backend/tests/geo_monitoring/reports/conftest.py`（`_insert_report` 支持 report_type/period/oss_id）、`backend/tests/geo_monitoring/reports/test_storage.py`、`test_api.py`（适配 OSS-only）
- Test: `backend/tests/geo_monitoring/reports/test_report_generation_oss.py`

**Interfaces:**
- Produces（storage.py）：
  - `create_run_reports` 改为产出 `report_type='single_run'`、`relative_storage_path=None`。
  - `process_report_generation(db, report_id, *, oss_client, storage=None) -> GeoReport`：认领→generating→渲染（single_run/periodic）→按断点上传/确认→completed/failed。
  - `list_project_reports(db, project_id, *, page, page_size, report_type=None, status=None, start_at=None, end_at=None) -> tuple[list, int]`。
  - `read_report_bytes` 边界：OSS-only 报告（无 relative_storage_path）抛业务错误 `40922`。
- Consumes：`get_oss_client`、`build_report_context`、`build_periodic_report_context`、`render_pdf/render_html/render_markdown`。

- [ ] **Step 1: 写失败测试（断点/幂等/不重复上传/历史兼容/40922）**

`test_report_generation_oss.py` 用伪 `FakeOSS`（记录 upload/confirm 调用、可控失败）：
```python
class FakeOSS:
    def __init__(self, *, fail_confirm=0):
        self.uploads = []
        self.confirms = []
        self._fail_confirm = fail_confirm
    def upload(self, *, file_name, content, content_type):
        self.uploads.append(file_name)
        return "OSS-FAKE-1"
    def confirm(self, *, biz_id, oss_id):
        if self._fail_confirm > 0:
            self._fail_confirm -= 1
            from app.geo_monitoring.reports.oss_client import OSSUnrecoverableError
            raise OSSUnrecoverableError("confirm failed")
        self.confirms.append((biz_id, oss_id))
```
用例覆盖：
1. `single_run` 走 OSS：`process_report_generation` 后 `status=completed`、`oss_id` 非空、`completed_at` 非空、`FakeOSS.confirms==[(id,oss_id)]`、本地无文件写入。
2. `oss_id` 已存在但未 confirm：只重试 confirm，`FakeOSS.uploads` 不增加。
3. confirm 失败→`status=failed`、`oss_id` 已落库（再跑只 confirm）。
4. 历史本地报告（`relative_storage_path` 非空 + 已 completed）`read_report_bytes` 仍可读本地（保留 `report_storage` 夹具写文件）。
5. OSS-only 报告下载 → `BusinessException(code=40922)`。

骨架：
```python
def test_single_run_uploads_and_confirms(db, analyzed_run, report_storage, monkeypatch):
    from app.geo_monitoring.reports.storage import create_run_reports, process_report_generation, GeoReport
    reports = create_run_reports(db, analyzed_run["run_id"], formats=["pdf"])
    report = reports[0]
    assert report.report_type == "single_run"
    assert report.relative_storage_path is None
    fake = FakeOSS()
    out = process_report_generation(db, report.id, oss_client=fake, storage=report_storage)
    assert out.status == "completed"
    assert out.oss_id == "OSS-FAKE-1"
    assert out.completed_at is not None
    assert len(fake.uploads) == 1 and len(fake.confirms) == 1


def test_existing_oss_id_only_retries_confirm(db, analyzed_run, report_storage):
    from app.geo_monitoring.reports.storage import create_run_reports, process_report_generation
    report = create_run_reports(db, analyzed_run["run_id"], formats=["pdf"])[0]
    fake = FakeOSS(fail_confirm=1)
    out = process_report_generation(db, report.id, oss_client=fake, storage=report_storage)
    assert out.status == "failed"
    assert out.oss_id == "OSS-FAKE-1"
    # 再跑：已有 oss_id，不再 upload
    fake2 = FakeOSS()
    out2 = process_report_generation(db, report.id, oss_client=fake2, storage=report_storage)
    assert out2.status == "completed"
    assert fake2.uploads == []
```

- [ ] **Step 2: 运行确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/reports/test_report_generation_oss.py`
Expected: FAIL（`process_report_generation` 不存在 / 行为不符）。

- [ ] **Step 3: 实现 storage.py 管线**

改 `create_run_reports`：`GeoReport(... report_type="single_run", relative_storage_path=None)`，去掉 flush 后回填 `relative_storage_path` 的逻辑。保留 `run.report_status="running"`。

新增 `process_report_generation`：
```python
def process_report_generation(
    db: Session,
    report_id: int,
    *,
    oss_client,
    storage: ReportStorage | None = None,
) -> GeoReport:
    report = db.get(GeoReport, report_id)
    if report is None or report.is_deleted:
        raise BusinessException(message="报告不存在", code=40420, status_code=404)
    if report.status == "completed":
        return report

    report.status = "generating"
    report.error_message = None
    db.commit()

    try:
        content = _render_report_content(db, report)
        file_size = len(content)
        checksum = hashlib.sha256(content).hexdigest()

        if not report.oss_id:
            oss_id = oss_client.upload(
                file_name=report.file_name,
                content=content,
                content_type=_content_type_for(report.format),
            )
            # 上传成功立即短事务落库 oss_id
            report.oss_id = oss_id
            db.commit()

        oss_client.confirm(biz_id=str(report.id), oss_id=report.oss_id)

        report.status = "completed"
        report.file_size = file_size
        report.checksum = checksum
        report.completed_at = now_store()
        report.error_message = None
        _advance_run_report_status(db, report)
        db.commit()
    except Exception as exc:
        report.status = "failed"
        report.error_message = _sanitize_error(exc)
        _advance_run_report_status(db, report)
        db.commit()
        return report
    db.refresh(report)
    return report


def _render_report_content(db: Session, report: GeoReport) -> bytes:
    if report.report_type == "single_run":
        if report.run_id is None:
            raise BusinessException(message="报告缺少 run_id", code=40060)
        context = build_report_context(db, report.run_id)
    else:
        if report.period_start is None or report.period_end is None:
            raise BusinessException(message="周期报告缺少周期边界", code=40060)
        context = build_periodic_report_context(
            db, report.project_id, report.period_start, report.period_end
        )
    if report.format == "pdf":
        return render_pdf(context)
    if report.format == "md":
        return render_markdown(context).encode("utf-8")
    if report.format == "html":
        return render_html(context).encode("utf-8")
    raise BusinessException(message=f"不支持的报告格式: {report.format}", code=40060)


def _content_type_for(fmt: str) -> str:
    return {"pdf": "application/pdf", "md": "text/markdown",
            "html": "text/html"}.get(fmt, "application/octet-stream")


def _sanitize_error(exc: Exception) -> str:
    msg = str(exc).splitlines()[0][:200] if str(exc) else exc.__class__.__name__
    return msg
```
保留 `generate_report_content` 旧本地写文件函数名 → 删除其本地写逻辑、改为委托 `process_report_generation`（用 `get_oss_client()`），以兼容历史调用；但 Actor 直接调 `process_report_generation`。增加 `_advance_run_report_status(db, report)`：仅 `report_type=='single_run'` 且 `report.run_id` 非空时，按既有规则更新 `MonitorRun.report_status`（无其它 pending/generating 时 completed/failed）。

`list_project_reports`：
```python
def list_project_reports(
    db: Session, project_id: int, *, page: int = 1, page_size: int = 20,
    report_type: str | None = None, status: str | None = None,
    start_at: datetime | None = None, end_at: datetime | None = None,
) -> tuple[list[GeoReport], int]:
    conditions = [GeoReport.project_id == project_id, GeoReport.is_deleted.is_(False)]
    if report_type:
        conditions.append(GeoReport.report_type == report_type)
    if status:
        conditions.append(GeoReport.status == status)
    if start_at is not None or end_at is not None:
        # 传入任一时间边界只返回周期报告
        conditions.append(GeoReport.period_start.is_not(None))
        conditions.append(GeoReport.period_end.is_not(None))
        if start_at is not None:
            conditions.append(GeoReport.period_end > start_at)
        if end_at is not None:
            conditions.append(GeoReport.period_start < end_at)
    total = db.scalar(select(func.count()).select_from(GeoReport).where(*conditions)) or 0
    items = list(
        db.execute(
            select(GeoReport).where(*conditions)
            .order_by(GeoReport.id.desc())
            .offset((page - 1) * page_size).limit(page_size)
        ).scalars().all()
    )
    return items, total
```

`read_report_bytes` 增加 OSS-only 判定：
```python
def read_report_bytes(report: GeoReport, storage: ReportStorage | None = None) -> bytes:
    if report.status != "completed":
        raise BusinessException(message="报告尚未生成完成", code=40921, status_code=409)
    if not report.relative_storage_path:
        raise BusinessException(
            message="OSS 报告下载暂未支持", code=40922, status_code=409,
        )
    storage = storage or _default_storage()
    return storage.read_bytes(report.relative_storage_path)
```
保留 `delete_report`（仅删除本地历史文件 + 软删除，不调用 OSS）、`purge_expired_reports`（仅软删除）。

- [ ] **Step 4: 改 Actor 走新管线**

`backend/app/worker/actors/report.py` 的 `generate_report_task`：
```python
@dramatiq.actor(queue_name="report", max_retries=0)
def generate_report_task(report_id: int) -> None:
    db = _open_session()
    try:
        from app.geo_monitoring.reports.oss_client import get_oss_client
        from app.geo_monitoring.reports.storage import (
            ReportStorage, process_report_generation,
        )
        storage = ReportStorage(get_settings().REPORT_STORAGE_DIR)
        report = process_report_generation(
            db, report_id, oss_client=get_oss_client(), storage=storage
        )
        logger.info(
            "report generated report_id=%s report_type=%s status=%s size=%s",
            report_id, report.report_type, report.status, report.file_size,
        )
    except Exception:
        logger.exception("report generation failed report_id=%s", report_id)
        raise
    finally:
        db.close()
```

- [ ] **Step 5: 更新 `__init__.py` 导出** `process_report_generation`、`list_project_reports`、`PeriodicReportNoData`（从 renderer）、`build_periodic_report_context`。

- [ ] **Step 6: 适配 conftest `_insert_report`** 增加 `report_type="single_run"`、`period_start/period_end/oss_id` 可选参数（默认 single_run）。

- [ ] **Step 7: 适配 `test_storage.py` / `test_api.py`** —— 将「写本地文件 + 下载」改为「OSS-only + 40922」；保留本地存储原语（`write_report_file`/`read_bytes`/`delete_file`）测试与历史报告下载测试。

- [ ] **Step 8: 运行测试确认通过**

Run: `backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/reports/test_report_generation_oss.py backend/tests/geo_monitoring/reports/test_storage.py backend/tests/geo_monitoring/reports/test_api.py`
Expected: PASS。

- [ ] **Step 9: 提交**
```bash
git add backend/app/geo_monitoring/reports/ backend/app/worker/actors/report.py backend/tests/geo_monitoring/reports/
git commit -m "feat(report): OSS-only generation pipeline with resume and download boundary"
```

---

## Task 7: 周期批次 Actor

**Files:**
- Modify: `backend/app/worker/actors/report.py`
- Test: `backend/tests/geo_monitoring/reports/test_periodic_batch_actor.py`

**Interfaces:**
- Produces：`run_periodic_report_batch(report_type: str, period_start_iso: str, period_end_iso: str) -> dict`（返回扫描/跳过/创建/复用/入队失败计数）。
- Consumes：`is_natural_period`、`resolve_metric_scope`、`process_report_generation`（间接，通过投递 `generate_report_task`）。

- [ ] **Step 1: 写失败测试（有效项目筛选/无数据跳过/幂等/已删除不复活/completed 跳过/只投递单报告）**

`test_periodic_batch_actor.py`：
```python
def test_no_data_project_skipped(db, analyzed_run, monkeypatch):
    from datetime import datetime
    from app.worker.actors.report import run_periodic_report_batch
    sent = []
    monkeypatch.setattr("app.worker.actors.report.generate_report_task.send",
                        lambda rid: sent.append(rid))
    result = run_periodic_report_batch.fn(
        "weekly", datetime(2099, 1, 6).isoformat(), datetime(2099, 1, 13).isoformat()
    )
    assert result["created"] == 0
    assert result["no_data"] >= 1
    assert sent == []


def test_idempotent_create_and_dispatch(db, analyzed_run, monkeypatch):
    from datetime import datetime
    from app.geo_monitoring.services.analysis_scope import resolve_metric_scope
    from app.worker.actors.report import run_periodic_report_batch
    s, e = resolve_metric_scope(db, analyzed_run["project_id"], run_id=None,
        start_at=datetime(2020,1,1), end_at=datetime(2099,1,1)).requested_start_at, None
    # 用 anchor run completed_at 所在周
    sent = []
    monkeypatch.setattr("app.worker.actors.report.generate_report_task.send",
                        lambda rid: sent.append(rid))
    r1 = run_periodic_report_batch.fn("weekly", datetime(2026,7,20).isoformat(), datetime(2026,7,27).isoformat())
    r2 = run_periodic_report_batch.fn("weekly", datetime(2026,7,20).isoformat(), datetime(2026,7,27).isoformat())
    assert r1["created"] == 1 and r2["created"] == 0 and r2["reused"] == 1
    # 只在 pending/failed 时投递
    assert len(sent) >= 1
```
（再覆盖：软删除同周期不复活、completed 跳过、入队失败计数、非自然边界拒绝。）

- [ ] **Step 2: 运行确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/reports/test_periodic_batch_actor.py`
Expected: FAIL。

- [ ] **Step 3: 实现批次 Actor**

`backend/app/worker/actors/report.py` 增加：
```python
@dramatiq.actor(queue_name="report", max_retries=0)
def run_periodic_report_batch(
    report_type: str, period_start_iso: str, period_end_iso: str
) -> dict:
    from datetime import datetime

    from app.geo_monitoring.models import MonitorProject
    from app.geo_monitoring.reports.period import is_natural_period, PERIODIC_REPORT_TYPES
    from app.geo_monitoring.reports.storage import GeoReport
    from app.geo_monitoring.services.analysis_scope import resolve_metric_scope

    period_start = datetime.fromisoformat(period_start_iso)
    period_end = datetime.fromisoformat(period_end_iso)
    if report_type not in PERIODIC_REPORT_TYPES:
        raise BusinessException(message=f"非法周期类型: {report_type}", code=40060)
    if not is_natural_period(report_type, period_start, period_end):
        raise BusinessException(message="非法自然周期边界", code=40060)

    db = _open_session()
    counts = {"scanned": 0, "no_data": 0, "created": 0, "reused": 0,
              "completed": 0, "deleted": 0, "enqueue_failed": 0}
    try:
        projects = list(
            db.execute(
                select(MonitorProject).where(
                    MonitorProject.status == "active",
                    MonitorProject.is_deleted.is_(False),
                )
            ).scalars().all()
        )
        for project in projects:
            counts["scanned"] += 1
            existing = db.execute(
                select(GeoReport).where(
                    GeoReport.project_id == project.id,
                    GeoReport.report_type == report_type,
                    GeoReport.period_start == period_start,
                    GeoReport.period_end == period_end,
                    GeoReport.format == "pdf",
                )
            ).scalars().first()
            if existing is not None:
                if existing.is_deleted:
                    counts["deleted"] += 1
                    continue
                if existing.status == "completed":
                    counts["completed"] += 1
                    continue
                _dispatch_report(existing.id)
                counts["reused"] += 1
                continue

            # 无既有 → 检查数据
            scope = resolve_metric_scope(
                db, project.id, run_id=None,
                start_at=period_start, end_at=period_end,
            )
            if not scope.run_ids or scope.anchor_run_id is None:
                counts["no_data"] += 1
                logger.info(
                    "periodic skip no_data project_id=%s report_type=%s period=%s..%s",
                    project.id, report_type, period_start_iso, period_end_iso,
                )
                continue
            report = GeoReport(
                project_id=project.id,
                run_id=None,
                status="pending",
                format="pdf",
                file_name=_periodic_file_name(report_type, period_start, period_end),
                relative_storage_path=None,
                report_type=report_type,
                period_start=period_start,
                period_end=period_end,
            )
            stamp_tenant_fields(report)
            db.add(report)
            try:
                db.commit()
            except Exception:
                db.rollback()
                # 并发下被别处创建 → 复用
                other = db.execute(
                    select(GeoReport).where(
                        GeoReport.project_id == project.id,
                        GeoReport.report_type == report_type,
                        GeoReport.period_start == period_start,
                        GeoReport.period_end == period_end,
                        GeoReport.format == "pdf",
                    )
                ).scalars().first()
                if other and not other.is_deleted and other.status != "completed":
                    _dispatch_report(other.id)
                    counts["reused"] += 1
                continue
            db.refresh(report)
            try:
                generate_report_task.send(report.id)
                counts["created"] += 1
            except Exception:
                counts["enqueue_failed"] += 1
                report.status = "failed"
                report.error_message = "周期报告入队失败"
                db.commit()
        logger.info("periodic batch report_type=%s counts=%s", report_type, counts)
        return counts
    finally:
        db.close()


def _dispatch_report(report_id: int) -> None:
    generate_report_task.send(report_id)


def _periodic_file_name(report_type: str, period_start, period_end) -> str:
    return f"report-{report_type}-{period_start.strftime('%Y%m%d')}-{period_end.strftime('%Y%m%d')}.pdf"
```
顶部 import：`from sqlalchemy import select`、`from app.core.exceptions import BusinessException`、`from app.geo_monitoring.services.tenant_access import stamp_tenant_fields`。

- [ ] **Step 4: 运行测试确认通过**

Run: `backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/reports/test_periodic_batch_actor.py`
Expected: PASS。

- [ ] **Step 5: 提交**
```bash
git add backend/app/worker/actors/report.py backend/tests/geo_monitoring/reports/test_periodic_batch_actor.py
git commit -m "feat(report): periodic batch actor with idempotent create and no_data skip"
```

---

## Task 8: 调度器四个固定 Cron

**Files:**
- Modify: `backend/app/scheduler/jobs.py`、`backend/app/scheduler/main.py`
- Test: `backend/tests/scheduler/test_periodic_report_jobs.py`

**Interfaces:**
- Produces（jobs.py）：`register_periodic_report_jobs(scheduler, *, now_func=now_store)` 注册四类 cron；`periodic_report_fire_callback(report_type, *, now_func)` 计算上一周期并投递 `run_periodic_report_batch.send(...)`。
- main.py：`create_scheduler` 中注册。

- [ ] **Step 1: 写失败测试（ID/Cron/时区/触发时间/只投递批次）**

`backend/tests/scheduler/test_periodic_report_jobs.py`：
```python
from apscheduler.schedulers.background import BackgroundScheduler
from app.scheduler import jobs as scheduler_jobs
from app.geo_monitoring.reports.period import PERIODIC_REPORT_JOB_SPECS


def test_four_periodic_jobs_registered():
    scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
    scheduler.start()
    try:
        scheduler_jobs.register_periodic_report_jobs(scheduler)
        ids = {j.id for j in scheduler.get_jobs()}
        assert {"periodic_report:weekly", "periodic_report:monthly",
                "periodic_report:quarterly", "periodic_report:yearly"} <= ids
        weekly = scheduler.get_job("periodic_report:weekly")
        assert weekly.next_run_time is not None
        # 周一 02:00 Asia/Shanghai
        assert weekly.next_run_time.hour == 2
        assert weekly.next_run_time.weekday() == 0  # Monday
    finally:
        scheduler.shutdown()


def test_fire_callback_only_dispatches_batch(monkeypatch):
    sent = []
    monkeypatch.setattr("app.scheduler.jobs.run_periodic_report_batch.send",
                        lambda *a, **k: sent.append((a, k)))
    from datetime import datetime
    scheduler_jobs.periodic_report_fire_callback(
        "weekly", now_func=lambda: datetime(2026, 7, 27, 2, 0, 0))
    assert len(sent) == 1
    args = sent[0][0]
    assert args[0] == "weekly"
```

- [ ] **Step 2: 运行确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -v backend/tests/scheduler/test_periodic_report_jobs.py`
Expected: FAIL。

- [ ] **Step 3: 实现 jobs.py**

```python
from apscheduler.triggers.cron import CronTrigger
from app.core.timezone import now_store
from app.geo_monitoring.reports.period import (
    PERIODIC_REPORT_JOB_SPECS, PERIODIC_REPORT_TIMEZONE, compute_previous_period,
)
from app.worker.actors.report import run_periodic_report_batch


def periodic_report_fire_callback(report_type: str, *, now_func=now_store) -> None:
    moment = now_func()
    period_start, period_end = compute_previous_period(report_type, moment)
    run_periodic_report_batch.send(
        report_type, period_start.isoformat(), period_end.isoformat()
    )


def register_periodic_report_jobs(scheduler) -> None:
    tz = PERIODIC_REPORT_TIMEZONE
    for spec in PERIODIC_REPORT_JOB_SPECS:
        trigger = CronTrigger(
            day_of_week=spec.day_of_week,
            day=spec.day,
            month=spec.month,
            hour=spec.hour,
            minute=spec.minute,
            timezone=tz,
        )
        scheduler.add_job(
            periodic_report_fire_callback,
            trigger=trigger,
            args=[spec.report_type],
            id=spec.job_id,
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
        )
```
（`CronTrigger(day_of_week=None,...)` 等参数为 None 时 APScheduler 视作「每」。）

`main.py` 的 `create_scheduler` 在 `sync_job()` 注册之后、`return scheduler` 之前调用：
```python
    scheduler_jobs.register_periodic_report_jobs(scheduler)
```
（位于既有 `scheduler.add_job(sync_job, ...)` 与 `sync_job()` 之后。）

- [ ] **Step 4: 运行测试确认通过**

Run: `backend\.venv\Scripts\python.exe -m pytest -v backend/tests/scheduler/test_periodic_report_jobs.py`
Expected: PASS。

- [ ] **Step 5: 提交**
```bash
git add backend/app/scheduler/jobs.py backend/app/scheduler/main.py backend/tests/scheduler/test_periodic_report_jobs.py
git commit -m "feat(scheduler): register four fixed periodic report cron jobs"
```

---

## Task 9: 报告中心 API + payload + 下载边界

**Files:**
- Modify: `backend/app/geo_monitoring/api/reports.py`
- Test: `backend/tests/geo_monitoring/reports/test_report_center_api.py`

**Interfaces:**
- Produces：`GET /projects/{project_id}/reports`（分页/筛选/周期相交/租户隔离）；`_report_payload` 新增 `report_type/period_start/period_end/oss_id`；下载 OSS-only 报告返回 `40922`。

- [ ] **Step 1: 写失败测试**

`test_report_center_api.py`：
```python
def test_list_project_reports_pagination_and_filter(db, client, project_id, target_brand_id, session_factory):
    # 通过 storage 直接插入周期 + 单 Run 报告，断言分页、report_type/status 筛选、
    # 传入 start_at/end_at 时只返回周期报告、租户隔离（不同 tenant 看不到）。
    ...


def test_download_oss_only_returns_40922(db, client, ...):
    # 插入 oss_id 非空、relative_storage_path=None 的 completed 报告 → 下载 code==40922
    ...
```

- [ ] **Step 2: 运行确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/reports/test_report_center_api.py`
Expected: FAIL。

- [ ] **Step 3: 实现 API**

`reports.py` `_report_payload` 增加：
```python
        "report_type": report.report_type,
        "period_start": report.period_start.isoformat() if report.period_start else None,
        "period_end": report.period_end.isoformat() if report.period_end else None,
        "oss_id": report.oss_id,
```
新增端点：
```python
@router.get("/projects/{project_id}/reports", summary="分页查询项目报告中心")
def list_project_reports(
    project_id: int = Path(..., ge=1),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    report_type: str | None = Query(None),
    status: str | None = Query(None),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    db: Session = Depends(get_db),
) -> dict:
    ensure_project_tenant_access(db, project_id)
    items, total = list_project_reports(
        db, project_id, page=page, page_size=page_size,
        report_type=report_type, status=status, start_at=start_at, end_at=end_at,
    )
    data = [_report_payload(item) for item in items]
    return paginate(data, total=total, page=page, page_size=page_size)
```
顶部 import `from datetime import datetime`、`from app.geo_monitoring.services.tenant_access import ensure_project_tenant_access`、`from app.geo_monitoring.reports.storage import list_project_reports`。下载端点 `download_report` 维持调用 `read_report_bytes`（其内部已对 OSS-only 抛 40922）。

- [ ] **Step 4: 运行测试确认通过**

Run: `backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/reports/test_report_center_api.py`
Expected: PASS。

- [ ] **Step 5: 提交**
```bash
git add backend/app/geo_monitoring/api/reports.py backend/tests/geo_monitoring/reports/test_report_center_api.py
git commit -m "feat(report): project report center API with period filter and download boundary"
```

---

## Task 10: 文档（.env.example / README / change-note）

**Files:**
- Modify: `backend/.env.example`、`README.md`
- Create: `docs/change-notes/periodic-report-oss-storage.md`

- [ ] **Step 1: `.env.example` 增加脱敏 OSS 配置**（值用占位符，非真实凭证）：
```
# OSS 报告存储（新报告统一 OSS-only；登录体与 encrypt-key 成对生成，运维离线加密）
OSS_BASE_URL=
OSS_CLIENT_ID=
OSS_LOGIN_ENCRYPTED_BODY=
OSS_LOGIN_ENCRYPT_KEY=
OSS_CONNECT_TIMEOUT_SECONDS=5
OSS_READ_TIMEOUT_SECONDS=30
OSS_TOKEN_SAFETY_WINDOW_SECONDS=60
OSS_UPLOAD_PURPOSE_CODE=geo-document
```

- [ ] **Step 2: README 补充** OSS-only 报告依赖（四类固定周期任务、登录/上传/确认链路、不保存 URL/token、下载暂不支持）与生产 fail-fast 条件（`APP_ENV=prod` 必填 `OSS_BASE_URL/OSS_CLIENT_ID/OSS_LOGIN_ENCRYPTED_BODY/OSS_LOGIN_ENCRYPT_KEY`）。

- [ ] **Step 3: 新增 change-note** `docs/change-notes/periodic-report-oss-storage.md`：记录 API（新增 `GET /projects/{id}/reports`、payload 新字段、下载 40922）、表结构（geo_report 字段/约束、迁移 0028）、周期任务（四个固定 cron）、OSS 链路与重试/断点、配置项、下载限制、测试清单、对两份总文档「待集成阶段同步」说明（不在本分支改）。

- [ ] **Step 4: 验证**
```
git diff --check
git status --short
```
Expected: 无空白错误；仅本功能相关文件。

- [ ] **Step 5: 提交**
```bash
git add backend/.env.example README.md docs/change-notes/periodic-report-oss-storage.md
git commit -m "docs(report): OSS-only report config, README and change-note"
```

---

## 最终验证

- [ ] `backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports`
- [ ] `backend\.venv\Scripts\python.exe -m pytest -v backend\tests\scheduler`
- [ ] `backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring`
- [ ] `backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads`（单 head `geo_monitoring_0028`）
- [ ] `backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql`
- [ ] `git diff --check`、`git status --short`（无无关改动/敏感信息/乱码）

## Self-Review 待办（实现后逐条核对）

1. 周/月/季/年边界（含跨年、季度、闰年）单测覆盖。
2. 四个 Scheduler job 的 ID/Cron/时区/触发时间 + 只投递批次 Actor。
3. 有效项目筛选、无数据跳过、并发幂等（唯一约束）。
4. 周期 scope 与页面 daily_latest 一致、跨 Run 确定性聚合、anchor 洞察。
5. 迁移回填 single_run、可空字段、周期唯一约束（含软删除占键）。
6. 登录/token 缓存/过期/401 刷新、multipart 上传与 ossId、confirm 字段、上传后落库 oss_id、confirm 失败不重复上传、三次重试与不可恢复错误。
7. 手工与周期均 OSS-only、历史下载兼容、新报告 40922、删除只软删除。
8. 报告中心分页/筛选/租户隔离、传入时间边界只返周期报告。
9. 日志不含凭证/token。
