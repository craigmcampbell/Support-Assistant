from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from typing import Any, Literal, NoReturn

import httpx
from pydantic import BaseModel, Field

from support_assistant.config import Settings, get_settings
from support_assistant.schemas import ChatResponse

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"

logger = logging.getLogger("uvicorn.error")


class UnknownModelError(ValueError):
    def __init__(self, model: str, detail: str) -> None:
        self.model = model
        super().__init__(f"unknown model {model!r}: {detail}")


def _raise_unknown_model(model: str, detail: str) -> NoReturn:
    logger.error("unknown model %r: %s", model, detail, extra={"model": model})
    raise UnknownModelError(model, detail)


def _error_message(resp: httpx.Response) -> str:
    try:
        body: object = resp.json()
    except (ValueError, json.JSONDecodeError):
        return resp.text
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            message = error.get("message")
            if isinstance(message, str) and message:
                return message
    return resp.text or f"HTTP {resp.status_code}"


def _raise_for_chat(resp: httpx.Response, model: str) -> None:
    if resp.is_success:
        return
    msg = _error_message(resp)
    if resp.status_code in {400, 404} and "model" in msg.lower():
        _raise_unknown_model(model, msg)
    resp.raise_for_status()


class OpenRouterClient:
    """Thin async wrapper over OpenRouter's OpenAI-compatible /chat/completions."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str = DEFAULT_BASE_URL,
        temperature: float = 0.0,
        timeout: float = 60.0,
    ) -> None:
        if not api_key:
            raise ValueError("OPENROUTER_API_KEY is not set")
        self._model = model
        self._temperature = temperature
        self._http = httpx.AsyncClient(
            base_url=base_url,
            timeout=timeout,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
        )

    def _model_id(self, model: str | None) -> str:
        chosen = model or self._model
        if not chosen:
            _raise_unknown_model(chosen, "CHAT_MODEL is not set")
        return chosen

    async def chat(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float | None = None,
        tools: list[ToolSpec] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
    ) -> ChatCompletion:
        chosen = self._model_id(model)
        payload = {
            "model": chosen,
            "temperature": self._temperature if temperature is None else temperature,
            "messages": messages,
        }
        if tools is not None:
            payload["tools"] = [t.model_dump() for t in tools]
        if tool_choice is not None:
            payload["tool_choice"] = tool_choice
        resp = await self._http.post("/chat/completions", json=payload)
        _raise_for_chat(resp, chosen)
        return ChatCompletion.model_validate(resp.json())

    async def chat_stream(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float | None = None,
        tools: list[ToolSpec] | None = None,
    ) -> AsyncIterator[str]:
        """Stream a chat completion, yielding each content delta as a str."""
        chosen = self._model_id(model)
        payload = {
            "model": chosen,
            "temperature": self._temperature if temperature is None else temperature,
            "messages": messages,
            "stream": True,
        }
        if tools is not None:
            payload["tools"] = [t.model_dump() for t in tools]

        async with self._http.stream("POST", "/chat/completions", json=payload) as resp:
            if not resp.is_success:
                await resp.aread()
            _raise_for_chat(resp, chosen)
            async for line in resp.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                data = line[len("data:"):].strip()
                if data == "[DONE]":
                    break
                chunk = json.loads(data)
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                content = delta.get("content")
                if content:
                    yield content

    async def aclose(self) -> None:
        await self._http.aclose()

def build_client(settings: Settings | None = None) -> OpenRouterClient:
    if settings is None:
        settings = get_settings()
    return OpenRouterClient(
        api_key=settings.openrouter_api_key,
        base_url=settings.openrouter_base_url or DEFAULT_BASE_URL,
        model=settings.chat_model,
    )

class AssistantMessage(BaseModel):
    role: str
    content: str | None = None          # None when the message is tool-calls only
    tool_calls: list[ToolCall] = Field(default_factory=list)


class CompletionChoice(BaseModel):
    message: AssistantMessage
    finish_reason: str | None = None


class ChatCompletion(BaseModel):
    id: str
    model: str
    choices: list[CompletionChoice]

def to_chat_response(completion: ChatCompletion, *, thread_id: str) -> ChatResponse:
    content = completion.choices[0].message.content or ""
    return ChatResponse(thread_id=thread_id, answer=content, sources=[])

def first_tool_calls(completion: ChatCompletion) -> list[ToolCall]:
    return completion.choices[0].message.tool_calls

class ToolCallFunction(BaseModel):
    name: str
    arguments: str                       # JSON-encoded string; decode with json.loads


class ToolCall(BaseModel):
    id: str
    type: Literal["function"] = "function"
    function: ToolCallFunction


class FunctionSpec(BaseModel):
    name: str
    description: str = ""
    parameters: dict[str, Any] = Field(default_factory=dict)   # JSON Schema


class ToolSpec(BaseModel):
    type: Literal["function"] = "function"
    function: FunctionSpec