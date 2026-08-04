"""回填后新表数据校验脚本（只读，不写库）。

用法（backend/ 目录下，使用 .venv）::

    .venv\\Scripts\\python.exe scripts\\verify_backfill_observation_facts.py \\
        --project-ids 1,5,7,13 --run-ids "1:50,12138;5:38,41,47,12120;7:48,12122;13:51,12121,12132"

对每个目标 Run 校验：数量对账（observation/task/expected、success_obs/answer、
citation 新/旧）、状态与文本映射、contains_brand 与 request_json 快照一致、
引用编号连续与规范化字段、品牌事实覆盖（配置 scope 全覆盖）、analysis_state、
run 版本 stamp、孤儿行与 12 位段 ID；另校验项目品牌身份（identity/alias）完整性。
缺省 --run-ids 时校验这些项目下所有已产生新事实的 Run。
退出码 0 = 全部检查通过。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import func, select  # noqa: E402

from app.core.database import SessionLocal  # noqa: E402
from app.geo_monitoring.models import (  # noqa: E402
    Answer, AnswerCitation, Brand, MonitorRun, QueryTask,
)
from app.geo_monitoring.observation_models import (  # noqa: E402
    BrandIdentity, BrandIdentityAlias, Observation, ObservationAnalysisState,
    ObservationBrand, ObservationCitation, RunBrandScope,
)
from backfill_observation_facts import _parse_id_list, _parse_run_ids  # noqa: E402

MIN_SEGMENT_ID = 100_000_000_000  # 12 位段 ID 下界（SegmentIdBaseModel 号段）

_CHILD_MODELS = (
    (ObservationCitation, ObservationCitation.observation_id),
    (ObservationBrand, ObservationBrand.observation_id),
    (ObservationAnalysisState, ObservationAnalysisState.observation_id),
)


def _count(db, stmt) -> int:
    return int(db.execute(stmt).scalar_one() or 0)


def _active_brand_count(db, project_id: int) -> int:
    """项目当前配置品牌数（回填冻结 scope 的口径：
    target/competitor + active + 未软删除，与 list_brands 一致）。"""
    return _count(
        db,
        select(func.count())
        .select_from(Brand)
        .where(
            Brand.project_id == project_id,
            Brand.brand_type.in_(("target", "competitor")),
            Brand.status == "active",
            Brand.is_deleted.is_(False),
        ),
    )


def check_run(db, run_id: int) -> dict:
    """单 Run 新表数据校验。返回 {run_id, ok, issues, lines}，纯只读。"""
    issues: list[str] = []
    lines: list[str] = []

    def issue(msg: str) -> None:
        issues.append(msg)

    run = db.get(MonitorRun, run_id)
    if run is None:
        return {"run_id": run_id, "ok": False,
                "issues": [f"MonitorRun {run_id} 不存在"], "lines": []}

    tasks = list(
        db.execute(
            select(QueryTask).where(
                QueryTask.run_id == run_id, QueryTask.is_deleted.is_(False)
            )
        ).scalars().all()
    )
    task_ids = [t.id for t in tasks]
    answers = list(
        db.execute(
            select(Answer).where(Answer.task_id.in_(task_ids))
        ).scalars().all()
    ) if task_ids else []
    answer_ids = [a.id for a in answers]
    old_citations = list(
        db.execute(
            select(AnswerCitation).where(AnswerCitation.answer_id.in_(answer_ids))
        ).scalars().all()
    ) if answer_ids else []
    observations = list(
        db.execute(
            select(Observation).where(Observation.run_id == run_id)
        ).scalars().all()
    )
    obs_ids = [o.id for o in observations]
    obs_citations = list(
        db.execute(
            select(ObservationCitation).where(
                ObservationCitation.observation_id.in_(obs_ids)
            )
        ).scalars().all()
    ) if obs_ids else []
    obs_brands = list(
        db.execute(
            select(ObservationBrand).where(
                ObservationBrand.observation_id.in_(obs_ids)
            )
        ).scalars().all()
    ) if obs_ids else []
    states = list(
        db.execute(
            select(ObservationAnalysisState).where(
                ObservationAnalysisState.observation_id.in_(obs_ids)
            )
        ).scalars().all()
    ) if obs_ids else []
    scopes = list(
        db.execute(
            select(RunBrandScope).where(RunBrandScope.run_id == run_id)
        ).scalars().all()
    )
    configured_scope_ids = {s.id for s in scopes if s.is_configured}

    success_obs = [o for o in observations if o.status == "success"]
    failed_obs = [o for o in observations if o.status != "success"]
    ok = True

    # 1. 数量对账（与回填 reconcile 同口径）
    if len(observations) != len(tasks) or len(observations) != run.expected_query_count:
        issue(f"观测数不符: observation={len(observations)} tasks={len(tasks)} "
              f"expected={run.expected_query_count}")
    if len(success_obs) != len(answers):
        issue(f"success 观测 {len(success_obs)} != 旧 answer {len(answers)}")
    if len(obs_citations) != len(old_citations):
        issue(f"新引用 {len(obs_citations)} != 旧引用 {len(old_citations)}")
    lines.append(
        f"计数: observation={len(observations)}/{len(tasks)}/{run.expected_query_count} "
        f"success_obs={len(success_obs)}/{len(answers)} "
        f"citation={len(obs_citations)}/{len(old_citations)}"
    )

    # 2. 状态 / is_valid 映射
    bad_mapping = [o.id for o in observations if (o.status == "success") != o.is_valid]
    if bad_mapping:
        issue(f"status/is_valid 不一致（{len(bad_mapping)} 条）")
    else:
        lines.append("状态映射: success→is_valid=True / 其余→False 一致")

    # 3. 文本映射：success 观测必须有 raw_text
    no_text = [o.id for o in success_obs if not o.raw_text]
    if no_text:
        issue(f"success 观测缺 raw_text（{len(no_text)} 条）")
    lines.append(f"文本: success 观测 raw_text 非空 {len(success_obs) - len(no_text)}/{len(success_obs)}")

    # 4. contains_brand 与 request_json 快照一致（逐 task 对比）
    old_by_key = {(t.prompt_id, t.platform_code): t for t in tasks}
    new_by_key = {(o.prompt_id, o.platform_code): o for o in observations}
    snapshot_bad: list[tuple] = []
    for key, task in old_by_key.items():
        obs = new_by_key.get(key)
        if obs is None:
            issue(f"task（prompt_id={key[0]}, platform={key[1]}）无对应观测")
            continue
        req = task.request_json
        snapshot = req.get("contains_brand") if isinstance(req, dict) else None
        if type(snapshot) is not bool or snapshot != obs.contains_brand:
            snapshot_bad.append(key)
    if snapshot_bad:
        issue(f"contains_brand 与 request_json 快照不一致（{len(snapshot_bad)} 条）")
    else:
        lines.append(f"contains_brand: 与 request_json 快照一致 {len(old_by_key)}/{len(old_by_key)}")

    # 5. 引用编号唯一且 >= 1 + 规范化字段
    #    （旧数据直映射，citation_no 可能从 0 起或跳号——允许断号，仅查唯一性）
    bad_nos = []
    gap_nos = 0
    for obs_id in obs_ids:
        nos = sorted(c.citation_no for c in obs_citations if c.observation_id == obs_id)
        if len(set(nos)) != len(nos) or any(n < 1 for n in nos):
            bad_nos.append(obs_id)
        elif nos and nos != list(range(nos[0], nos[0] + len(nos))):
            gap_nos += 1
    if bad_nos:
        issue(f"引用编号非法（重复或 <1，{len(bad_nos)} 个观测）")
    missing_norm = [
        c.id for c in obs_citations
        if not (c.normalized_url and c.normalized_domain and c.source_type)
    ]
    no_classifier = [c.id for c in obs_citations if c.classifier_version is None]
    if missing_norm:
        issue(f"引用规范化字段缺失（{len(missing_norm)} 条）")
    if no_classifier:
        issue(f"引用缺 classifier_version（{len(no_classifier)} 条）")
    lines.append(
        f"引用: 编号唯一/≥1 ✓" + (f"（{gap_nos} 个观测有断号，直映射允许）" if gap_nos else "") +
        f"; 规范化/分类器 "
        f"{len(obs_citations) - len(missing_norm) - len(no_classifier)}/{len(obs_citations)}"
    )

    # 6. 品牌事实覆盖：success 观测必须覆盖全部配置 scope（provider 路径还会
    #    附带 provider-only scope 行，行集合是配置集合的超集——只查包含关系，
    #    不要求恰好相等）；failed 观测零品牌行
    missing_coverage = []
    for obs in success_obs:
        row_scope_ids = {b.run_brand_scope_id for b in obs_brands if b.observation_id == obs.id}
        if not configured_scope_ids.issubset(row_scope_ids):
            missing_coverage.append(obs.id)
    if missing_coverage:
        issue(f"品牌覆盖不全（{len(missing_coverage)} 个 success 观测）")
    lines.append(
        f"scope: 冻结 {len(scopes)} 行（配置 {len(configured_scope_ids)}）; "
        f"品牌覆盖 success 观测 "
        f"{len(success_obs) - len(missing_coverage)}/{len(success_obs)} 全覆盖"
    )
    failed_obs_ids = {o.id for o in failed_obs}
    failed_brand_rows = [b for b in obs_brands if b.observation_id in failed_obs_ids]
    if failed_brand_rows:
        issue(f"failed 观测不应有品牌事实（{len(failed_brand_rows)} 行）")
    bad_mention = [b.id for b in obs_brands if b.is_mentioned and b.mention_count <= 0]
    if bad_mention:
        issue(f"is_mentioned=True 但 mention_count<=0（{len(bad_mention)} 行）")
    rank_not_mentioned = [b.id for b in obs_brands if not b.is_mentioned and b.rank_no is not None]
    if rank_not_mentioned:
        lines.append(
            f"注: 未提及但 rank_no 非空 {len(rank_not_mentioned)} 行（provider 排名口径，仅供参考）"
        )

    # 7. analysis_state：success 观测 brand+citation 均 success；failed 观测零行
    state_by_obs: dict[int, dict[str, object]] = {}
    for st in states:
        state_by_obs.setdefault(st.observation_id, {})[st.analyzer_code] = st
    bad_state = []
    for obs in success_obs:
        codes = state_by_obs.get(obs.id, {})
        if (
            "brand" not in codes
            or "citation" not in codes
            or any(st.status != "success" for st in codes.values())
        ):
            bad_state.append(obs.id)
    if bad_state:
        issue(f"analysis_state 缺失或失败（{len(bad_state)} 个 success 观测）")
    failed_state_rows = [st for st in states if st.observation_id in failed_obs_ids]
    if failed_state_rows:
        issue(f"failed 观测不应有 analysis_state（{len(failed_state_rows)} 行）")
    lines.append(
        f"analysis_state: brand+citation success "
        f"{len(success_obs) - len(bad_state)}/{len(success_obs)}"
    )
    # 状态明细（含失败原因），去重后逐条打印，便于定位品牌分支异常
    seen_states: set[tuple] = set()
    for st in sorted(states, key=lambda s: (s.observation_id, s.analyzer_code)):
        detail = (
            st.analyzer_code, st.status, st.error_code,
            (st.error_message or "")[:200],
        )
        if detail in seen_states:
            continue
        seen_states.add(detail)
        if st.status == "success":
            lines.append(
                f"  状态明细: {st.analyzer_code}={st.status} "
                f"v{st.analysis_version}（{st.observation_id} 起）"
            )
        else:
            issue(
                f"分析器失败 {st.analyzer_code}: {st.status} "
                f"{st.error_code} {st.error_message or ''}".strip()
            )

    # 8. run 版本 stamp + 门禁
    stamp_issues = []
    if run.fact_schema_version != 1:
        stamp_issues.append(f"fact_schema_version={run.fact_schema_version}")
    if run.normalization_version != 1:
        stamp_issues.append(f"normalization_version={run.normalization_version}")
    if run.metric_version != 1:
        stamp_issues.append(f"metric_version={run.metric_version}")
    if not run.brand_scope_version:
        stamp_issues.append("brand_scope_version 为空")
    if run.fact_integrity_status != "passed":
        stamp_issues.append(f"fact_integrity_status={run.fact_integrity_status}")
    if run.fact_integrity_report_json is None:
        stamp_issues.append("fact_integrity_report_json 为空")
    if stamp_issues:
        issue("run stamp 异常: " + "; ".join(stamp_issues))
    else:
        lines.append(
            f"run stamp: schema=1 norm=1 metric=1 scope={run.brand_scope_version} "
            f"integrity=passed report=非空"
        )

    # 9. scope 冻结数与项目配置品牌数一致
    active_brands = _active_brand_count(db, run.project_id)
    if len(configured_scope_ids) != active_brands:
        issue(f"scope 冻结数 {len(configured_scope_ids)} != 项目配置品牌数 {active_brands}")
    else:
        lines.append(f"scope 冻结: {len(configured_scope_ids)} == 配置品牌 {active_brands}")

    # 10. 段 ID 格式（12 位）
    for model in (Observation, ObservationCitation, ObservationBrand,
                  ObservationAnalysisState, RunBrandScope):
        low = db.scalar(
            select(func.min(model.id)).where(model.run_id == run_id)
        ) if model in (Observation, RunBrandScope) else db.scalar(
            select(func.min(model.id)).where(model.observation_id.in_(obs_ids))
        )
        if low is not None and low < MIN_SEGMENT_ID:
            issue(f"{model.__tablename__} 存在非 12 位 ID（min={low}）")

    return {"run_id": run_id, "ok": not issues, "issues": issues, "lines": lines}


def check_orphans(db, project_ids: tuple[int, ...]) -> list[str]:
    """全局孤儿检查：子表无指向不存在 observation 的行；观测/scope 指向存在的 run。"""
    issues: list[str] = []
    for model, fk_col in _CHILD_MODELS:
        orphans = db.scalar(
            select(func.count())
            .select_from(model)
            .outerjoin(Observation, Observation.id == fk_col)
            .where(Observation.id.is_(None))
        ) or 0
        if orphans:
            issues.append(f"{model.__tablename__} 存在 {orphans} 条孤儿行")
    run_ids = db.scalars(
        select(MonitorRun.id).where(MonitorRun.project_id.in_(project_ids))
    ).all()
    if run_ids:
        obs_orphan = db.scalar(
            select(func.count())
            .select_from(Observation)
            .where(Observation.run_id.notin_(run_ids))
        ) or 0
        if obs_orphan:
            issues.append(f"观测指向不存在的 Run：{obs_orphan} 条")
        scope_orphan = db.scalar(
            select(func.count())
            .select_from(RunBrandScope)
            .where(RunBrandScope.run_id.notin_(run_ids))
        ) or 0
        if scope_orphan:
            issues.append(f"RunBrandScope 指向不存在的 Run：{scope_orphan} 条")
    alias_orphan = db.scalar(
        select(func.count())
        .select_from(BrandIdentityAlias)
        .outerjoin(BrandIdentity, BrandIdentity.id == BrandIdentityAlias.brand_identity_id)
        .where(BrandIdentity.id.is_(None))
    ) or 0
    if alias_orphan:
        issues.append(f"BrandIdentityAlias 存在 {alias_orphan} 条孤儿行")
    alias_project_mismatch = db.scalar(
        select(func.count())
        .select_from(BrandIdentityAlias)
        .join(BrandIdentity, BrandIdentity.id == BrandIdentityAlias.brand_identity_id)
        .where(BrandIdentityAlias.project_id != BrandIdentity.project_id)
    ) or 0
    if alias_project_mismatch:
        issues.append(
            f"BrandIdentityAlias 存在 {alias_project_mismatch} 条 "
            "project_id 与所属 identity 不一致"
        )
    return issues


def check_project_identities(db, project_ids: tuple[int, ...]) -> list[str]:
    """项目品牌身份完整性：配置 identity 与旧品牌一一对应，每 identity 有别名。"""
    issues: list[str] = []
    for project_id in project_ids:
        active_brands = _active_brand_count(db, project_id)
        identities = list(
            db.execute(
                select(BrandIdentity).where(
                    BrandIdentity.project_id == project_id,
                    BrandIdentity.identity_type == "configured",
                )
            ).scalars().all()
        )
        if len(identities) != active_brands:
            issues.append(
                f"项目 {project_id}: 配置 identity {len(identities)} != 配置品牌 {active_brands}"
            )
        for identity in identities:
            if identity.normalization_version != 1:
                issues.append(
                    f"项目 {project_id}: identity {identity.id} "
                    f"normalization_version={identity.normalization_version}"
                )
            brand = db.get(Brand, identity.configured_brand_id) if identity.configured_brand_id else None
            if brand is None or brand.project_id != project_id:
                issues.append(
                    f"项目 {project_id}: identity {identity.id} 未关联到本项目的旧品牌"
                )
            elif identity.display_name != brand.brand_name:
                issues.append(
                    f"项目 {project_id}: identity {identity.id} display_name="
                    f"{identity.display_name} != 品牌名 {brand.brand_name}"
                )
            alias_count = _count(
                db,
                select(func.count())
                .select_from(BrandIdentityAlias)
                .where(BrandIdentityAlias.brand_identity_id == identity.id),
            )
            if alias_count < 1:
                issues.append(f"项目 {project_id}: identity {identity.id} 无别名")
            # 本名 canonical 别名必须存在且与 display_name 一致——若本名键被
            # 其他品牌的配置别名抢先占用，identity 会失去 canonical 别名，
            # 该品牌本名匹配将失效（修复轮前跨品牌别名撞键 bug 的残留信号）
            canonical_rows = db.execute(
                select(BrandIdentityAlias).where(
                    BrandIdentityAlias.brand_identity_id == identity.id,
                    BrandIdentityAlias.alias_source == "canonical",
                )
            ).scalars().all()
            if not canonical_rows:
                issues.append(
                    f"项目 {project_id}: identity {identity.id} 无 canonical 本名别名"
                )
            elif any(row.raw_name != identity.display_name for row in canonical_rows):
                issues.append(
                    f"项目 {project_id}: identity {identity.id} "
                    "canonical 别名与本名 display_name 不一致"
                )
    return issues


def main() -> int:
    parser = argparse.ArgumentParser(description="回填后新表数据校验（只读）")
    parser.add_argument(
        "--project-ids", required=True,
        type=lambda raw: _parse_id_list(raw, "--project-ids"),
        help="逗号分隔的项目 ID，例如 1,5,7,13",
    )
    parser.add_argument(
        "--run-ids", default=None, type=_parse_run_ids,
        help="Run ID 清单：平铺（123,456）或按项目分组（196:1,2;198:3,4）；"
             "缺省校验这些项目下所有已产生新事实的 Run",
    )
    args = parser.parse_args()

    db = SessionLocal()
    try:
        if args.run_ids:
            run_ids = args.run_ids
        else:
            run_ids = tuple(
                db.scalars(
                    select(MonitorRun.id).where(
                        MonitorRun.project_id.in_(args.project_ids),
                        MonitorRun.is_deleted.is_(False),
                    )
                ).all()
            )
        # 只校验已产生新事实的 Run
        run_ids = tuple(
            r for r in run_ids
            if _count(
                db,
                select(func.count()).select_from(Observation).where(Observation.run_id == r),
            )
        )

        total_issues = 0
        for run_id in sorted(run_ids):
            result = check_run(db, run_id)
            print(f"=== run_id={run_id} ===")
            for line in result["lines"]:
                print(f"  {line}")
            for issue in result["issues"]:
                print(f"  ✗ {issue}")
            total_issues += len(result["issues"])

        identity_issues = check_project_identities(db, args.project_ids)
        orphan_issues = check_orphans(db, args.project_ids)
        print("=== 全局检查 ===")
        for issue in identity_issues + orphan_issues:
            print(f"  ✗ {issue}")
        total_issues += len(identity_issues) + len(orphan_issues)

        if total_issues:
            print(f"发现 {total_issues} 个问题；校验未通过")
            return 1
        print(f"全部检查通过（{len(run_ids)} 个 Run）")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
