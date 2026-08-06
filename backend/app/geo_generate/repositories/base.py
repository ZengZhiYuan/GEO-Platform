"""仓储层通用查询工具：复用监测侧分页实现，避免重复定义。

当前列表函数按监测侧 `brands.py` 风格手写 count + offset/limit；
本 re-export 供后续 service / API 层需要复用监测侧分页时使用。
"""

from app.geo_monitoring.repositories.base import paginate

__all__ = ["paginate"]
