"""生成域自有 LLM 封装（openai-compatible 同步 chat completion）。

不依赖 geo_monitoring.agents.llm。
"""

from __future__ import annotations

from typing import Any

from openai import OpenAI

from app.core.config import Settings, get_settings


class GenerateLlmError(Exception):
    """生成域 LLM 调用失败。"""


class GenerateLlmNotConfiguredError(GenerateLlmError):
    """生成域 LLM 配置缺失（base_url / api_key / model）。"""


class GenerateLlm:
    """OpenAI-compatible 同步文本生成客户端。"""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_seconds: float,
        client: Any | None = None,
    ) -> None:
        self._model = model
        self._client = client or OpenAI(
            base_url=base_url.rstrip("/"),
            api_key=api_key,
            timeout=timeout_seconds,
            max_retries=0,
        )

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> GenerateLlm:
        cfg = settings or get_settings()
        base_url = (cfg.GEO_GENERATE_LLM_BASE_URL or "").strip()
        api_key = (cfg.GEO_GENERATE_LLM_API_KEY or "").strip()
        model = (cfg.GEO_GENERATE_LLM_MODEL or "").strip()
        if not base_url or not api_key or not model:
            raise GenerateLlmNotConfiguredError(
                "GEO_GENERATE_LLM_BASE_URL / GEO_GENERATE_LLM_API_KEY / "
                "GEO_GENERATE_LLM_MODEL must be configured"
            )
        return cls(
            base_url=base_url,
            api_key=api_key,
            model=model,
            timeout_seconds=float(cfg.GEO_GENERATE_LLM_TIMEOUT_SECONDS),
        )

    def generate_text(self, *, system_prompt: str, user_prompt: str) -> str:
        try:
            response = self._client.chat.completions.create(
                model=self._model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            )
        except GenerateLlmError:
            raise
        except Exception as exc:
            raise GenerateLlmError(str(exc) or exc.__class__.__name__) from exc

        try:
            content = response.choices[0].message.content
        except (AttributeError, IndexError, TypeError) as exc:
            raise GenerateLlmError("LLM response missing message content") from exc

        if content is None:
            raise GenerateLlmError("LLM response content is empty")
        return str(content)
