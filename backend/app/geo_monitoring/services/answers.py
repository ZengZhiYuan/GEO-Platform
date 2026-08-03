"""答案采集结果服务。"""

from sqlalchemy.exc import IntegrityError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_monitoring.models import Answer, Prompt
from app.geo_monitoring.repositories import answers as answer_repo
from app.geo_monitoring.repositories import runs as run_repo
from app.geo_monitoring.schemas import AnswerCreate, AnswerDetailRead, AnswerRead
from app.geo_monitoring.services.answer_metadata import (
    build_answer_metadata_fields,
    truncate_text,
)
from app.geo_monitoring.services.metadata import resolve_prompt_type_label


# 按 ID 查询答案，不存在则抛业务异常
def get_answer(db: Session, answer_id: int) -> Answer:
    answer = answer_repo.get_by_id(db, answer_id)
    if answer is None:
        raise BusinessException(message="答案不存在", code=40400)
    return answer


def _load_prompts_by_ids(db: Session, prompt_ids: set[int]) -> dict[int, Prompt]:
    if not prompt_ids:
        return {}
    rows = (
        db.execute(
            select(Prompt).where(
                Prompt.id.in_(prompt_ids),
                Prompt.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    return {prompt.id: prompt for prompt in rows}


def _load_prompt_for_answer(db: Session, answer: Answer) -> Prompt:
    prompt = _load_prompts_by_ids(db, {answer.prompt_id}).get(answer.prompt_id)
    if prompt is None:
        raise BusinessException(message="监测问题不存在", code=40400)
    return prompt


def build_answer_detail_read(
    db: Session, answer: Answer, *, prompt: Prompt | None = None
) -> AnswerDetailRead:
    resolved_prompt = prompt if prompt is not None else _load_prompt_for_answer(db, answer)
    base = AnswerRead.model_validate(answer).model_dump()
    metadata = build_answer_metadata_fields(answer.raw_response_json)
    reasoning = answer.reasoning
    reasoning_content = reasoning.reasoning_content if reasoning else None
    reasoning_summary = reasoning.reasoning_summary if reasoning else None
    # 有独立推理记录时，reasoning_text 优先取完整推理内容（截断展示）；
    # 否则回退 raw_response metadata（受 COLLECTION_RAW_RESPONSE_ENABLED 影响）。
    reasoning_text = (
        truncate_text(reasoning_content)
        if reasoning_content is not None
        else metadata["reasoning_text"]
    )
    return AnswerDetailRead(
        **base,
        prompt_text=resolved_prompt.prompt_text,
        prompt_type=resolved_prompt.prompt_type,
        prompt_type_label=resolve_prompt_type_label(resolved_prompt.prompt_type),
        reasoning_text=reasoning_text,
        reasoning_summary=reasoning_summary,
        reasoning_content=reasoning_content,
        search_keywords=metadata["search_keywords"],
        raw_response_safe=metadata["raw_response_safe"],
        brand_results=answer.brand_results,
    )


# 获取答案详情 DTO
def get_answer_detail(db: Session, answer_id: int) -> AnswerDetailRead:
    return build_answer_detail_read(db, get_answer(db, answer_id))


# 按 ID 列表批量获取答案详情；去重保序，全部未命中则 404
def list_answer_details(db: Session, answer_ids: list[int]) -> list[AnswerDetailRead]:
    ordered_unique: list[int] = []
    seen: set[int] = set()
    for answer_id in answer_ids:
        if answer_id < 1 or answer_id in seen:
            continue
        seen.add(answer_id)
        ordered_unique.append(answer_id)
    if not ordered_unique:
        raise BusinessException(message="答案不存在", code=40400)

    answers = answer_repo.list_by_ids(db, ordered_unique)
    by_id = {answer.id: answer for answer in answers}
    prompts_by_id = _load_prompts_by_ids(
        db, {answer.prompt_id for answer in answers}
    )

    items: list[AnswerDetailRead] = []
    for answer_id in ordered_unique:
        answer = by_id.get(answer_id)
        if answer is None:
            continue
        prompt = prompts_by_id.get(answer.prompt_id)
        if prompt is None:
            # 与「部分 ID 不存在」一致：跳过无法组装详情的行，不拖垮整批
            continue
        items.append(build_answer_detail_read(db, answer, prompt=prompt))
    if not items:
        raise BusinessException(message="答案不存在", code=40400)
    return items


# 分页列出某次运行下的答案
def list_run_answers(
    db: Session,
    *,
    run_id: int,
    page: int,
    page_size: int,
) -> tuple[list[Answer], int]:
    if run_repo.get_by_id(db, run_id) is None:
        raise BusinessException(message="监测运行不存在", code=40400)
    return answer_repo.list_by_run_id(
        db, run_id=run_id, page=page, page_size=page_size
    )


# 创建答案记录，同一任务幂等返回已有答案
def create_answer(db: Session, payload: AnswerCreate) -> Answer:
    existing = answer_repo.get_by_task_id(db, payload.task_id)
    if existing is not None:
        return existing

    answer = Answer(**payload.model_dump())
    try:
        answer_repo.add(db, answer)
        db.commit()
    except IntegrityError:
        # 并发写入冲突时回滚并尝试返回已存在记录
        db.rollback()
        existing = answer_repo.get_by_task_id(db, payload.task_id)
        if existing is not None:
            return existing
        raise BusinessException(message="答案写入冲突", code=40904, status_code=409)
    db.refresh(answer)
    return answer
