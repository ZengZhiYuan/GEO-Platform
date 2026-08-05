"""生成域 API 依赖注入点（OSS confirm / delete）。"""

from __future__ import annotations


class _OssDeleterNotImplemented:
    """默认 deleter：明确失败，测试必须 override，不得连真实 OSS。"""

    def delete(self, *, oss_id: str) -> None:
        raise NotImplementedError("OSS delete HTTP 调用尚未实现（PLAN-00 Task 2 TODO）")

    def delete_many(self, *, oss_ids: list[str]) -> None:
        raise NotImplementedError(
            "OSS delete_many HTTP 调用尚未实现（PLAN-00 Task 2 TODO）"
        )


def get_oss_confirmer():
    """返回具备 confirm(biz_id=..., oss_id=...) 的对象；默认接监测侧 OSSClient。"""
    from app.geo_monitoring.reports.oss_client import get_oss_client

    return get_oss_client()


def get_oss_deleter():
    """返回具备 delete(oss_id=...) 与 delete_many(oss_ids=...) 协议的对象。

    具体 HTTP 调用为本主题 TODO；默认实现可先抛明确的 NotImplementedError，
    测试必须 override，不得连接真实 OSS。
    """
    return _OssDeleterNotImplemented()
