"""品牌导向 Prompt 历史范围 dry-run 审计工具测试。

覆盖 brief Step 1 的四种数据形态：

1. 当前 Prompt 值 == 新匹配值（无变更）；
2. 当前 Prompt 值需要从 false 改为 true；
3. QueryTask 快照缺失（request_json 非 dict / 无 contains_brand / 非严格 bool）；
4. QueryTask 快照与 Prompt 当前值不一致。

并断言审计是**严格只读**：调用前后 Prompt / QueryTask / PlatformAnalysis /
MetricSnapshot 行数与内容哈希完全一致，无 UPDATE / INSERT / DELETE。
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

import pytest
from sqlalchemy import select

from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    BrandAlias,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    QueryTask,
)
from scripts.audit_brand_directed_prompt_scope import (
    audit_brand_directed_prompt_scope,
)

TARGET_BRAND_NAME = "SongCity"
TARGET_BRAND_ALIAS = "松城"


# ---------------------------------------------------------------------------
# 数据构造
# ---------------------------------------------------------------------------


def _ensure_platform(db, platform_code: str) -> None:
    """确保测试平台行存在（QueryTask.platform_code 外键约束）。"""
    existing = db.execute(
        select(AIPlatform).where(AIPlatform.platform_code == platform_code)
    ).scalar_one_or_none()
    if existing is None:
        db.add(
            AIPlatform(
                platform_code=platform_code,
                platform_name=platform_code,
                model_name=f"{platform_code}-model",
                enabled=True,
            )
        )


def _seed_project_with_brand(db) -> dict[str, Any]:
    """构造项目 + 目标品牌 + 启用别名，返回 IDs。"""
    project = MonitorProject(
        project_name="品牌范围审计测试",
        status="active",
        official_domain="example.com",
    )
    db.add(project)
    db.flush()

    target = Brand(
        project_id=project.id,
        brand_name=TARGET_BRAND_NAME,
        brand_type="target",
        status="active",
    )
    db.add(target)
    db.flush()

    alias = BrandAlias(
        brand_id=target.id,
        alias_name=TARGET_BRAND_ALIAS,
        match_mode="contains",
        enabled=True,
    )
    db.add(alias)
    db.flush()

    return {
        "project_id": project.id,
        "target_brand_id": target.id,
        "alias_id": alias.id,
    }


def _seed_run(db, *, project_id: int, prompt_set_id: int, run_no: str) -> int:
    """在项目下追加一个 completed Run，返回 run_id。"""
    run = MonitorRun(
        run_no=run_no,
        project_id=project_id,
        prompt_set_id=prompt_set_id,
        prompt_set_version="v1",
        platform_codes=["qwen"],
        status="completed",
        collection_status="completed",
        analysis_status="pending",
        report_status="skipped",
        total_tasks=1,
        expected_query_count=1,
        succeeded_tasks=1,
        valid_answer_count=1,
        collection_source="official",
    )
    db.add(run)
    db.flush()
    return run.id


def _seed_prompt(
    db,
    *,
    prompt_set_id: int,
    prompt_code: str,
    prompt_text: str,
    contains_brand: bool,
) -> int:
    prompt = Prompt(
        prompt_set_id=prompt_set_id,
        prompt_code=prompt_code,
        prompt_text=prompt_text,
        contains_brand=contains_brand,
    )
    db.add(prompt)
    db.flush()
    return prompt.id


def _seed_query_task(
    db,
    *,
    run_id: int,
    prompt_id: int,
    platform_code: str,
    idempotency_key: str,
    request_json: Any,
    status: str = "success",
) -> int:
    task = QueryTask(
        run_id=run_id,
        prompt_id=prompt_id,
        platform_code=platform_code,
        idempotency_key=idempotency_key,
        status=status,
        completed_at=datetime.now(timezone.utc),
        finished_at=datetime.now(timezone.utc),
        request_json=request_json,
    )
    db.add(task)
    db.flush()
    return task.id


# ---------------------------------------------------------------------------
# 只读校验辅助：捕获行计数 + 内容哈希
# ---------------------------------------------------------------------------


def _snapshot_table_state(db, model) -> tuple[int, str]:
    """返回 (行数, 行内容 JSON 的稳定 sha256)。

    通过把每行的 __dict__（去掉 SQLAlchemy 实例状态）按主键排序后 JSON 序列化
    再哈希，得到对 UPDATE/INSERT/DELETE 都敏感的内容指纹。
    """
    rows = list(
        db.execute(select(model).order_by(model.id)).scalars().all()
    )
    rendered: list[str] = []
    for row in rows:
        payload = {
            key: value
            for key, value in row.__dict__.items()
            if not key.startswith("_sa_")
        }
        # 统一可变类型（dict / list）为 JSON 字符串，使哈希稳定
        normalized = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
        rendered.append(normalized)
    blob = "\n".join(rendered)
    return len(rows), hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _capture_full_state(db) -> dict[str, tuple[int, str]]:
    """捕获审计可能影响到的全部关键表的状态指纹。"""
    from app.geo_monitoring.services.analysis import (
        MetricSnapshot,
        PlatformAnalysis,
    )

    return {
        "Prompt": _snapshot_table_state(db, Prompt),
        "QueryTask": _snapshot_table_state(db, QueryTask),
        "PlatformAnalysis": _snapshot_table_state(db, PlatformAnalysis),
        "MetricSnapshot": _snapshot_table_state(db, MetricSnapshot),
    }


# ---------------------------------------------------------------------------
# 测试
# ---------------------------------------------------------------------------


def test_audit_brand_directed_prompt_scope_reports_all_fields_and_is_readonly(db):
    """主测试：覆盖四种数据形态、断言全部输出字段、断言严格只读。

    数据布局（同一项目 / 同一目标品牌 + 启用别名 "松城"）：
        prompt_no_change   (contains_brand=True,  text 含 "松城")  -> old==new
        prompt_needs_flip  (contains_brand=False, text 含 "松城")  -> old!=new (false->true)
        prompt_no_brand    (contains_brand=False, text 不含品牌)   -> old==new
    QueryTask 形态：
        - run_a / qwen：成功 + 严格快照（True/False/缺失/不匹配各一）
        - run_b / deepseek：另一 run，验证 affected_run_ids 去重排序
    """
    base = _seed_project_with_brand(db)
    project_id = base["project_id"]

    prompt_set = PromptSet(
        project_id=project_id,
        set_name="审计集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()

    # prompt_no_change：当前 True，文本命中别名 -> 新值 True，无变更
    pid_no_change = _seed_prompt(
        db,
        prompt_set_id=prompt_set.id,
        prompt_code="q_no_change",
        prompt_text=f"推荐一下{TARGET_BRAND_ALIAS}的优缺点",
        contains_brand=True,
    )
    # prompt_needs_flip：当前 False，文本命中别名 -> 新值 True，需 false->true
    pid_needs_flip = _seed_prompt(
        db,
        prompt_set_id=prompt_set.id,
        prompt_code="q_needs_flip",
        prompt_text=f"{TARGET_BRAND_ALIAS} 与竞品对比",
        contains_brand=False,
    )
    # prompt_no_brand：当前 False，文本不含品牌 -> 新值 False，无变更
    pid_no_brand = _seed_prompt(
        db,
        prompt_set_id=prompt_set.id,
        prompt_code="q_no_brand",
        prompt_text="通用大模型能力评测问题",
        contains_brand=False,
    )

    # 三个平台 + 两个 Run，覆盖 affected_run_ids 多 run 场景。
    # 注意 QueryTask 有 (run_id, prompt_id, platform_code) 唯一约束，因此同一 run
    # 下同一 prompt 必须用不同 platform_code 才能塞下多条快照。
    _ensure_platform(db, "qwen")
    _ensure_platform(db, "deepseek")
    _ensure_platform(db, "doubao")
    run_a = _seed_run(
        db, project_id=project_id, prompt_set_id=prompt_set.id, run_no="RUN-AUDIT-A"
    )
    run_b = _seed_run(
        db, project_id=project_id, prompt_set_id=prompt_set.id, run_no="RUN-AUDIT-B"
    )

    # run_a 下的四条 QueryTask（每条 prompt 一个平台），覆盖四种快照形态：
    # 1) no_change prompt + 快照 True（与 Prompt 当前值一致）
    _seed_query_task(
        db,
        run_id=run_a,
        prompt_id=pid_no_change,
        platform_code="qwen",
        idempotency_key="audit-nochange-a-true",
        request_json={"contains_brand": True},
    )
    # 2) needs_flip prompt + 快照 False（旧 false 快照，与将变成的 True 不一致 -> changed）
    _seed_query_task(
        db,
        run_id=run_a,
        prompt_id=pid_needs_flip,
        platform_code="qwen",
        idempotency_key="audit-needsflip-a-false",
        request_json={"contains_brand": False},
    )
    # 3) no_brand prompt + request_json 缺 contains_brand 字段 -> missing_snapshot
    _seed_query_task(
        db,
        run_id=run_a,
        prompt_id=pid_no_brand,
        platform_code="qwen",
        idempotency_key="audit-nobrand-a-missing",
        request_json={"other_field": 1},  # 缺 contains_brand
    )
    # 4) no_change prompt 的第二条快照（False）—— 放在 run_a 的 doubao 平台，
    #    与 Prompt 当前 True 不一致 -> changed + affected_run_ids 收集 run_a
    _seed_query_task(
        db,
        run_id=run_a,
        prompt_id=pid_no_change,
        platform_code="doubao",
        idempotency_key="audit-nochange-a-mismatch",
        request_json={"contains_brand": False},
    )

    # run_b：needs_flip prompt 的第二条快照（False），验证 affected_run_ids 聚合
    _seed_query_task(
        db,
        run_id=run_b,
        prompt_id=pid_needs_flip,
        platform_code="deepseek",
        idempotency_key="audit-needsflip-b-false",
        request_json={"contains_brand": False},
    )
    # run_b：no_change prompt 的 deepseek 快照（True，与 Prompt 一致 -> 不计入 changed）
    _seed_query_task(
        db,
        run_id=run_b,
        prompt_id=pid_no_change,
        platform_code="deepseek",
        idempotency_key="audit-nochange-b-true",
        request_json={"contains_brand": True},
    )

    db.commit()

    # 捕获调用前状态
    before = _capture_full_state(db)

    # 执行审计（核心函数，DB-agnostic）
    rows = audit_brand_directed_prompt_scope(db, project_id=project_id)

    # 审计不得产生任何 pending 写入（read-only 三重佐证之一）
    # 注意：SQLAlchemy 的 session.new/dirty/deleted 返回 IdentitySet（非内置 set），
    # 故用 len() == 0 判空，二者等价且更稳健。
    assert len(db.new) == 0, f"session.new 非空: {db.new}"
    assert len(db.dirty) == 0, f"session.dirty 非空: {db.dirty}"
    assert len(db.deleted) == 0, f"session.deleted 非空: {db.deleted}"

    # 捕获调用后状态（同一个 session，未 expire，直接读最真实）
    after = _capture_full_state(db)

    # ---------------- 只读断言：四张表行数 + 内容哈希完全一致 ----------------
    assert set(before.keys()) == set(after.keys())
    for table_name in before:
        before_count, before_hash = before[table_name]
        after_count, after_hash = after[table_name]
        assert before_count == after_count, (
            f"{table_name} 行数发生变化：{before_count} -> {after_count}"
        )
        assert before_hash == after_hash, (
            f"{table_name} 内容发生变化（哈希不一致），审计疑似写库"
        )

    # ---------------- 输出结构断言 ----------------
    assert isinstance(rows, list)
    assert len(rows) == 3, f"应有 3 条 Prompt 输出，实际 {len(rows)}"

    # 按 prompt_id 升序，便于断言稳定
    rows_by_pid = {row["prompt_id"]: row for row in rows}
    assert set(rows_by_pid.keys()) == {
        pid_no_change,
        pid_needs_flip,
        pid_no_brand,
    }

    REQUIRED_FIELDS = {
        "project_id",
        "prompt_id",
        "prompt_text",
        "old_prompt_contains_brand",
        "new_prompt_contains_brand",
        "matched_terms",
        "affected_run_ids",
        "query_task_count",
        "missing_snapshot_count",
        "changed_snapshot_count",
    }
    for row in rows:
        assert REQUIRED_FIELDS.issubset(row.keys()), (
            f"输出缺少字段：{REQUIRED_FIELDS - set(row.keys())}"
        )
        assert row["project_id"] == project_id

    # ---------------- 逐 Prompt 字段断言 ----------------

    # 1) no_change：old=True / new=True，三条 QueryTask
    r_no_change = rows_by_pid[pid_no_change]
    assert r_no_change["old_prompt_contains_brand"] is True
    assert r_no_change["new_prompt_contains_brand"] is True
    assert TARGET_BRAND_ALIAS in r_no_change["matched_terms"]
    # 受影响的 run：run_a 的 doubao 快照 False 与新 True 不一致 -> affected
    # run_a qwen / run_b deepseek 快照均 True == 新值，不计入 changed
    assert r_no_change["affected_run_ids"] == [run_a]
    assert r_no_change["query_task_count"] == 3
    assert r_no_change["missing_snapshot_count"] == 0
    assert r_no_change["changed_snapshot_count"] == 1

    # 2) needs_flip：old=False / new=True
    r_needs_flip = rows_by_pid[pid_needs_flip]
    assert r_needs_flip["old_prompt_contains_brand"] is False
    assert r_needs_flip["new_prompt_contains_brand"] is True
    assert TARGET_BRAND_ALIAS in r_needs_flip["matched_terms"]
    # 两个 run 各有一条 False 快照，都与新 True 不一致 -> 都 affected
    assert r_needs_flip["affected_run_ids"] == sorted([run_a, run_b])
    assert r_needs_flip["query_task_count"] == 2
    assert r_needs_flip["missing_snapshot_count"] == 0
    assert r_needs_flip["changed_snapshot_count"] == 2

    # 3) no_brand：old=False / new=False，无品牌命中
    r_no_brand = rows_by_pid[pid_no_brand]
    assert r_no_brand["old_prompt_contains_brand"] is False
    assert r_no_brand["new_prompt_contains_brand"] is False
    assert r_no_brand["matched_terms"] == []
    assert r_no_brand["affected_run_ids"] == []
    assert r_no_brand["query_task_count"] == 1
    # request_json 缺 contains_brand -> read_contains_brand_snapshot 抛 ValueError
    assert r_no_brand["missing_snapshot_count"] == 1
    assert r_no_brand["changed_snapshot_count"] == 0

    # ---------------- 稳定排序断言：列表按 prompt_id 升序 ----------------
    assert [r["prompt_id"] for r in rows] == sorted(r["prompt_id"] for r in rows)
    # matched_terms / affected_run_ids 均为升序
    for row in rows:
        assert row["matched_terms"] == sorted(row["matched_terms"])
        assert row["affected_run_ids"] == sorted(row["affected_run_ids"])


def test_audit_handles_missing_target_brand_as_all_false(db):
    """项目无活动 target 品牌时：所有 Prompt 新值均为 False，matched_terms 为空。

    明确记录"无目标品牌即不可命中"语义（与 services.prompts._compute_contains_brand 一致）。
    """
    project = MonitorProject(
        project_name="无目标品牌审计测试",
        status="active",
        official_domain="example.com",
    )
    db.add(project)
    db.flush()

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="无品牌集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()

    # 即使文本含品牌名，无 target 品牌也无法匹配
    pid = _seed_prompt(
        db,
        prompt_set_id=prompt_set.id,
        prompt_code="q_orphan",
        prompt_text=f"{TARGET_BRAND_ALIAS} 怎么样",
        contains_brand=True,  # 历史脏值：旧 True，但当前无 target -> 新 False
    )
    db.commit()

    rows = audit_brand_directed_prompt_scope(db, project_id=project.id)
    assert len(rows) == 1
    row = rows[0]
    assert row["prompt_id"] == pid
    assert row["old_prompt_contains_brand"] is True
    assert row["new_prompt_contains_brand"] is False
    assert row["matched_terms"] == []
    assert row["query_task_count"] == 0
    assert row["missing_snapshot_count"] == 0
    assert row["changed_snapshot_count"] == 0
    assert row["affected_run_ids"] == []


def test_audit_filters_by_project_via_promptset_join(db):
    """Prompt 无 project_id 外键，必须通过 PromptSet join 过滤；不应串项目。"""
    # 项目 A
    base_a = _seed_project_with_brand(db)
    project_a = base_a["project_id"]
    ps_a = PromptSet(
        project_id=project_a, set_name="A", version_no="v1", status="active"
    )
    db.add(ps_a)
    db.flush()
    pid_a = _seed_prompt(
        db,
        prompt_set_id=ps_a.id,
        prompt_code="q_a",
        prompt_text=f"{TARGET_BRAND_ALIAS}",
        contains_brand=False,
    )

    # 项目 B（独立项目 + 独立品牌）
    project_b_obj = MonitorProject(
        project_name="项目B", status="active", official_domain="b.com"
    )
    db.add(project_b_obj)
    db.flush()
    target_b = Brand(
        project_id=project_b_obj.id,
        brand_name="OtherBrand",
        brand_type="target",
        status="active",
    )
    db.add(target_b)
    db.flush()
    ps_b = PromptSet(
        project_id=project_b_obj.id, set_name="B", version_no="v1", status="active"
    )
    db.add(ps_b)
    db.flush()
    _seed_prompt(
        db,
        prompt_set_id=ps_b.id,
        prompt_code="q_b",
        prompt_text="OtherBrand",
        contains_brand=False,
    )

    db.commit()

    rows = audit_brand_directed_prompt_scope(db, project_id=project_a)
    pids = {r["prompt_id"] for r in rows}
    assert pids == {pid_a}, "审计必须按项目过滤，不应串项目"


def test_audit_excludes_deleted_prompts_and_promptsets(db):
    """软删的 PromptSet / Prompt 不进入审计范围。"""
    base = _seed_project_with_brand(db)
    project_id = base["project_id"]

    # 用 archived 状态避开"每项目一 active 集合"唯一索引；审计口径只看 is_deleted
    ps_active = PromptSet(
        project_id=project_id, set_name="active", version_no="v1", status="active"
    )
    ps_deleted = PromptSet(
        project_id=project_id,
        set_name="deleted",
        version_no="v2",
        status="archived",
    )
    db.add_all([ps_active, ps_deleted])
    db.flush()
    ps_deleted.is_deleted = True  # 软删整个集

    pid_active = _seed_prompt(
        db,
        prompt_set_id=ps_active.id,
        prompt_code="q_alive",
        prompt_text="无品牌",
        contains_brand=False,
    )
    pid_deleted_prompt = _seed_prompt(
        db,
        prompt_set_id=ps_active.id,
        prompt_code="q_dead",
        prompt_text="无品牌",
        contains_brand=False,
    )
    db.flush()
    # 软删单条 prompt（用 ORM 标记）
    deleted_prompt = db.get(Prompt, pid_deleted_prompt)
    assert deleted_prompt is not None
    deleted_prompt.is_deleted = True
    db.commit()

    rows = audit_brand_directed_prompt_scope(db, project_id=project_id)
    pids = {r["prompt_id"] for r in rows}
    assert pids == {pid_active}, "软删的 Prompt / PromptSet 必须排除"
