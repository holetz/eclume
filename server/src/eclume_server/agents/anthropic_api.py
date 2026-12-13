"""Provider `anthropic`: Anthropic's API through the official SDK, with the key registered by the admin."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import anthropic

from eclume_server.agents.base import (
    CONTEXT_TOO_LONG,
    OUTPUT_TRUNCATED_MESSAGE,
    PROVIDER_AUTH,
    PROVIDER_BAD_REQUEST,
    PROVIDER_NOT_CONFIGURED,
    PROVIDER_OUTPUT_TRUNCATED,
    PROVIDER_RATE_LIMITED,
    PROVIDER_REFUSED,
    PROVIDER_TIMEOUT,
    PROVIDER_UNAVAILABLE,
    Completion,
    ProviderConfig,
    ProviderError,
)

if TYPE_CHECKING:
    import httpx2

_SERVER_ERROR = 500


def _content(context: str, prompt: str) -> str | list[dict[str, Any]]:
    """The user message; the context becomes a separate block, marked for the prompt cache."""
    if not context:
        return prompt
    return [
        {"type": "text", "text": context, "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": prompt},
    ]


# The `error.type` of the API's error body. It is the only signal of an error that arrives mid-stream,
# as an SSE `error` event inside a 200 response, where the status code says nothing.
_TYPE_CODES = {
    "overloaded_error": PROVIDER_UNAVAILABLE,
    "api_error": PROVIDER_UNAVAILABLE,
    "rate_limit_error": PROVIDER_RATE_LIMITED,
    "timeout_error": PROVIDER_TIMEOUT,
    "authentication_error": PROVIDER_AUTH,
    "permission_error": PROVIDER_AUTH,
}
_REQUEST_TIMEOUT = 408
_CONFLICT = 409


def _status_error(exc: anthropic.APIStatusError) -> ProviderError:
    message = f"API da Anthropic respondeu {exc.status_code}: {exc.message}"
    if exc.type in _TYPE_CODES:
        return ProviderError(_TYPE_CODES[exc.type], message)
    if exc.status_code == _REQUEST_TIMEOUT:
        return ProviderError(PROVIDER_TIMEOUT, message)
    if exc.status_code == _CONFLICT or exc.status_code >= _SERVER_ERROR:
        return ProviderError(PROVIDER_UNAVAILABLE, message)
    if "prompt is too long" in exc.message.lower():
        return ProviderError(CONTEXT_TOO_LONG, message)
    return ProviderError(PROVIDER_BAD_REQUEST, message)


def _check_stop(stop_reason: str | None) -> None:
    """A refusal or a reply cut at the output-token limit is an error, never a finished text."""
    if stop_reason == "refusal":
        raise ProviderError(PROVIDER_REFUSED, "O modelo recusou gerar o resumo.")
    if stop_reason == "max_tokens":
        raise ProviderError(PROVIDER_OUTPUT_TRUNCATED, OUTPUT_TRUNCATED_MESSAGE)


class AnthropicProvider:
    """Messages API in streaming (long replies do not hit the HTTP timeout)."""

    def __init__(self, config: ProviderConfig, *, http_client: httpx2.AsyncClient | None = None) -> None:
        """Provider for `config`; `http_client` swaps the transport (tests)."""
        self.config = config
        self._http_client = http_client

    def _client(self) -> anthropic.AsyncAnthropic:
        if not self.config.api_key:
            # Without an explicit key the SDK would fall back to the process's environment variables and profiles.
            raise ProviderError(
                PROVIDER_NOT_CONFIGURED,
                "O provider anthropic não tem api_key cadastrada nem o segredo anthropic_api_key da plataforma.",
            )
        # The retries belong to the summary job, which records each attempt.
        return anthropic.AsyncAnthropic(
            api_key=self.config.api_key,
            base_url=self.config.base_url or None,
            timeout=self.config.timeout_s,
            max_retries=0,
            http_client=self._http_client,
        )

    async def complete(self, system: str, prompt: str, *, context: str = "") -> Completion:
        """One message with the prompt; refusals and API errors become `ProviderError`."""
        params: dict[str, Any] = {
            "model": self.config.model,
            "max_tokens": self.config.max_output_tokens,
            "system": system,
            "messages": [{"role": "user", "content": _content(context, prompt)}],
        }
        if self.config.temperature is not None:
            params["temperature"] = self.config.temperature
        try:
            async with self._client().messages.stream(**params) as stream:
                message = await stream.get_final_message()
        except anthropic.AuthenticationError as exc:
            raise ProviderError(PROVIDER_AUTH, f"Chave da API da Anthropic recusada: {exc.message}") from exc
        except anthropic.PermissionDeniedError as exc:
            raise ProviderError(PROVIDER_AUTH, f"Chave sem permissão: {exc.message}") from exc
        except anthropic.RateLimitError as exc:
            raise ProviderError(PROVIDER_RATE_LIMITED, f"Limite de uso da API da Anthropic: {exc.message}") from exc
        except anthropic.APIStatusError as exc:
            raise _status_error(exc) from exc
        except anthropic.APITimeoutError as exc:
            raise ProviderError(PROVIDER_TIMEOUT, "A API da Anthropic não respondeu a tempo.") from exc
        except anthropic.APIConnectionError as exc:
            raise ProviderError(PROVIDER_UNAVAILABLE, f"Sem conexão com a API da Anthropic: {exc}") from exc
        _check_stop(message.stop_reason)
        text = "".join(block.text for block in message.content if block.type == "text").strip()
        if not text:
            raise ProviderError(PROVIDER_UNAVAILABLE, "A API da Anthropic respondeu sem texto.")
        return Completion(text=text, model=message.model)
