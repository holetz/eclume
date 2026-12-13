"""Provider `ollama`: `POST {base_url}/api/chat`, not resident and only with an empty GPU queue.

The GTX 1660 (6 GB) cannot hold the ASR and an LLM at the same time. Before each call the provider
asks whether `eclume:gpu` is empty — arq keeps the job in the queue until it finishes, so empty means
nothing queued and nothing running — and asks for `keep_alive: 0`, so Ollama unloads the model as
soon as it answers. A busy queue becomes `gpu_busy`, which the summary job postpones without spending an attempt.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from eclume_server.agents.base import (
    GPU_BUSY,
    OUTPUT_TRUNCATED_MESSAGE,
    PROVIDER_NOT_CONFIGURED,
    PROVIDER_OUTPUT_TRUNCATED,
    PROVIDER_UNAVAILABLE,
    Completion,
    ProviderConfig,
    ProviderError,
    with_context,
)
from eclume_server.agents.openai_compat import post_json

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    import httpx


class OllamaProvider:
    """Ollama's native API, which accepts `keep_alive` and `num_ctx`."""

    def __init__(
        self,
        config: ProviderConfig,
        *,
        gpu_idle: Callable[[], Awaitable[bool]],
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Provider for `config`; `gpu_idle` says whether the GPU queue is empty."""
        self.config = config
        self.gpu_idle = gpu_idle
        self.transport = transport

    async def complete(self, system: str, prompt: str, *, context: str = "") -> Completion:
        """One conversation, with the model unloaded right after."""
        if not self.config.base_url:
            raise ProviderError(PROVIDER_NOT_CONFIGURED, "O provider ollama precisa de base_url.")
        if not await self.gpu_idle():
            raise ProviderError(GPU_BUSY, "A fila da GPU tem transcrições; o Ollama espera ela esvaziar.")
        options: dict[str, Any] = {"num_ctx": self.config.context_window, "num_predict": self.config.max_output_tokens}
        if self.config.temperature is not None:
            options["temperature"] = self.config.temperature
        body = {
            "model": self.config.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": with_context(context, prompt)},
            ],
            "stream": False,
            "keep_alive": 0,
            "options": options,
        }
        url = self.config.base_url.rstrip("/") + "/api/chat"
        document = await post_json(self.config, url, body, who="o Ollama", transport=self.transport)
        message = document.get("message")
        text = str(message.get("content") or "").strip() if isinstance(message, dict) else ""
        if document.get("done_reason") == "length":
            raise ProviderError(PROVIDER_OUTPUT_TRUNCATED, OUTPUT_TRUNCATED_MESSAGE)
        if not text:
            raise ProviderError(PROVIDER_UNAVAILABLE, "O Ollama respondeu sem texto.")
        return Completion(text=text, model=str(document.get("model") or self.config.model))
