import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse

from support_assistant.config import get_settings
from support_assistant.llm import (
    OpenRouterClient,
    UnknownModelError,
    build_client,
    to_chat_response,
)
from support_assistant.schemas import ChatRequest, ChatResponse


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    # Build the client only if a key is configured; otherwise None (dev/test without a key).
    llm = build_client(settings) if settings.openrouter_api_key else None
    app.state.llm = llm
    print(f"startup: llm={'on' if llm else 'OFF (no OPENROUTER_API_KEY)'}")
    yield
    if llm is not None:
        await llm.aclose()
    print("shutdown: closing up")


app = FastAPI(title="Support Assistant API", version="0.2.0", lifespan=lifespan)


def get_llm(request: Request) -> OpenRouterClient | None:
    llm: OpenRouterClient | None = request.app.state.llm
    return llm

def _sse(payload: dict[str, str]) -> str:
    """Wrap a dict as one SSE 'data:' event (trailing blank line required)."""
    return f"data: {json.dumps(payload)}\n\n"

@app.post("/chat/stream")
async def chat_stream_endpoint(
    req: ChatRequest,
    llm: OpenRouterClient | None = Depends(get_llm),
) -> StreamingResponse:
    if llm is None:
        raise HTTPException(status_code=503, detail="LLM not configured (set OPENROUTER_API_KEY)")

    async def event_stream() -> AsyncIterator[str]:
        try:
            async for delta in llm.chat_stream([{"role": "user", "content": req.message}]):
                yield _sse({"type": "delta", "content": delta})
            yield _sse({"type": "done"})
        except Exception as exc:
            yield _sse({"type": "error", "message": str(exc)})

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/chat", response_model=ChatResponse)
async def chat(
    req: ChatRequest,
    llm: OpenRouterClient | None = Depends(get_llm),
) -> ChatResponse:
    if llm is None:
        raise HTTPException(status_code=503, detail="LLM not configured (set OPENROUTER_API_KEY)")
    try:
        completion = await llm.chat([{"role": "user", "content": req.message}])
    except UnknownModelError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return to_chat_response(completion, thread_id=req.thread_id or "dev")