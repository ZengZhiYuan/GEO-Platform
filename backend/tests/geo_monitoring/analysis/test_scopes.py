"""严格快照读取测试（contains_brand 快照字段）。"""

from __future__ import annotations

import pytest

from app.geo_monitoring.analysis.scopes import (
    BRAND_METRIC_SCOPE,
    CALCULATION_VERSION,
    read_contains_brand_snapshot,
)


def test_module_exposes_version_and_scope_constants():
    # 版本号与品牌指标样本池标识由下游任务稳定引用；
    # 版本升级（破坏性口径变更）时同步更新此处并登记 change-note
    assert CALCULATION_VERSION == 3
    assert BRAND_METRIC_SCOPE == "organic_brand"


@pytest.mark.parametrize("value", [True, False])
def test_read_snapshot_accepts_strict_bool(value):
    # 严格的 True / False 必须原样返回
    assert read_contains_brand_snapshot({"contains_brand": value}) is value


def test_read_snapshot_missing_field_raises():
    # 缺字段属于数据完整性问题，需历史修复
    with pytest.raises(ValueError) as exc:
        read_contains_brand_snapshot({"other": 1})
    msg = str(exc.value)
    assert "contains_brand" in msg
    assert "历史修复" in msg


def test_read_snapshot_none_raises():
    # None 不能被当成 False
    with pytest.raises(ValueError) as exc:
        read_contains_brand_snapshot({"contains_brand": None})
    assert "contains_brand" in str(exc.value)
    assert "历史修复" in str(exc.value)


@pytest.mark.parametrize("value", [0, 1])
def test_read_snapshot_int_truthy_raises(value):
    # 0 / 1 不是严格 bool，旧数据需历史修复
    with pytest.raises(ValueError) as exc:
        read_contains_brand_snapshot({"contains_brand": value})
    assert "contains_brand" in str(exc.value)
    assert "历史修复" in str(exc.value)


@pytest.mark.parametrize("value", ["false", "true", "True"])
def test_read_snapshot_string_bool_raises(value):
    # 字符串 "false"/"true" 不能被当作 bool
    with pytest.raises(ValueError) as exc:
        read_contains_brand_snapshot({"contains_brand": value})
    assert "contains_brand" in str(exc.value)
    assert "历史修复" in str(exc.value)


def test_read_snapshot_non_dict_raises():
    # request_json 必须是 dict，否则属于结构性问题
    with pytest.raises(ValueError) as exc:
        read_contains_brand_snapshot(None)
    assert "contains_brand" in str(exc.value)
    assert "历史修复" in str(exc.value)


def test_read_snapshot_error_does_not_leak_other_fields():
    # 错误信息中不应泄露 request_json 中的其它字段
    with pytest.raises(ValueError) as exc:
        read_contains_brand_snapshot({"secret_field": "leak-me", "contains_brand": None})
    assert "secret_field" not in str(exc.value)
    assert "leak-me" not in str(exc.value)
