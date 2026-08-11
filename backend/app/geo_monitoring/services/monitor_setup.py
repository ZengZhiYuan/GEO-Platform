"""品牌诊断/监控统一设置服务。"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
from uuid import uuid4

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
from app.geo_monitoring.services.brands import (
    _ensure_target_available,
    _resurrect_or_create_brand,
)
from app.geo_monitoring.services.prompt_type_inference import infer_prompt_type
from app.geo_monitoring.services.prompts import (
    activate_prompt_set,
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


@dataclass(frozen=True)
class _SetupStateSnapshot:
    """保存前的版本现状快照（autoflush=False 会话下必须先读后写）。

    结构五维的冻结基准在 PromptSet.schema_fingerprint 上（见 persist 流程），
    这里只快照 active/draft 集与 Prompt 行。
    """

    active_prompt_set: PromptSet | None
    active_prompts: tuple[Prompt, ...]
    draft_prompt_set: PromptSet | None
    draft_prompts: tuple[Prompt, ...]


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
    items, _ = brand_repo.list_brands(
        db,
        project_id=project_id,
        page=1,
        page_size=500,
        brand_type="competitor",
    )
    return items


def _get_draft_prompt_set(db: Session, project_id: int) -> PromptSet | None:
    items, _ = prompt_repo.list_prompt_sets(
        db, project_id=project_id, page=1, page_size=100, status="draft"
    )
    return items[0] if items else None


def _discard_draft_prompt_set(db: Session, prompt_set: PromptSet) -> None:
    """丢弃草稿集（软删，与 delete_prompt_set 口径一致）。"""
    prompt_set.is_deleted = True
    prompt_set.deleted_at = now_store()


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


def _snapshot_setup_state(db: Session, project_id: int) -> _SetupStateSnapshot:
    """读取保存前的版本现状；必须先于任何写操作调用（会话 autoflush=False）。

    结构五维不在此读取：随版本持久化的 schema_fingerprint 才是与 active/draft
    比较的冻结基准，全局表在首次存草稿时已被写为草稿内容，不能作为判定依据。
    """
    active_set = _get_active_prompt_set(db, project_id)
    draft_set = _get_draft_prompt_set(db, project_id)
    return _SetupStateSnapshot(
        active_prompt_set=active_set,
        active_prompts=tuple(_list_set_prompts(db, active_set.id)) if active_set else (),
        draft_prompt_set=draft_set,
        draft_prompts=tuple(_list_set_prompts(db, draft_set.id)) if draft_set else (),
    )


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
    draft_prompt_set = _get_draft_prompt_set(db, project_id)
    prompt_set = draft_prompt_set or active_prompt_set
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
        "draft_prompt_set_id": draft_prompt_set.id if draft_prompt_set else None,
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


def _replace_competitors(db: Session, project_id: int, payload) -> list[Brand]:
    existing = _list_competitor_brands(db, project_id)
    desired_names = {item.brand_name for item in payload.competitors}
    for brand in existing:
        if brand.brand_name not in desired_names:
            brand.is_deleted = True
            brand.deleted_at = now_store()
    existing_by_name = {brand.brand_name: brand for brand in existing}
    saved: list[Brand] = []
    for item in payload.competitors:
        brand = existing_by_name.get(item.brand_name)
        if brand is None:
            if (
                brand_repo.find_duplicate_name(db, project_id, item.brand_name)
                is not None
            ):
                raise BusinessException(message="项目内品牌名称不能重复", code=40012)
            brand = _resurrect_or_create_brand(
                db,
                project_id=project_id,
                brand_name=item.brand_name,
                brand_type="competitor",
            )
            db.flush()
        else:
            brand.is_deleted = False
            brand.deleted_at = None
            brand.brand_type = "competitor"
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


def _ensure_draft_prompt_set(db: Session, project_id: int) -> PromptSet:
    prompt_set = _get_draft_prompt_set(db, project_id)
    if prompt_set is not None:
        return prompt_set
    version_no = f"setup-{uuid4().hex[:8]}"
    prompt_set = PromptSet(
        project_id=project_id,
        set_name="监测设置问题集",
        version_no=version_no,
        status="draft",
    )
    prompt_repo.add_prompt_set(db, prompt_set)
    db.flush()
    return prompt_set


def _replace_ai_questions(
    db: Session,
    *,
    project_id: int,
    prompt_set: PromptSet,
    resolved: list[ResolvedQuestion],
) -> None:
    """按归一化结果同步 Prompt 行：相同 prompt_code 的行原地更新内容，只对
    新增题号插入、对移除题号软删除。

    geo_prompt 的 (prompt_set_id, prompt_code) 唯一约束不含软删标记，同一草稿
    重复编辑同一题号必须原地更新（含复用此前被软删的行），不得软删后再插入。
    """
    # 含软删行的全量查询：重加此前移除的题号时需复用其行，否则触发唯一约束冲突。
    existing = list(
        db.execute(
            select(Prompt)
            .where(Prompt.prompt_set_id == prompt_set.id)
            .order_by(Prompt.sort_order, Prompt.id)
        )
        .scalars()
        .all()
    )

    def row_key(row: Prompt) -> tuple:
        return (
            row.prompt_code,
            _content_hash(row.prompt_text or ""),
            row.prompt_type,
            row.core_keyword_id,
            row.sort_order,
        )

    item_keys = [
        (
            item.prompt_code,
            _content_hash(item.prompt_text),
            item.prompt_type,
            item.core_keyword_id,
            item.sort_order,
        )
        for item in resolved
    ]
    # 一对一消费匹配：item 按序命中第一个未消费且 prompt_code 相同的行。
    matched_rows: list[Prompt | None] = [None] * len(resolved)
    consumed = [False] * len(existing)
    for item_index, item in enumerate(resolved):
        for row_index, row in enumerate(existing):
            if not consumed[row_index] and row.prompt_code == item.prompt_code:
                consumed[row_index] = True
                matched_rows[item_index] = row
                break
    # 需要重算 contains_brand 时才加载一次目标品牌/启用别名上下文。
    any_rewrite = any(
        row is None or row_key(row) != item_keys[item_index]
        for item_index, row in enumerate(matched_rows)
    )
    match_target = match_aliases = None
    if any_rewrite:
        match_target, match_aliases = load_prompt_contains_brand_match_context(
            db, project_id=project_id
        )
    for row_index, row in enumerate(existing):
        if not consumed[row_index]:
            row.is_deleted = True
            row.deleted_at = now_store()
    prompt_set.prompt_count = len(resolved)
    for item_index, item in enumerate(resolved):
        row = matched_rows[item_index]
        if row is None:
            # 新增题号：插入新行。
            prompt_repo.add_prompt(
                db,
                Prompt(
                    prompt_set_id=prompt_set.id,
                    prompt_code=item.prompt_code,
                    prompt_text=item.prompt_text,
                    prompt_type=item.prompt_type,
                    core_keyword_id=item.core_keyword_id,
                    contains_brand=compute_prompt_contains_brand_for_text(
                        item.prompt_text,
                        target=match_target,
                        aliases=match_aliases,
                    ),
                    sort_order=item.sort_order,
                    content_hash=_content_hash(item.prompt_text),
                ),
            )
        elif row_key(row) != item_keys[item_index]:
            # 同题号内容已变：原地更新（唯一约束不释放软删键，不得删后重插）。
            row.prompt_text = item.prompt_text
            row.prompt_type = item.prompt_type
            row.core_keyword_id = item.core_keyword_id
            row.sort_order = item.sort_order
            row.content_hash = _content_hash(item.prompt_text)
            # contains_brand 收口为后端只读分类：基于最终 prompt_text 与已加载的
            # 目标/别名上下文判定。
            row.contains_brand = compute_prompt_contains_brand_for_text(
                item.prompt_text,
                target=match_target,
                aliases=match_aliases,
            )
            row.is_deleted = False
            row.deleted_at = None
        elif row.is_deleted:
            # 重加此前移除的题号且内容未变：恢复软删行。
            row.is_deleted = False
            row.deleted_at = None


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


def _structural_fingerprint(
    payload: MonitorSetupSave, selected_platform_codes: list[str]
) -> str:
    """五维结构配置（平台/目标品牌/竞品/核心词）的确定性指纹。

    与问题集分离：问题集按行内容比对；指纹随 PromptSet 版本冻结，作为草稿发布
    时与 active 版本比较的基准（全局表在首次存草稿时已被写为草稿内容）。
    """
    brand = payload.brand
    competitors = [
        {
            "name": item.brand_name,
            "words": sorted(_normalize_words(item.competitor_words)),
        }
        for item in payload.competitors
    ]
    competitors.sort(key=lambda item: item["name"])
    keywords = [
        {
            "keyword": item.keyword,
            "description": item.description,
            "sort_order": item.sort_order or 0,
            "enabled": item.enabled,
        }
        for item in payload.core_keywords
    ]
    keywords.sort(key=lambda item: item["keyword"])
    structural = {
        "platforms": sorted(selected_platform_codes),
        "brand": {
            "brand_name": brand.brand_name,
            "official_domain": brand.official_domain,
            "description": brand.description,
            "brand_words": sorted(_normalize_words(brand.brand_words)),
        },
        "competitors": competitors,
        "keywords": keywords,
    }
    return sha256(
        json.dumps(
            structural, sort_keys=True, ensure_ascii=False
        ).encode("utf-8")
    ).hexdigest()


def _questions_differ(
    resolved: list[ResolvedQuestion], prompts: list[Prompt]
) -> bool:
    """按有序元组比对；list_prompts 按 (sort_order, id) 排序，与重写顺序一致。

    contains_brand 为文本+品牌状态的导出量（两维均已入比），enabled 为 prompts
    API 私有字段（monitor-setup 载荷无此字段），均不进入比对元组。
    """
    if len(resolved) != len(prompts):
        return True
    for item, row in zip(resolved, prompts):
        if (
            item.prompt_code != row.prompt_code
            or _content_hash(item.prompt_text) != _content_hash(row.prompt_text or "")
            or item.prompt_type != row.prompt_type
            or item.core_keyword_id != row.core_keyword_id
            or item.sort_order != row.sort_order
        ):
            return True
    return False


def persist_monitor_setup(
    db: Session, project: MonitorProject, payload: MonitorSetupSave
) -> PersistMonitorSetupResult:
    if payload.brand is None:
        raise BusinessException(message="品牌设置不能为空", code=40028)
    # 写前快照：会话 autoflush=False，任何写操作前必须完成现状读取。
    snapshot = _snapshot_setup_state(db, project.id)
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
    fingerprint = _structural_fingerprint(payload, selected_platform_codes)
    active_set = snapshot.active_prompt_set
    draft_set = snapshot.draft_prompt_set
    # 与 active 版本冻结指纹比较；NULL（存量版本）按"已变化"处理，保持旧行为。
    # 全局表在首次存草稿时已被写为草稿内容，不能作为判定基准。
    struct_changed_active = (
        active_set is None
        or active_set.schema_fingerprint is None
        or fingerprint != active_set.schema_fingerprint
    )
    struct_changed_draft = (
        draft_set is None
        or draft_set.schema_fingerprint is None
        or fingerprint != draft_set.schema_fingerprint
    )
    # 幂等落库：品牌/竞品/核心词按名称原地更新，未变化时行 id 不变。
    target = _upsert_target_brand(db, project.id, payload)
    _replace_competitors(db, project.id, payload)
    keywords = _replace_core_keywords(db, project.id, payload)
    keyword_by_name = {item.keyword: item for item in keywords}
    # 问题集归一化与双比对（写后；核心词未变时 keyword_by_name 与全局一致）。
    # 空 ai_questions 不归一化、不重写，判定退化为"现有 prompts 非空"。
    if payload.ai_questions:
        resolved = _resolve_ai_questions(
            db, payload=payload, target_brand=target, keyword_by_name=keyword_by_name
        )
        questions_changed_active = _questions_differ(
            resolved, snapshot.active_prompts
        )
        questions_changed_draft = _questions_differ(resolved, snapshot.draft_prompts)
    else:
        resolved = None
        questions_changed_active = bool(snapshot.active_prompts)
        questions_changed_draft = bool(snapshot.draft_prompts)
    changed_vs_active = struct_changed_active or questions_changed_active
    if changed_vs_active:
        prompt_set = _ensure_draft_prompt_set(db, project.id)
        if struct_changed_draft or questions_changed_draft:
            # 草稿尚未持有该配置：冻结指纹并按需重写问题行；否则复用草稿（发布路径）。
            prompt_set.schema_fingerprint = fingerprint
            if resolved is not None:
                _replace_ai_questions(
                    db,
                    project_id=project.id,
                    prompt_set=prompt_set,
                    resolved=resolved,
                )
    elif draft_set is not None:
        # 请求已恢复为 active 配置：既有草稿既不等于 active 也不等于本次请求。
        # 继续复用会让 GET 返回平台/品牌（active）与问题（draft）的混合配置，
        # 前端回填会保存出用户从未提交过的版本——明确丢弃该草稿。
        _discard_draft_prompt_set(db, draft_set)
        prompt_set = active_set
    else:
        # 五维全未变且无草稿：复用 active 集，不新建版本。
        prompt_set = active_set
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
        prompt_set=prompt_set, changed_vs_active=changed_vs_active
    )


def save_monitor_setup(db: Session, project_id: int, payload: MonitorSetupSave) -> dict:
    project = require_active_project(db, project_id)
    try:
        result = persist_monitor_setup(db, project, payload)
        db.commit()
        # 品牌/竞品配置变更不在 analytics 双指纹修订范围内，必须显式失效缓存
        invalidate_project_scope_cache(project_id)
        # 激活门：配置未变时复用 active 集，不新建版本、不激活。
        if (
            payload.activate_prompt_set
            and result.changed_vs_active
            and result.prompt_set.status == "draft"
            and result.prompt_set.prompt_count > 0
        ):
            activate_prompt_set(db, result.prompt_set.id)
    except BusinessException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise
    return get_monitor_setup(db, project_id)
