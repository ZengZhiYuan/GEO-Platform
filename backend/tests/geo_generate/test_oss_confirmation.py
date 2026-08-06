"""单对象 OSS 确认 / 删除事务编排测试。"""

from __future__ import annotations

from unittest.mock import Mock

import pytest
from sqlalchemy import func, select

from app.core.exceptions import BusinessException
from app.geo_generate.models import KbImage
from app.geo_generate.services.oss_confirmation import (
    commit_after_oss_confirm,
    commit_after_oss_delete,
    confirm_oss_entity,
    delete_oss_entity,
)


def test_confirm_failure_rolls_back_row(db, target_brand):
    confirmer = Mock()
    confirmer.confirm.side_effect = RuntimeError("confirm failed")
    row = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        group_id=1,
        file_name="a.png",
        oss_id="OSS-1",
    )

    with pytest.raises(BusinessException) as exc:
        confirm_oss_entity(db, row, oss_id="OSS-1", confirmer=confirmer)

    assert exc.value.code == 50220
    assert db.scalar(select(func.count()).select_from(KbImage)) == 0
    confirmer.confirm.assert_called_once()


def test_confirm_success_then_commit(db, target_brand):
    confirmer = Mock()
    row = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        group_id=1,
        file_name="ok.png",
        oss_id="OSS-OK",
    )
    confirm_oss_entity(db, row, oss_id="OSS-OK", confirmer=confirmer)
    commit_after_oss_confirm(db, biz_id=row.id, oss_id="OSS-OK")
    confirmer.confirm.assert_called_once_with(biz_id=str(row.id), oss_id="OSS-OK")
    assert db.scalar(select(func.count()).select_from(KbImage)) == 1


def test_commit_after_oss_confirm_failure_code(db, target_brand):
    confirmer = Mock()
    row = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        group_id=1,
        file_name="c.png",
        oss_id="OSS-C",
    )
    confirm_oss_entity(db, row, oss_id="OSS-C", confirmer=confirmer)
    db.commit = Mock(side_effect=RuntimeError("commit failed"))
    with pytest.raises(BusinessException) as exc:
        commit_after_oss_confirm(db, biz_id=row.id, oss_id="OSS-C")
    assert exc.value.code == 50020


def test_delete_failure_rolls_back_status_change(db, ready_material):
    deleter = Mock()
    deleter.delete.side_effect = RuntimeError("delete failed")
    ready_material.status = "deleting"  # 模拟错误地把状态变更放在 OSS 之前或同事务
    db.flush()
    with pytest.raises(BusinessException) as exc:
        delete_oss_entity(db, oss_id="OSS-1", deleter=deleter)
    assert exc.value.code == 50221
    db.refresh(ready_material)
    assert ready_material.status == "ready"
    deleter.delete.assert_called_once_with(oss_id="OSS-1")


def test_delete_success_then_commit(db, ready_material):
    deleter = Mock()
    delete_oss_entity(db, oss_id=ready_material.oss_id, deleter=deleter)
    ready_material.status = "deleting"
    commit_after_oss_delete(
        db, biz_id=ready_material.id, oss_id=ready_material.oss_id
    )
    deleter.delete.assert_called_once_with(oss_id="OSS-1")
    db.refresh(ready_material)
    assert ready_material.status == "deleting"


def test_commit_after_oss_delete_failure_code(db, ready_material):
    deleter = Mock()
    delete_oss_entity(db, oss_id=ready_material.oss_id, deleter=deleter)
    ready_material.status = "deleting"
    db.commit = Mock(side_effect=RuntimeError("commit failed"))
    with pytest.raises(BusinessException) as exc:
        commit_after_oss_delete(
            db, biz_id=ready_material.id, oss_id=ready_material.oss_id
        )
    assert exc.value.code == 50021
