from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

# A schema-open type for YAML frontmatter we don't own. New keys land here untouched.
Frontmatter = dict[str, Any]

class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    model: str | None = None          # optional per-request model override
    thread_id: str | None = None 


class Source(BaseModel):
    heading: str | None = None
    path: str
    score: float | None = None
    title: str


class ChatResponse(BaseModel):
    answer: str
    thread_id: str
    sources: list[Source] = []


class DocumentMetadata(BaseModel):
    frontmatter: Frontmatter = Field(default_factory=dict)
    headings: list[str] = []
    modified: datetime | None = None
    path: str
    tags: list[str] = []
    title: str

class Chunk(BaseModel):
    heading_path: str
    id: str                            # stable id: "path::heading::index"
    metadata: DocumentMetadata
    text: str