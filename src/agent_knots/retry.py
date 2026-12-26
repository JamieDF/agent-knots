"""Transient failure classification for OpenAI-compatible session models."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import openai
from strands import ModelRetryStrategy
from strands.retry.model_retry_strategy import AfterModelCallEvent
from strands.retry.retry_strategy import RetryDecision
from strands.types.exceptions import ModelNetworkException, ModelThrottledException

RetryNotice = Callable[[int, int, float], None]
CONNECTION_MAX_ATTEMPTS = 3


def is_transient_model_error(exception: Exception) -> bool:
    if isinstance(exception, (ModelThrottledException, ModelNetworkException)):
        return True
    if isinstance(exception, openai.APIConnectionError):
        return True
    if not isinstance(exception, openai.APIStatusError):
        return False
    return exception.status_code in (408, 409, 429) or exception.status_code >= 500


class ProviderRetryStrategy(ModelRetryStrategy):
    def __init__(
        self, *, max_attempts: int = 6, backoff: Any = None,
        on_retry: RetryNotice | None = None,
    ) -> None:
        super().__init__(max_attempts=max_attempts, backoff=backoff)
        self._on_retry = on_retry

    def is_retryable(self, exception: Exception) -> bool:
        return is_transient_model_error(exception)

    async def compute_retry_decision(self, event: AfterModelCallEvent) -> RetryDecision:
        decision = await super().compute_retry_decision(event)
        if not decision.retry or decision.wait is None:
            return decision

        wait = decision.wait
        max_attempts = self._max_attempts
        if isinstance(event.exception, openai.APIConnectionError):
            max_attempts = min(max_attempts, CONNECTION_MAX_ATTEMPTS)
            if self._current_attempt >= CONNECTION_MAX_ATTEMPTS:
                return RetryDecision(retry=False)
            wait = min(wait, float(self._current_attempt))

        if self._on_retry is not None:
            self._on_retry(self._current_attempt + 1, max_attempts, wait)
        return RetryDecision(retry=True, wait=wait)
