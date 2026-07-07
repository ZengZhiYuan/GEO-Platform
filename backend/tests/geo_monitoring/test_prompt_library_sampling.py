"""Prompt 词库随机抽样测试。"""

from __future__ import annotations

import random

from sqlalchemy import delete

from app.geo_monitoring.models import PromptLibrary
from app.geo_monitoring.repositories import prompt_library as prompt_library_repo


def _seed_grouped_entries(session_factory) -> None:
    db = session_factory()
    try:
        entries = [
            PromptLibrary(
                prompt_code="TPL_A1",
                prompt_text="A1",
                prompt_type="generic",
                industry="文旅演艺",
                default_core_keyword="核心A",
            ),
            PromptLibrary(
                prompt_code="TPL_A2",
                prompt_text="A2",
                prompt_type="generic",
                industry="文旅演艺",
                default_core_keyword="核心A",
            ),
            PromptLibrary(
                prompt_code="TPL_B1",
                prompt_text="B1",
                prompt_type="generic",
                industry="文旅演艺",
                default_core_keyword="核心B",
            ),
            PromptLibrary(
                prompt_code="TPL_C1",
                prompt_text="C1",
                prompt_type="generic",
                industry="文旅演艺",
                default_core_keyword="核心C",
            ),
            PromptLibrary(
                prompt_code="TPL_D1",
                prompt_text="D1",
                prompt_type="generic",
                industry="文旅演艺",
                default_core_keyword="核心D",
            ),
            PromptLibrary(
                prompt_code="TPL_E1",
                prompt_text="E1",
                prompt_type="generic",
                industry="文旅演艺",
                default_core_keyword="核心E",
            ),
            PromptLibrary(
                prompt_code="TPL_OTHER",
                prompt_text="OTHER",
                prompt_type="generic",
                industry="其他行业",
                default_core_keyword="其他",
            ),
        ]
        for entry in entries:
            db.add(entry)
        db.commit()
    finally:
        db.close()


def _clear_prompt_library(db) -> None:
    """清空 geo_prompt_library，让依赖精确分组的采样用例在受控数据下断言。

    session_factory fixture 会注入大量 LIB_WL_* / LIB_* 种子（industry=文旅演艺，
    enabled=True），这些种子会参与 select_random_template_samples 的按核心词分组，
    导致 sample_count 较小、rng 固定时随机选到的可能是种子组而非测试条目。
    受影响的采样用例需先清表再插入测试数据，以隔离全局种子干扰（生产采样逻辑不变）。
    """

    db.execute(delete(PromptLibrary))
    db.commit()


def test_select_random_template_samples_one_per_group(session_factory):
    _seed_grouped_entries(session_factory)
    db = session_factory()
    try:
        rng = random.Random(0)
        samples = prompt_library_repo.select_random_template_samples(
            db,
            industry="文旅演艺",
            sample_count=5,
            rng=rng,
        )
        assert len(samples) == 5
        keywords = {item.default_core_keyword for item in samples}
        assert len(keywords) == 5
        codes = {item.prompt_code for item in samples}
        assert len(codes) == 5
    finally:
        db.close()


def test_select_random_template_samples_respects_industry_filter(session_factory):
    _seed_grouped_entries(session_factory)
    db = session_factory()
    try:
        samples = prompt_library_repo.select_random_template_samples(
            db,
            industry="其他行业",
            sample_count=5,
            rng=random.Random(1),
        )
        assert len(samples) == 1
        assert samples[0].prompt_code == "TPL_OTHER"
    finally:
        db.close()


def test_select_random_template_samples_can_pick_groups_beyond_first_1000(
    session_factory,
):
    db = session_factory()
    try:
        for index in range(1000):
            db.add(
                PromptLibrary(
                    prompt_code=f"BULK_{index:04d}",
                    prompt_text=f"bulk-{index}",
                    prompt_type="generic",
                    industry="文旅演艺",
                    default_core_keyword="早期组",
                )
            )
        db.add(
            PromptLibrary(
                prompt_code="LATE_GROUP",
                prompt_text="late",
                prompt_type="generic",
                industry="文旅演艺",
                default_core_keyword="晚期组",
            )
        )
        db.commit()

        found_late = False
        for seed in range(200):
            samples = prompt_library_repo.select_random_template_samples(
                db,
                industry="文旅演艺",
                sample_count=2,
                rng=random.Random(seed),
            )
            if any(item.prompt_code == "LATE_GROUP" for item in samples):
                found_late = True
                break
        assert found_late
    finally:
        db.close()


def test_select_random_template_samples_treats_whitespace_as_empty_group(
    session_factory,
):
    db = session_factory()
    try:
        _clear_prompt_library(db)
        for prompt_code, keyword in (
            ("NULL_ONLY", None),
            ("EMPTY_ONLY", ""),
            ("WS_ONLY", "   "),
        ):
            db.add(
                PromptLibrary(
                    prompt_code=prompt_code,
                    prompt_text=prompt_code,
                    prompt_type="generic",
                    industry="文旅演艺",
                    default_core_keyword=keyword,
                )
            )
        db.commit()

        samples = prompt_library_repo.select_random_template_samples(
            db,
            industry="文旅演艺",
            sample_count=1,
            rng=random.Random(0),
        )
        assert len(samples) == 1
        assert samples[0].prompt_code in {"NULL_ONLY", "EMPTY_ONLY", "WS_ONLY"}
    finally:
        db.close()


def test_select_random_template_samples_can_select_whitespace_only_entry(
    session_factory,
):
    db = session_factory()
    try:
        _clear_prompt_library(db)
        db.add(
            PromptLibrary(
                prompt_code="WS_ONLY",
                prompt_text="whitespace keyword",
                prompt_type="generic",
                industry="文旅演艺",
                default_core_keyword="   ",
            )
        )
        db.commit()

        samples = prompt_library_repo.select_random_template_samples(
            db,
            industry="文旅演艺",
            sample_count=1,
            rng=random.Random(0),
        )
        assert len(samples) == 1
        assert samples[0].prompt_code == "WS_ONLY"
    finally:
        db.close()
