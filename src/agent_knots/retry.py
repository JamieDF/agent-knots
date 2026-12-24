"""Transient failure classification for OpenAI-compatible session models."""

from __future__ import annotations

import openai
from strands import ModelRetryStrategy


class ProviderRetryStrategy(ModelRetryStrategy):
    def is_retryable(self, exception: Exception) -> bool:
        if super().is_retryable(exception):
            return True
        if isinstance(exception, openai.APIConnectionError):
            return True
        if not isinstance(exception, openai.APIStatusError):
            return False
        return exception.status_code in (408, 409, 429) or exception.status_code >= 500
