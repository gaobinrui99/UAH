"""Bounded A0 retrieval over a reviewed, synthetic catalog. No external readers."""
from __future__ import annotations

import re
import sqlite3
from typing import Annotated, Literal

from pydantic import Field

from ..goals import TargetId
from ..settings import Strict


Label = Annotated[str, Field(max_length=80, pattern=r"\S")]
Keyword = Annotated[str, Field(pattern=r"^[a-z0-9\u4e00-\u9fff-]{1,32}$")]
Backend = Literal["fts5", "keywords"]


class Query(Strict):
    question: str = Field(max_length=256, pattern=r"\S")
    subject_id: TargetId
    tool: Label
    tool_version: Label


class Citation(Strict):
    knowledge_id: TargetId
    version: int = Field(ge=1)
    chunk_id: TargetId
    source: Label
    section: Label
    text: str = Field(max_length=512, pattern=r"\S")


class Passage(Strict):
    citation: Citation
    tool: Label
    tool_version: Label
    subject_id: TargetId | None
    approved: bool = False
    # Ordered, pre-segmented index terms supplied by the catalog, never by chat.
    terms: tuple[Keyword, ...] = Field(min_length=1, max_length=16)

    @property
    def series(self):
        return self.citation.knowledge_id, self.tool, self.tool_version, self.subject_id


class Result(Strict):
    backend: Backend
    hits: tuple[Citation, ...] = Field(max_length=3)
    gap: Literal["no_match", "needs_observation"] | None


_ALIASES = {
    "缺纸": ("缺纸", "纸不够", "没纸", "纸用完"),
    "停止": ("停止", "停机", "停了"),
    "纸盒": ("纸盒", "纸匣"),
    "空闲": ("空闲", "闲置"),
    "默认": ("默认", "初始值"),
    "卡纸": ("卡纸", "夹纸"),
    "维护码": ("维护码",),
    "外发": ("外发",),
}


def _terms(question: str) -> set[str]:
    words = {term for term, aliases in _ALIASES.items() if any(a in question for a in aliases)}
    # Preserve whole identifiers. An unrecognized code must not accidentally
    # match the known prefix, even if other printer vocabulary is present.
    words.update(re.findall(r"[a-z0-9_-]+", question.casefold()))
    if words == {"停止"} and question != "停止" and not any(
            key in question for key in ("打印", "状态", "停机")):
        return set()
    return words


def _create_fts(db: sqlite3.Connection):
    db.execute("CREATE VIRTUAL TABLE lookup USING fts5(terms)")


class Index:
    """Disposable SQLite index. A trusted caller supplies the catalog and scope."""
    def __init__(self, passages: tuple[Passage, ...], *, use_fts: bool = True):
        self._passages = tuple(passages)
        self._db = sqlite3.connect(":memory:")
        self.backend: Backend = "keywords"
        try:
            if use_fts:
                try:
                    _create_fts(self._db)
                except sqlite3.OperationalError as exc:
                    if "no such module: fts5" not in str(exc):
                        raise
                else:
                    self.backend = "fts5"
            self._build()
        except Exception:
            self._db.close()
            raise

    def _build(self):
        self._db.execute("""CREATE TABLE catalog (
            id INTEGER PRIMARY KEY, subject TEXT, tool TEXT, version TEXT, enabled INTEGER
        )""")
        # Pin the newest approved edition within each scope. Withdrawing a
        # current passage must never bring an obsolete edition back into use.
        latest = {}
        for item in self._passages:
            if item.approved:
                latest[item.series] = max(item.citation.version, latest.get(item.series, 0))
        seen = set()
        for i, item in enumerate(self._passages, 1):
            ref = item.citation
            key = (ref.knowledge_id, ref.version, ref.chunk_id)
            if key in seen:
                raise ValueError("duplicate citation")
            seen.add(key)
            enabled = item.approved and ref.version == latest[item.series]
            self._db.execute("INSERT INTO catalog VALUES (?, ?, ?, ?, ?)",
                             (i, item.subject_id, item.tool, item.tool_version, enabled))
            if self.backend == "fts5" and enabled:
                self._db.execute("INSERT INTO lookup(rowid, terms) VALUES (?, ?)",
                                 (i, " ".join(item.terms)))
        self._db.commit()

    def __enter__(self) -> Index:
        return self

    def __exit__(self, *args):
        self._db.close()

    @property
    def size_bytes(self) -> int:
        pages = self._db.execute("PRAGMA page_count").fetchone()[0]
        return pages * self._db.execute("PRAGMA page_size").fetchone()[0]

    def search(self, req: Query) -> Result:
        # A manual can explain a term, never attest a current reading.
        if any(word in req.question for word in ("现在", "目前", "此刻", "当前", "实时")):
            return Result(backend=self.backend, hits=(), gap="needs_observation")
        words = _terms(req.question)
        if not words:
            return Result(backend=self.backend, hits=(), gap="no_match")

        sql = """SELECT id FROM catalog WHERE enabled = 1
                 AND (subject IS NULL OR subject = ?) AND tool = ? AND version = ?"""
        args = [req.subject_id, req.tool, req.tool_version]
        if self.backend == "fts5":
            # Only normalized, quoted terms enter MATCH. Never pass raw query syntax.
            sql += " AND id IN (SELECT rowid FROM lookup WHERE lookup MATCH ?)"
            args.append(" AND ".join(f'"{word}"' for word in sorted(words)))

        matches = []
        for (i,) in self._db.execute(sql, args):
            item = self._passages[i - 1]
            # Recheck exact membership because FTS may split hyphenated codes.
            if words.issubset(item.terms):
                matches.append(item)
        matches.sort(key=lambda p: (p.terms[0] not in words, p.citation.knowledge_id,
                                    p.citation.chunk_id))
        hits = []
        for item in matches:
            if not any(hit.text == item.citation.text for hit in hits):
                hits.append(item.citation)
            if len(hits) == 3:
                break
        return Result(backend=self.backend, hits=tuple(hits), gap=None if hits else "no_match")

    def verify(self, req: Query, citation: Citation) -> bool:
        """Check the full reference and exact passage against current visible results."""
        return citation in self.search(req).hits

    def revoke(self, citation: Citation):
        """Block the row immediately, even before its FTS entry is rebuilt."""
        for i, item in enumerate(self._passages, 1):
            if item.citation == citation:
                self._db.execute("UPDATE catalog SET enabled=0 WHERE id=?", (i,))
                self._db.commit()
                return
        raise ValueError("unknown citation")
