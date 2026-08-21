import logging

import httpx
import pytest
import respx
from pydantic import ValidationError

from support_assistant.config import Settings
from support_assistant.llm import (
    DEFAULT_BASE_URL,
    FunctionSpec,
    OpenRouterClient,
    ToolSpec,
    UnknownModelError,
    build_client,
    first_tool_calls,
)


@respx.mock
async def test_chat_returns_content() -> None:
    route = respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "model": "openai/gpt-4o-mini",
                "choices": [
                    {"message": {"role": "assistant", "content": "hello from mock"}}
                ],
            },
        )
    )

    client = OpenRouterClient(api_key="test-key", model="openai/gpt-4o-mini")
    try:
        data = await client.chat([{"role": "user", "content": "hi"}])
    finally:
        await client.aclose()

    assert route.called
    assert data.choices[0].message.content == "hello from mock"


@respx.mock
async def test_chat_raises_validation_error_on_bad_shape() -> None:
    respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
        return_value=httpx.Response(200, json={"choices": "not-a-list"})
    )
    client = OpenRouterClient(api_key="test-key", model="m")
    try:
        with pytest.raises(ValidationError):
            await client.chat([{"role": "user", "content": "hi"}])
    finally:
        await client.aclose()

@respx.mock
async def test_chat_sends_tools_in_request() -> None:
    route = respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
        return_value=httpx.Response(200, json={
            "id": "x", "model": "m",
            "choices": [{"message": {"role": "assistant", "content": "ok"}}],
        })
    )
    client = OpenRouterClient(api_key="k", model="m")
    tool = ToolSpec(function=FunctionSpec(
        name="search_docs", description="search", parameters={"type": "object", "properties": {}}
    ))
    try:
        await client.chat([{"role": "user", "content": "hi"}], tools=[tool])
    finally:
        await client.aclose()
    body = route.calls[0].request.content.decode()
    assert '"tools"' in body and "search_docs" in body


@respx.mock
async def test_parses_tool_calls_from_response() -> None:
    respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
        return_value=httpx.Response(200, json={
            "id": "x", "model": "m",
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "id": "call_1", "type": "function",
                        "function": {"name": "search_docs", "arguments": '{"query": "reset"}'},
                    }],
                },
            }],
        })
    )
    client = OpenRouterClient(api_key="k", model="m")
    try:
        data = await client.chat([{"role": "user", "content": "hi"}])
    finally:
        await client.aclose()
    calls = first_tool_calls(data)
    assert calls[0].function.name == "search_docs"
    assert calls[0].function.arguments == '{"query": "reset"}'

SSE_BODY = (
    'data: {"choices":[{"delta":{"role":"assistant"}}]}\n\n'
    'data: {"choices":[{"delta":{"content":"Hel"}}]}\n\n'
    'data: {"choices":[{"delta":{"content":"lo"}}]}\n\n'
    'data: [DONE]\n\n'
)


@respx.mock
async def test_chat_stream_yields_deltas() -> None:
    respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
        return_value=httpx.Response(200, content=SSE_BODY.encode())
    )
    client = OpenRouterClient(api_key="k", model="m")
    parts: list[str] = []
    try:
        async for piece in client.chat_stream([{"role": "user", "content": "hi"}]):
            parts.append(piece)
    finally:
        await client.aclose()
    assert parts == ["Hel", "lo"]


async def test_chat_raises_unknown_model_when_unset() -> None:
    client = OpenRouterClient(api_key="k", model="")
    try:
        with pytest.raises(UnknownModelError, match="CHAT_MODEL"):
            await client.chat([{"role": "user", "content": "hi"}])
    finally:
        await client.aclose()


@respx.mock
async def test_chat_raises_unknown_model_on_invalid_id(
    caplog: pytest.LogCaptureFixture,
) -> None:
    respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
        return_value=httpx.Response(
            400,
            json={"error": {"code": 400, "message": "nope is not a valid model ID"}},
        )
    )
    client = OpenRouterClient(api_key="k", model="nope")
    try:
        with caplog.at_level(logging.ERROR, logger="uvicorn.error"):
            with pytest.raises(UnknownModelError, match="nope"):
                await client.chat([{"role": "user", "content": "hi"}])
    finally:
        await client.aclose()
    assert "nope" in caplog.text


@respx.mock
async def test_chat_raises_http_status_on_unauthorized() -> None:
    respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
        return_value=httpx.Response(
            401,
            json={"error": {"message": "Missing Authentication header"}},
        )
    )
    client = OpenRouterClient(api_key="k", model="m")
    try:
        with pytest.raises(httpx.HTTPStatusError):
            await client.chat([{"role": "user", "content": "hi"}])
    finally:
        await client.aclose()


@respx.mock
async def test_build_client_falls_back_to_default_base_url() -> None:
    route = respx.post(f"{DEFAULT_BASE_URL}/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "x",
                "model": "m",
                "choices": [{"message": {"role": "assistant", "content": "ok"}}],
            },
        )
    )
    client = build_client(Settings(openrouter_api_key="k", chat_model="m"))
    try:
        await client.chat([{"role": "user", "content": "hi"}])
    finally:
        await client.aclose()
    assert route.called


@respx.mock
async def test_chat_stream_raises_unknown_model_on_invalid_id() -> None:
    respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
        return_value=httpx.Response(
            400,
            json={"error": {"code": 400, "message": "nope is not a valid model ID"}},
        )
    )
    client = OpenRouterClient(api_key="k", model="nope")
    try:
        with pytest.raises(UnknownModelError, match="nope"):
            async for _ in client.chat_stream([{"role": "user", "content": "hi"}]):
                pass
    finally:
        await client.aclose()

@respx.mock
async def test_chat_raises_on_http_error() -> None:
    respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
        return_value=httpx.Response(500, json={"error": {"message": "boom"}})
    )
    client = OpenRouterClient(api_key="k", model="m")
    try:
        with pytest.raises(httpx.HTTPStatusError):
            await client.chat([{"role": "user", "content": "hi"}])
    finally:
        await client.aclose()
