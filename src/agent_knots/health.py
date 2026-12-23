"""Provider-specific probes for model health checks."""

from abc import ABC, abstractmethod
from urllib.parse import urlparse

import httpx


class HealthProbe(ABC):
    def __init__(self, base_url: str | None, api_key: str) -> None:
        self.base_url = (base_url or "https://api.openai.com/v1").rstrip("/")
        self.headers = {"Authorization": f"Bearer {api_key}"}

    @classmethod
    def matches(cls, base_url: str | None) -> bool:
        return False

    @abstractmethod
    async def get_models(self, client: httpx.AsyncClient) -> httpx.Response:
        """Return the provider's model-list response."""
        ...


class OpenAIHealthProbe(HealthProbe):
    @classmethod
    def matches(cls, base_url: str | None) -> bool:
        return True

    async def get_models(self, client: httpx.AsyncClient) -> httpx.Response:
        return await client.get(f"{self.base_url}/models", headers=self.headers)


class MistralHealthProbe(OpenAIHealthProbe):
    @classmethod
    def matches(cls, base_url: str | None) -> bool:
        parsed = urlparse(base_url or "")
        return (
            parsed.hostname == "api.mistral.ai"
            and parsed.path.rstrip("/") == "/openai/v1"
        )

    async def get_models(self, client: httpx.AsyncClient) -> httpx.Response:
        response = await super().get_models(client)
        if response.status_code != 404 or not self.matches(self.base_url):
            return response
        parsed = urlparse(self.base_url)
        native_url = f"{parsed.scheme}://{parsed.netloc}/v1/models"
        return await client.get(native_url, headers=self.headers)


_PROBE_TYPES: tuple[type[HealthProbe], ...] = (MistralHealthProbe, OpenAIHealthProbe)


def create_health_probe(base_url: str | None, api_key: str) -> HealthProbe:
    probe_type = next(
        (probe for probe in _PROBE_TYPES if probe.matches(base_url)),
        OpenAIHealthProbe,
    )
    return probe_type(base_url, api_key)
