"""优化理由生成：协议与未配置默认实现。"""

from __future__ import annotations

from typing import Protocol

from app.core.exceptions import BusinessException


class OptimizationReasonGenerator(Protocol):
    def generate(self, issue_context: dict) -> tuple[str, dict, str]:
        """返回 (optimization_reason, reason_prompt, reason_model)。"""


class UnconfiguredOptimizationReasonGenerator:
    def generate(self, issue_context: dict) -> tuple[str, dict, str]:
        raise BusinessException(message="优化理由生成能力未配置", code=50346)
