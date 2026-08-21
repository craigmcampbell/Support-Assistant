from collections.abc import AsyncIterator

from fastapi.testclient import TestClient

from support_assistant.app import app, get_llm
from support_assistant.llm import UnknownModelError


class FakeLLM:
    async def chat(self, messages: object, **kwargs: object) -> object:
        from support_assistant.llm import AssistantMessage, ChatCompletion, CompletionChoice
        return ChatCompletion(
            id="fake", model="fake",
            choices=[
                CompletionChoice(
                    message=AssistantMessage(role="assistant", content="hi from fake")
                )
            ],
        )

    async def chat_stream(self, messages: object, **kwargs: object) -> AsyncIterator[str]:
        for piece in ["Hel", "lo"]:
            yield piece

    async def aclose(self) -> None:
        pass


class BadModelLLM:
    async def chat(self, messages: object, **kwargs: object) -> object:
        raise UnknownModelError("nope", "is not a valid model ID")

    async def aclose(self) -> None:
        pass


def test_chat_returns_answer() -> None:
    app.dependency_overrides[get_llm] = lambda: FakeLLM()
    try:
        with TestClient(app) as client:                 # context manager triggers lifespan
            resp = client.post("/chat", json={"message": "hello"})
    finally:
        app.dependency_overrides.clear()

    assert resp.status_code == 200
    assert resp.json()["answer"] == "hi from fake"


def test_chat_maps_unknown_model_to_400() -> None:
    app.dependency_overrides[get_llm] = lambda: BadModelLLM()
    try:
        with TestClient(app) as client:
            resp = client.post("/chat", json={"message": "hello"})
    finally:
        app.dependency_overrides.clear()

    assert resp.status_code == 400
    assert "nope" in resp.json()["detail"]

def test_chat_stream_returns_sse_events() -> None:
    app.dependency_overrides[get_llm] = lambda: FakeLLM()
    try:
        with TestClient(app) as client:
            resp = client.post("/chat/stream", json={"message": "hi"})
    finally:
        app.dependency_overrides.clear()

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert 'data: {"type": "delta", "content": "Hel"}' in resp.text
    assert 'data: {"type": "delta", "content": "lo"}' in resp.text
    assert '{"type": "done"}' in resp.text

def test_chat_503_when_no_llm_configured() -> None:
    app.dependency_overrides[get_llm] = lambda: None
    try:
        with TestClient(app) as client:
            resp = client.post("/chat", json={"message": "hi"})
    finally:
        app.dependency_overrides.clear()
    assert resp.status_code == 503