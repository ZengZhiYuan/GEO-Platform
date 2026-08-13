"""品牌知识整份 Markdown 读写的输入输出 Schema。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


# 人工编辑请求：一次提交整份 markdown，后端解析后按知识项保存。
class KnowledgeMarkdownUpdate(BaseModel):
    content: str = Field(description="整份品牌知识 markdown")


# 保存过程中被容错处理的块，随响应返回，避免静默丢失。
class KnowledgeWarning(BaseModel):
    # 模板项缺失/模板外块时：missing_block 为 kb_key，unknown_block 为块标题
    kb_key: str
    reason: Literal["missing_block", "unknown_block"]


class KnowledgeSaveResult(BaseModel):
    saved_count: int
    saved_item_ids: list[int]
    task_ids: list[int]
    warnings: list[KnowledgeWarning]
