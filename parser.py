"""Markdown, YAML frontmatter, wikilinks, tags, and heading-aware chunk parser for Obsidian."""

from __future__ import annotations

import datetime
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

import yaml

# Portuguese and English high-frequency stopwords kept compact for technical/knowledge vaults.
STOPWORDS: frozenset[str] = frozenset(
    {
        # Portuguese
        "a", "o", "as", "os", "um", "uma", "uns", "umas", "de", "do", "da", "dos", "das",
        "em", "no", "na", "nos", "nas", "por", "para", "com", "sem", "sob", "sobre",
        "entre", "ate", "apos", "ante", "contra", "desde", "que", "qual", "quais",
        "como", "quando", "onde", "porque", "pois", "mas", "porem", "contudo", "todavia",
        "ou", "nem", "se", "nao", "sim", "mais", "menos", "muito", "muita", "muitos",
        "muitas", "pouco", "pouca", "todo", "toda", "todos", "todas", "este", "esta",
        "estes", "estas", "esse", "essa", "esses", "essas", "aquele", "aquela", "isto",
        "isso", "aquilo", "ele", "ela", "eles", "elas", "nos", "vos", "seu", "sua",
        "seus", "suas", "meu", "minha", "meus", "minhas", "ao", "aos", "pelo", "pela",
        "pelos", "pelas", "num", "numa", "ser", "estar", "ter", "haver", "foi", "era",
        "sao", "esta", "estao", "tem", "ja", "tambem", "so", "apenas", "ainda", "aqui",
        # English
        "the", "an", "and", "or", "but", "if", "then", "else", "when", "where", "why",
        "how", "what", "which", "who", "whom", "this", "that", "these", "those", "is",
        "are", "was", "were", "be", "been", "being", "have", "has", "had", "do", "does",
        "did", "will", "would", "shall", "should", "can", "could", "may", "might", "must",
        "of", "in", "on", "at", "to", "for", "from", "by", "with", "about", "as", "into",
        "through", "during", "before", "after", "above", "below", "up", "down", "out",
        "off", "over", "under", "again", "further", "once", "here", "there", "all", "any",
        "both", "each", "few", "more", "most", "other", "some", "such", "no", "nor", "not",
        "only", "own", "same", "so", "than", "too", "very", "just", "it", "its", "they",
        "them", "their", "we", "our", "you", "your", "he", "him", "his", "she", "her",
    }
)

FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})")
HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
WIKILINK_RE = re.compile(r"(!)?\[\[([^\[\]\r\n]+?)\]\]")
INLINE_TAG_RE = re.compile(r"(?<![A-Za-z0-9_/`])#([A-Za-zÀ-ÿ][A-Za-zÀ-ÿ0-9_/-]*)")
INLINE_CODE_RE = re.compile(r"`[^`\r\n]+`")
TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_+#.-]*[a-z0-9+#]|[a-z0-9]{2,}")


@dataclass
class ParsedLink:
    target_raw: str
    heading: str | None = None
    alias: str | None = None
    link_type: str = "wikilink"  # "wikilink" | "embed"


@dataclass
class ParsedChunk:
    chunk_index: int
    heading: str
    heading_path: str
    content: str
    token_count: int


@dataclass
class ParsedNote:
    title: str
    frontmatter: dict[str, Any] = field(default_factory=dict)
    body: str = ""
    tags: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    headings: list[str] = field(default_factory=list)
    links: list[ParsedLink] = field(default_factory=list)
    chunks: list[ParsedChunk] = field(default_factory=list)
    word_count: int = 0


def normalize_text(text: str) -> str:
    """Lowercase and strip combining diacritics (e.g., 'Decisão' -> 'decisao')."""
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFD", text)
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return stripped.lower()


def tokenize(text: str, *, keep_stopwords: bool = False) -> list[str]:
    """Tokenize text into accent-folded lowercase terms suitable for TF-IDF and BM25."""
    norm = normalize_text(text)
    raw_tokens = TOKEN_RE.findall(norm)
    tokens: list[str] = []
    for tok in raw_tokens:
        tok = tok.strip("._-")
        if len(tok) < 2:
            continue
        if not keep_stopwords and tok in STOPWORDS:
            continue
        tokens.append(tok)
    return tokens


def _json_safe(value: Any) -> Any:
    """Recursively convert YAML values (dates, sets, etc.) to JSON-safe Python primitives."""
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def parse_frontmatter(raw: str) -> tuple[dict[str, Any], str]:
    """Extract YAML frontmatter from Markdown text, returning (frontmatter, body)."""
    match = FRONTMATTER_RE.match(raw)
    if not match:
        return {}, raw
    yaml_text = match.group(1)
    body = raw[match.end() :]
    try:
        loaded = yaml.safe_load(yaml_text)
    except yaml.YAMLError:
        return {}, raw
    if not isinstance(loaded, dict):
        return {}, body
    return _json_safe(loaded), body


def serialize_frontmatter(frontmatter: dict[str, Any]) -> str:
    """Serialize a dictionary as clean YAML frontmatter."""
    if not frontmatter:
        return ""
    dumped = yaml.safe_dump(
        _json_safe(frontmatter),
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    ).strip()
    return f"---\n{dumped}\n---\n"


def _strip_code_blocks_and_inline_code(text: str) -> str:
    """Return text with fenced code blocks and inline code spans replaced by whitespace."""
    out_lines: list[str] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    for line in text.splitlines():
        m = FENCE_RE.match(line)
        if m:
            marker = m.group(1)
            if not in_fence:
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len:
                in_fence = False
            out_lines.append("")
            continue
        if in_fence:
            out_lines.append("")
        else:
            out_lines.append(INLINE_CODE_RE.sub(" ", line))
    return "\n".join(out_lines)


def _normalize_str_list(val: Any) -> list[str]:
    if val is None:
        return []
    if isinstance(val, str):
        parts = re.split(r"[,\s]+", val.strip())
        return [p for p in parts if p]
    if isinstance(val, list):
        return [str(x).strip() for x in val if x is not None and str(x).strip()]
    return [str(val).strip()]


def extract_tags(frontmatter: dict[str, Any], body: str) -> list[str]:
    """Extract normalized unique tags from YAML frontmatter and inline #tags."""
    seen: set[str] = set()
    tags: list[str] = []

    def _add(raw_tag: str) -> None:
        cleaned = raw_tag.strip().lstrip("#").strip("/")
        if not cleaned:
            return
        key = normalize_text(cleaned)
        if key not in seen:
            seen.add(key)
            tags.append(cleaned.lower())

    for key in ("tags", "tag"):
        for item in _normalize_str_list(frontmatter.get(key)):
            _add(item)

    clean_body = _strip_code_blocks_and_inline_code(body)
    for match in INLINE_TAG_RE.finditer(clean_body):
        _add(match.group(1))
    return tags


def extract_aliases(frontmatter: dict[str, Any]) -> list[str]:
    """Extract aliases from YAML frontmatter."""
    seen: set[str] = set()
    aliases: list[str] = []
    for key in ("aliases", "alias"):
        val = frontmatter.get(key)
        items = val if isinstance(val, list) else ([val] if isinstance(val, str) else [])
        for item in items:
            s = str(item).strip()
            k = normalize_text(s)
            if s and k not in seen:
                seen.add(k)
                aliases.append(s)
    return aliases


def extract_links(body: str) -> list[ParsedLink]:
    """Extract Obsidian [[wikilinks]] and ![[embeds]] outside code blocks."""
    clean_body = _strip_code_blocks_and_inline_code(body)
    links: list[ParsedLink] = []
    seen: set[tuple[str, str | None, str]] = set()
    for match in WIKILINK_RE.finditer(clean_body):
        is_embed = bool(match.group(1))
        inner = match.group(2).strip()
        if not inner:
            continue
        alias: str | None = None
        if "|" in inner:
            target_part, alias_part = inner.split("|", 1)
            alias = alias_part.strip() or None
        else:
            target_part = inner
        heading: str | None = None
        if "#" in target_part:
            file_part, heading_part = target_part.split("#", 1)
            heading = heading_part.strip() or None
        else:
            file_part = target_part
        target_raw = file_part.strip()
        if not target_raw:
            continue  # Same-note heading link [[#Section]]
        link_type = "embed" if is_embed else "wikilink"
        dedup_key = (normalize_text(target_raw), normalize_text(heading or ""), link_type)
        if dedup_key not in seen:
            seen.add(dedup_key)
            links.append(
                ParsedLink(
                    target_raw=target_raw,
                    heading=heading,
                    alias=alias,
                    link_type=link_type,
                )
            )
    return links


def _split_long_section(text: str, max_chars: int = 1200, overlap_chars: int = 180) -> list[str]:
    """Split a long section cleanly on paragraph boundaries while keeping fenced blocks intact."""
    text = text.strip()
    if not text:
        return []
    if len(text) <= max_chars:
        return [text]

    # Group lines into atomic blocks (fenced code blocks stay together, paragraphs split on blank lines).
    blocks: list[str] = []
    buf: list[str] = []
    in_fence = False
    fence_char = ""
    fence_len = 0

    for line in text.splitlines():
        m = FENCE_RE.match(line)
        if m:
            marker = m.group(1)
            if not in_fence:
                if buf:
                    blocks.append("\n".join(buf).strip())
                    buf = []
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
                buf.append(line)
            elif marker[0] == fence_char and len(marker) >= fence_len:
                buf.append(line)
                blocks.append("\n".join(buf).strip())
                buf = []
                in_fence = False
            else:
                buf.append(line)
            continue

        if in_fence:
            buf.append(line)
        elif not line.strip():
            if buf:
                blocks.append("\n".join(buf).strip())
                buf = []
        else:
            buf.append(line)

    if buf:
        blocks.append("\n".join(buf).strip())

    pieces: list[str] = []
    current = ""
    for blk in blocks:
        if not blk:
            continue
        candidate = f"{current}\n\n{blk}" if current else blk
        if len(candidate) <= max_chars:
            current = candidate
        else:
            if current:
                pieces.append(current)
                tail = current[-overlap_chars:].strip() if overlap_chars > 0 else ""
                # Avoid cutting mid-word in overlap
                if tail and len(current) > overlap_chars:
                    space_idx = tail.find(" ")
                    if space_idx != -1:
                        tail = tail[space_idx + 1 :].strip()
                current = f"{tail}\n\n{blk}" if tail and len(tail) + len(blk) + 2 <= max_chars else blk
            else:
                # Single block bigger than max_chars: hard-slice with overlap
                start = 0
                step = max(200, max_chars - overlap_chars)
                while start < len(blk):
                    pieces.append(blk[start : start + max_chars].strip())
                    start += step
                current = ""
    if current:
        pieces.append(current)
    return [p for p in pieces if p]


def chunk_markdown(
    title: str,
    body: str,
    *,
    max_chars: int = 1200,
    overlap_chars: int = 180,
) -> tuple[list[str], list[ParsedChunk]]:
    """Split Markdown body into heading-aware chunks with breadcrumb paths."""
    headings_found: list[str] = []
    heading_stack: list[tuple[int, str]] = []
    sections: list[tuple[str, str, list[str]]] = []

    current_heading = title
    current_path = title
    current_lines: list[str] = []

    in_fence = False
    fence_char = ""
    fence_len = 0

    for line in body.splitlines():
        fm = FENCE_RE.match(line)
        if fm:
            marker = fm.group(1)
            if not in_fence:
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len:
                in_fence = False
            current_lines.append(line)
            continue

        if not in_fence:
            hm = HEADING_RE.match(line)
            if hm:
                if any(l.strip() for l in current_lines):
                    sections.append((current_heading, current_path, current_lines))
                    current_lines = []
                level = len(hm.group(1))
                text = hm.group(2).strip()
                headings_found.append(text)
                while heading_stack and heading_stack[-1][0] >= level:
                    heading_stack.pop()
                heading_stack.append((level, text))
                current_heading = text
                crumb_parts = [h for _, h in heading_stack]
                if not crumb_parts or normalize_text(crumb_parts[0]) != normalize_text(title):
                    crumb_parts = [title] + crumb_parts
                current_path = " > ".join(crumb_parts)
                current_lines.append(line)
                continue

        current_lines.append(line)

    if any(l.strip() for l in current_lines):
        sections.append((current_heading, current_path, current_lines))

    # Merge bare heading-only sections (e.g. a lone "# Title" followed immediately by "## Contexto")
    # into the next section so RAG chunks always carry substantive body text.
    merged_sections: list[tuple[str, str, list[str]]] = []
    pending_header_lines: list[str] = []
    for heading, heading_path, lines in sections:
        non_empty = [l for l in lines if l.strip()]
        is_heading_only = len(non_empty) == 1 and bool(HEADING_RE.match(non_empty[0]))
        if is_heading_only:
            pending_header_lines.extend(lines)
            continue
        if pending_header_lines:
            lines = pending_header_lines + [""] + lines
            pending_header_lines = []
        merged_sections.append((heading, heading_path, lines))
    if pending_header_lines:
        merged_sections.append((title, title, pending_header_lines))

    chunks: list[ParsedChunk] = []
    idx = 0
    for heading, heading_path, lines in merged_sections:
        sec_text = "\n".join(lines).strip()
        for piece in _split_long_section(sec_text, max_chars=max_chars, overlap_chars=overlap_chars):
            chunks.append(
                ParsedChunk(
                    chunk_index=idx,
                    heading=heading,
                    heading_path=heading_path,
                    content=piece,
                    token_count=max(1, len(piece) // 4),
                )
            )
            idx += 1

    if not chunks:
        chunks.append(
            ParsedChunk(
                chunk_index=0,
                heading=title,
                heading_path=title,
                content=body.strip() or title,
                token_count=max(1, len(body.strip() or title) // 4),
            )
        )

    return headings_found, chunks


def extract_section(body: str, heading_query: str) -> str | None:
    """Return the Markdown content of the first heading matching heading_query."""
    target = normalize_text(heading_query.strip().lstrip("#").strip())
    if not target:
        return None

    in_fence = False
    fence_char = ""
    fence_len = 0
    capturing = False
    capture_level = 0
    captured: list[str] = []

    for line in body.splitlines():
        fm = FENCE_RE.match(line)
        if fm:
            marker = fm.group(1)
            if not in_fence:
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len:
                in_fence = False
            if capturing:
                captured.append(line)
            continue

        if not in_fence:
            hm = HEADING_RE.match(line)
            if hm:
                level = len(hm.group(1))
                text = hm.group(2).strip()
                if capturing:
                    if level <= capture_level:
                        break
                    captured.append(line)
                    continue
                if normalize_text(text) == target or target in normalize_text(text):
                    capturing = True
                    capture_level = level
                    captured.append(line)
                    continue

        if capturing:
            captured.append(line)

    if not captured:
        return None
    return "\n".join(captured).strip()


def parse_note(raw: str, fallback_title: str) -> ParsedNote:
    """Parse an Obsidian Markdown note into structured metadata, links, tags, and chunks."""
    frontmatter, body = parse_frontmatter(raw)
    title = str(frontmatter.get("title") or "").strip()
    if not title:
        # Look for first H1 heading outside code blocks
        in_fence = False
        for line in body.splitlines():
            if FENCE_RE.match(line):
                in_fence = not in_fence
                continue
            if not in_fence:
                hm = HEADING_RE.match(line)
                if hm and len(hm.group(1)) == 1:
                    title = hm.group(2).strip()
                    break
    if not title:
        title = fallback_title

    tags = extract_tags(frontmatter, body)
    aliases = extract_aliases(frontmatter)
    links = extract_links(body)
    headings, chunks = chunk_markdown(title, body)
    word_count = len(re.findall(r"\S+", body))

    return ParsedNote(
        title=title,
        frontmatter=frontmatter,
        body=body,
        tags=tags,
        aliases=aliases,
        headings=headings,
        links=links,
        chunks=chunks,
        word_count=word_count,
    )
