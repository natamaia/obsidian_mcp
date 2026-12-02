"""Safe Vault CRUD operations, project-local vault scaffolding, activity logging, attachments, and Graphify/Notion bridges."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from indexer import VaultIndex
from parser import (
    extract_section,
    normalize_text,
    parse_frontmatter,
    parse_note,
    serialize_frontmatter,
)

SLUG_RE = re.compile(r"[^a-z0-9]+")
PROJECT_VAULT_DIRNAME = "obsidian"

KIND_TO_FOLDER: dict[str, str] = {
    "decision": "03-Decisions",
    "adr": "03-Decisions",
    "project": "02-Projects",
    "knowledge": "04-Knowledge",
    "learning": "04-Knowledge",
    "troubleshooting": "04-Knowledge",
    "note": "04-Knowledge",
    "report": "01-Reports",
    "activity": "02-Activity-Log",
    "architecture": "04-Architecture",
    "graphify": "05-Graphify",
    "notion": "06-Notion-Cache",
    "inbox": "00-Inbox",
    "moc": "01-MOCs",
}

DEFAULT_APP_JSON = {
    "useMarkdownLinks": False,
    "newLinkFormat": "shortest",
    "attachmentFolderPath": "99-Attachments",
    "strictLineBreaks": False,
    "showFrontmatter": True,
    "propertiesInDocument": "visible",
}

DEFAULT_CORE_PLUGINS = [
    "file-explorer",
    "global-search",
    "switcher",
    "graph",
    "backlink",
    "outgoing-link",
    "tag-pane",
    "page-preview",
    "templates",
    "command-palette",
    "markdown-importer",
    "outline",
    "properties",
]


def _slugify(text: str) -> str:
    norm = normalize_text(text)
    slug = SLUG_RE.sub("-", norm).strip("-")
    return slug or "untitled"


def _today() -> str:
    return date.today().isoformat()


def _now_stamp() -> str:
    return datetime.now().strftime("%Y-%m-%d-%H%M")


def ensure_git_excluded(project_root: Path, entry: str = f"{PROJECT_VAULT_DIRNAME}/") -> dict[str, Any]:
    """Ensure entry is listed in .git/info/exclude so the project vault is never versioned."""
    git_marker = project_root / ".git"
    if not git_marker.exists():
        return {"git_repo": False, "excluded": False, "exclude_file": None}

    if git_marker.is_dir():
        git_dir = git_marker
    else:
        # Handle git worktrees / submodules where .git is a file containing "gitdir: <path>"
        raw = git_marker.read_text(encoding="utf-8", errors="replace").strip()
        if not raw.lower().startswith("gitdir:"):
            return {"git_repo": False, "excluded": False, "exclude_file": None}
        rel_gitdir = raw.split(":", 1)[1].strip()
        git_dir = (project_root / rel_gitdir).resolve()

    exclude_file = git_dir / "info" / "exclude"
    exclude_file.parent.mkdir(parents=True, exist_ok=True)
    existing_text = exclude_file.read_text(encoding="utf-8", errors="replace") if exclude_file.exists() else ""
    existing_lines = [line.strip() for line in existing_text.splitlines()]
    normalized_entry = entry.strip()
    bare = normalized_entry.rstrip("/")

    if normalized_entry not in existing_lines and bare not in existing_lines:
        prefix = "" if (not existing_text or existing_text.endswith("\n")) else "\n"
        addition = f"{prefix}# Local Obsidian RAG vault (untracked)\n{normalized_entry}\n"
        exclude_file.write_text(existing_text + addition, encoding="utf-8")
        added = True
    else:
        added = False

    return {
        "git_repo": True,
        "excluded": True,
        "added_now": added,
        "exclude_file": str(exclude_file),
    }


def scaffold_project_vault(
    project_path: str | Path,
    *,
    project_name: str | None = None,
    global_ops: VaultOps | None = None,
) -> dict[str, Any]:
    """Initialize <project_path>/obsidian/ as a local non-versioned Obsidian RAG vault."""
    project_root = Path(project_path).expanduser().resolve()
    if not project_root.exists() or not project_root.is_dir():
        raise FileNotFoundError(f"Project directory does not exist: {project_root}")

    if project_root.name == PROJECT_VAULT_DIRNAME:
        vault_dir = project_root
        project_root = project_root.parent
    else:
        vault_dir = project_root / PROJECT_VAULT_DIRNAME

    name = (project_name or project_root.name).strip()
    slug = _slugify(name)
    today = _today()

    # Create Obsidian config & folder structure
    obsidian_cfg = vault_dir / ".obsidian"
    obsidian_cfg.mkdir(parents=True, exist_ok=True)
    app_json_path = obsidian_cfg / "app.json"
    if not app_json_path.exists():
        app_json_path.write_text(json.dumps(DEFAULT_APP_JSON, indent=2) + "\n", encoding="utf-8")
    plugins_json_path = obsidian_cfg / "core-plugins.json"
    if not plugins_json_path.exists():
        plugins_json_path.write_text(json.dumps(DEFAULT_CORE_PLUGINS, indent=2) + "\n", encoding="utf-8")

    for sub in ("01-Reports", "02-Activity-Log", "03-Decisions", "04-Architecture", "99-Attachments"):
        (vault_dir / sub).mkdir(parents=True, exist_ok=True)

    home_path = vault_dir / "Home.md"
    created_home = False
    if not home_path.exists():
        home_fm = {
            "type": "moc",
            "status": "active",
            "project": name,
            "repo_path": str(project_root),
            "tags": ["moc", "home", "project", slug],
            "aliases": [f"{name} Knowledge", f"{name} Home"],
            "created": today,
            "updated": today,
        }
        home_body = (
            f"# {name} — Conhecimento do Projeto\n\n"
            f"Vault local do Obsidian (`{vault_dir}`) não versionado no Git, usado como base de memória e RAG para o projeto `{name}` (`{project_root}`).\n\n"
            "## Estrutura\n\n"
            "- `01-Reports/` — Relatórios técnicos, inspeções e análises detalhadas.\n"
            "- `02-Activity-Log/` — Registro contínuo do que foi analisado, decidido e implementado.\n"
            "- `03-Decisions/` — Decisões arquiteturais (ADRs) específicas do projeto.\n"
            "- `04-Architecture/` — Mapas técnicos e resumos sincronizados do Graphify.\n"
            "- `99-Attachments/` — Dados brutos (JSON, CSV, logs) fora do índice `.md`.\n\n"
            "## Registro Recente\n\n"
            "_As atividades registradas via `log_project_activity` aparecem automaticamente abaixo._\n"
        )
        home_path.write_text(serialize_frontmatter(home_fm) + "\n" + home_body, encoding="utf-8")
        created_home = True

    git_info = ensure_git_excluded(project_root, f"{PROJECT_VAULT_DIRNAME}/")

    global_pointer: dict[str, Any] | None = None
    if global_ops is not None and vault_dir != global_ops.vault_path:
        ptr_rel = f"02-Projects/{slug}.md"
        ptr_title = f"Projeto: {name}"
        ptr_body = (
            f"Vault local de conhecimento do projeto **{name}**.\n\n"
            f"- **Repositório**: `{project_root}`\n"
            f"- **Vault local (não versionado)**: `{vault_dir}`\n"
            f"- **Uso no MCP**: passe `project_path=\"{project_root}\"` em `rag_query`, `log_project_activity`, `read_note` e demais ferramentas.\n"
        )
        global_pointer = global_ops.create_note(
            ptr_rel,
            title=ptr_title,
            content=ptr_body,
            note_type="project",
            tags=["project", slug],
            aliases=[name, slug],
            source="local",
            related=["Projects-MOC", "Home"],
            extra_frontmatter={
                "project": name,
                "repo_path": str(project_root),
                "project_vault": str(vault_dir),
            },
            overwrite=True,
        )
        # Ensure Projects-MOC links to this project pointer without duplicates
        moc_ref = global_ops.index.resolve_note_ref("01-MOCs/Projects-MOC.md")
        if moc_ref:
            moc_note = global_ops.read_note(moc_ref, include_links=False)
            link_token = f"[[{slug}]]"
            if link_token not in moc_note["content"]:
                global_ops.update_note(
                    moc_ref,
                    f"- {link_token} — `{project_root}` (vault local: `obsidian/`)",
                    mode="append_section",
                    heading="Projects MOC",
                )

    return {
        "status": "initialized",
        "project_name": name,
        "project_path": str(project_root),
        "vault_path": str(vault_dir),
        "created_home": created_home,
        "git_exclude": git_info,
        "global_pointer": global_pointer["path"] if global_pointer else None,
    }


class VaultOps:
    """Safe filesystem and knowledge operations backed by VaultIndex."""

    def __init__(self, index: VaultIndex) -> None:
        self.index = index
        self.vault_path = index.vault_path

    def safe_resolve(self, rel_path: str, *, ensure_md: bool = True) -> tuple[str, Path]:
        """Resolve a relative path strictly inside the vault root."""
        cleaned = rel_path.strip().lstrip("/")
        if not cleaned:
            raise ValueError("Path cannot be empty.")
        if ensure_md and not cleaned.lower().endswith(".md"):
            cleaned += ".md"
        candidate = (self.vault_path / cleaned).resolve()
        try:
            rel = candidate.relative_to(self.vault_path).as_posix()
        except ValueError as exc:
            raise ValueError(f"Path escapes vault root: {rel_path}") from exc
        top = rel.split("/", 1)[0]
        if top in {".obsidian-rag", ".git"}:
            raise ValueError(f"Access to internal directory is forbidden: {top}")
        return rel, candidate

    def safe_resolve_attachment(self, name: str) -> tuple[str, Path]:
        """Resolve an attachment path strictly inside <vault>/99-Attachments/."""
        cleaned = name.strip().lstrip("/")
        if cleaned.startswith("99-Attachments/"):
            cleaned = cleaned[len("99-Attachments/") :]
        if not cleaned:
            raise ValueError("Attachment name cannot be empty.")
        att_root = (self.vault_path / "99-Attachments").resolve()
        candidate = (att_root / cleaned).resolve()
        try:
            rel_inside = candidate.relative_to(att_root).as_posix()
        except ValueError as exc:
            raise ValueError(f"Attachment path escapes 99-Attachments: {name}") from exc
        return f"99-Attachments/{rel_inside}", candidate

    def save_attachment(
        self,
        source_path: str,
        *,
        dest_name: str | None = None,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Copy an external file into <vault>/99-Attachments/ with SHA-256 verification."""
        src = Path(source_path).expanduser().resolve()
        if not src.exists() or not src.is_file():
            raise FileNotFoundError(f"Source attachment not found: {src}")

        rel_att, dst = self.safe_resolve_attachment(dest_name or src.name)
        if dst.exists() and not overwrite:
            raise FileExistsError(f"Attachment already exists: {rel_att}. Pass overwrite=True to replace.")

        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

        sha = hashlib.sha256(dst.read_bytes()).hexdigest()
        return {
            "status": "saved",
            "source_path": str(src),
            "attachment_path": rel_att,
            "full_path": str(dst),
            "size_bytes": dst.stat().st_size,
            "sha256": sha,
        }

    def read_attachment(
        self,
        attachment_name: str,
        *,
        json_path: str | None = None,
        search: str | None = None,
        max_chars: int = 20000,
    ) -> dict[str, Any]:
        """Read a text or JSON attachment from 99-Attachments/, with optional dot-path and substring filter."""
        rel_att, dst = self.safe_resolve_attachment(attachment_name)
        if not dst.exists() or not dst.is_file():
            raise FileNotFoundError(f"Attachment not found: {rel_att}")

        max_chars = max(500, min(100000, int(max_chars)))
        raw = dst.read_text(encoding="utf-8", errors="replace")

        if dst.suffix.lower() == ".json":
            data: Any = json.loads(raw)
            if json_path:
                for part in [p for p in json_path.split(".") if p]:
                    if isinstance(data, dict) and part in data:
                        data = data[part]
                    elif isinstance(data, list) and part.isdigit():
                        idx = int(part)
                        if 0 <= idx < len(data):
                            data = data[idx]
                        else:
                            raise KeyError(f"Index out of range at '{part}' in json_path '{json_path}'")
                    else:
                        raise KeyError(f"Key '{part}' not found in json_path '{json_path}'")

            total_items: int | None = len(data) if isinstance(data, (list, dict)) else None
            matched_count: int | None = None
            if search:
                needle = normalize_text(search)
                if isinstance(data, list):
                    filtered = [
                        item for item in data if needle in normalize_text(json.dumps(item, ensure_ascii=False))
                    ]
                    matched_count = len(filtered)
                    data = filtered
                elif isinstance(data, dict):
                    filtered_dict = {
                        k: v
                        for k, v in data.items()
                        if needle in normalize_text(f"{k} {json.dumps(v, ensure_ascii=False)}")
                    }
                    matched_count = len(filtered_dict)
                    data = filtered_dict

            serialized = json.dumps(data, ensure_ascii=False, indent=2)
            truncated = len(serialized) > max_chars
            return {
                "attachment_path": rel_att,
                "size_bytes": dst.stat().st_size,
                "json_path": json_path,
                "search": search,
                "total_items": total_items,
                "matched_count": matched_count,
                "truncated": truncated,
                "content": serialized[:max_chars] if truncated else serialized,
            }

        # Plain text attachment
        if search:
            needle = normalize_text(search)
            lines = [line for line in raw.splitlines() if needle in normalize_text(line)]
            text = "\n".join(lines)
            matched_count = len(lines)
        else:
            text = raw
            matched_count = None

        truncated = len(text) > max_chars
        return {
            "attachment_path": rel_att,
            "size_bytes": dst.stat().st_size,
            "search": search,
            "matched_count": matched_count,
            "truncated": truncated,
            "content": text[:max_chars] if truncated else text,
        }

    def read_note(
        self,
        note_ref: str,
        *,
        heading: str | None = None,
        include_links: bool = True,
    ) -> dict[str, Any]:
        rel_path = self.index.resolve_note_ref(note_ref)
        if not rel_path:
            raise FileNotFoundError(f"Note not found: {note_ref}")
        _, full_path = self.safe_resolve(rel_path, ensure_md=False)
        raw = full_path.read_text(encoding="utf-8", errors="replace")
        parsed = parse_note(raw, fallback_title=full_path.stem)

        content = parsed.body.strip()
        section_found = True
        if heading:
            sec = extract_section(parsed.body, heading)
            if sec is None:
                section_found = False
                content = ""
            else:
                content = sec

        result: dict[str, Any] = {
            "path": rel_path,
            "title": parsed.title,
            "frontmatter": parsed.frontmatter,
            "tags": parsed.tags,
            "aliases": parsed.aliases,
            "headings": parsed.headings,
            "word_count": parsed.word_count,
            "heading_filter": heading,
            "section_found": section_found,
            "content": content,
        }
        if include_links:
            result["links"] = self.index.get_neighbors(rel_path)
        return result

    def create_note(
        self,
        path: str,
        title: str,
        content: str,
        *,
        note_type: str = "note",
        tags: list[str] | None = None,
        aliases: list[str] | None = None,
        source: str = "local",
        related: list[str] | None = None,
        extra_frontmatter: dict[str, Any] | None = None,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        rel_path, full_path = self.safe_resolve(path, ensure_md=True)
        if full_path.exists() and not overwrite:
            raise FileExistsError(f"Note already exists: {rel_path}. Use update_note or overwrite=True.")

        today = _today()
        fm: dict[str, Any] = {
            "type": note_type,
            "status": "active",
            "tags": sorted({t.strip().lstrip("#").lower() for t in (tags or []) if t.strip()}),
            "aliases": [a.strip() for a in (aliases or []) if a.strip()],
            "source": source,
            "created": today,
            "updated": today,
        }
        if extra_frontmatter:
            for k, v in extra_frontmatter.items():
                fm[k] = v

        body = content.strip()
        if not body.startswith("# "):
            body = f"# {title}\n\n{body}" if body else f"# {title}"

        if related:
            links_block = "\n".join(
                f"- [[{r.strip().strip('[]')}]]" for r in related if r.strip()
            )
            if links_block and "## Relacionados" not in body and "## Related" not in body:
                body = f"{body}\n\n## Relacionados\n\n{links_block}"

        full_text = serialize_frontmatter(fm) + "\n" + body + "\n"
        full_path.parent.mkdir(parents=True, exist_ok=True)
        full_path.write_text(full_text, encoding="utf-8")
        sync_info = self.index.sync()

        return {
            "status": "created",
            "path": rel_path,
            "title": title,
            "frontmatter": fm,
            "sync": sync_info,
        }

    def update_note(
        self,
        note_ref: str,
        content: str,
        *,
        mode: str = "append",
        heading: str | None = None,
    ) -> dict[str, Any]:
        rel_path = self.index.resolve_note_ref(note_ref)
        if not rel_path:
            raise FileNotFoundError(f"Note not found: {note_ref}")
        _, full_path = self.safe_resolve(rel_path, ensure_md=False)
        raw = full_path.read_text(encoding="utf-8", errors="replace")
        fm, body = parse_frontmatter(raw)
        fm["updated"] = _today()

        mode = mode.strip().lower()
        new_chunk = content.strip()

        if mode == "replace":
            new_body = new_chunk
        elif mode == "prepend":
            new_body = f"{new_chunk}\n\n{body.strip()}".strip()
        elif mode == "append":
            new_body = f"{body.strip()}\n\n{new_chunk}".strip()
        elif mode == "append_section":
            if not heading:
                raise ValueError("heading is required when mode='append_section'.")
            new_body = self._append_under_heading(body, heading, new_chunk)
        else:
            raise ValueError(f"Invalid mode '{mode}'. Expected: append, prepend, replace, append_section.")

        full_text = (serialize_frontmatter(fm) + "\n" if fm else "") + new_body + "\n"
        full_path.write_text(full_text, encoding="utf-8")
        sync_info = self.index.sync()

        return {
            "status": "updated",
            "mode": mode,
            "path": rel_path,
            "heading": heading,
            "sync": sync_info,
        }

    def _append_under_heading(self, body: str, heading: str, addition: str) -> str:
        target = normalize_text(heading.strip().lstrip("#").strip())
        lines = body.splitlines()
        heading_re = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
        found_idx = -1
        found_level = 0
        insert_idx = len(lines)

        for i, line in enumerate(lines):
            m = heading_re.match(line)
            if not m:
                continue
            lvl = len(m.group(1))
            txt = m.group(2).strip()
            if found_idx == -1:
                if normalize_text(txt) == target or target in normalize_text(txt):
                    found_idx = i
                    found_level = lvl
            else:
                if lvl <= found_level:
                    insert_idx = i
                    break

        if found_idx == -1:
            return f"{body.strip()}\n\n## {heading.strip().lstrip('#').strip()}\n\n{addition}".strip()

        before = "\n".join(lines[:insert_idx]).rstrip()
        after = "\n".join(lines[insert_idx:]).lstrip()
        if after:
            return f"{before}\n\n{addition}\n\n{after}"
        return f"{before}\n\n{addition}"

    def update_frontmatter(
        self,
        note_ref: str,
        updates: dict[str, Any],
        *,
        remove_keys: list[str] | None = None,
    ) -> dict[str, Any]:
        rel_path = self.index.resolve_note_ref(note_ref)
        if not rel_path:
            raise FileNotFoundError(f"Note not found: {note_ref}")
        _, full_path = self.safe_resolve(rel_path, ensure_md=False)
        raw = full_path.read_text(encoding="utf-8", errors="replace")
        fm, body = parse_frontmatter(raw)

        for k, v in updates.items():
            if k == "tags" and isinstance(v, list):
                existing_tags = fm.get("tags") if isinstance(fm.get("tags"), list) else []
                merged = sorted(
                    {str(t).strip().lstrip("#").lower() for t in existing_tags + v if str(t).strip()}
                )
                fm["tags"] = merged
            else:
                fm[k] = v

        for k in remove_keys or []:
            fm.pop(k, None)

        fm["updated"] = _today()
        full_text = serialize_frontmatter(fm) + "\n" + body.lstrip("\n")
        full_path.write_text(full_text, encoding="utf-8")
        sync_info = self.index.sync()

        return {"status": "frontmatter_updated", "path": rel_path, "frontmatter": fm, "sync": sync_info}

    def log_project_activity(
        self,
        title: str,
        summary: str,
        *,
        kind: str = "analysis",
        details: str | None = None,
        findings: list[str] | None = None,
        files_touched: list[str] | None = None,
        decisions: list[str] | None = None,
        next_steps: list[str] | None = None,
        tags: list[str] | None = None,
        related: list[str] | None = None,
        project_name: str | None = None,
        auto_link: bool = True,
    ) -> dict[str, Any]:
        """Record a dated activity/knowledge note in 02-Activity-Log/ and append a link in Home.md."""
        norm_kind = kind.strip().lower() or "analysis"
        slug = _slugify(title)[:64]
        stamp = _now_stamp()
        rel_path = f"02-Activity-Log/{stamp}-{slug}.md"

        # Avoid collisions if logged twice in the same minute
        _, full = self.safe_resolve(rel_path)
        if full.exists():
            rel_path = f"02-Activity-Log/{stamp}-{slug}-{datetime.now().strftime('%S')}.md"

        sections: list[str] = [f"# {title}", "", "## Resumo", "", summary.strip()]
        if details and details.strip():
            sections.extend(["", "## Detalhes", "", details.strip()])
        if findings:
            sections.extend(["", "## Descobertas / O que foi feito", ""])
            sections.extend(f"- {item.strip()}" for item in findings if str(item).strip())
        if decisions:
            sections.extend(["", "## Decisões", ""])
            sections.extend(f"- {item.strip()}" for item in decisions if str(item).strip())
        if files_touched:
            sections.extend(["", "## Arquivos Envolvidos", ""])
            sections.extend(f"- `{item.strip()}`" for item in files_touched if str(item).strip())
        if next_steps:
            sections.extend(["", "## Próximos Passos", ""])
            sections.extend(f"- [ ] {item.strip()}" for item in next_steps if str(item).strip())

        suggested_links: list[str] = list(related or [])
        if "Home" not in suggested_links and (self.vault_path / "Home.md").exists():
            suggested_links.append("Home")

        if auto_link:
            query_text = f"{title} {summary} {' '.join(findings or [])}"[:500]
            rag = self.index.rag_query(query_text, top_k=3, expand_graph=False)
            for hit in rag.get("results", []):
                stem = Path(hit["path"]).stem
                if hit["score"] >= 0.35 and stem not in suggested_links and stem != Path(rel_path).stem:
                    suggested_links.append(stem)

        all_tags = sorted(
            {
                "activity-log",
                norm_kind,
                *(t.strip().lstrip("#").lower() for t in (tags or []) if t.strip()),
            }
        )
        extra_fm: dict[str, Any] = {
            "kind": norm_kind,
            "logged_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        }
        if project_name:
            extra_fm["project"] = project_name
        if files_touched:
            extra_fm["files_touched"] = [str(f).strip() for f in files_touched if str(f).strip()]

        res = self.create_note(
            rel_path,
            title=title,
            content="\n".join(sections),
            note_type="activity-log",
            tags=all_tags,
            source="agent-activity",
            related=suggested_links,
            extra_frontmatter=extra_fm,
            overwrite=False,
        )

        # Append concise bullet to Home.md under ## Registro Recente if present
        home_ref = self.index.resolve_note_ref("Home.md")
        if home_ref:
            stem = Path(rel_path).stem
            short_summary = summary.strip().replace("\n", " ")
            if len(short_summary) > 140:
                short_summary = short_summary[:137] + "..."
            entry_line = f"- `{_today()}` (`{norm_kind}`): [[{stem}|{title}]] — {short_summary}"
            self.update_note(home_ref, entry_line, mode="append_section", heading="Registro Recente")

        res["auto_linked"] = suggested_links
        return res

    def sync_graphify_summary(
        self,
        project_path: str,
        *,
        project_name: str | None = None,
    ) -> dict[str, Any]:
        """Import a project's graphify-out/GRAPH_REPORT.md summary into 05-Graphify/ or 04-Architecture/."""
        proj = Path(project_path).expanduser().resolve()
        if not proj.exists():
            raise FileNotFoundError(f"Project path does not exist: {proj}")

        report_path = proj / "graphify-out" / "GRAPH_REPORT.md"
        graph_json_path = proj / "graphify-out" / "graph.json"
        if not report_path.exists():
            raise FileNotFoundError(
                f"Graphify report not found at {report_path}. Run /graphify on the project first."
            )

        name = (project_name or proj.name).strip()
        slug = _slugify(name)
        report_text = report_path.read_text(encoding="utf-8", errors="replace").strip()

        graph_meta: dict[str, Any] = {}
        if graph_json_path.exists():
            try:
                gdata = json.loads(graph_json_path.read_text(encoding="utf-8", errors="replace"))
                graph_meta["nodes"] = len(gdata.get("nodes", []))
                graph_meta["edges"] = len(gdata.get("links", gdata.get("edges", [])))
            except (json.JSONDecodeError, OSError):
                pass

        extra_fm: dict[str, Any] = {
            "project": name,
            "repo_path": str(proj),
            "graphify_report": str(report_path),
            "synced_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        }
        if graph_meta:
            extra_fm["graph_nodes"] = graph_meta.get("nodes", 0)
            extra_fm["graph_edges"] = graph_meta.get("edges", 0)

        content_parts = [
            f"# Graphify Summary: {name}",
            "",
            f"- **Repositório**: `{proj}`",
            f"- **Relatório fonte**: `{report_path}`",
        ]
        if graph_meta:
            content_parts.append(
                f"- **Tamanho do grafo**: {graph_meta['nodes']} nós / {graph_meta['edges']} arestas"
            )
        content_parts.extend(
            [
                "",
                "> Para consultas profundas de símbolos, caminhos mínimos ou god nodes, consulte o **Graphify MCP** neste repositório.",
                "",
                "---",
                "",
                report_text,
            ]
        )

        # Project vaults use 04-Architecture/, global vault uses 05-Graphify/
        if (self.vault_path / "04-Architecture").exists() and not (self.vault_path / "05-Graphify").exists():
            rel_target = f"04-Architecture/graphify-{slug}.md"
            related = ["Home"]
        else:
            rel_target = f"05-Graphify/{slug}.md"
            related = ["Graphify-Index", "Architecture-MOC"]

        res = self.create_note(
            rel_target,
            title=f"Graphify Summary: {name}",
            content="\n".join(content_parts),
            note_type="graphify-summary",
            tags=["graphify", "architecture", slug],
            aliases=[name, f"graphify-{slug}"],
            source="graphify",
            related=related,
            extra_frontmatter=extra_fm,
            overwrite=True,
        )
        res["graph_meta"] = graph_meta
        return res

    def capture_context(
        self,
        kind: str,
        title: str,
        content: str,
        *,
        tags: list[str] | None = None,
        project: str | None = None,
        notion_page_id: str | None = None,
        related: list[str] | None = None,
        auto_link: bool = True,
    ) -> dict[str, Any]:
        """Quick structured capture of decisions, learnings, reports, project notes, or Notion summaries."""
        norm_kind = kind.strip().lower()
        folder = KIND_TO_FOLDER.get(norm_kind, "00-Inbox")
        slug = _slugify(title)

        if norm_kind in {"decision", "adr"}:
            filename = f"{slug}.md" if slug.startswith("adr-") else f"ADR-{_today()}-{slug}.md"
            note_type = "adr"
            default_tags = ["adr", "architecture"]
            default_moc = "Architecture-MOC" if (self.vault_path / "01-MOCs" / "Architecture-MOC.md").exists() else "Home"
        elif norm_kind == "notion":
            filename = f"{slug}.md"
            note_type = "notion-summary"
            default_tags = ["notion", "reference"]
            default_moc = "Notion-Cache-Index" if (self.vault_path / "06-Notion-Cache" / "Notion-Cache-Index.md").exists() else "Home"
        elif norm_kind == "project":
            filename = f"{slug}.md"
            note_type = "project"
            default_tags = ["project"]
            default_moc = "Projects-MOC" if (self.vault_path / "01-MOCs" / "Projects-MOC.md").exists() else "Home"
        elif norm_kind == "report":
            filename = f"{slug}.md"
            note_type = "report"
            default_tags = ["report"]
            default_moc = "Home"
        else:
            filename = f"{slug}.md"
            note_type = norm_kind if norm_kind in {"knowledge", "learning", "troubleshooting"} else "note"
            default_tags = [note_type]
            default_moc = "Home"

        all_tags = sorted({*(t.strip().lstrip("#").lower() for t in (tags or []) if t.strip()), *default_tags})
        if project:
            all_tags = sorted({*all_tags, _slugify(project)})

        suggested_links: list[str] = list(related or [])
        if default_moc not in suggested_links:
            suggested_links.append(default_moc)

        if auto_link:
            rag = self.index.rag_query(f"{title} {content[:400]}", top_k=3, expand_graph=False)
            for hit in rag.get("results", []):
                stem = Path(hit["path"]).stem
                if hit["score"] >= 0.35 and stem not in suggested_links and stem != Path(filename).stem:
                    suggested_links.append(stem)

        extra_fm: dict[str, Any] = {}
        if project:
            extra_fm["project"] = project
        if notion_page_id:
            extra_fm["notion_page_id"] = notion_page_id

        source = "notion" if norm_kind == "notion" or notion_page_id else "local"
        rel_path = f"{folder}/{filename}"
        _, full = self.safe_resolve(rel_path)
        if full.exists():
            rel_path = f"{folder}/{Path(filename).stem}-{_today()}.md"

        res = self.create_note(
            rel_path,
            title=title,
            content=content,
            note_type=note_type,
            tags=all_tags,
            source=source,
            related=suggested_links,
            extra_frontmatter=extra_fm,
            overwrite=False,
        )
        res["auto_linked"] = suggested_links
        return res
