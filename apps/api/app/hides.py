"""Hides that survive re-chunking.

An admin save of «Общая база одним текстом» deletes and re-creates every general chunk with new ids, and
the importer creates a new version whenever the source files change — both would silently resurrect a chunk
that a merge decision had hidden. So a hide is remembered by CONTENT HASH, not by chunk id, and re-applied
after every re-chunk and publish.
"""
from __future__ import annotations

import hashlib

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import ChunkHide, KnowledgeChunk


def content_sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def remember_hide(db: Session, chunk: KnowledgeChunk, reason: str = "", alert_id: str | None = None) -> str:
    """Record that this exact text must stay hidden, whatever id it gets next time."""
    sha = content_sha(chunk.content)
    if not db.scalar(select(ChunkHide).where(ChunkHide.content_sha == sha)):
        db.add(ChunkHide(
            content_sha=sha,
            topic=chunk.topic,
            title=(chunk.title or "")[:400],
            reason=(reason or "")[:400],
            alert_id=alert_id,
        ))
    chunk.approval_status = "hidden"
    return sha


def apply_hidden_overrides(db: Session, version_id: str) -> int:
    """Re-hide every chunk of the version whose text is on the hide list. Returns how many were hidden."""
    db.flush()  # SessionLocal runs with autoflush=False: pending inserts must be visible to the query
    shas = {h.content_sha: h.topic for h in db.scalars(select(ChunkHide)).all()}
    if not shas:
        return 0
    hidden = 0
    for chunk in db.scalars(select(KnowledgeChunk).where(KnowledgeChunk.version_id == version_id)).all():
        if shas.get(content_sha(chunk.content)) == chunk.topic and chunk.approval_status != "hidden":
            chunk.approval_status = "hidden"
            hidden += 1
    return hidden
