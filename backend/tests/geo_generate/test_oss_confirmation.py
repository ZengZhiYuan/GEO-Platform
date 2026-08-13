"""OSS 确认 / 删除事务编排测试（生成域统一 confirm-batch）。"""

from __future__ import annotations

from unittest.mock import Mock

import pytest
from sqlalchemy import func, select

from app.core.exceptions import BusinessException
from app.geo_generate.assets.models import KbImage
from app.geo_generate.core.oss_confirmation import (
    commit_after_oss_confirm,
    commit_after_oss_delete,
    confirm_oss_entities,
    delete_oss_entity,
)


def test_confirm_batch_failure_rolls_back_row(db, target_brand):
    confirmer = Mock()
    confirmer.confirm_batch.side_effect = RuntimeError("confirm failed")
    row = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        group_id=1,
        file_name="a.png",
        oss_id="OSS-1",
    )

    with pytest.raises(BusinessException) as exc:
        confirm_oss_entities(db, items=[(row, "OSS-1")], confirmer=confirmer)

    assert exc.value.code == 50220
    assert db.scalar(select(func.count()).select_from(KbImage)) == 0
    confirmer.confirm_batch.assert_called_once()
    confirmer.confirm.assert_not_called()


def test_confirm_success_then_commit(db, target_brand):
    confirmer = Mock()
    row = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        group_id=1,
        file_name="ok.png",
        oss_id="OSS-OK",
    )
    confirm_oss_entities(db, items=[(row, "OSS-OK")], confirmer=confirmer)
    commit_after_oss_confirm(db, biz_id=row.id, oss_id="OSS-OK")
    confirmer.confirm_batch.assert_called_once_with(
        bindings=[(str(row.id), "OSS-OK")]
    )
    confirmer.confirm.assert_not_called()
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
    confirm_oss_entities(db, items=[(row, "OSS-C")], confirmer=confirmer)
    db.commit = Mock(side_effect=RuntimeError("commit failed"))
    with pytest.raises(BusinessException) as exc:
        commit_after_oss_confirm(db, biz_id=row.id, oss_id="OSS-C")
    assert exc.value.code == 50020


def test_confirm_oss_entities_batch_bindings(db, target_brand):
    confirmer = Mock()
    rows = [
        KbImage(
            project_id=target_brand.project_id,
            brand_id=target_brand.id,
            group_id=1,
            file_name=f"{i}.png",
            oss_id=f"OSS-{i}",
        )
        for i in (1, 2)
    ]
    confirm_oss_entities(
        db,
        items=[(rows[0], "OSS-1"), (rows[1], "OSS-2")],
        confirmer=confirmer,
    )
    confirmer.confirm_batch.assert_called_once()
    bindings = confirmer.confirm_batch.call_args.kwargs["bindings"]
    assert bindings == [(str(rows[0].id), "OSS-1"), (str(rows[1].id), "OSS-2")]
    confirmer.confirm.assert_not_called()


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
