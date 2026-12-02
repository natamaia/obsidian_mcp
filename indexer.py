"""SQLite FTS5 (BM25) + TF-IDF (NumPy) + Wikilink Graph Hybrid RAG Engine."""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from parser import normalize_text, parse_note, tokenize

IGNORED_DIRS: frozenset[str] = frozenset(
    {".obsidian", ".obsidian-rag", ".git", ".trash", "node_modules", "__pycache__", ".venv"}
)

SCHEMA_VERSION = "1"

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notes (
    path TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    stem TEXT NOT NULL,
    folder TEXT NOT NULL,
    mtime_ns INTEGER NOT NULL,
    size INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    note_type TEXT NOT NULL DEFAULT 'note',
    frontmatter_json TEXT NOT NULL,
    tags_json TEXT NOT NULL,
    aliases_json TEXT NOT NULL,
    headings_json TEXT NOT NULL,
    word_count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    note_path TEXT NOT NULL REFERENCES notes(path) ON DELETE CASCADE,
    chunk_index INTEGER NOT NULL,
    heading TEXT NOT NULL,
    heading_path TEXT NOT NULL,
    content TEXT NOT NULL,
    token_count INTEGER NOT NULL,
    tf_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_chunks_note_path ON chunks(note_path);

CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    title,
    heading_path,
    tags,
    content,
    tokenize='unicode61 remove_diacritics 2'
);

CREATE TABLE IF NOT EXISTS links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_path TEXT NOT NULL REFERENCES notes(path) ON DELETE CASCADE,
    target_raw TEXT NOT NULL,
    target_path TEXT,
    heading TEXT,
    alias TEXT,
    link_type TEXT NOT NULL DEFAULT 'wikilink'
);

CREATE INDEX IF NOT EXISTS idx_links_source ON links(source_path);
CREATE INDEX IF NOT EXISTS idx_links_target ON links(target_path);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _sanitize_fts_token(tok: str) -> str:
    # Keep alphanumeric characters only for safe FTS5 token queries.
    cleaned = "".join(ch for ch in tok if ch.isalnum())
    return cleaned


class VaultIndex:
    """Incremental SQLite + TF-IDF + Link Graph RAG index over an Obsidian vault."""

    def __init__(self, vault_path: str | Path, db_path: str | Path | None = None) -> None:
        self.vault_path = Path(vault_path).expanduser().resolve()
        self.db_path = (
            Path(db_path).expanduser().resolve()
            if db_path
            else self.vault_path / ".obsidian-rag" / "index.db"
        )
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA_SQL)
        self._check_schema_version()

        # In-memory TF-IDF cache (rebuilt lazily when index changes)
        self._tfidf_dirty = True
        self._vocab: dict[str, int] = {}
        self._idf: np.ndarray | None = None
        self._chunk_ids: list[int] = []
        self._chunk_note_paths: list[str] = []
        self._chunk_matrix: np.ndarray | None = None  # L2-normalized dense (N_chunks x V) for small/med vaults

    def close(self) -> None:
        self.conn.close()

    def _check_schema_version(self) -> None:
        row = self.conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        if not row or row["value"] != SCHEMA_VERSION:
            self.conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)",
                (SCHEMA_VERSION,),
            )
            self.conn.commit()

    def _iter_vault_markdown(self) -> list[tuple[str, Path]]:
        files: list[tuple[str, Path]] = []
        if not self.vault_path.exists():
            return files

        def _walk(directory: Path) -> None:
            for entry in sorted(directory.iterdir(), key=lambda p: p.name.lower()):
                if entry.is_dir():
                    if entry.name in IGNORED_DIRS or entry.name.startswith("."):
                        continue
                    _walk(entry)
                elif entry.is_file() and entry.suffix.lower() == ".md":
                    rel = entry.relative_to(self.vault_path).as_posix()
                    files.append((rel, entry))

        _walk(self.vault_path)
        return files

    def sync(self, *, force: bool = False) -> dict[str, Any]:
        """Incrementally index added, modified, and deleted Markdown files."""
        t0 = time.perf_counter()
        existing: dict[str, tuple[int, int, str]] = {}
        if not force:
            for row in self.conn.execute("SELECT path, mtime_ns, size, sha256 FROM notes"):
                existing[row["path"]] = (row["mtime_ns"], row["size"], row["sha256"])
        else:
            self.conn.execute("DELETE FROM links")
            self.conn.execute("DELETE FROM chunks")
            self.conn.execute("DELETE FROM chunks_fts")
            self.conn.execute("DELETE FROM notes")

        disk_files = self._iter_vault_markdown()
        disk_map = dict(disk_files)

        added = 0
        updated = 0
        deleted = 0
        unchanged = 0

        # Remove deleted notes
        if not force:
            for rel_path in list(existing.keys()):
                if rel_path not in disk_map:
                    self._delete_note_rows(rel_path)
                    deleted += 1

        # Add or update changed notes
        for rel_path, full_path in disk_files:
            try:
                st = full_path.stat()
            except OSError:
                continue

            prev = existing.get(rel_path)
            if not force and prev and prev[0] == st.st_mtime_ns and prev[1] == st.st_size:
                unchanged += 1
                continue

            raw = full_path.read_text(encoding="utf-8", errors="replace")
            digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
            if not force and prev and prev[2] == digest:
                # Only mtime changed, content identical
                self.conn.execute(
                    "UPDATE notes SET mtime_ns = ?, size = ? WHERE path = ?",
                    (st.st_mtime_ns, st.st_size, rel_path),
                )
                unchanged += 1
                continue

            self._upsert_note(rel_path, full_path, raw, st.st_mtime_ns, st.st_size, digest)
            if prev:
                updated += 1
            else:
                added += 1

        changed = added > 0 or updated > 0 or deleted > 0 or force
        if changed:
            self._resolve_all_links()
            self._tfidf_dirty = True

        self.conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES('last_sync', ?)",
            (_now_iso(),),
        )
        self.conn.commit()
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)

        return {
            "added": added,
            "updated": updated,
            "deleted": deleted,
            "unchanged": unchanged,
            "total_notes": len(disk_files),
            "elapsed_ms": elapsed_ms,
        }

    def _delete_note_rows(self, rel_path: str) -> None:
        chunk_ids = [
            r["id"] for r in self.conn.execute("SELECT id FROM chunks WHERE note_path = ?", (rel_path,))
        ]
        for cid in chunk_ids:
            self.conn.execute("DELETE FROM chunks_fts WHERE rowid = ?", (cid,))
        self.conn.execute("DELETE FROM notes WHERE path = ?", (rel_path,))

    def _upsert_note(
        self,
        rel_path: str,
        full_path: Path,
        raw: str,
        mtime_ns: int,
        size: int,
        digest: str,
    ) -> None:
        self._delete_note_rows(rel_path)
        parsed = parse_note(raw, fallback_title=full_path.stem)
        folder = str(Path(rel_path).parent.as_posix())
        if folder == ".":
            folder = ""
        note_type = str(parsed.frontmatter.get("type") or "note").strip().lower()
        updated_at = str(
            parsed.frontmatter.get("updated")
            or datetime.fromtimestamp(mtime_ns / 1e9, tz=timezone.utc).date().isoformat()
        )

        self.conn.execute(
            """
            INSERT INTO notes(
                path, title, stem, folder, mtime_ns, size, sha256, note_type,
                frontmatter_json, tags_json, aliases_json, headings_json, word_count, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rel_path,
                parsed.title,
                full_path.stem,
                folder,
                mtime_ns,
                size,
                digest,
                note_type,
                json.dumps(parsed.frontmatter, ensure_ascii=False),
                json.dumps(parsed.tags, ensure_ascii=False),
                json.dumps(parsed.aliases, ensure_ascii=False),
                json.dumps(parsed.headings, ensure_ascii=False),
                parsed.word_count,
                updated_at,
            ),
        )

        tags_str = " ".join(parsed.tags)
        for chunk in parsed.chunks:
            # Include title, heading_path, tags with gentle repetition for TF-IDF term frequency
            toks = (
                tokenize(parsed.title) * 2
                + tokenize(chunk.heading_path)
                + tokenize(tags_str)
                + tokenize(chunk.content)
            )
            tf = dict(Counter(toks))
            cur = self.conn.execute(
                """
                INSERT INTO chunks(note_path, chunk_index, heading, heading_path, content, token_count, tf_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rel_path,
                    chunk.chunk_index,
                    chunk.heading,
                    chunk.heading_path,
                    chunk.content,
                    chunk.token_count,
                    json.dumps(tf, ensure_ascii=False),
                ),
            )
            chunk_id = cur.lastrowid
            self.conn.execute(
                "INSERT INTO chunks_fts(rowid, title, heading_path, tags, content) VALUES (?, ?, ?, ?, ?)",
                (chunk_id, parsed.title, chunk.heading_path, tags_str, chunk.content),
            )

        for link in parsed.links:
            self.conn.execute(
                """
                INSERT INTO links(source_path, target_raw, target_path, heading, alias, link_type)
                VALUES (?, ?, NULL, ?, ?, ?)
                """,
                (rel_path, link.target_raw, link.heading, link.alias, link.link_type),
            )

    def _build_lookup_table(self) -> dict[str, str]:
        """Build case/accent-insensitive resolution map: relpath/stem/title/alias -> note path."""
        lookup: dict[str, str] = {}
        rows = self.conn.execute("SELECT path, title, stem, aliases_json FROM notes").fetchall()
        # Priority: exact path > path without .md > stem > title > alias
        for row in rows:
            p = row["path"]
            lookup[normalize_text(p)] = p
            if p.lower().endswith(".md"):
                lookup[normalize_text(p[:-3])] = p
        for row in rows:
            p = row["path"]
            lookup.setdefault(normalize_text(row["stem"]), p)
        for row in rows:
            p = row["path"]
            lookup.setdefault(normalize_text(row["title"]), p)
        for row in rows:
            p = row["path"]
            for alias in json.loads(row["aliases_json"]):
                lookup.setdefault(normalize_text(alias), p)
        return lookup

    def resolve_note_ref(self, ref: str) -> str | None:
        """Resolve a path, stem, title, or alias to a vault-relative Markdown path."""
        self.sync()
        key = normalize_text(ref.strip().strip("[]"))
        if not key:
            return None
        lookup = self._build_lookup_table()
        if key in lookup:
            return lookup[key]
        if key.endswith(".md") and key[:-3] in lookup:
            return lookup[key[:-3]]
        return None

    def _resolve_all_links(self) -> None:
        lookup = self._build_lookup_table()
        link_rows = self.conn.execute("SELECT id, target_raw FROM links").fetchall()
        updates: list[tuple[str | None, int]] = []
        for row in link_rows:
            raw = row["target_raw"].strip()
            k = normalize_text(raw)
            resolved = lookup.get(k)
            if not resolved and k.endswith(".md"):
                resolved = lookup.get(k[:-3])
            if not resolved and "/" in k:
                resolved = lookup.get(k.rsplit("/", 1)[-1])
            updates.append((resolved, row["id"]))
        self.conn.executemany("UPDATE links SET target_path = ? WHERE id = ?", updates)

    def _ensure_tfidf_cache(self) -> None:
        if not self._tfidf_dirty and self._chunk_matrix is not None:
            return

        rows = self.conn.execute("SELECT id, note_path, tf_json FROM chunks ORDER BY id").fetchall()
        self._chunk_ids = [r["id"] for r in rows]
        self._chunk_note_paths = [r["note_path"] for r in rows]

        if not rows:
            self._vocab = {}
            self._idf = np.zeros(0, dtype=np.float32)
            self._chunk_matrix = np.zeros((0, 0), dtype=np.float32)
            self._tfidf_dirty = False
            return

        tfs: list[dict[str, int]] = [json.loads(r["tf_json"]) for r in rows]
        df: Counter[str] = Counter()
        for tf in tfs:
            for term in tf:
                df[term] += 1

        # Cap vocabulary at top 25k terms by document frequency if vault gets huge
        if len(df) > 25000:
            vocab_terms = [t for t, _ in df.most_common(25000)]
        else:
            vocab_terms = list(df.keys())

        self._vocab = {term: i for i, term in enumerate(vocab_terms)}
        n_docs = len(rows)
        idf = np.zeros(len(vocab_terms), dtype=np.float32)
        for term, idx in self._vocab.items():
            idf[idx] = math.log((n_docs + 1.0) / (df[term] + 1.0)) + 1.0
        self._idf = idf

        mat = np.zeros((n_docs, len(vocab_terms)), dtype=np.float32)
        for row_idx, tf in enumerate(tfs):
            for term, count in tf.items():
                col = self._vocab.get(term)
                if col is not None and count > 0:
                    mat[row_idx, col] = (1.0 + math.log(count)) * idf[col]

        norms = np.linalg.norm(mat, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        self._chunk_matrix = mat / norms
        self._tfidf_dirty = False

    def _get_allowed_note_paths(
        self,
        *,
        folder: str | None = None,
        tags: list[str] | None = None,
        note_type: str | None = None,
        include_templates: bool = False,
    ) -> set[str]:
        rows = self.conn.execute("SELECT path, folder, note_type, tags_json FROM notes").fetchall()
        norm_folder = folder.strip("/") if folder else None
        wanted_tags = {normalize_text(t.lstrip("#")) for t in (tags or []) if t.strip()}
        wanted_type = note_type.strip().lower() if note_type else None
        allow_templates = include_templates or bool(norm_folder and norm_folder.startswith("99-Templates"))

        allowed: set[str] = set()
        for r in rows:
            path = r["path"]
            if not allow_templates and path.startswith("99-Templates/"):
                continue
            if norm_folder and not (path.startswith(norm_folder + "/") or r["folder"] == norm_folder):
                continue
            if wanted_type and r["note_type"] != wanted_type:
                continue
            if wanted_tags:
                note_tags = {normalize_text(t) for t in json.loads(r["tags_json"])}
                if not wanted_tags.issubset(note_tags):
                    continue
            allowed.add(path)
        return allowed

    def _fts5_search(self, query: str, limit: int = 40) -> list[tuple[int, float]]:
        """Run FTS5 BM25 search, combining strict prefix-AND and relaxed OR queries."""
        raw_tokens = tokenize(query)
        if not raw_tokens:
            raw_tokens = tokenize(query, keep_stopwords=True)
        fts_tokens = [_sanitize_fts_token(t) for t in raw_tokens]
        fts_tokens = [t for t in fts_tokens if len(t) >= 2]
        if not fts_tokens:
            return []

        scores: dict[int, float] = {}
        queries: list[tuple[str, float]] = []
        if len(fts_tokens) > 1:
            and_q = " AND ".join(f"{t}*" for t in fts_tokens[:8])
            queries.append((and_q, 1.25))
        or_q = " OR ".join(f"{t}*" for t in fts_tokens[:12])
        queries.append((or_q, 1.0))

        for q_str, mult in queries:
            try:
                rows = self.conn.execute(
                    """
                    SELECT rowid AS chunk_id, bm25(chunks_fts, 4.0, 2.5, 2.0, 1.0) AS rank_score
                    FROM chunks_fts
                    WHERE chunks_fts MATCH ?
                    ORDER BY rank_score
                    LIMIT ?
                    """,
                    (q_str, limit),
                ).fetchall()
            except sqlite3.OperationalError:
                continue
            for r in rows:
                # SQLite bm25 returns negative values where more negative = better match
                pos_score = (-float(r["rank_score"])) * mult
                cid = int(r["chunk_id"])
                if cid not in scores or pos_score > scores[cid]:
                    scores[cid] = pos_score

        return sorted(scores.items(), key=lambda kv: kv[1], reverse=True)

    def _tfidf_search(self, query: str, allowed_paths: set[str], limit: int = 40) -> list[tuple[int, float]]:
        self._ensure_tfidf_cache()
        if self._chunk_matrix is None or self._idf is None or len(self._chunk_ids) == 0:
            return []

        q_tokens = tokenize(query)
        if not q_tokens:
            q_tokens = tokenize(query, keep_stopwords=True)
        if not q_tokens:
            return []

        q_tf = Counter(q_tokens)
        q_vec = np.zeros(len(self._vocab), dtype=np.float32)
        for term, count in q_tf.items():
            col = self._vocab.get(term)
            if col is not None:
                q_vec[col] = (1.0 + math.log(count)) * self._idf[col]
        q_norm = float(np.linalg.norm(q_vec))
        if q_norm == 0.0:
            return []
        q_vec /= q_norm

        sims = self._chunk_matrix @ q_vec
        results: list[tuple[int, float]] = []
        for idx, sim in enumerate(sims):
            s = float(sim)
            if s > 0.01 and self._chunk_note_paths[idx] in allowed_paths:
                results.append((self._chunk_ids[idx], s))
        results.sort(key=lambda kv: kv[1], reverse=True)
        return results[:limit]

    def get_neighbors(self, note_path: str) -> dict[str, list[str]]:
        outgoing = [
            r["target_path"]
            for r in self.conn.execute(
                "SELECT DISTINCT target_path FROM links WHERE source_path = ? AND target_path IS NOT NULL",
                (note_path,),
            )
            if r["target_path"] != note_path
        ]
        backlinks = [
            r["source_path"]
            for r in self.conn.execute(
                "SELECT DISTINCT source_path FROM links WHERE target_path = ?",
                (note_path,),
            )
            if r["source_path"] != note_path
        ]
        unresolved = [
            r["target_raw"]
            for r in self.conn.execute(
                "SELECT DISTINCT target_raw FROM links WHERE source_path = ? AND target_path IS NULL",
                (note_path,),
            )
        ]
        return {"outgoing": sorted(outgoing), "backlinks": sorted(backlinks), "unresolved": sorted(unresolved)}

    def rag_query(
        self,
        query: str,
        *,
        top_k: int = 6,
        folder: str | None = None,
        tags: list[str] | None = None,
        note_type: str | None = None,
        expand_graph: bool = True,
        max_tokens: int = 2500,
        include_templates: bool = False,
    ) -> dict[str, Any]:
        """Hybrid RAG retrieval: BM25 + TF-IDF cosine via RRF + 1-hop wikilink graph expansion."""
        self.sync()
        allowed_paths = self._get_allowed_note_paths(
            folder=folder, tags=tags, note_type=note_type, include_templates=include_templates
        )
        if not allowed_paths:
            return {
                "query": query,
                "results": [],
                "related_notes": [],
                "total_tokens_used": 0,
                "filters": {"folder": folder, "tags": tags, "note_type": note_type},
            }

        # Fetch chunk metadata for allowed paths when scoring
        fts_raw = self._fts5_search(query, limit=60)
        # Filter FTS hits by allowed_paths
        fts_hits: list[tuple[int, float]] = []
        if fts_raw:
            placeholders = ",".join("?" for _ in fts_raw)
            id_to_path = {
                r["id"]: r["note_path"]
                for r in self.conn.execute(
                    f"SELECT id, note_path FROM chunks WHERE id IN ({placeholders})",
                    [cid for cid, _ in fts_raw],
                )
            }
            fts_hits = [(cid, sc) for cid, sc in fts_raw if id_to_path.get(cid) in allowed_paths]

        tfidf_hits = self._tfidf_search(query, allowed_paths, limit=60)

        # Reciprocal Rank Fusion (k=40) + cosine/bm25 tiebreak
        rrf_k = 40.0
        combined: dict[int, float] = defaultdict(float)
        signal_info: dict[int, dict[str, float]] = defaultdict(dict)

        for rank, (cid, sc) in enumerate(fts_hits, start=1):
            combined[cid] += 1.15 / (rrf_k + rank)
            signal_info[cid]["bm25"] = round(sc, 4)

        for rank, (cid, sc) in enumerate(tfidf_hits, start=1):
            combined[cid] += 1.0 / (rrf_k + rank) + (0.015 * sc)
            signal_info[cid]["tfidf_cosine"] = round(sc, 4)

        # Graph expansion: find 1-hop linked notes of top 3 seed notes
        related_notes_summary: list[dict[str, Any]] = []
        if expand_graph and combined:
            ranked_seed_cids = sorted(combined.keys(), key=lambda c: combined[c], reverse=True)[:8]
            placeholders = ",".join("?" for _ in ranked_seed_cids)
            seed_paths = list(
                dict.fromkeys(
                    r["note_path"]
                    for r in self.conn.execute(
                        f"SELECT id, note_path FROM chunks WHERE id IN ({placeholders})",
                        ranked_seed_cids,
                    )
                )
            )[:3]

            neighbor_weights: Counter[str] = Counter()
            for sp in seed_paths:
                nb = self.get_neighbors(sp)
                for p in nb["outgoing"] + nb["backlinks"]:
                    if p in allowed_paths and p not in seed_paths:
                        neighbor_weights[p] += 1

            # Boost existing candidate chunks from linked notes, or pull lead chunk if highly connected
            if neighbor_weights:
                for n_path, weight in neighbor_weights.most_common(6):
                    nrow = self.conn.execute(
                        "SELECT path, title, note_type, tags_json FROM notes WHERE path = ?",
                        (n_path,),
                    ).fetchone()
                    if nrow:
                        related_notes_summary.append(
                            {
                                "path": nrow["path"],
                                "title": nrow["title"],
                                "type": nrow["note_type"],
                                "tags": json.loads(nrow["tags_json"]),
                                "link_hops": 1,
                                "shared_connections": weight,
                            }
                        )
                    lead_chunk = self.conn.execute(
                        "SELECT id FROM chunks WHERE note_path = ? ORDER BY chunk_index ASC LIMIT 1",
                        (n_path,),
                    ).fetchone()
                    if lead_chunk:
                        cid = int(lead_chunk["id"])
                        boost = 0.0025 * min(weight, 3)
                        combined[cid] += boost
                        signal_info[cid]["graph_boost"] = round(boost, 4)

        if not combined:
            return {
                "query": query,
                "results": [],
                "related_notes": [],
                "total_tokens_used": 0,
                "filters": {"folder": folder, "tags": tags, "note_type": note_type},
            }

        max_score = max(combined.values()) or 1.0
        ordered_cids = sorted(combined.keys(), key=lambda c: combined[c], reverse=True)

        # Fetch chunk & note details and pack under token budget (max 2 chunks per note for diversity)
        results: list[dict[str, Any]] = []
        per_note_count: Counter[str] = Counter()
        tokens_used = 0

        for cid in ordered_cids:
            if len(results) >= top_k:
                break
            row = self.conn.execute(
                """
                SELECT c.id, c.note_path, c.chunk_index, c.heading, c.heading_path, c.content, c.token_count,
                       n.title, n.note_type, n.tags_json, n.frontmatter_json, n.updated_at
                FROM chunks c
                JOIN notes n ON n.path = c.note_path
                WHERE c.id = ?
                """,
                (cid,),
            ).fetchone()
            if not row:
                continue
            npath = row["note_path"]
            if per_note_count[npath] >= 2 and len(ordered_cids) > top_k:
                continue
            ctok = int(row["token_count"])
            if results and tokens_used + ctok > max_tokens:
                continue

            nb = self.get_neighbors(npath)
            citation = f"[[{Path(npath).stem}#{row['heading']}]]"
            results.append(
                {
                    "score": round(combined[cid] / max_score, 4),
                    "signals": signal_info.get(cid, {}),
                    "citation": citation,
                    "path": npath,
                    "title": row["title"],
                    "heading_path": row["heading_path"],
                    "type": row["note_type"],
                    "tags": json.loads(row["tags_json"]),
                    "updated_at": row["updated_at"],
                    "content": row["content"],
                    "token_count": ctok,
                    "outgoing_links": nb["outgoing"][:8],
                    "backlinks": nb["backlinks"][:8],
                }
            )
            per_note_count[npath] += 1
            tokens_used += ctok

        return {
            "query": query,
            "result_count": len(results),
            "total_tokens_used": tokens_used,
            "results": results,
            "related_notes": related_notes_summary,
        }

    def get_note_graph(self, note_ref: str, *, depth: int = 1) -> dict[str, Any]:
        """Return 1-hop or 2-hop wikilink & backlink neighborhood plus shared-tag notes."""
        depth = max(1, min(2, int(depth)))
        start_path = self.resolve_note_ref(note_ref)
        if not start_path:
            raise FileNotFoundError(f"Note not found: {note_ref}")

        visited: set[str] = {start_path}
        frontier: set[str] = {start_path}
        edges: list[dict[str, str]] = []
        hops: dict[str, int] = {start_path: 0}

        for hop in range(1, depth + 1):
            next_frontier: set[str] = set()
            for node in frontier:
                nb = self.get_neighbors(node)
                for target in nb["outgoing"]:
                    edges.append({"source": node, "target": target, "direction": "outgoing"})
                    if target not in visited:
                        visited.add(target)
                        hops[target] = hop
                        next_frontier.add(target)
                for src in nb["backlinks"]:
                    edges.append({"source": src, "target": node, "direction": "backlink"})
                    if src not in visited:
                        visited.add(src)
                        hops[src] = hop
                        next_frontier.add(src)
            frontier = next_frontier

        # Deduplicate edges
        dedup_edges = list({(e["source"], e["target"]): e for e in edges}.values())

        nodes: list[dict[str, Any]] = []
        for p in sorted(visited, key=lambda x: (hops[x], x)):
            r = self.conn.execute(
                "SELECT path, title, note_type, tags_json FROM notes WHERE path = ?",
                (p,),
            ).fetchone()
            if r:
                nodes.append(
                    {
                        "path": r["path"],
                        "title": r["title"],
                        "type": r["note_type"],
                        "tags": json.loads(r["tags_json"]),
                        "hop": hops[p],
                    }
                )

        # Also find notes sharing at least 2 tags (or 1 tag if small vault)
        start_row = self.conn.execute("SELECT tags_json FROM notes WHERE path = ?", (start_path,)).fetchone()
        start_tags = set(json.loads(start_row["tags_json"])) if start_row else set()
        shared_tag_notes: list[dict[str, Any]] = []
        if start_tags:
            for r in self.conn.execute("SELECT path, title, tags_json FROM notes WHERE path != ?", (start_path,)):
                if r["path"].startswith("99-Templates/"):
                    continue
                common = sorted(start_tags.intersection(json.loads(r["tags_json"])))
                if common:
                    shared_tag_notes.append(
                        {"path": r["path"], "title": r["title"], "shared_tags": common}
                    )
            shared_tag_notes.sort(key=lambda x: len(x["shared_tags"]), reverse=True)

        unresolved = self.get_neighbors(start_path)["unresolved"]
        return {
            "center": start_path,
            "depth": depth,
            "nodes": nodes,
            "edges": dedup_edges,
            "unresolved_links": unresolved,
            "shared_tag_notes": shared_tag_notes[:8],
        }

    def list_notes(
        self,
        *,
        folder: str | None = None,
        tag: str | None = None,
        note_type: str | None = None,
        search_title: str | None = None,
        limit: int = 50,
        sort_by: str = "updated",
    ) -> list[dict[str, Any]]:
        self.sync()
        rows = self.conn.execute(
            "SELECT path, title, folder, note_type, tags_json, aliases_json, word_count, updated_at FROM notes"
        ).fetchall()

        norm_folder = folder.strip("/") if folder else None
        norm_tag = normalize_text(tag.lstrip("#")) if tag else None
        norm_type = note_type.strip().lower() if note_type else None
        norm_title = normalize_text(search_title) if search_title else None

        items: list[dict[str, Any]] = []
        for r in rows:
            if norm_folder and not (r["path"].startswith(norm_folder + "/") or r["folder"] == norm_folder):
                continue
            tags = json.loads(r["tags_json"])
            if norm_tag and norm_tag not in {normalize_text(t) for t in tags}:
                continue
            if norm_type and r["note_type"] != norm_type:
                continue
            if norm_title:
                hay = normalize_text(r["title"] + " " + r["path"] + " " + " ".join(json.loads(r["aliases_json"])))
                if norm_title not in hay:
                    continue
            items.append(
                {
                    "path": r["path"],
                    "title": r["title"],
                    "folder": r["folder"],
                    "type": r["note_type"],
                    "tags": tags,
                    "word_count": r["word_count"],
                    "updated_at": r["updated_at"],
                }
            )

        if sort_by == "title":
            items.sort(key=lambda x: normalize_text(x["title"]))
        else:
            items.sort(key=lambda x: (x["updated_at"], x["path"]), reverse=True)
        return items[: max(1, min(limit, 500))]

    def find_by_tag(self, tags: list[str], *, match_all: bool = False) -> list[dict[str, Any]]:
        self.sync()
        wanted = {normalize_text(t.lstrip("#")) for t in tags if t.strip()}
        if not wanted:
            return []

        results: list[dict[str, Any]] = []
        for r in self.conn.execute(
            "SELECT path, title, note_type, tags_json, updated_at FROM notes ORDER BY updated_at DESC"
        ):
            note_tags = json.loads(r["tags_json"])
            norm_note_tags = {normalize_text(t) for t in note_tags}
            matched = wanted.issubset(norm_note_tags) if match_all else bool(wanted.intersection(norm_note_tags))
            if matched:
                lead = self.conn.execute(
                    "SELECT content FROM chunks WHERE note_path = ? ORDER BY chunk_index ASC LIMIT 1",
                    (r["path"],),
                ).fetchone()
                snippet = (lead["content"][:220].replace("\n", " ") + "...") if lead and len(lead["content"]) > 220 else (lead["content"].replace("\n", " ") if lead else "")
                results.append(
                    {
                        "path": r["path"],
                        "title": r["title"],
                        "type": r["note_type"],
                        "tags": note_tags,
                        "updated_at": r["updated_at"],
                        "snippet": snippet,
                    }
                )
        return results

    def vault_stats(self) -> dict[str, Any]:
        sync_info = self.sync()
        note_count = self.conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
        chunk_count = self.conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        link_count = self.conn.execute("SELECT COUNT(*) FROM links").fetchone()[0]
        resolved_links = self.conn.execute("SELECT COUNT(*) FROM links WHERE target_path IS NOT NULL").fetchone()[0]
        total_words = self.conn.execute("SELECT COALESCE(SUM(word_count), 0) FROM notes").fetchone()[0]

        folders: Counter[str] = Counter()
        tag_counts: Counter[str] = Counter()
        all_paths: set[str] = set()
        for r in self.conn.execute("SELECT path, folder, tags_json FROM notes"):
            all_paths.add(r["path"])
            folders[r["folder"] or "(root)"] += 1
            for t in json.loads(r["tags_json"]):
                tag_counts[t] += 1

        # Top hub notes (most incoming backlinks)
        hubs = [
            {"path": r["target_path"], "backlinks": r["cnt"]}
            for r in self.conn.execute(
                """
                SELECT target_path, COUNT(DISTINCT source_path) AS cnt
                FROM links
                WHERE target_path IS NOT NULL
                GROUP BY target_path
                ORDER BY cnt DESC
                LIMIT 8
                """
            )
        ]

        connected = {
            r[0]
            for r in self.conn.execute("SELECT DISTINCT source_path FROM links WHERE target_path IS NOT NULL")
        } | {
            r[0]
            for r in self.conn.execute("SELECT DISTINCT target_path FROM links WHERE target_path IS NOT NULL")
        }
        orphans = sorted(
            p for p in (all_paths - connected) if not p.startswith("99-Templates/")
        )

        last_sync = self.conn.execute("SELECT value FROM meta WHERE key = 'last_sync'").fetchone()

        return {
            "vault_path": str(self.vault_path),
            "index_db": str(self.db_path),
            "notes": note_count,
            "chunks": chunk_count,
            "total_words": total_words,
            "links": {"total": link_count, "resolved": resolved_links, "unresolved": link_count - resolved_links},
            "folders": dict(folders.most_common()),
            "top_tags": [{"tag": t, "count": c} for t, c in tag_counts.most_common(15)],
            "hub_notes": hubs,
            "orphan_notes": orphans[:20],
            "last_sync": last_sync["value"] if last_sync else None,
            "sync_elapsed_ms": sync_info["elapsed_ms"],
        }
