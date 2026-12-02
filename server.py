#!/usr/bin/env python3
"""Obsidian Local RAG MCP Server (Multi-Vault Stdio JSON-RPC 2.0 + CLI).

Supports both:
- Global vault (OBSIDIAN_VAULT_PATH, default ~/vaults/knowledge-base)
- Per-project untracked Obsidian vaults (<project_path>/obsidian/)

Provides hybrid BM25 (SQLite FTS5) + TF-IDF (NumPy) + Wikilink Graph RAG retrieval,
continuous project activity logging, attachment handling, and Graphify/Notion bridges.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from pathlib import Path
from typing import Any

from indexer import VaultIndex
from vault_ops import PROJECT_VAULT_DIRNAME, VaultOps, scaffold_project_vault

SERVER_NAME = "obsidian-rag-mcp"
SERVER_VERSION = "2.0.0"
DEFAULT_PROTOCOL_VERSION = "2024-11-05"
DEFAULT_VAULT_PATH = str(Path.home() / "vaults" / "knowledge-base")

VAULT_TARGET_PROPS: dict[str, Any] = {
    "project_path": {
        "type": "string",
        "description": "Optional project root directory; automatically targets <project_path>/obsidian/ (untracked project vault).",
    },
    "vault_path": {
        "type": "string",
        "description": "Optional explicit Obsidian vault directory override. Defaults to OBSIDIAN_VAULT_PATH when neither project_path nor vault_path is set.",
    },
}


def _with_vault_props(props: dict[str, Any]) -> dict[str, Any]:
    merged = dict(props)
    merged.update(VAULT_TARGET_PROPS)
    return merged


TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "name": "rag_query",
        "description": (
            "Hybrid RAG search combining SQLite FTS5 (BM25), TF-IDF cosine similarity (NumPy), "
            "and 1-hop wikilink/backlink graph expansion. When project_path is passed with scope='both' (default), "
            "searches BOTH <project_path>/obsidian/ and the global vault, merging results under max_tokens."
        ),
        "inputSchema": {
            "type": "object",
            "properties": _with_vault_props(
                {
                    "query": {"type": "string", "description": "Natural language question or keywords."},
                    "scope": {
                        "type": "string",
                        "enum": ["both", "project", "global"],
                        "default": "both",
                        "description": "When project_path is provided, search 'both' (project+global), 'project' only, or 'global' only.",
                    },
                    "top_k": {"type": "integer", "default": 6, "minimum": 1, "maximum": 20},
                    "folder": {"type": "string", "description": "Optional vault subfolder filter (e.g. '01-Reports')."},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "note_type": {"type": "string"},
                    "expand_graph": {"type": "boolean", "default": True},
                    "max_tokens": {"type": "integer", "default": 2500, "minimum": 200, "maximum": 12000},
                    "include_templates": {"type": "boolean", "default": False},
                }
            ),
            "required": ["query"],
        },
    },
    {
        "name": "init_project_vault",
        "description": (
            "Initialize an untracked Obsidian RAG vault at <project_path>/obsidian/, automatically "
            "excluding obsidian/ from Git via .git/info/exclude and registering a lightweight pointer in the global vault."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": "Absolute path to the project root directory."},
                "project_name": {"type": "string", "description": "Optional project display name."},
                "register_in_global": {"type": "boolean", "default": True},
            },
            "required": ["project_path"],
        },
    },
    {
        "name": "log_project_activity",
        "description": (
            "Save a structured knowledge/activity note inside <project_path>/obsidian/02-Activity-Log/ "
            "documenting what was analyzed, discovered, decided, or implemented in the project, "
            "auto-initializing the untracked project vault if needed and updating Home.md."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": "Absolute path to the project root directory."},
                "title": {"type": "string", "description": "Concise title of what was analyzed or done."},
                "summary": {"type": "string", "description": "Short 2-4 sentence executive summary."},
                "kind": {
                    "type": "string",
                    "enum": ["analysis", "implementation", "investigation", "fix", "report", "decision"],
                    "default": "analysis",
                },
                "details": {"type": "string", "description": "Optional detailed technical notes in Markdown."},
                "findings": {"type": "array", "items": {"type": "string"}, "description": "Bullet list of key findings or actions taken."},
                "files_touched": {"type": "array", "items": {"type": "string"}, "description": "Relevant file paths analyzed or modified."},
                "decisions": {"type": "array", "items": {"type": "string"}},
                "next_steps": {"type": "array", "items": {"type": "string"}},
                "tags": {"type": "array", "items": {"type": "string"}},
                "related": {"type": "array", "items": {"type": "string"}},
                "auto_link": {"type": "boolean", "default": True},
            },
            "required": ["project_path", "title", "summary"],
        },
    },
    {
        "name": "save_attachment",
        "description": "Copy a raw file (e.g. JSON, CSV, log) into <vault>/99-Attachments/ with SHA-256 verification without polluting the Markdown RAG index.",
        "inputSchema": {
            "type": "object",
            "properties": _with_vault_props(
                {
                    "source_path": {"type": "string", "description": "Absolute path of the source file to store."},
                    "dest_name": {"type": "string", "description": "Optional destination filename inside 99-Attachments/."},
                    "overwrite": {"type": "boolean", "default": False},
                }
            ),
            "required": ["source_path"],
        },
    },
    {
        "name": "read_attachment",
        "description": "Read or query a raw text/JSON attachment in <vault>/99-Attachments/ with optional JSON dot-path navigation and substring filtering.",
        "inputSchema": {
            "type": "object",
            "properties": _with_vault_props(
                {
                    "attachment_name": {"type": "string", "description": "Filename inside 99-Attachments/ (e.g. 'report.json')."},
                    "json_path": {"type": "string", "description": "Optional dot-path into a JSON attachment (e.g. 'section.items')."},
                    "search": {"type": "string", "description": "Optional case/accent-insensitive substring filter."},
                    "max_chars": {"type": "integer", "default": 20000, "minimum": 500, "maximum": 100000},
                }
            ),
            "required": ["attachment_name"],
        },
    },
    {
        "name": "vault_stats",
        "description": "Return Obsidian vault health: note/chunk/link counts, folders, top tags, hub notes (most backlinked), and orphan notes.",
        "inputSchema": {"type": "object", "properties": _with_vault_props({})},
    },
    {
        "name": "reindex_vault",
        "description": "Synchronize or force-rebuild the SQLite FTS5 + TF-IDF + link graph index.",
        "inputSchema": {
            "type": "object",
            "properties": _with_vault_props({"force": {"type": "boolean", "default": False}}),
        },
    },
    {
        "name": "list_notes",
        "description": "List notes in the target Obsidian vault filtered by folder, tag, frontmatter type, or title substring.",
        "inputSchema": {
            "type": "object",
            "properties": _with_vault_props(
                {
                    "folder": {"type": "string"},
                    "tag": {"type": "string"},
                    "note_type": {"type": "string"},
                    "search_title": {"type": "string"},
                    "limit": {"type": "integer", "default": 50, "minimum": 1, "maximum": 200},
                    "sort_by": {"type": "string", "enum": ["updated", "title"], "default": "updated"},
                }
            ),
        },
    },
    {
        "name": "read_note",
        "description": "Read an Obsidian note by path, filename stem, title, or alias, returning frontmatter, headings, links, and body (or a specific section).",
        "inputSchema": {
            "type": "object",
            "properties": _with_vault_props(
                {
                    "note_ref": {"type": "string"},
                    "heading": {"type": "string"},
                    "include_links": {"type": "boolean", "default": True},
                }
            ),
            "required": ["note_ref"],
        },
    },
    {
        "name": "get_note_graph",
        "description": "Traverse outgoing wikilinks and incoming backlinks around a note (1 or 2 hops) plus notes sharing tags.",
        "inputSchema": {
            "type": "object",
            "properties": _with_vault_props(
                {
                    "note_ref": {"type": "string"},
                    "depth": {"type": "integer", "default": 1, "minimum": 1, "maximum": 2},
                }
            ),
            "required": ["note_ref"],
        },
    },
    {
        "name": "find_by_tag",
        "description": "Find all notes matching one or more tags (OR by default, or AND when match_all=true).",
        "inputSchema": {
            "type": "object",
            "properties": _with_vault_props(
                {
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "match_all": {"type": "boolean", "default": False},
                }
            ),
            "required": ["tags"],
        },
    },
    {
        "name": "create_note",
        "description": "Create a new Markdown note with standardized YAML frontmatter and optional wikilink relations, immediately updating the RAG index.",
        "inputSchema": {
            "type": "object",
            "properties": _with_vault_props(
                {
                    "path": {"type": "string"},
                    "title": {"type": "string"},
                    "content": {"type": "string"},
                    "note_type": {"type": "string", "default": "note"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "aliases": {"type": "array", "items": {"type": "string"}},
                    "source": {"type": "string", "default": "local"},
                    "related": {"type": "array", "items": {"type": "string"}},
                    "extra_frontmatter": {"type": "object"},
                    "overwrite": {"type": "boolean", "default": False},
                }
            ),
            "required": ["path", "title", "content"],
        },
    },
    {
        "name": "update_note",
        "description": "Update an existing note via append, prepend, replace, or append_section (under a specific heading), auto-updating the RAG index.",
        "inputSchema": {
            "type": "object",
            "properties": _with_vault_props(
                {
                    "note_ref": {"type": "string"},
                    "content": {"type": "string"},
                    "mode": {"type": "string", "enum": ["append", "prepend", "replace", "append_section"], "default": "append"},
                    "heading": {"type": "string"},
                }
            ),
            "required": ["note_ref", "content"],
        },
    },
    {
        "name": "update_frontmatter",
        "description": "Merge/update YAML frontmatter fields without changing the note body.",
        "inputSchema": {
            "type": "object",
            "properties": _with_vault_props(
                {
                    "note_ref": {"type": "string"},
                    "updates": {"type": "object"},
                    "remove_keys": {"type": "array", "items": {"type": "string"}},
                }
            ),
            "required": ["note_ref", "updates"],
        },
    },
    {
        "name": "sync_graphify_summary",
        "description": "Import a repository's graphify-out/GRAPH_REPORT.md into the project vault (04-Architecture/) or global vault (05-Graphify/).",
        "inputSchema": {
            "type": "object",
            "properties": _with_vault_props(
                {
                    "repo_path": {"type": "string", "description": "Optional path to repo with graphify-out/GRAPH_REPORT.md (defaults to project_path)."},
                    "project_name": {"type": "string"},
                }
            ),
            "required": ["project_path"],
        },
    },
    {
        "name": "capture_context",
        "description": "Quickly capture durable context (ADR decision, report, learning, troubleshooting, project context, or distilled Notion summary) with automatic wikilink suggestions.",
        "inputSchema": {
            "type": "object",
            "properties": _with_vault_props(
                {
                    "kind": {
                        "type": "string",
                        "enum": ["decision", "adr", "project", "report", "knowledge", "learning", "troubleshooting", "notion", "inbox"],
                    },
                    "title": {"type": "string"},
                    "content": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "project": {"type": "string"},
                    "notion_page_id": {"type": "string"},
                    "related": {"type": "array", "items": {"type": "string"}},
                    "auto_link": {"type": "boolean", "default": True},
                }
            ),
            "required": ["kind", "title", "content"],
        },
    },
]


class ObsidianMCPServer:
    """Multi-vault MCP JSON-RPC 2.0 Stdio Server for Obsidian RAG."""

    def __init__(self, default_vault_path: str | Path, db_path: str | Path | None = None) -> None:
        self.default_vault_path = Path(default_vault_path).expanduser().resolve()
        self.default_db_path = Path(db_path).expanduser().resolve() if db_path else None
        self._vaults: dict[Path, tuple[VaultIndex, VaultOps]] = {}
        # Warm default global vault on startup
        self.index, self.ops = self._get_vault(self.default_vault_path, db_path=self.default_db_path)

    def _get_vault(
        self, vault_path: Path, *, db_path: Path | None = None
    ) -> tuple[VaultIndex, VaultOps]:
        resolved = vault_path.expanduser().resolve()
        if resolved not in self._vaults:
            idx = VaultIndex(resolved, db_path=db_path)
            idx.sync()
            self._vaults[resolved] = (idx, VaultOps(idx))
        return self._vaults[resolved]

    def resolve_target_vault(
        self,
        *,
        project_path: str | None = None,
        vault_path: str | None = None,
        auto_init_project: bool = False,
    ) -> tuple[VaultIndex, VaultOps, str]:
        """Resolve (index, ops, label) for either an explicit vault, <project_path>/obsidian, or global vault."""
        if vault_path:
            vp = Path(vault_path).expanduser().resolve()
            idx, ops = self._get_vault(vp)
            return idx, ops, "custom"

        if project_path:
            proj = Path(project_path).expanduser().resolve()
            vp = proj if proj.name == PROJECT_VAULT_DIRNAME else proj / PROJECT_VAULT_DIRNAME
            if auto_init_project and not (vp / ".obsidian").exists():
                scaffold_project_vault(proj, global_ops=self.ops)
            idx, ops = self._get_vault(vp)
            return idx, ops, "project"

        return self.index, self.ops, "global"

    def close(self) -> None:
        for idx, _ in self._vaults.values():
            idx.close()
        self._vaults.clear()

    def _rag_query_multi(self, args: dict[str, Any]) -> dict[str, Any]:
        project_path = args.get("project_path")
        vault_path = args.get("vault_path")
        scope = str(args.get("scope") or ("both" if project_path else "global")).strip().lower()
        top_k = int(args.get("top_k", 6))
        max_tokens = int(args.get("max_tokens", 2500))
        common_kwargs = {
            "query": str(args["query"]),
            "top_k": top_k,
            "folder": args.get("folder"),
            "tags": args.get("tags"),
            "note_type": args.get("note_type"),
            "expand_graph": bool(args.get("expand_graph", True)),
            "max_tokens": max_tokens,
            "include_templates": bool(args.get("include_templates", False)),
        }

        if vault_path or not project_path or scope == "global":
            idx, _, label = self.resolve_target_vault(
                project_path=None if scope == "global" else project_path,
                vault_path=vault_path,
            )
            res = idx.rag_query(**common_kwargs)
            for item in res.get("results", []):
                item["vault"] = label
                item["vault_path"] = str(idx.vault_path)
            res["scope"] = label
            return res

        proj_root = Path(project_path).expanduser().resolve()
        proj_vault_dir = proj_root if proj_root.name == PROJECT_VAULT_DIRNAME else proj_root / PROJECT_VAULT_DIRNAME
        proj_exists = proj_vault_dir.exists()

        if scope == "project":
            if not proj_exists:
                return {
                    "query": common_kwargs["query"],
                    "scope": "project",
                    "result_count": 0,
                    "total_tokens_used": 0,
                    "results": [],
                    "related_notes": [],
                    "note": f"Project vault not initialized at {proj_vault_dir}. Call init_project_vault or log_project_activity first.",
                }
            p_idx, _, _ = self.resolve_target_vault(project_path=project_path)
            res = p_idx.rag_query(**common_kwargs)
            for item in res.get("results", []):
                item["vault"] = "project"
                item["vault_path"] = str(p_idx.vault_path)
            res["scope"] = "project"
            return res

        # scope == "both": combine project vault (1.1x preference) + global vault
        combined_results: list[dict[str, Any]] = []
        combined_related: list[dict[str, Any]] = []

        if proj_exists and proj_vault_dir != self.default_vault_path:
            p_idx, _, _ = self.resolve_target_vault(project_path=project_path)
            p_res = p_idx.rag_query(**common_kwargs)
            for item in p_res.get("results", []):
                item["vault"] = "project"
                item["vault_path"] = str(p_idx.vault_path)
                item["_rank_score"] = round(float(item["score"]) * 1.1, 4)
                combined_results.append(item)
            for rel in p_res.get("related_notes", []):
                rel["vault"] = "project"
                combined_related.append(rel)

        g_res = self.index.rag_query(**common_kwargs)
        for item in g_res.get("results", []):
            item["vault"] = "global"
            item["vault_path"] = str(self.index.vault_path)
            item["_rank_score"] = float(item["score"])
            combined_results.append(item)
        for rel in g_res.get("related_notes", []):
            rel["vault"] = "global"
            combined_related.append(rel)

        combined_results.sort(key=lambda x: x["_rank_score"], reverse=True)
        packed: list[dict[str, Any]] = []
        tokens_used = 0
        for item in combined_results:
            if len(packed) >= top_k:
                break
            ctok = int(item.get("token_count", 0))
            if packed and tokens_used + ctok > max_tokens:
                continue
            item.pop("_rank_score", None)
            packed.append(item)
            tokens_used += ctok

        return {
            "query": common_kwargs["query"],
            "scope": "both",
            "project_vault": str(proj_vault_dir) if proj_exists else None,
            "global_vault": str(self.index.vault_path),
            "result_count": len(packed),
            "total_tokens_used": tokens_used,
            "results": packed,
            "related_notes": combined_related[:10],
        }

    def dispatch_tool(self, name: str, args: dict[str, Any]) -> Any:
        if name == "rag_query":
            return self._rag_query_multi(args)

        if name == "init_project_vault":
            register_in_global = bool(args.get("register_in_global", True))
            res = scaffold_project_vault(
                args["project_path"],
                project_name=args.get("project_name"),
                global_ops=self.ops if register_in_global else None,
            )
            # Warm project index
            idx, _ = self._get_vault(Path(res["vault_path"]))
            res["sync"] = idx.sync()
            return res

        if name == "log_project_activity":
            project_path = str(args["project_path"])
            proj_root = Path(project_path).expanduser().resolve()
            proj_name = proj_root.parent.name if proj_root.name == PROJECT_VAULT_DIRNAME else proj_root.name
            _, ops, _ = self.resolve_target_vault(project_path=project_path, auto_init_project=True)
            res = ops.log_project_activity(
                title=str(args["title"]),
                summary=str(args["summary"]),
                kind=str(args.get("kind", "analysis")),
                details=args.get("details"),
                findings=args.get("findings"),
                files_touched=args.get("files_touched"),
                decisions=args.get("decisions"),
                next_steps=args.get("next_steps"),
                tags=args.get("tags"),
                related=args.get("related"),
                project_name=proj_name,
                auto_link=bool(args.get("auto_link", True)),
            )
            res["vault_path"] = str(ops.vault_path)
            return res

        project_path = args.get("project_path")
        vault_path = args.get("vault_path")

        if name == "save_attachment":
            _, ops, _ = self.resolve_target_vault(
                project_path=project_path, vault_path=vault_path, auto_init_project=bool(project_path)
            )
            return ops.save_attachment(
                source_path=str(args["source_path"]),
                dest_name=args.get("dest_name"),
                overwrite=bool(args.get("overwrite", False)),
            )

        if name == "read_attachment":
            _, ops, _ = self.resolve_target_vault(project_path=project_path, vault_path=vault_path)
            return ops.read_attachment(
                attachment_name=str(args["attachment_name"]),
                json_path=args.get("json_path"),
                search=args.get("search"),
                max_chars=int(args.get("max_chars", 20000)),
            )

        if name == "sync_graphify_summary":
            repo_path = str(args.get("repo_path") or args["project_path"])
            # Write into project vault if it exists (or vault_path given), else global vault
            target_project = project_path if (project_path and (Path(project_path).expanduser().resolve() / PROJECT_VAULT_DIRNAME).exists()) else None
            _, ops, _ = self.resolve_target_vault(project_path=target_project, vault_path=vault_path)
            return ops.sync_graphify_summary(
                project_path=repo_path,
                project_name=args.get("project_name"),
            )

        # Standard vault-scoped tools
        auto_init = name in {"create_note", "capture_context"} and bool(project_path)
        idx, ops, _ = self.resolve_target_vault(
            project_path=project_path, vault_path=vault_path, auto_init_project=auto_init
        )

        if name == "vault_stats":
            return idx.vault_stats()
        if name == "reindex_vault":
            return idx.sync(force=bool(args.get("force", False)))
        if name == "list_notes":
            return idx.list_notes(
                folder=args.get("folder"),
                tag=args.get("tag"),
                note_type=args.get("note_type"),
                search_title=args.get("search_title"),
                limit=int(args.get("limit", 50)),
                sort_by=str(args.get("sort_by", "updated")),
            )
        if name == "read_note":
            return ops.read_note(
                note_ref=str(args["note_ref"]),
                heading=args.get("heading"),
                include_links=bool(args.get("include_links", True)),
            )
        if name == "get_note_graph":
            return idx.get_note_graph(
                note_ref=str(args["note_ref"]),
                depth=int(args.get("depth", 1)),
            )
        if name == "find_by_tag":
            return idx.find_by_tag(
                tags=list(args.get("tags", [])),
                match_all=bool(args.get("match_all", False)),
            )
        if name == "create_note":
            return ops.create_note(
                path=str(args["path"]),
                title=str(args["title"]),
                content=str(args["content"]),
                note_type=str(args.get("note_type", "note")),
                tags=args.get("tags"),
                aliases=args.get("aliases"),
                source=str(args.get("source", "local")),
                related=args.get("related"),
                extra_frontmatter=args.get("extra_frontmatter"),
                overwrite=bool(args.get("overwrite", False)),
            )
        if name == "update_note":
            return ops.update_note(
                note_ref=str(args["note_ref"]),
                content=str(args["content"]),
                mode=str(args.get("mode", "append")),
                heading=args.get("heading"),
            )
        if name == "update_frontmatter":
            return ops.update_frontmatter(
                note_ref=str(args["note_ref"]),
                updates=dict(args.get("updates", {})),
                remove_keys=args.get("remove_keys"),
            )
        if name == "capture_context":
            return ops.capture_context(
                kind=str(args["kind"]),
                title=str(args["title"]),
                content=str(args["content"]),
                tags=args.get("tags"),
                project=args.get("project"),
                notion_page_id=args.get("notion_page_id"),
                related=args.get("related"),
                auto_link=bool(args.get("auto_link", True)),
            )
        raise ValueError(f"Unknown tool: {name}")

    def list_resources(self) -> list[dict[str, Any]]:
        notes = self.index.list_notes(limit=200, sort_by="updated")
        resources: list[dict[str, Any]] = [
            {
                "uri": "obsidian://stats",
                "name": "Vault Statistics",
                "description": "Live health, tag, hub, and orphan summary of the global Obsidian RAG vault.",
                "mimeType": "application/json",
            }
        ]
        for n in notes:
            resources.append(
                {
                    "uri": f"obsidian://note/{n['path']}",
                    "name": n["title"],
                    "description": f"[{n['type']}] {n['path']}",
                    "mimeType": "text/markdown",
                }
            )
        return resources

    def read_resource(self, uri: str) -> dict[str, Any]:
        if uri == "obsidian://stats":
            return {
                "contents": [
                    {
                        "uri": uri,
                        "mimeType": "application/json",
                        "text": json.dumps(self.index.vault_stats(), ensure_ascii=False, indent=2),
                    }
                ]
            }
        prefix = "obsidian://note/"
        if uri.startswith(prefix):
            rel = uri[len(prefix) :]
            _, full_path = self.ops.safe_resolve(rel, ensure_md=False)
            if not full_path.exists():
                raise FileNotFoundError(f"Resource not found: {uri}")
            return {
                "contents": [
                    {
                        "uri": uri,
                        "mimeType": "text/markdown",
                        "text": full_path.read_text(encoding="utf-8", errors="replace"),
                    }
                ]
            }
        raise ValueError(f"Unsupported resource URI: {uri}")

    def handle_request(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method = msg.get("method")
        req_id = msg.get("id")
        params = msg.get("params") or {}

        if req_id is None:
            return None

        try:
            if method == "initialize":
                client_proto = params.get("protocolVersion") or DEFAULT_PROTOCOL_VERSION
                result = {
                    "protocolVersion": client_proto,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                    },
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                    "instructions": (
                        "Obsidian Local RAG MCP Server (Multi-Vault). Pass project_path to target a "
                        "project's untracked <project>/obsidian/ vault (rag_query defaults to scope='both' "
                        "merging project + global memory). Call log_project_activity after substantive "
                        "analyses, investigations, or implementations to persist project knowledge."
                    ),
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS_SCHEMA}
            elif method == "tools/call":
                tool_name = params.get("name")
                tool_args = params.get("arguments") or {}
                try:
                    payload = self.dispatch_tool(str(tool_name), dict(tool_args))
                    result = {
                        "content": [
                            {"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}
                        ],
                        "isError": False,
                    }
                except Exception as exc:
                    result = {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps({"error": str(exc)}, ensure_ascii=False, indent=2),
                            }
                        ],
                        "isError": True,
                    }
            elif method == "resources/list":
                result = {"resources": self.list_resources()}
            elif method == "resources/read":
                result = self.read_resource(str(params.get("uri", "")))
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }
            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        except Exception as exc:
            sys.stderr.write(f"[{SERVER_NAME}] Error handling {method}: {exc}\n{traceback.format_exc()}\n")
            sys.stderr.flush()
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32603, "message": str(exc)},
            }

    def serve_stdio(self) -> None:
        """Main JSON-RPC 2.0 newline-delimited stdio loop."""
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as exc:
                err = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                sys.stdout.write(json.dumps(err, ensure_ascii=False) + "\n")
                sys.stdout.flush()
                continue

            response = self.handle_request(msg)
            if response is not None:
                sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
                sys.stdout.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Obsidian Local RAG MCP Server (Multi-Vault)")
    parser.add_argument(
        "--vault",
        default=os.environ.get("OBSIDIAN_VAULT_PATH", DEFAULT_VAULT_PATH),
        help="Path to the global Obsidian vault directory.",
    )
    parser.add_argument(
        "--project",
        default=None,
        help="Optional project root directory (targets <project>/obsidian/).",
    )
    parser.add_argument(
        "--db",
        default=os.environ.get("OBSIDIAN_INDEX_PATH"),
        help="Optional path to SQLite RAG index DB for global vault.",
    )
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("serve", help="Run MCP stdio server (default).")

    p_idx = sub.add_parser("index", help="Index/sync the target vault.")
    p_idx.add_argument("--force", action="store_true")

    p_q = sub.add_parser("query", help="Run a hybrid RAG query.")
    p_q.add_argument("text")
    p_q.add_argument("--top-k", type=int, default=5)
    p_q.add_argument("--scope", choices=["both", "project", "global"], default=None)

    sub.add_parser("stats", help="Print vault stats.")

    p_init = sub.add_parser("init-project", help="Initialize <project>/obsidian/ vault.")
    p_init.add_argument("project_dir")
    p_init.add_argument("--name", default=None)
    p_init.add_argument("--no-global-pointer", action="store_true")

    p_att = sub.add_parser("read-attachment", help="Inspect an attachment inside 99-Attachments/.")
    p_att.add_argument("name")
    p_att.add_argument("--json-path", default=None)
    p_att.add_argument("--search", default=None)

    args = parser.parse_args(argv)
    cmd = args.cmd or "serve"

    server = ObsidianMCPServer(args.vault, db_path=args.db)
    try:
        if cmd == "serve":
            server.serve_stdio()
        elif cmd == "index":
            res = server.dispatch_tool("reindex_vault", {"force": args.force, "project_path": args.project})
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif cmd == "query":
            q_args: dict[str, Any] = {
                "query": args.text,
                "top_k": args.top_k,
                "project_path": args.project,
            }
            if args.scope:
                q_args["scope"] = args.scope
            res = server.dispatch_tool("rag_query", q_args)
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif cmd == "stats":
            res = server.dispatch_tool("vault_stats", {"project_path": args.project})
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif cmd == "init-project":
            res = server.dispatch_tool(
                "init_project_vault",
                {
                    "project_path": args.project_dir,
                    "project_name": args.name,
                    "register_in_global": not args.no_global_pointer,
                },
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif cmd == "read-attachment":
            res = server.dispatch_tool(
                "read_attachment",
                {
                    "attachment_name": args.name,
                    "json_path": args.json_path,
                    "search": args.search,
                    "project_path": args.project,
                },
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
    finally:
        server.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
