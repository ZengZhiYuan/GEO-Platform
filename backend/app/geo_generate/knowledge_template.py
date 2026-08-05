"""品牌知识固定模板。

模板叶子定义知识库的固定结构：`kb_key` 是知识项唯一键，
`group_key` / `group_title` / `sort_order` 只用于整份 Markdown 的
分组与排序渲染，不新增数据库字段（见 API SPEC §8.2 约定）。

⚠️ 完整模板仍是实施阻塞门：需求规格只给出五个示例键，未确认
完整的 `kb_key + title + group_key + group_title + sort_order` 清单。
本常量先按示例键占位落地（title 按 kb_key 语义推断），完整表
须由产品确认后逐行替换，不得把占位当作最终生产模板。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class KnowledgeTemplateLeaf:
    kb_key: str
    title: str
    group_key: str
    group_title: str
    sort_order: int


# 占位模板：完整表待产品确认；sort_order 为组内排序，
# 分组顺序按组内最小 sort_order 与 kb_key 稳定排列。
KNOWLEDGE_TEMPLATE: tuple[KnowledgeTemplateLeaf, ...] = (
    KnowledgeTemplateLeaf(
        kb_key="brand.basic_info.introduction",
        title="品牌介绍",
        group_key="brand.basic_info",
        group_title="基本信息",
        sort_order=10,
    ),
    KnowledgeTemplateLeaf(
        kb_key="brand.basic_info.founded_at",
        title="成立时间",
        group_key="brand.basic_info",
        group_title="基本信息",
        sort_order=20,
    ),
    KnowledgeTemplateLeaf(
        kb_key="brand.positioning.target_audience",
        title="目标受众",
        group_key="brand.positioning",
        group_title="品牌定位",
        sort_order=10,
    ),
    KnowledgeTemplateLeaf(
        kb_key="brand.product.core_products",
        title="核心产品",
        group_key="brand.product",
        group_title="产品",
        sort_order=10,
    ),
    KnowledgeTemplateLeaf(
        kb_key="brand.service.service_scope",
        title="服务范围",
        group_key="brand.service",
        group_title="服务",
        sort_order=10,
    ),
)
