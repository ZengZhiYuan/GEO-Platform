"""品牌诊断/监控统一设置服务。"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.core.timezone import now_store
from app.geo_monitoring.models import (
    Brand,
    BrandAlias,
    CoreKeyword,
    MonitorProject,
    Prompt,
    PromptSet,
)
from app.geo_monitoring.repositories import brands as brand_repo
from app.geo_monitoring.repositories import core_keywords as core_keyword_repo
from app.geo_monitoring.repositories import prompts as prompt_repo
from app.geo_monitoring.schemas import MonitorSetupSave
from app.geo_monitoring.services import platforms as platform_service
from app.geo_monitoring.services import prompt_library as prompt_library_service
from app.geo_monitoring.services import schedules as schedule_service
from app.geo_monitoring.services.analytics_cache import invalidate_project_scope_cache
from app.geo_monitoring.services.platform_collection_options import (
    normalize_platform_toggle_maps,
    serialize_platform_toggles,
)
from app.geo_monitoring.services.brand_matcher import normalize_brand_match_text
from app.geo_monitoring.services.brands import (
    _ensure_target_available,
    _resurrect_or_create_brand,
)
from app.geo_monitoring.services.project_configuration import (
    CoreKeywordDefinition,
    PromptDefinitionQuestion,
    TargetBrandDefinition,
    activate_prompt_definition_if_changed,
    compute_definition_fingerprint,
    lock_project_configuration,
    load_active_definition_questions,
    sync_target_scope_version,
)
from app.geo_monitoring.services.prompt_type_inference import infer_prompt_type
from app.geo_monitoring.services.prompts import (
    compute_prompt_contains_brand_for_text,
    load_prompt_contains_brand_match_context,
)
from app.geo_monitoring.services.projects import require_active_project


@dataclass(frozen=True)
class ResolvedQuestion:
    """归一化后的 AI 问题条目，供重写与幂等比对共用。"""

    prompt_code: str
    prompt_text: str
    prompt_type: str
    core_keyword_id: int | None
    sort_order: int


@dataclass(frozen=True)
class PersistMonitorSetupResult:
    """持久化结果：使用的 PromptSet 与相对 active 版本是否发生改变。"""

    prompt_set: PromptSet
    changed_vs_active: bool


def _content_hash(prompt_text: str) -> str:
    return sha256(prompt_text.encode("utf-8")).hexdigest()


def _normalize_words(words: list[str]) -> list[str]:
    return list(dict.fromkeys(word.strip() for word in words if word.strip()))


def _brand_aliases(db: Session, brand_id: int) -> list[str]:
    aliases, _ = brand_repo.list_aliases(db, brand_id=brand_id, page=1, page_size=500)
    ordered = sorted(
        (alias for alias in aliases if alias.enabled),
        key=lambda item: item.id,
    )
    return [alias.alias_name for alias in ordered]


def _sync_aliases(db: Session, brand_id: int, words: list[str]) -> None:
    existing, _ = brand_repo.list_aliases(db, brand_id=brand_id, page=1, page_size=500)
    existing_by_name = {alias.alias_name: alias for alias in existing}
    desired = _normalize_words(words)
    for alias in existing:
        if alias.alias_name not in desired and not alias.is_deleted:
            alias.is_deleted = True
            alias.deleted_at = now_store()
    for word in desired:
        alias = existing_by_name.get(word)
        if alias is None:
            brand_repo.add_alias(
                db,
                BrandAlias(brand_id=brand_id, alias_name=word, match_mode="contains"),
            )
        else:
            alias.is_deleted = False
            alias.deleted_at = None
            alias.enabled = True


def _get_target_brand(db: Session, project_id: int) -> Brand | None:
    brand_id = brand_repo.find_target_brand_id(db, project_id)
    if brand_id is None:
        return None
    return brand_repo.get_by_id(db, brand_id)


def _list_competitor_brands(db: Session, project_id: int) -> list[Brand]:
    """GET 与保存基线共用的当前在册竞品列表：active、未删除。"""
    items, _ = brand_repo.list_brands(
        db,
        project_id=project_id,
        page=1,
        page_size=500,
        brand_type="competitor",
        status="active",
    )
    return items


def _get_active_prompt_set(db: Session, project_id: int) -> PromptSet | None:
    return prompt_repo.find_active_prompt_set(db, project_id)


def _list_set_prompts(db: Session, prompt_set_id: int) -> list[Prompt]:
    """分页读取一个 PromptSet 的全部未删除 Prompt 行（不截断 >500 条）。"""
    collected: list[Prompt] = []
    page = 1
    while True:
        batch, total = prompt_repo.list_prompts(
            db, prompt_set_id=prompt_set_id, page=page, page_size=500
        )
        collected.extend(batch)
        if len(collected) >= total:
            break
        page += 1
    return collected


def _serialize_brand(db: Session, brand: Brand) -> dict:
    return {
        "id": brand.id,
        "brand_name": brand.brand_name,
        "official_domain": brand.official_domain,
        "description": brand.description,
        "brand_words": _brand_aliases(db, brand.id),
    }


def _serialize_competitor(db: Session, brand: Brand) -> dict:
    return {
        "id": brand.id,
        "brand_name": brand.brand_name,
        "competitor_words": _brand_aliases(db, brand.id),
    }


def _serialize_ai_questions(db: Session, prompt_set_id: int) -> list[dict]:
    prompts = _list_set_prompts(db, prompt_set_id)
    keyword_map: dict[int, str] = {}
    if prompts:
        keyword_ids = {prompt.core_keyword_id for prompt in prompts if prompt.core_keyword_id}
        if keyword_ids:
            rows = list(
                db.execute(
                    select(CoreKeyword).where(
                        CoreKeyword.id.in_(keyword_ids),
                        CoreKeyword.is_deleted.is_(False),
                    )
                )
                .scalars()
                .all()
            )
            keyword_map = {row.id: row.keyword for row in rows}
    result: list[dict] = []
    for prompt in prompts:
        core_keyword = keyword_map.get(prompt.core_keyword_id or -1)
        result.append(
            {
                "prompt_id": prompt.id,
                "prompt_code": prompt.prompt_code,
                "prompt_text": prompt.prompt_text,
                "prompt_type": prompt.prompt_type,
                "core_keyword": core_keyword,
                "core_keyword_id": prompt.core_keyword_id,
                "from_library": prompt.prompt_code.startswith("LIB_"),
                # contains_brand 为服务端只读分类，回写数据库后直接透出
                "contains_brand": prompt.contains_brand,
            }
        )
    return result


def get_monitor_setup(db: Session, project_id: int) -> dict:
    project = require_active_project(db, project_id)
    target = _get_target_brand(db, project_id)
    competitors = _list_competitor_brands(db, project_id)
    keywords = core_keyword_repo.list_all_for_project(db, project_id)
    active_prompt_set = _get_active_prompt_set(db, project_id)
    prompt_set = active_prompt_set
    ai_questions = (
        _serialize_ai_questions(db, prompt_set.id) if prompt_set is not None else []
    )
    available, _ = platform_service.list_platforms(
        db, page=1, page_size=100, enabled=True
    )
    selected_platform_codes = list(project.default_platform_codes or [])
    deep_thinking_map = dict(project.deep_thinking_enabled_by_platform or {})
    search_enabled_map = dict(project.search_enabled_by_platform or {})
    molizhishu_mappings = platform_service.load_molizhishu_platform_mappings(db)
    resolved_deep, resolved_search = serialize_platform_toggles(
        selected_platform_codes,
        deep_thinking_by_platform=deep_thinking_map,
        search_enabled_by_platform=search_enabled_map,
        molizhishu_mappings=molizhishu_mappings,
    )
    return {
        "brand": _serialize_brand(db, target) if target else None,
        "competitors": [_serialize_competitor(db, item) for item in competitors],
        "core_keywords": [
            {
                "id": item.id,
                "keyword": item.keyword,
                "description": item.description,
                "sort_order": item.sort_order,
                "enabled": item.enabled,
            }
            for item in keywords
        ],
        "ai_questions": ai_questions,
        "available_platforms": [
            {
                "platform_code": item.platform_code,
                "platform_name": item.platform_name,
                "enabled": item.enabled,
            }
            for item in available
        ],
        "selected_platform_codes": selected_platform_codes,
        "deep_thinking_enabled_by_platform": resolved_deep,
        "search_enabled_by_platform": resolved_search,
        "provider_screenshot": project.provider_screenshot,
        "active_prompt_set_id": active_prompt_set.id if active_prompt_set else None,
        "monitor_frequency": schedule_service.list_project_monitor_frequencies(
            db, project_id
        ),
    }


def _validate_platform_codes(db: Session, platform_codes: list[str]) -> list[str]:
    if not platform_codes:
        return []
    available, _ = platform_service.list_platforms(
        db, page=1, page_size=100, enabled=True
    )
    allowed = {item.platform_code for item in available}
    invalid = [code for code in platform_codes if code not in allowed]
    if invalid:
        raise BusinessException(
            message=f"平台不可用: {', '.join(invalid)}",
            code=40025,
        )
    return platform_codes


def _upsert_target_brand(db: Session, project_id: int, payload) -> Brand:
    brand_payload = payload.brand
    target = _get_target_brand(db, project_id)
    if target is None:
        _ensure_target_available(db, project_id)
        if (
            brand_repo.find_duplicate_name(db, project_id, brand_payload.brand_name)
            is not None
        ):
            raise BusinessException(message="项目内品牌名称不能重复", code=40012)
        target = _resurrect_or_create_brand(
            db,
            project_id=project_id,
            brand_name=brand_payload.brand_name,
            brand_type="target",
            official_domain=brand_payload.official_domain,
            description=brand_payload.description,
        )
        db.flush()
    else:
        if brand_payload.brand_name != target.brand_name and (
            brand_repo.find_duplicate_name(db, project_id, brand_payload.brand_name)
            is not None
        ):
            raise BusinessException(message="项目内品牌名称不能重复", code=40012)
        target.brand_name = brand_payload.brand_name
        target.official_domain = brand_payload.official_domain
        target.description = brand_payload.description
    _sync_aliases(db, target.id, brand_payload.brand_words)
    return target


def _restore_competitor_row(brand: Brand) -> None:
    """恢复 disabled/软删竞品为 active；代次只递增一次（disabled+软删 同样一次）。"""
    brand.is_deleted = False
    brand.deleted_at = None
    brand.status = "active"
    brand.activation_generation += 1


def _replace_competitors(db: Session, project_id: int, payload) -> list[Brand]:
    """按规格 6.2 状态表解析 competitors[]：表达"保存后应处于 active 的竞品集合"。

    - 传 id：按 ID 更新/改名/恢复；disabled 或软删恢复各 +1 一次；
    - 不传 id：同名 competitor 复用（active 不加代、非 active 恢复 +1），
      无同名则新建（代次 1）；同名 target/candidate/kb_competitor（含软删）拒绝；
    - 省略：active 竞品软删；disabled 竞品保持 disabled 不再软删、不递增。
    全部校验在任何写入前完成，任一失败由调用方事务回滚保证零写入。
    """
    all_brands = brand_repo.list_all_brands_including_deleted(db, project_id)
    competitors = [row for row in all_brands if row.brand_type == "competitor"]
    competitor_by_id = {row.id: row for row in competitors}
    competitor_by_name = {row.brand_name: row for row in competitors}
    other_brand_names = {
        row.brand_name for row in all_brands if row.brand_type != "competitor"
    }

    # 载荷内冲突校验：重复 ID、规范化后重复名称
    seen_ids: set[int] = set()
    seen_name_keys: set[str] = set()
    for item in payload.competitors:
        if item.id is not None:
            if item.id in seen_ids:
                raise BusinessException(
                    message="competitors 中存在重复品牌 ID", code=40012
                )
            seen_ids.add(item.id)
        name_key = normalize_brand_match_text(item.brand_name)
        if name_key in seen_name_keys:
            raise BusinessException(
                message="competitors 中存在重复品牌名称", code=40012
            )
        seen_name_keys.add(name_key)

    # 解析每一条目到目标 Brand（写前校验）
    resolved: list[tuple[object, Brand | None]] = []
    for item in payload.competitors:
        if item.id is not None:
            brand = competitor_by_id.get(item.id)
            if brand is None:
                raise BusinessException(
                    message="竞品不存在或不属于当前项目", code=40400
                )
            if item.brand_name != brand.brand_name and any(
                row.brand_name == item.brand_name and row.id != brand.id
                for row in all_brands
            ):
                raise BusinessException(
                    message="项目内品牌名称不能重复", code=40012
                )
            resolved.append((item, brand))
        else:
            brand = competitor_by_name.get(item.brand_name)
            if brand is None and item.brand_name in other_brand_names:
                raise BusinessException(
                    message="项目内品牌名称不能重复", code=40012
                )
            resolved.append((item, brand))

    # 一个条目用 ID、另一个条目用名称指向同一 Brand
    name_resolved_ids = {
        brand.id
        for (item, brand) in resolved
        if item.id is None and brand is not None
    }
    id_resolved_ids = {
        brand.id for (item, brand) in resolved if item.id is not None and brand is not None
    }
    if name_resolved_ids & id_resolved_ids:
        raise BusinessException(
            message="competitors 中多个条目指向同一品牌", code=40012
        )

    # 写入阶段：先处理省略的存量竞品
    target_ids = {brand.id for (_, brand) in resolved if brand is not None}
    for brand in competitors:
        if brand.id not in target_ids and not brand.is_deleted:
            if brand.status == "active":
                brand.is_deleted = True
                brand.deleted_at = now_store()
            # disabled 保持 disabled：不额外软删、不递增代次

    saved: list[Brand] = []
    for item, brand in resolved:
        if brand is None:
            brand = Brand(
                project_id=project_id,
                brand_name=item.brand_name,
                brand_type="competitor",
                status="active",
            )
            db.add(brand)
            db.flush()
        else:
            was_active = (not brand.is_deleted) and brand.status == "active"
            # 改名必须依靠 ID 表达
            if item.id is not None and item.brand_name != brand.brand_name:
                brand.brand_name = item.brand_name
            if not was_active:
                _restore_competitor_row(brand)
        _sync_aliases(db, brand.id, item.competitor_words)
        saved.append(brand)
    return saved


def _replace_core_keywords(db: Session, project_id: int, payload) -> list[CoreKeyword]:
    existing = core_keyword_repo.list_all_for_project(db, project_id)
    desired = {item.keyword: item for item in payload.core_keywords}
    for keyword in existing:
        if keyword.keyword not in desired:
            keyword.is_deleted = True
            keyword.deleted_at = now_store()
    existing_by_name = {keyword.keyword: keyword for keyword in existing}
    saved: list[CoreKeyword] = []
    for item in payload.core_keywords:
        keyword = existing_by_name.get(item.keyword)
        if keyword is None:
            keyword = CoreKeyword(
                project_id=project_id,
                keyword=item.keyword,
                description=item.description,
                sort_order=item.sort_order,
                enabled=item.enabled,
            )
            core_keyword_repo.add(db, keyword)
            db.flush()
        else:
            keyword.is_deleted = False
            keyword.deleted_at = None
            keyword.description = item.description
            keyword.sort_order = item.sort_order
            keyword.enabled = item.enabled
        saved.append(keyword)
    return saved


def _resolve_ai_questions(
    db: Session,
    *,
    payload: MonitorSetupSave,
    target_brand: Brand,
    keyword_by_name: dict[str, CoreKeyword],
) -> list[ResolvedQuestion]:
    """共享归一化：解析入库条目。异常与抛出顺序与既有实现完全一致。"""
    resolved: list[ResolvedQuestion] = []
    for index, item in enumerate(payload.ai_questions, start=1):
        prompt_text = item.prompt_text
        prompt_type = item.prompt_type
        core_keyword_name = item.core_keyword
        library_code = item.library_prompt_code
        if library_code:
            library_entry = prompt_library_service.get_library_entry_by_code(
                db, library_code
            )
            if library_entry is None:
                raise BusinessException(message="Prompt 词库条目不存在", code=40400)
            prompt_text = prompt_library_service.render_template_value(
                library_entry.prompt_text,
                brand_name=target_brand.brand_name,
            )
            prompt_type = library_entry.prompt_type
            core_keyword_name = (
                core_keyword_name
                or prompt_library_service.render_template_value(
                    library_entry.default_core_keyword,
                    brand_name=target_brand.brand_name,
                )
            )
        if not prompt_text:
            raise BusinessException(message="AI 问题文本不能为空", code=40026)
        keyword = keyword_by_name.get(core_keyword_name or "")
        if core_keyword_name and keyword is None:
            raise BusinessException(
                message=f"核心词不存在: {core_keyword_name}",
                code=40027,
            )
        inferred_type = infer_prompt_type(
            prompt_text,
            brand_name=target_brand.brand_name,
            core_keyword=core_keyword_name,
        )
        final_type = prompt_type or inferred_type
        prompt_code = item.prompt_code or library_code or f"Q{index:03d}"
        resolved.append(
            ResolvedQuestion(
                prompt_code=prompt_code,
                prompt_text=prompt_text.strip(),
                prompt_type=final_type,
                core_keyword_id=keyword.id if keyword else None,
                sort_order=index * 10,
            )
        )
    return resolved


def _definition_questions(
    resolved: list[ResolvedQuestion] | None,
    keyword_by_id: dict[int, CoreKeyword],
    db: Session,
    project_id: int,
) -> tuple[PromptDefinitionQuestion, ...]:
    """构造定义指纹的问题元组；空问题请求退化为当前 active 的问题行。"""
    if resolved is not None:
        return tuple(
            PromptDefinitionQuestion(
                prompt_code=item.prompt_code,
                prompt_text=item.prompt_text,
                prompt_type=item.prompt_type,
                core_keyword_key=(
                    keyword_by_id[item.core_keyword_id].keyword
                    if item.core_keyword_id in keyword_by_id
                    else None
                ),
                core_keyword_id=item.core_keyword_id,
                sort_order=item.sort_order,
            )
            for item in resolved
        )
    return load_active_definition_questions(db, project_id)


def persist_monitor_setup(
    db: Session, project: MonitorProject, payload: MonitorSetupSave
) -> PersistMonitorSetupResult:
    """在单一事务内应用完整监测配置（调用方持有项目行锁并负责提交）。

    竞品增删改/别名/启停不进入定义指纹；Prompt/平台/目标品牌/核心词变化时
    直接创建新的 active PromptSet 并归档旧版本；保存成功即完整生效。
    """
    if payload.brand is None:
        raise BusinessException(message="品牌设置不能为空", code=40028)
    selected_platform_codes = _validate_platform_codes(
        db, payload.selected_platform_codes
    )
    molizhishu_mappings = platform_service.load_molizhishu_platform_mappings(db)
    stored_deep, stored_search = normalize_platform_toggle_maps(
        selected_platform_codes,
        deep_thinking_by_platform=payload.deep_thinking_enabled_by_platform,
        search_enabled_by_platform=payload.search_enabled_by_platform,
        molizhishu_mappings=molizhishu_mappings,
    )
    # 幂等落库：品牌/竞品/核心词按状态机与名称原地更新，未变化时行 id 不变。
    target = _upsert_target_brand(db, project.id, payload)
    _replace_competitors(db, project.id, payload)
    keywords = _replace_core_keywords(db, project.id, payload)
    # autoflush=False 会话：显式 flush 让后续定义指纹读取看到本事务全部写入
    db.flush()
    keyword_by_name = {item.keyword: item for item in keywords}
    keyword_by_id = {item.id: item for item in keywords}
    # 问题集归一化：空 ai_questions 表示复用当前 active 问题（定义未变时零版本写入）。
    resolved = (
        _resolve_ai_questions(
            db, payload=payload, target_brand=target, keyword_by_name=keyword_by_name
        )
        if payload.ai_questions
        else None
    )
    questions = _definition_questions(resolved, keyword_by_id, db, project.id)

    definition_target = TargetBrandDefinition(
        brand_name=target.brand_name,
        official_domain=target.official_domain,
        description=target.description,
        enabled_brand_words=tuple(_brand_aliases(db, target.id)),
    )
    definition_keywords = tuple(
        CoreKeywordDefinition(
            keyword=item.keyword,
            description=item.description,
            sort_order=item.sort_order,
            enabled=item.enabled,
        )
        for item in keywords
    )
    fingerprint = compute_definition_fingerprint(
        platform_codes=selected_platform_codes,
        target=definition_target,
        core_keywords=definition_keywords,
        questions=questions,
    )
    active_set = _get_active_prompt_set(db, project.id)
    would_roll = (
        active_set is None or active_set.definition_fingerprint != fingerprint
    )
    if would_roll and not payload.ai_questions:
        # 定义已变化却未提交问题列表：拒绝变更，保留旧 active（规格 13.2）。
        raise BusinessException(
            message="监测定义已变化：请提交完整问题列表后再保存",
            code=40022,
        )

    match_target, match_aliases = load_prompt_contains_brand_match_context(
        db, project_id=project.id
    )
    prompt_set, changed = activate_prompt_definition_if_changed(
        db,
        project=project,
        set_name="监测设置问题集",
        platform_codes=selected_platform_codes,
        target=definition_target,
        core_keywords=definition_keywords,
        questions=questions,
        contains_brand_decider=lambda text: compute_prompt_contains_brand_for_text(
            text, target=match_target, aliases=match_aliases
        ),
    )
    sync_target_scope_version(db, project)

    # 采集开关无条件更新。
    project.default_platform_codes = selected_platform_codes
    project.deep_thinking_enabled_by_platform = stored_deep
    project.search_enabled_by_platform = stored_search
    project.provider_screenshot = payload.provider_screenshot
    if payload.brand.official_domain:
        project.official_domain = payload.brand.official_domain
    # 多频次调度：非空数组 = 项目完整调度集合，事务式协调（相同集合零写入）。
    # 缺省/空数组表示不修改调度，与 PUT 契约一致；频率变化不进 PromptSet 指纹。
    if payload.monitor_frequency:
        schedule_service.reconcile_project_schedules(
            db,
            project.id,
            payload.monitor_frequency,
        )
    return PersistMonitorSetupResult(
        prompt_set=prompt_set, changed_vs_active=changed
    )


def save_monitor_setup(db: Session, project_id: int, payload: MonitorSetupSave) -> dict:
    require_active_project(db, project_id)
    project = lock_project_configuration(db, project_id)
    try:
        result = persist_monitor_setup(db, project, payload)
        db.commit()
    except BusinessException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise
    # 品牌/竞品/定义配置变更不在 analytics 双指纹修订范围内，必须显式失效缓存
    invalidate_project_scope_cache(project_id)
    return get_monitor_setup(db, project_id)
