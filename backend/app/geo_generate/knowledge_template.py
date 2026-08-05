"""品牌知识固定模板。

模板叶子定义知识库的固定结构：`kb_key` 是知识项唯一键，
`group_key` / `group_title` / `sort_order` 只用于整份 Markdown 的
分组与排序渲染，不新增数据库字段（见 API SPEC §8.2 约定）。

本常量为 PLAN-02 控制器裁决的完整预设表（13 项）；产品后续确认后
可整体替换本常量，md 读写机制与模板键集合解耦，无需改解析/保存逻辑。
`sort_order` 为全局排序（渲染按 sort_order ASC, kb_key ASC；
分组顺序 = 组内最小 sort_order 首次出现）。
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


# 预设完整表（plan02-preset-template.md）；单一事实来源，勿另建平行模板。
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
        kb_key="brand.basic_info.headquarters",
        title="总部所在地",
        group_key="brand.basic_info",
        group_title="基本信息",
        sort_order=30,
    ),
    KnowledgeTemplateLeaf(
        kb_key="brand.basic_info.official_website",
        title="官方网站",
        group_key="brand.basic_info",
        group_title="基本信息",
        sort_order=40,
    ),
    KnowledgeTemplateLeaf(
        kb_key="brand.positioning.slogan",
        title="品牌口号",
        group_key="brand.positioning",
        group_title="品牌定位",
        sort_order=50,
    ),
    KnowledgeTemplateLeaf(
        kb_key="brand.positioning.target_audience",
        title="目标受众",
        group_key="brand.positioning",
        group_title="品牌定位",
        sort_order=60,
    ),
    KnowledgeTemplateLeaf(
        kb_key="brand.positioning.differentiation",
        title="差异化优势",
        group_key="brand.positioning",
        group_title="品牌定位",
        sort_order=70,
    ),
    KnowledgeTemplateLeaf(
        kb_key="brand.product.core_products",
        title="核心产品",
        group_key="brand.product",
        group_title="产品",
        sort_order=80,
    ),
    KnowledgeTemplateLeaf(
        kb_key="brand.product.product_highlights",
        title="产品卖点",
        group_key="brand.product",
        group_title="产品",
        sort_order=90,
    ),
    KnowledgeTemplateLeaf(
        kb_key="brand.service.service_scope",
        title="服务范围",
        group_key="brand.service",
        group_title="服务",
        sort_order=100,
    ),
    KnowledgeTemplateLeaf(
        kb_key="brand.service.service_promise",
        title="服务承诺",
        group_key="brand.service",
        group_title="服务",
        sort_order=110,
    ),
    KnowledgeTemplateLeaf(
        kb_key="brand.strength.honors",
        title="荣誉资质",
        group_key="brand.strength",
        group_title="企业实力",
        sort_order=120,
    ),
    KnowledgeTemplateLeaf(
        kb_key="brand.strength.milestones",
        title="发展历程",
        group_key="brand.strength",
        group_title="企业实力",
        sort_order=130,
    ),
)
