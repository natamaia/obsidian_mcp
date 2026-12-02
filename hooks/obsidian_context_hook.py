#!/usr/bin/env python3
"""Antigravity SessionStart hook: detects project-local obsidian/ vault and injects RAG/activity context."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

HOME_DIR = Path.home().resolve()
WORKSPACE_ROOT = Path(
    os.environ.get("OBSIDIAN_WORKSPACE_ROOT", str(HOME_DIR / "workspace"))
).expanduser().resolve()
_extra_ignored = [
    Path(p).expanduser().resolve()
    for p in os.environ.get("OBSIDIAN_IGNORED_WORKSPACES", "").split(os.pathsep)
    if p.strip()
]
IGNORED_WORKSPACES = {HOME_DIR, *_extra_ignored}


def find_project_root(paths: list[str]) -> Path | None:
    for raw in paths:
        if not raw:
            continue
        p = Path(raw).expanduser().resolve()
        if p in IGNORED_WORKSPACES or not p.is_dir():
            continue
        if (p / "obsidian").is_dir() or (p / ".git").exists():
            return p
        if WORKSPACE_ROOT in p.parents:
            return p
    return None


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        print("{}")
        return 0

    candidates: list[str] = []
    if isinstance(payload.get("workspacePaths"), list):
        candidates.extend(str(x) for x in payload["workspacePaths"])
    if payload.get("cwd"):
        candidates.append(str(payload["cwd"]))

    project = find_project_root(candidates)
    if not project:
        print("{}")
        return 0

    vault_dir = project / "obsidian"
    if vault_dir.is_dir():
        md_count = sum(1 for p in vault_dir.rglob("*.md") if ".obsidian" not in p.parts)
        act_dir = vault_dir / "02-Activity-Log"
        recent = sorted(act_dir.glob("*.md"), reverse=True)[:3] if act_dir.is_dir() else []
        recent_str = ", ".join(p.stem for p in recent) if recent else "nenhuma atividade registrada ainda"
        msg = (
            f"[Obsidian Project Vault ativo] project_path=\"{project}\" ({vault_dir}, {md_count} notas; "
            f"recentes: {recent_str}). Consulte obsidian:rag_query(query=..., project_path=\"{project}\", scope=\"both\") "
            f"antes de decisões/análises e salve descobertas ou entregas relevantes via "
            f"obsidian:log_project_activity(project_path=\"{project}\", ...)."
        )
    else:
        msg = (
            f"[Obsidian Project Vault] Projeto detectado em project_path=\"{project}\" (sem pasta obsidian/ ainda). "
            f"Ao concluir análises, relatórios ou implementações relevantes, use "
            f"obsidian:log_project_activity(project_path=\"{project}\", ...) para inicializar automaticamente "
            f"\"{project}/obsidian/\" (não versionado no Git via .git/info/exclude) e registrar o conhecimento."
        )

    out = {"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
