"""Deep verification for 'supplement' alerts: is the document chunk really NEW, or already
covered / partially covered / in conflict with the source context?

No external calls: corpus-internal tf-idf + term coverage + value comparison + a retrieval probe
through the app's own lexical search (works in demo mode, where embeddings are off).

Verdicts:
  covered   source already expresses this (a merge would duplicate)
  partial   source covers part of it (merge adds only the uncovered part)
  new       nothing comparable in the source (safe to merge)
  conflict  a value in the document disagrees with a comparable source chunk
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter

from sqlalchemy import select
from sqlalchemy.orm import Session

from .knowledge import _lexical_hits
from .models import KnowledgeChunk, KnowledgeVersion, MergeAlert

STOP = set("""и в во не что он на я с со как а то все она так его но да ты к у же вы за бы по только ее мне
было вот от меня еще нет о из ему теперь когда даже ну вдруг ли если уже или ни быть был него до вас нибудь
опять уж вам ведь там потом себя ничего ей может они тут где есть надо ней для мы тебя их чем была сам чтоб
без будто чего раз себе под будет ж тогда кто этот того потому этого какой совсем ним здесь этом один
почти мой тем чтобы нее сейчас были куда зачем всех никогда можно при наконец два об другой хоть после над
больше тот через эти нас про всего них какая много разве три эту моя впрочем хорошо свою этой перед иногда
лучше чуть том нельзя такой им более всегда конечно всю между также которые который которая которое
конкурс конкурса конкурсе проекта проекте проект заявки заявку заявка музей музея году год также""".split())

MONTHS = {
    "январ": 1, "феврал": 2, "март": 3, "апрел": 4, "ма": 5, "июн": 6,
    "июл": 7, "август": 8, "сентябр": 9, "октябр": 10, "ноябр": 11, "декабр": 12,
}
# year is REQUIRED and must look like a year (2000-2100); this alone kills phone numbers and money
DATE = re.compile(
    r"\b(\d{1,2})[.\s](?:(\d{1,2})|(" + "|".join(MONTHS) + r")[а-яё]*)[.\s](\d{4})\b", re.I)
SUM = re.compile(r"(\d[\d\u00a0\s]{2,14}?)\s*(?:руб|₽|млн|миллион)", re.I)
PCT = re.compile(r"(\d{1,3})\s*%|(\d{1,3})\s*\([а-яё]+\)\s*процент", re.I)


def _canon_date(m: re.Match) -> str | None:
    day = int(m.group(1))
    month = int(m.group(2)) if m.group(2) else MONTHS.get(m.group(3).lower()[:6]) if m.group(3) else None
    year = int(m.group(4))
    if not month or not (1 <= day <= 31) or not (1 <= month <= 12) or not (2000 <= year <= 2100):
        return None
    return "%04d-%02d-%02d" % (year, month, day)


def _canon_sum(m: re.Match) -> str | None:
    digits = re.sub(r"\D", "", m.group(1))
    value = int(digits) if digits else 0
    return str(value) if value >= 100000 else None   # ignore small per-diem figures


def _canon_pct(m: re.Match) -> str | None:
    raw = m.group(1) or m.group(2)
    value = int(raw) if raw else None
    return str(value) if value is not None and 0 < value <= 100 else None


def toks(text: str) -> list[str]:
    return [t for t in re.findall(r"[а-яa-z0-9]+", text.lower().replace("ё", "е")) if len(t) >= 4 and t not in STOP]


def shingles(words: list[str], n: int = 5) -> set[tuple[str, ...]]:
    return {tuple(words[i:i + n]) for i in range(len(words) - n + 1)}


def values(text: str) -> dict[str, set[str]]:
    dates = {d for d in (_canon_date(m) for m in DATE.finditer(text)) if d}
    sums = {s for s in (_canon_sum(m) for m in SUM.finditer(text)) if s}
    pcts = {p for p in (_canon_pct(m) for m in PCT.finditer(text)) if p}
    return {"dates": dates, "sums": sums, "pcts": pcts}


def build_vectors(chunks: list[KnowledgeChunk]) -> tuple[dict[str, Counter], dict[str, float]]:
    tfs, df = {}, Counter()
    for c in chunks:
        tf = Counter(toks(c.content))
        tfs[c.id] = tf
        for t in tf:
            df[t] += 1
    n = max(1, len(chunks))
    idf = {t: math.log((n + 1) / (d + 1)) + 1 for t, d in df.items()}
    return tfs, idf


def cosine(a: Counter, b: Counter, idf: dict[str, float]) -> float:
    if not a or not b:
        return 0.0
    dot = sum(a[t] * b[t] * idf.get(t, 1.0) ** 2 for t in a if t in b)
    na = math.sqrt(sum((a[t] * idf.get(t, 1.0)) ** 2 for t in a))
    nb = math.sqrt(sum((b[t] * idf.get(t, 1.0)) ** 2 for t in b))
    return dot / (na * nb) if na and nb else 0.0


def deep_check(db: Session, alert: MergeAlert, source: list[KnowledgeChunk],
               tfs: dict[str, Counter], idf: dict[str, float]) -> dict:
    doc = db.get(KnowledgeChunk, alert.doc_chunk_id)
    if not doc:
        return {"verdict": "unknown", "reason": "document chunk missing"}

    dt = Counter(toks(doc.content))
    dsh = shingles(toks(doc.content))
    dv = values(doc.content)

    scored = []
    for c in source:
        st = tfs.get(c.id, Counter())
        if not st:
            continue
        term_cov = len(set(dt) & set(st)) / max(1, len(set(dt)))
        sh_cov = len(dsh & shingles(toks(c.content))) / max(1, len(dsh))
        cos = cosine(dt, st, idf)
        scored.append({
            "chunk_id": c.id, "title": c.title[:120],
            "term_coverage": round(term_cov, 3), "shingle_coverage": round(sh_cov, 3),
            "cosine": round(cos, 3), "combined": round(0.5 * term_cov + 0.3 * cos + 0.2 * sh_cov, 3),
        })
    scored.sort(key=lambda s: -s["combined"])
    best = scored[0] if scored else None

    # value conflicts against the closest source chunks
    conflicts = []
    for cand in scored[:5]:
        if cand["term_coverage"] < 0.55:
            continue
        src = next(c for c in source if c.id == cand["chunk_id"])
        sv = values(src.content)
        for field in ("dates", "sums", "pcts"):
            if dv[field] and sv[field] and dv[field] != sv[field]:
                conflicts.append({"field": field, "source": ", ".join(sorted(sv[field])[:3]),
                                  "document": ", ".join(sorted(dv[field])[:3]),
                                  "source_chunk": src.title[:100]})

    # which document key terms are absent from the whole source
    src_terms = set().union(*[set(t) for t in tfs.values()]) if tfs else set()
    new_terms = [t for t, _ in dt.most_common(40) if t not in src_terms][:12]

    # retrieval probe: can the current index answer this section at all?
    probe_q = f"{doc.title.split('(')[0].strip()} {doc.content[:160]}"
    probe = _lexical_hits(source, probe_q, 3)
    probe_hits = [{"title": h.chunk.title[:100], "score": round(h.score, 1)} for h in probe]

    # cosine alone is not evidence of coverage: legal boilerplate shares vocabulary across sections.
    if conflicts:
        verdict = "conflict"
    elif best and (best["shingle_coverage"] >= 0.35
                   or (best["term_coverage"] >= 0.70 and best["cosine"] >= 0.45)):
        verdict = "covered"
    elif best and (best["term_coverage"] >= 0.45
                   or (best["cosine"] >= 0.55 and best["term_coverage"] >= 0.30)):
        verdict = "partial"
    else:
        verdict = "new"

    return {
        "verdict": verdict,
        "best_match": best,
        "alternatives": scored[1:4],
        "conflicts": conflicts,
        "new_terms": new_terms,
        "retrieval_probe": {"query_preview": probe_q[:140], "top": probe_hits},
        "method": "corpus tf-idf + term/shingle coverage + value diff + lexical probe (demo-safe)",
    }


def deep_check_all(db: Session, kinds: tuple[str, ...] = ("supplement",)) -> dict:
    version = db.scalar(select(KnowledgeVersion).where(KnowledgeVersion.status == "published"))
    if not version:
        return {"error": "no published version"}
    chunks = list(db.scalars(select(KnowledgeChunk).where(KnowledgeChunk.version_id == version.id)).all())
    source = [c for c in chunks if c.topic == "general" and "(раздел" not in c.title]
    tfs, idf = build_vectors(source)

    alerts = list(db.scalars(select(MergeAlert).where(MergeAlert.status == "pending",
                                                      MergeAlert.kind.in_(kinds))).all())
    counts: Counter[str] = Counter()
    for a in alerts:
        result = deep_check(db, a, source, tfs, idf)
        a.verdict = result["verdict"]
        a.deep_check_json = json.dumps(result, ensure_ascii=False)
        counts[result["verdict"]] += 1
    db.commit()
    return {"checked": len(alerts), "verdicts": dict(counts), "source_chunks": len(source)}
