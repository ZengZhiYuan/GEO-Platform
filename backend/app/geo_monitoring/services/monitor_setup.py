"""品牌诊断/监控统一设置服务。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256
import logging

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
from app.geo_monitoring.services.brand_matcher import (
    normalize_answer_text,
    normalize_brand_match_text,
)
from app.geo_monitoring.services.brands import (
    _ensure_target_available,
    _resurrect_or_create_brand,
)
from app.geo_monitoring.services.project_configuration import (
    CoreKeywordDefinition,
    PromptDefinitionQuestion,
    TargetAliasSemantics,
    TargetBrandDefinition,
    _clean_optional,
    _normalized_brand_keys,
    activate_prompt_definition_if_changed,
    compute_definition_fingerprint,
    compute_target_scope_version,
    load_active_definition_questions,
    load_core_keyword_definitions,
    load_target_brand_definition,
    lock_project_configuration,
    sync_target_scope_version,
)
from app.geo_monitoring.services.prompt_type_inference import infer_prompt_type
from app.geo_monitoring.services.prompts import (
    compute_prompt_contains_brand_for_text,
    load_prompt_contains_brand_match_context,
)
from app.geo_monitoring.services.projects import require_active_project

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ResolvedQuestion:
    """归一化后的 AI 问题条目，供重写与幂等比对共用。"""

    prompt_code: str
    prompt_text: str
    prompt_type: str
    core_keyword_id: int | None
    core_keyword_key: str | None
    sort_order: int


@dataclass(frozen=True)
class PersistMonitorSetupResult:
    """持久化结果：使用的 PromptSet、相对 active 是否换版、是否需要失效大盘缓存。"""

    prompt_set: PromptSet
    changed_vs_active: bool
    cache_invalidation_required: bool


@dataclass(frozen=True)
class MonitorSetupCollectionOptions:
    """项目采集配置（非 Prompt 定义）：开关映射、截图与官网字段。"""

    deep_thinking_by_platform: dict[str, bool]
    search_enabled_by_platform: dict[str, bool]
    provider_screenshot: int | None
    official_domain: str | None


@dataclass(frozen=True)
class MonitorSetupState:
    """当前数据库配置现状：计划阶段只读快照，不包含任何 ORM 写入。"""

    project: MonitorProject
    target: Brand | None
    target_definition: TargetBrandDefinition | None
    competitor_rows: tuple[Brand, ...]
    competitor_alias_names: dict[int, tuple[str, ...]]
    keyword_rows: tuple[CoreKeyword, ...]
    active_set: PromptSet | None
    active_questions: tuple[PromptDefinitionQuestion, ...]
    definition_fingerprint: str | None
    platform_codes: tuple[str, ...]
    collection_options: MonitorSetupCollectionOptions
    schedules: tuple[tuple[object, ...], ...]


@dataclass(frozen=True)
class MonitorSetupCandidate:
    """规范化后的请求配置：计划阶段只读候选，校验失败时零写入。"""

    platform_codes: tuple[str, ...]
    target: TargetBrandDefinition
    target_scope_match_keys: tuple
    target_scope_version: str | None
    resolved_competitors: tuple[tuple[object, Brand | None], ...]
    keyword_desired: dict[str, object]
    questions: tuple[PromptDefinitionQuestion, ...]
    definition_fingerprint: str
    collection_options: MonitorSetupCollectionOptions
    schedules: tuple[tuple[object, ...], ...]


@dataclass(frozen=True)
class MonitorSetupDiff:
    """语义差异：仅对实际变化调用对应写入；竞品/采集开关不蕴含定义变化。"""

    definition_changed: bool
    target_scope_changed: bool
    target_changed: bool
    competitors_changed: bool
    core_keywords_changed: bool
    questions_changed: bool
    platforms_changed: bool
    collection_options_changed: bool
    schedules_changed: bool
    cache_invalidation_required: bool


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


def _resolve_competitor_entries(
    db: Session, project_id: int, payload
) -> list[tuple[object, Brand | None]]:
    """竞品条目身份解析（只读）：全部校验在写入前完成。

    - 传 id：按 ID 定位；disabled 或软删恢复各 +1 一次；
    - 不传 id：同名 competitor 复用，无同名则新建；同名 target/candidate/
      kb_competitor（含软删）拒绝；
    - 省略：active 竞品软删；disabled 竞品保持 disabled 不再软删、不递增。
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
    return resolved


def _replace_competitors(db: Session, project_id: int, payload) -> list[Brand]:
    """按规格 6.2 状态表写入 competitors[]：表达"保存后应处于 active 的竞品集合"。"""
    resolved = _resolve_competitor_entries(db, project_id, payload)
    competitors = [
        row
        for row in brand_repo.list_all_brands_including_deleted(db, project_id)
        if row.brand_type == "competitor"
    ]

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


_MISSING = object()


def _resolve_ai_questions(
    db: Session,
    *,
    payload: MonitorSetupSave,
    target_brand_name: str,
    keyword_id_by_name: dict[str, int | None],
) -> list[ResolvedQuestion]:
    """共享归一化：解析入库条目。异常与抛出顺序与既有实现完全一致。

    ``keyword_id_by_name`` 是期望核心词名称 → 落库 ID 的映射；计划阶段新词为
    ``None``（仅参与指纹业务键，不写库），应用阶段为写库后的真实 ID。
    """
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
                brand_name=target_brand_name,
            )
            prompt_type = library_entry.prompt_type
            core_keyword_name = (
                core_keyword_name
                or prompt_library_service.render_template_value(
                    library_entry.default_core_keyword,
                    brand_name=target_brand_name,
                )
            )
        if not prompt_text:
            raise BusinessException(message="AI 问题文本不能为空", code=40026)
        keyword_id = keyword_id_by_name.get(core_keyword_name or "", _MISSING)
        if core_keyword_name and keyword_id is _MISSING:
            raise BusinessException(
                message=f"核心词不存在: {core_keyword_name}",
                code=40027,
            )
        inferred_type = infer_prompt_type(
            prompt_text,
            brand_name=target_brand_name,
            core_keyword=core_keyword_name,
        )
        final_type = prompt_type or inferred_type
        prompt_code = item.prompt_code or library_code or f"Q{index:03d}"
        resolved.append(
            ResolvedQuestion(
                prompt_code=prompt_code,
                prompt_text=prompt_text.strip(),
                prompt_type=final_type,
                core_keyword_id=keyword_id if keyword_id is not _MISSING else None,
                core_keyword_key=(
                    core_keyword_name
                    if core_keyword_name and keyword_id is not _MISSING
                    else None
                ),
                sort_order=index * 10,
            )
        )
    return resolved


def _prompt_definition_questions(
    resolved: list[ResolvedQuestion],
) -> tuple[PromptDefinitionQuestion, ...]:
    """构造定义指纹的问题元组（core_keyword_id 仅写库追溯，不参与指纹）。"""
    return tuple(
        PromptDefinitionQuestion(
            prompt_code=item.prompt_code,
            prompt_text=item.prompt_text,
            prompt_type=item.prompt_type,
            core_keyword_key=item.core_keyword_key,
            core_keyword_id=item.core_keyword_id,
            sort_order=item.sort_order,
        )
        for item in resolved
    )


def _assign_if_changed(instance: object, attribute: str, value: object) -> bool:
    """仅在新旧值不同时赋值；返回是否发生赋值，阻止等值赋值产生无意义 UPDATE。"""
    if getattr(instance, attribute) == value:
        return False
    setattr(instance, attribute, value)
    return True


def _target_scope_match_keys(
    definition: TargetBrandDefinition | None,
) -> tuple | None:
    """目标品牌识别范围匹配键：规范化标准名 + 启用别名词集合。

    只包含同时进入定义指纹的成分（标准名、别名词），保证
    ``target_scope_changed`` 蕴含 ``definition_changed``。
    """
    if definition is None:
        return None
    return (
        normalize_brand_match_text(definition.brand_name),
        tuple(
            sorted(
                normalize_brand_match_text(word)
                for word in definition.enabled_brand_words
                if normalize_brand_match_text(word)
            )
        ),
    )


def _target_definitions_equal(
    left: TargetBrandDefinition | None,
    right: TargetBrandDefinition | None,
) -> bool:
    if left is None or right is None:
        return left is right
    return (
        left.brand_name.strip() == right.brand_name.strip()
        and _clean_optional(left.official_domain) == _clean_optional(right.official_domain)
        and _clean_optional(left.description) == _clean_optional(right.description)
        and _normalized_brand_keys(left.enabled_brand_words)
        == _normalized_brand_keys(right.enabled_brand_words)
    )


def _normalized_schedule_tuples(
    payloads: Sequence[object],
) -> tuple[tuple[object, ...], ...]:
    """调度的规范化静态元组：顺序无关比较，缺省/空数组返回空元组。"""
    return tuple(
        sorted(
            (
                item.name,
                item.cron_expr,
                item.timezone,
                bool(item.enabled),
                item.misfire_policy,
            )
            for item in payloads
        )
    )


def _rebuild_definition_fingerprint(
    db: Session,
    project: MonitorProject,
    questions: Sequence[PromptDefinitionQuestion],
) -> str | None:
    """按当前持久化定义重建指纹（供空指纹历史 active 集比较，不写库）。"""
    target = load_target_brand_definition(db, project.id)
    if target is None:
        return None
    return compute_definition_fingerprint(
        platform_codes=tuple(project.default_platform_codes or []),
        target=target,
        core_keywords=load_core_keyword_definitions(db, project.id),
        questions=questions,
    )


def _load_monitor_setup_state(
    db: Session, project_id: int
) -> MonitorSetupState:
    """读取当前数据库配置现状（计划阶段只读；调用方已持有项目行锁）。"""
    project = db.get(MonitorProject, project_id)
    target = _get_target_brand(db, project_id)
    target_definition = load_target_brand_definition(db, project_id)
    competitor_rows = tuple(
        row
        for row in brand_repo.list_all_brands_including_deleted(db, project_id)
        if row.brand_type == "competitor"
    )
    competitor_alias_names: dict[int, tuple[str, ...]] = {}
    competitor_ids = [row.id for row in competitor_rows]
    if competitor_ids:
        alias_rows = (
            db.execute(
                select(BrandAlias).where(
                    BrandAlias.brand_id.in_(competitor_ids),
                    BrandAlias.is_deleted.is_(False),
                    BrandAlias.enabled.is_(True),
                ).order_by(BrandAlias.id.asc())
            )
            .scalars()
            .all()
        )
        grouped: dict[int, list[str]] = {}
        for alias in alias_rows:
            grouped.setdefault(alias.brand_id, []).append(alias.alias_name)
        competitor_alias_names = {
            brand_id: tuple(names) for brand_id, names in grouped.items()
        }
    keyword_rows = tuple(core_keyword_repo.list_all_for_project(db, project_id))
    active_set = _get_active_prompt_set(db, project_id)
    active_questions = load_active_definition_questions(db, project_id)
    # 空指纹历史 active 集：从当前持久化定义重建后比较，不得以空指纹强制换版
    fingerprint = None
    if active_set is not None:
        fingerprint = (
            active_set.definition_fingerprint
            if active_set.definition_fingerprint
            else _rebuild_definition_fingerprint(db, project, active_questions)
        )
    schedules = tuple(
        sorted(
            tuple(
                (
                    item["name"],
                    item["cron_expr"],
                    item["timezone"],
                    bool(item["enabled"]),
                    item["misfire_policy"],
                )
                for item in schedule_service.list_project_monitor_frequencies(
                    db, project_id
                )
            ),
            key=lambda row: row[0],
        )
    )
    return MonitorSetupState(
        project=project,
        target=target,
        target_definition=target_definition,
        competitor_rows=competitor_rows,
        competitor_alias_names=competitor_alias_names,
        keyword_rows=keyword_rows,
        active_set=active_set,
        active_questions=active_questions,
        definition_fingerprint=fingerprint,
        platform_codes=tuple(sorted(set(project.default_platform_codes or []))),
        collection_options=MonitorSetupCollectionOptions(
            deep_thinking_by_platform=dict(
                project.deep_thinking_enabled_by_platform or {}
            ),
            search_enabled_by_platform=dict(
                project.search_enabled_by_platform or {}
            ),
            provider_screenshot=project.provider_screenshot,
            official_domain=project.official_domain,
        ),
        schedules=schedules,
    )


def _candidate_target_scope_version(
    db: Session,
    target: Brand | None,
    brand_name: str,
    words: list[str],
) -> str | None:
    """候选目标范围版本：与写路径同口径（命中既有别名行时保留匹配语义）。"""
    existing_by_name: dict[str, BrandAlias] = {}
    if target is not None:
        existing_by_name = {
            row.alias_name: row
            for row in db.execute(
                select(BrandAlias).where(BrandAlias.brand_id == target.id)
            )
            .scalars()
            .all()
        }
    semantics = tuple(
        TargetAliasSemantics(
            normalized_key=normalize_brand_match_text(word),
            match_mode=(
                existing_by_name[word].match_mode
                if word in existing_by_name
                else "contains"
            ),
            normalized_context_keys=(
                tuple(
                    normalize_brand_match_text(keyword)
                    for keyword in (existing_by_name[word].context_keywords or ())
                )
                if word in existing_by_name
                else ()
            ),
        )
        for word in words
    )
    return compute_target_scope_version(
        brand_name=brand_name,
        status="active",
        brand_role="target",
        aliases=semantics,
    )


def _build_monitor_setup_candidate(
    db: Session, project: MonitorProject, payload: MonitorSetupSave
) -> MonitorSetupCandidate:
    """构造规范化候选快照（计划阶段只读；校验失败时零写入）。"""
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
    resolved_competitors = _resolve_competitor_entries(db, project.id, payload)

    # 目标品牌名称冲突校验（与 _upsert_target_brand 写路径同口径，计划阶段先行）
    current_target = _get_target_brand(db, project.id)
    if current_target is None:
        if (
            brand_repo.find_duplicate_name(db, project.id, payload.brand.brand_name)
            is not None
        ):
            raise BusinessException(message="项目内品牌名称不能重复", code=40012)
    elif (
        payload.brand.brand_name != current_target.brand_name
        and brand_repo.find_duplicate_name(
            db, project.id, payload.brand.brand_name
        )
        is not None
    ):
        raise BusinessException(message="项目内品牌名称不能重复", code=40012)

    # 目标定义与目标范围候选（竞品绝不进入任何输入维度）
    brand_words = _normalize_words(payload.brand.brand_words)
    target_definition = TargetBrandDefinition(
        brand_name=payload.brand.brand_name,
        official_domain=payload.brand.official_domain,
        description=payload.brand.description,
        enabled_brand_words=tuple(brand_words),
    )
    target_scope_version = _candidate_target_scope_version(
        db, current_target, payload.brand.brand_name, brand_words
    )

    # 核心词期望集合：计划阶段只读，新词 id 为 None（仅参与指纹业务键）
    state_keyword_rows = core_keyword_repo.list_all_for_project(db, project.id)
    state_keyword_by_name = {row.keyword: row for row in state_keyword_rows}
    keyword_desired: dict[str, object] = {}
    keyword_id_by_name: dict[str, int | None] = {}
    for item in payload.core_keywords:
        row = state_keyword_by_name.get(item.keyword)
        keyword_desired[item.keyword] = item
        keyword_id_by_name[item.keyword] = row.id if row is not None else None

    # 问题集归一化：空 ai_questions 表示复用当前 active 问题（定义未变时零版本写入）
    resolved = (
        _resolve_ai_questions(
            db,
            payload=payload,
            target_brand_name=payload.brand.brand_name,
            keyword_id_by_name=keyword_id_by_name,
        )
        if payload.ai_questions
        else None
    )
    questions = (
        _prompt_definition_questions(resolved)
        if resolved is not None
        else load_active_definition_questions(db, project.id)
    )
    definition_keywords = tuple(
        CoreKeywordDefinition(
            keyword=item.keyword,
            description=item.description,
            sort_order=item.sort_order,
            enabled=item.enabled,
        )
        for item in payload.core_keywords
    )
    fingerprint = compute_definition_fingerprint(
        platform_codes=selected_platform_codes,
        target=target_definition,
        core_keywords=definition_keywords,
        questions=questions,
    )
    return MonitorSetupCandidate(
        platform_codes=tuple(selected_platform_codes),
        target=target_definition,
        target_scope_match_keys=_target_scope_match_keys(target_definition),
        target_scope_version=target_scope_version,
        resolved_competitors=tuple(resolved_competitors),
        keyword_desired=keyword_desired,
        questions=questions,
        definition_fingerprint=fingerprint,
        collection_options=MonitorSetupCollectionOptions(
            deep_thinking_by_platform=stored_deep,
            search_enabled_by_platform=stored_search,
            provider_screenshot=payload.provider_screenshot,
            # 空官方域名不清理项目字段（沿用既有契约）
            official_domain=(
                payload.brand.official_domain
                if payload.brand.official_domain
                else project.official_domain
            ),
        ),
        schedules=_normalized_schedule_tuples(payload.monitor_frequency),
    )


def _competitors_changed(
    state: MonitorSetupState, candidate: MonitorSetupCandidate
) -> bool:
    """竞品状态机会否产生任何变化：省略软删、改名、恢复、别名集合差异、新增。"""
    resolved_by_id: dict[int, tuple[object, Brand]] = {}
    has_new = False
    for item, brand in candidate.resolved_competitors:
        if brand is None:
            has_new = True
        else:
            resolved_by_id[brand.id] = (item, brand)
    for row in state.competitor_rows:
        entry = resolved_by_id.get(row.id)
        if entry is None:
            if not row.is_deleted and row.status == "active":
                return True  # 省略 → 软删
            continue
        item, brand = entry
        was_active = (not brand.is_deleted) and brand.status == "active"
        if item.brand_name != brand.brand_name:
            return True  # 改名（必须依靠 ID 表达）
        if not was_active:
            return True  # disabled / 软删恢复
        if sorted(_normalize_words(item.competitor_words)) != sorted(
            state.competitor_alias_names.get(row.id, ())
        ):
            return True  # 别名集合变化
    return has_new


def _keywords_changed(
    state: MonitorSetupState, candidate: MonitorSetupCandidate
) -> bool:
    """核心词集合或业务字段变化：省略软删、新增、字段差异。"""
    current = {row.keyword: row for row in state.keyword_rows}
    for row in state.keyword_rows:
        item = candidate.keyword_desired.get(row.keyword)
        if item is None:
            return True  # 省略 → 软删
        if (
            row.description,
            int(row.sort_order),
            bool(row.enabled),
        ) != (
            item.description,
            int(item.sort_order),
            bool(item.enabled),
        ):
            return True
    return any(keyword not in current for keyword in candidate.keyword_desired)


def _question_key(question: PromptDefinitionQuestion) -> tuple:
    """指纹同口径的问题比较键（排除 core_keyword_id 写库追溯字段）。"""
    return (
        question.prompt_code.strip(),
        normalize_answer_text(question.prompt_text),
        question.prompt_type.strip(),
        question.core_keyword_key.strip() if question.core_keyword_key else None,
        int(question.sort_order),
    )


def _questions_changed(
    state: MonitorSetupState, candidate: MonitorSetupCandidate
) -> bool:
    return tuple(
        sorted(_question_key(q) for q in state.active_questions)
    ) != tuple(sorted(_question_key(q) for q in candidate.questions))


def _diff_monitor_setup(
    state: MonitorSetupState, candidate: MonitorSetupCandidate
) -> MonitorSetupDiff:
    """计算语义差异；不添加、不删除、不修改任何 ORM 实体。"""
    definition_changed = (
        candidate.definition_fingerprint != state.definition_fingerprint
    )
    target_scope_changed = (
        candidate.target_scope_match_keys
        != _target_scope_match_keys(state.target_definition)
    )
    target_changed = not _target_definitions_equal(
        state.target_definition, candidate.target
    )
    competitors_changed = _competitors_changed(state, candidate)
    core_keywords_changed = _keywords_changed(state, candidate)
    questions_changed = _questions_changed(state, candidate)
    # 平台集合按去重排序集合比较（顺序无关）：仅重排是语义 no-op；
    # 落库仍保留请求顺序（GET 既有行为不变）。
    platforms_changed = (
        sorted(candidate.platform_codes) != sorted(state.platform_codes)
    )
    collection_options_changed = (
        candidate.collection_options != state.collection_options
    )
    # 缺省/空数组表示不修改调度（与 PUT 契约一致）：非空集合才参与比较
    schedules_changed = (
        bool(candidate.schedules) and candidate.schedules != state.schedules
    )
    # 竞品、定义或采集配置变化会改变大盘可见范围，必须失效缓存；完全 no-op 不失效
    cache_invalidation_required = (
        competitors_changed
        or definition_changed
        or collection_options_changed
    )
    diff = MonitorSetupDiff(
        definition_changed=definition_changed,
        target_scope_changed=target_scope_changed,
        target_changed=target_changed,
        competitors_changed=competitors_changed,
        core_keywords_changed=core_keywords_changed,
        questions_changed=questions_changed,
        platforms_changed=platforms_changed,
        collection_options_changed=collection_options_changed,
        schedules_changed=schedules_changed,
        cache_invalidation_required=cache_invalidation_required,
    )
    # 定义相关差异必须蕴含定义变化（竞品与采集开关/调度不蕴含）
    assert not diff.target_scope_changed or diff.definition_changed
    assert not diff.core_keywords_changed or diff.definition_changed
    assert not diff.questions_changed or diff.definition_changed
    assert not diff.platforms_changed or diff.definition_changed
    return diff


def persist_monitor_setup(
    db: Session, project: MonitorProject, payload: MonitorSetupSave
) -> PersistMonitorSetupResult:
    """在单一事务内应用完整监测配置（调用方持有项目行锁并负责提交）。

    流程：锁定项目后读取规范化现状 → 构造无副作用候选快照 → 计算语义差异 →
    按差异定向写入。竞品增删改/别名/启停不进入定义指纹，也不滚动
    ``target_scope_version``；Prompt/平台/目标品牌/核心词真实变化时创建新的
    active PromptSet 并归档旧版本；相同规范化配置为完全 no-op。
    """
    # 计划阶段：只读快照与候选、语义差异，任何校验失败零写入
    state = _load_monitor_setup_state(db, project.id)
    candidate = _build_monitor_setup_candidate(db, project, payload)
    diff = _diff_monitor_setup(state, candidate)
    if diff.definition_changed and not payload.ai_questions:
        # 定义已变化却未提交问题列表：拒绝变更，保留旧 active（规格 13.2）。
        raise BusinessException(
            message="监测定义已变化：请提交完整问题列表后再保存",
            code=40022,
        )
    if diff.competitors_changed and diff.definition_changed:
        # 诊断信号：竞品与定义同时变化。可能是客户端携带过期快照 / 序列化差异
        # （空串与 null、遗漏字段）导致定义被误判为变化；不得因此阻止换版。
        logger.warning(
            "monitor_setup competitor change with definition change",
            extra={
                "project_id": project.id,
                "competitors_changed": True,
                "definition_changed": True,
            },
        )

    # 应用阶段：仅对实际变化调用既有生命周期逻辑
    if diff.target_changed:
        target = _upsert_target_brand(db, project.id, payload)
    else:
        target = state.target
    if diff.competitors_changed:
        _replace_competitors(db, project.id, payload)
    if diff.core_keywords_changed:
        keyword_rows = _replace_core_keywords(db, project.id, payload)
    else:
        keyword_rows = [
            row for row in state.keyword_rows if not row.is_deleted
        ]
    # autoflush=False 会话：显式 flush 让后续定义指纹读取看到本事务全部写入
    db.flush()
    keyword_id_by_name = {row.keyword: row.id for row in keyword_rows}
    if diff.platforms_changed:
        _assign_if_changed(
            project, "default_platform_codes", list(candidate.platform_codes)
        )
    if diff.collection_options_changed:
        _assign_if_changed(
            project,
            "deep_thinking_enabled_by_platform",
            candidate.collection_options.deep_thinking_by_platform,
        )
        _assign_if_changed(
            project,
            "search_enabled_by_platform",
            candidate.collection_options.search_enabled_by_platform,
        )
        _assign_if_changed(
            project, "provider_screenshot", payload.provider_screenshot
        )
        if payload.brand.official_domain:
            _assign_if_changed(
                project, "official_domain", payload.brand.official_domain
            )
    # 多频次调度：非空数组 = 项目完整调度集合，事务式协调（相同集合零写入）。
    # 缺省/空数组表示不修改调度，与 PUT 契约一致；频率变化不进 PromptSet 指纹。
    if diff.schedules_changed:
        schedule_service.reconcile_project_schedules(
            db,
            project.id,
            payload.monitor_frequency,
        )

    if diff.definition_changed:
        resolved = _resolve_ai_questions(
            db,
            payload=payload,
            target_brand_name=target.brand_name,
            keyword_id_by_name=keyword_id_by_name,
        )
        questions = _prompt_definition_questions(resolved)
        definition_keywords = tuple(
            CoreKeywordDefinition(
                keyword=item.keyword,
                description=item.description,
                sort_order=item.sort_order,
                enabled=item.enabled,
            )
            for item in payload.core_keywords
        )
        match_target, match_aliases = load_prompt_contains_brand_match_context(
            db, project_id=project.id
        )
        prompt_set, changed = activate_prompt_definition_if_changed(
            db,
            project=project,
            set_name="监测设置问题集",
            platform_codes=list(candidate.platform_codes),
            target=candidate.target,
            core_keywords=definition_keywords,
            questions=questions,
            contains_brand_decider=lambda text: compute_prompt_contains_brand_for_text(
                text, target=match_target, aliases=match_aliases
            ),
        )
    else:
        # 定义未变：直接复用计划阶段读取的 active PromptSet，绝不创建 Prompt 行
        prompt_set = state.active_set
        changed = False
    if diff.target_scope_changed:
        sync_target_scope_version(db, project)
        assert project.target_scope_version == candidate.target_scope_version
    # 结构化审计日志：diff 布尔、指纹前缀与 PromptSet 复用信息；
    # 不记录 Prompt 原文、品牌隐私字段或凭证。
    logger.info(
        "monitor_setup persisted",
        extra={
            "project_id": project.id,
            "definition_changed": diff.definition_changed,
            "target_scope_changed": diff.target_scope_changed,
            "target_changed": diff.target_changed,
            "competitors_changed": diff.competitors_changed,
            "core_keywords_changed": diff.core_keywords_changed,
            "questions_changed": diff.questions_changed,
            "platforms_changed": diff.platforms_changed,
            "collection_options_changed": diff.collection_options_changed,
            "schedules_changed": diff.schedules_changed,
            "old_fingerprint_prefix": (state.definition_fingerprint or "")[:12],
            "new_fingerprint_prefix": (candidate.definition_fingerprint or "")[:12],
            "prompt_set_id": prompt_set.id if prompt_set is not None else None,
            "prompt_set_reused": not diff.definition_changed,
        },
    )
    return PersistMonitorSetupResult(
        prompt_set=prompt_set,
        changed_vs_active=changed,
        cache_invalidation_required=diff.cache_invalidation_required,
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
    # 竞品/定义/采集配置变化不在 analytics 双指纹修订范围内，必须显式失效缓存；
    # 完全 no-op 保存不失效缓存。
    if result.cache_invalidation_required:
        invalidate_project_scope_cache(project_id)
    return get_monitor_setup(db, project_id)
