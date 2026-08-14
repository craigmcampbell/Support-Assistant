from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from support_assistant.config import get_settings


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    print(f"startup: vault at {settings.vault_path}, model {settings.chat_model}")
    yield
    print("shutdown: cleaning up")

app = FastAPI(title="Support Assistant API", version="0.1.0", lifespan=lifespan)

@app.get("/health")
async def health() -> dict[str, str]:
  return {"status": "ok"}