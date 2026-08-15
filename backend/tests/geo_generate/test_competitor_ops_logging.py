"""竞品写路径 / 品牌形象 / OSS 中文运维日志表征测试。"""

from __future__ import annotations

import logging
from unittest.mock import Mock

import pytest

from app.core.exceptions import BusinessException
from app.geo_generate.schemas.competitors import CompetitorAliasGenerateRequest
from app.geo_generate.schemas.profile import BrandProfileUpdate
from app.geo_generate.services.competitors import generate_competitor_aliases
from app.geo_generate.services.oss_confirmation import commit_after_oss_confirm
from app.geo_generate.services.profile import update_brand_profile
from tests.geo_generate.test_competitor_alias_generate import project  # noqa: F401


def test_generate_competitor_aliases_logs_success(db, project, caplog):
    from unittest.mock import AsyncMock

    from app.geo_generate.services.async_boundary import run_async_from_sync

    llm = AsyncMock()
    llm.generate_text.return_value = '["别名A", "别名B"]'

    async def _factory(context):
        return llm

    with caplog.at_level(logging.INFO):
        result = run_async_from_sync(
            lambda: generate_competitor_aliases(
                db,
                project_id=project.id,
                payload=CompetitorAliasGenerateRequest(brand_name="乌镇景区"),
                llm_factory=_factory,
            )
        )

    assert result.aliases
    joined = "\n".join(r.message for r in caplog.records)
    assert "[竞品] 开始生成别名" in joined
    assert "[竞品] 别名生成完成" in joined


def test_oss_commit_failure_logs_chinese_exception(db, caplog):
    db.commit = Mock(side_effect=RuntimeError("db boom"))  # type: ignore[method-assign]

    with caplog.at_level(logging.ERROR):
        with pytest.raises(BusinessException) as exc:
            commit_after_oss_confirm(db, biz_id=42, oss_id="OSS-LOG")

    assert exc.value.code == 50020
    assert any(
        "[OSS] 已确认但数据库提交失败" in r.message for r in caplog.records
    )


def test_profile_old_logo_delete_failure_logs_chinese(db, target_brand, caplog):
    target_brand.logo_oss_id = "OSS-OLD-LOGO"
    db.add(target_brand)
    db.commit()

    confirmer = Mock()
    deleter = Mock()
    deleter.delete.side_effect = RuntimeError("oss delete boom")

    with caplog.at_level(logging.ERROR):
        update_brand_profile(
            db,
            project_id=target_brand.project_id,
            payload=BrandProfileUpdate(
                brand_name=target_brand.brand_name,
                description=target_brand.description or "品牌描述",
                logo_oss_id="OSS-NEW-LOGO",
            ),
            confirmer=confirmer,
            deleter=deleter,
        )

    assert any(
        "[品牌形象] 旧 Logo OSS 删除失败" in r.message for r in caplog.records
    )
