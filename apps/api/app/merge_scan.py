"""Merge-alert detection between the ingested document and the base knowledge source.

Kinds:
  duplicate     base chunk largely restated by the document (>=50% 5-gram coverage)
  conflict      overlapping pair where extracted values differ      -> policy: take PDF
  supplement    document content with no base counterpart (<10% coverage) -> policy: keep document
  unconfirmed   base asserts values the document never states        -> policy: keep base, flag

Scan is idempotent: alerts are keyed by fingerprint, resolved ones are never overwritten.
"""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import KnowledgeChunk, KnowledgeVersion, MergeAlert, utcnow

DOC_TITLE_MARK = "(раздел"
DATE = re.compile(r"\b\d{1,2}[.\s](?:\d{1,2}|январ|феврал|март|апрел|ма[йя]|июн|июл|август|сентябр|октябр|ноябр|декабр)\w*[.\s]\d{2,4}\b", re.I)
SUM = re.compile(r"\b\d[\d\s]{0,12}(?:000|млн|миллион\w*)\b", re.I)
PCT = re.compile(r"\b\d{1,3}\s?%|\b\d{1,3}\s?\([а-яё]+\)\s?процент\w*", re.I)
YEAR = re.compile(r"\b20\d{2}\b")


def tokens(text: str) -> list[str]:
    return re.findall(r"[а-яa-z0-9]+", text.lower().replace("ё", "е"))


def shingles(words: list[str], n: int = 5) -> set[tuple[str, ...]]:
    return {tuple(words[i:i + n]) for i in range(len(words) - n + 1)}


def values(text: str) -> dict[str, list[str]]:
    def norm(values_: list[str]) -> list[str]:
        out, seen = [], set()
        for v in values_:
            v = re.sub(r"\s+", " ", v).strip()
            if v and v.lower() not in seen:
                seen.add(v.lower())
                out.append(v)
        return out

    return {
        "dates": norm([m.group(0) for m in DATE.finditer(text)]),
        "sums": norm([m.group(0) for m in SUM.finditer(text)]),
        "pcts": norm([m.group(0) for m in PCT.finditer(text)]),
    }


def digits(value: str) -> str:
    return re.sub(r"[^\d]", "", value)


def fingerprint(kind: str, doc_id: str, base_id: str | None, field: str, base_value: str, pdf_value: str) -> str:
    raw = "|".join([kind, doc_id, base_id or "-", field, base_value, pdf_value])
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


PATTERN_LABELS = [
    "сроки приёма заявок",
    "дата в формате ДД.ММ.ГГГГ",
    "срок «не позднее <дата> <год>»",
    "трудоустройство не позднее …",
]

INTERNAL_PATTERNS = [
    r"(?:с|до)\s+\d{1,2}\s+(?:апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)\s+20\d{2}",
    r"(?:не позднее|не ранее)\s+\d{1,2}[.\s]\d{1,2}[.\s]20\d{2}",
    r"(?:не позднее|не ранее)\s+\d{1,2}\s+(?:апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)\s+20\d{2}",
    r"трудоустройство не позднее[^;.]{0,40}20\d{2}",
]


def scan_internal(db: Session, base: list, add) -> int:
    """Base asserts the same kind of value with different years in different chunks."""
    found = 0
    for idx, pattern in enumerate(INTERNAL_PATTERNS):
        by_year: dict[str, tuple[str, str]] = {}
        for chunk in base:
            text = re.sub(r"\s+", " ", chunk.content)
            for m in re.finditer(pattern, text, re.I):
                tail = text[m.start(): m.start() + 80]
                y = YEAR.search(tail)
                if y and y.group(0) not in by_year:
                    by_year[y.group(0)] = (chunk.id, text[m.start(): m.start() + 160])
        if len(by_year) < 2:
            continue
        years = sorted(by_year)
        old_year, new_year = years[0], years[-1]
        old_id, old_ex = by_year[old_year]
        new_id, new_ex = by_year[new_year]
        add("internal", None, None, "dates", old_year, new_year, 0.0, "high", "hide_base",
            doc_chunk_id="pattern:%d" % idx, base_chunk_id=old_id,
            base_excerpt=old_ex, pdf_excerpt=new_ex,
            title="База противоречит себе: %s (%s)" % (PATTERN_LABELS[idx], ", ".join(years)),
            extra_fp=new_id)
        found += 1
    return found


def _excerpt(text: str, needle: str | None, width: int = 240) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    if needle:
        i = text.lower().find(needle.lower())
        if i >= 0:
            return text[max(0, i - width // 3): i + width]
    return text[:width]


def scan(db: Session) -> dict:
    version = db.scalar(select(KnowledgeVersion).where(KnowledgeVersion.status == "published"))
    if not version:
        return {"version": None, "created": 0, "skipped": 0, "scanned": 0}

    chunks = list(db.scalars(select(KnowledgeChunk).where(KnowledgeChunk.version_id == version.id)).all())
    docs = [c for c in chunks if DOC_TITLE_MARK in c.title and c.topic == "general"]
    # Merge scope is the SOURCE context only (topic='general'). The qa layer is curated answer text:
    # it is edited through the qa editor and is never hidden or rewritten by document merging.
    base = [c for c in chunks if c.topic == "general" and c not in docs]
    if not docs or not base:
        return {"version": version.id, "created": 0, "skipped": 0, "scanned": len(chunks),
                "note": "no document chunks or no base chunks"}

    base_sh = {c.id: shingles(tokens(c.content)) for c in base}
    doc_sh = {c.id: shingles(tokens(c.content)) for c in docs}

    # best base counterpart for every document chunk
    best: dict[str, tuple[float, KnowledgeChunk]] = {}
    for d in docs:
        ds = doc_sh[d.id]
        if not ds:
            continue
        scored = [(len(ds & base_sh[b.id]) / len(base_sh[b.id]), b) for b in base if base_sh[b.id]]
        if scored:
            best[d.id] = max(scored, key=lambda p: p[0])

    existing = {a.fingerprint: a for a in db.scalars(select(MergeAlert)).all()}
    created = skipped = 0

    def add(kind: str, doc, b, field: str, base_value: str,
            pdf_value: str, coverage: float, severity: str, action: str,
            doc_chunk_id: str | None = None, base_chunk_id: str | None = None,
            base_excerpt: str = "", pdf_excerpt: str = "", title: str = "",
            extra_fp: str = "") -> None:
        nonlocal created, skipped
        doc_id = doc_chunk_id if doc_chunk_id is not None else (doc.id if doc else "-")
        base_id = base_chunk_id if base_chunk_id is not None else (b.id if b else None)
        fp = fingerprint(kind, doc_id + (":" + extra_fp if extra_fp else ""), base_id, field, base_value, pdf_value)
        if fp in existing:
            skipped += 1
            return
        db.add(MergeAlert(
            fingerprint=fp, kind=kind, severity=severity, status="pending", proposed_action=action,
            doc_chunk_id=doc_id, base_chunk_id=base_id,
            title=title or (doc.title if doc else ""), doc_title=doc.title if doc else "",
            base_excerpt=base_excerpt or (_excerpt(b.content, base_value if base_value else None) if b else ""),
            pdf_excerpt=pdf_excerpt or (_excerpt(doc.content, pdf_value if pdf_value else None) if doc else ""),
            field=field, base_value=base_value, pdf_value=pdf_value, coverage=round(coverage, 3),
        ))
        created += 1

    for d in docs:
        cov, b = best.get(d.id, (0.0, None))
        if b is not None and cov >= 0.5:
            add("duplicate", d, b, "text", "", "", cov, "medium", "hide_base")
        elif cov < 0.10:
            # no counterpart exists: report the document chunk itself, not a nearest unrelated base row
            add("supplement", d, None, "text", "", "", cov, "low", "keep_document")
        if b is None or cov < 0.2:
            continue
        bv, dv = values(b.content), values(d.content)
        for field in ("dates", "sums", "pcts"):
            bs, ds_ = {digits(v) for v in bv[field]}, {digits(v) for v in dv[field]}
            if bs and ds_ and bs != ds_:
                add("conflict", d, b, field, ", ".join(bv[field][:3]), ", ".join(dv[field][:3]),
                    cov, "high", "take_pdf")
            elif bs and not ds_:
                add("unconfirmed", d, b, field, ", ".join(bv[field][:3]), "", cov, "low", "keep_base")

    internal = scan_internal(db, base, add)

    db.commit()

    summary = defaultdict(int)
    for a in db.scalars(select(MergeAlert)).all():
        summary[a.kind + "/" + a.status] += 1
    return {"version": version.id, "scanned": len(chunks), "document_chunks": len(docs),
            "base_chunks": len(base), "created": created, "skipped": skipped, "internal_conflicts": internal, "counts": dict(summary),
            "at": utcnow().isoformat()}
