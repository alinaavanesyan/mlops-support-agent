import hashlib
import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Identifier = Annotated[str, Field(min_length=1, max_length=200, pattern=r"^[\w.-]+$")]


def canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


class Document(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    document_id: Identifier
    version: Annotated[int, Field(ge=1)]
    title: Annotated[str, Field(min_length=1, max_length=300)]
    text: Annotated[str, Field(min_length=1)]
    scope: Literal["public", "tenant", "operator"]
    tenant_id: Identifier | None
    status: Literal["current", "obsolete"]
    source_kind: Literal["manual", "imported_note"]

    @model_validator(mode="after")
    def consistent(self):
        if (self.scope == "public") != (self.tenant_id is None):
            raise ValueError("Public documents have no tenant; restricted documents require one")
        if not self.text.strip() or not self.title.strip():
            raise ValueError("Document text and title must not be blank")
        return self

    def immutable(self) -> dict:
        return self.model_dump(exclude={"status"})


def load_corpus(path: Path) -> list[Document]:
    documents = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            raise ValueError(f"Empty JSONL record at line {number}")
        try:
            documents.append(Document.model_validate_json(line))
        except ValueError:
            # Do not echo potentially private text from validation exceptions.
            raise ValueError(f"Invalid knowledge document at line {number}") from None
    validate_corpus(documents)
    return sorted(documents, key=lambda doc: (doc.document_id, doc.version))


def validate_corpus(documents: list[Document]) -> None:
    if not documents:
        raise ValueError("Refusing an empty corpus")
    revisions, current = set(), set()
    for doc in documents:
        key = (doc.document_id, doc.version)
        if key in revisions:
            raise ValueError("Duplicate document revision")
        revisions.add(key)
        if doc.status == "current":
            if doc.document_id in current:
                raise ValueError("Multiple current revisions of one document")
            current.add(doc.document_id)
    for doc in documents:
        if doc.status == "current" and any(
            other.document_id == doc.document_id and other.version > doc.version
            for other in documents
        ):
            raise ValueError("Current revision must be the newest supplied revision")


def chunks(doc: Document, size: int, overlap: int) -> list[dict]:
    """Deterministic character windows; offsets are Python Unicode indices [start, end)."""
    if not 0 <= overlap < size:
        raise ValueError("Require 0 <= chunk_overlap < chunk_chars")
    result = []
    start = 0
    while start < len(doc.text):
        end = min(start + size, len(doc.text))
        # Prefer paragraph/sentence/word boundaries in the latter half of the window.
        if end < len(doc.text):
            for separator in ("\n\n", ". ", "\n", " "):
                split = doc.text.rfind(separator, start + max(size // 2, overlap), end)
                if split >= 0:
                    end = split + len(separator)
                    break
        fragment = {"ordinal": len(result), "start": start, "end": end, "text": doc.text[start:end]}
        fragment["chunk_id"] = digest(
            ["unicode-window-v1", doc.document_id, doc.version, size, overlap, start, end]
        )
        result.append(fragment)
        if end == len(doc.text):
            break
        start = end - overlap
    return result
