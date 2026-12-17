import argparse
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from nimbusdesk.db import build_engine
from nimbusdesk.rag.corpus import Document, chunks, digest, load_corpus, validate_corpus
from nimbusdesk.rag.embeddings import Embedder, LocalEmbedder, vectors
from nimbusdesk.rag.models import Chunk, Generation, Head, Revision
from nimbusdesk.settings import Settings


def pipeline(config: dict) -> dict:
    if config.get("ranking", "dense") not in {"dense", "hybrid"}:
        raise ValueError("Unknown ranking algorithm")
    if config["dimensions"] != 384:
        raise ValueError("The current schema requires 384-dimensional embeddings")
    if not 0 <= config["chunk_overlap"] < config["chunk_chars"]:
        raise ValueError("Invalid chunk size/overlap")
    if not 1 <= config["top_k"] <= 20 or not -1 <= config["min_score"] <= 1:
        raise ValueError("Invalid retrieval limits")
    if not 2 <= config["context_chars"] <= 32000 or not 1 <= config["max_tokens"] <= 512:
        raise ValueError("Invalid context/token budget")
    return {
        **{
            key: config[key]
            for key in (
                "model",
                "model_revision",
                "dimensions",
                "max_tokens",
                "chunk_chars",
                "chunk_overlap",
            )
        },
        "visibility": "public-current",
        "algorithm": "unicode-window-v1/e5-quantized-masked-mean-l2-v1/title-newline-text",
    }


def publish(engine, documents: list[Document], embedder: Embedder, config: dict) -> dict:
    validate_corpus(documents)
    documents = sorted(documents, key=lambda doc: (doc.document_id, doc.version))
    signature = pipeline(config)
    eligible = [d for d in documents if d.scope == "public" and d.status == "current"]
    manifest = [doc.model_dump() for doc in eligible]
    index_id = digest([manifest, signature, digest([d.model_dump() for d in documents])])
    with Session(engine) as db:
        if db.get(Head, 1) and db.get(Head, 1).index_id == index_id:
            return {"index_id": index_id, "changed": False}

    # Expensive computation precedes publication; failures cannot change the active index.
    rows, passages = [], []
    for doc in eligible:
        for fragment in chunks(doc, config["chunk_chars"], config["chunk_overlap"]):
            rows.append(
                Chunk(
                    index_id=index_id,
                    **fragment,
                    **doc.model_dump(exclude={"text"}),
                )
            )
            passages.append(doc.title + "\n" + fragment["text"])
    encoded = vectors(embedder.embed(passages), len(rows), config["dimensions"]) if rows else []
    for row, vector in zip(rows, encoded, strict=True):
        row.embedding = vector.tolist()

    with Session(engine) as db, db.begin():
        head = db.scalar(select(Head).where(Head.id == 1).with_for_update())
        if head is None:
            raise ValueError("Run retrieval migrations before indexing")
        if head.index_id == index_id:
            return {"index_id": index_id, "changed": False}
        # A document version is immutable, including its access labels. Reject stale
        # publishers even if another publisher committed while embeddings were computed.
        for doc in documents:
            known = db.get(Revision, (doc.document_id, doc.version))
            if known and known.content_sha256 != digest(doc.immutable()):
                raise ValueError("Document revision changed: increment its version")
            newest = db.scalar(
                select(Revision.version)
                .where(Revision.document_id == doc.document_id)
                .order_by(Revision.version.desc())
                .limit(1)
            )
            if doc.status == "current" and newest is not None and doc.version < newest:
                raise ValueError("Refusing to reactivate an older document version")
            if known is None:
                db.add(
                    Revision(
                        document_id=doc.document_id,
                        version=doc.version,
                        content=doc.immutable(),
                        content_sha256=digest(doc.immutable()),
                    )
                )
        db.flush()
        if db.get(Generation, index_id) is None:
            db.add(
                Generation(
                    index_id=index_id,
                    pipeline_sha256=digest(signature),
                    manifest=manifest,
                    pipeline=signature,
                )
            )
            db.flush()
            db.add_all(rows)
            db.flush()
        head.index_id = index_id
    return {"index_id": index_id, "changed": True, "documents": len(eligible), "chunks": len(rows)}


def main():
    parser = argparse.ArgumentParser(description="Atomically publish a full knowledge snapshot")
    parser.add_argument("--source", type=Path, default=Path("data/knowledge.jsonl"))
    parser.add_argument("--download-model", action="store_true")
    args = parser.parse_args()
    settings = Settings.from_env()
    config = settings.configuration()["retrieval"]
    engine = build_engine(settings.database_url)
    try:
        embedder = LocalEmbedder(config)
        # Restore a missing cache even when the corpus has already been published.
        if not embedder.available():
            embedder.files(download=args.download_model)
        print(
            publish(
                engine,
                load_corpus(args.source),
                embedder,
                config,
            )
        )
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
