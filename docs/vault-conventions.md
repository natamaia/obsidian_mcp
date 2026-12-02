# Convenções de Vault, Tags, Aliases e Scopes — `obsidian-rag-mcp`

Este documento descreve como o parser, o indexador e as operações do `obsidian-rag-mcp` organizam pastas, frontmatter, tags, aliases, wikilinks e escopos multi-vault.

---

## 1. Estrutura de Pastas

### Vault de projeto (`<projeto>/obsidian/`)
Criado automaticamente por `init_project_vault` ou `log_project_activity`:

| Pasta | Finalidade |
| :--- | :--- |
| `Home.md` | Índice principal do projeto; recebe automaticamente bullets na seção `## Registro Recente`. |
| `01-Reports/` | Relatórios técnicos, auditorias e análises detalhadas. |
| `02-Activity-Log/` | Notas datadas (`YYYY-MM-DD-HHMM-<slug>.md`) geradas por `log_project_activity`. |
| `03-Decisions/` | Decisões arquiteturais (ADRs) do projeto. |
| `04-Architecture/` | Mapas arquiteturais e resumos sincronizados via `sync_graphify_summary`. |
| `99-Attachments/` | Anexos brutos (`.json`, `.csv`, logs) fora da indexação Markdown. |
| `.obsidian-rag/index.db` | Banco SQLite (FTS5 + TF-IDF + grafo) gerenciado automaticamente. |

### Mapeamento automático de `kind` (`capture_context` e `log_project_activity`)

| `kind` | Pasta destino | `type` no frontmatter | Tags padrão |
| :--- | :--- | :--- | :--- |
| `decision`, `adr` | `03-Decisions/` | `adr` | `adr`, `architecture` |
| `project` | `02-Projects/` | `project` | `project` |
| `report` | `01-Reports/` | `report` | `report` |
| `knowledge`, `learning`, `troubleshooting` | `04-Knowledge/` | igual ao `kind` | igual ao `kind` |
| `notion` | `06-Notion-Cache/` | `notion-summary` | `notion`, `reference` |
| `inbox` | `00-Inbox/` | `note` | `note` |
| `activity` *(via `log_project_activity`)* | `02-Activity-Log/` | `activity-log` | `activity-log`, `<kind>` |

Valores aceitos no parâmetro `kind` de `log_project_activity`: `analysis`, `implementation`, `investigation`, `fix`, `report`, `decision`.

---

## 2. Frontmatter YAML

Notas criadas pelas ferramentas seguem o formato padronizado:

```yaml
---
type: note
status: active
tags:
  - architecture
  - rag
aliases:
  - Nome Alternativo
source: local
created: '2026-01-01'
updated: '2026-01-01'
---
```

- Campos de data são normalizados para formato ISO (`YYYY-MM-DD`).
- Notas em `99-Templates/` são excluídas automaticamente das buscas `rag_query`, exceto quando `include_templates=true` ou `folder="99-Templates"`.

---

## 3. Tags

O parser extrai e normaliza tags de duas fontes:
1. **Frontmatter YAML:** chaves `tags` ou `tag` (aceita lista YAML ou string separada por espaços/vírgulas).
2. **Tags inline no corpo Markdown:** padrão `#tag` e tags hierárquicas `#categoria/subcategoria`.

Regras aplicadas:
- Prefixo `#` e barras extras são removidos; tags são normalizadas para minúsculas e deduplicadas ignorando acentos.
- Tags dentro de blocos de código cercados (```` ``` ````) ou código inline (`` `...` ``) são ignoradas.
- Em `find_by_tag`, o padrão é correspondência `OR`; passe `match_all=true` para exigir todas as tags (`AND`).
- Em `rag_query`, o filtro `tags` exige que a nota contenha todas as tags informadas.

---

## 4. Aliases e Resolução de `note_ref`

As ferramentas `read_note`, `update_note`, `update_frontmatter` e `get_note_graph` aceitam qualquer referência no parâmetro `note_ref`. A resolução é insensível a maiúsculas, minúsculas e acentos, seguindo esta ordem de prioridade:

1. Caminho relativo completo com `.md` (ex.: `03-Decisions/ADR-001.md`)
2. Caminho relativo sem `.md` (ex.: `03-Decisions/ADR-001`)
3. Nome do arquivo sem extensão (`stem`, ex.: `ADR-001`)
4. Título da nota (`frontmatter.title` ou primeiro heading `# H1`)
5. Qualquer valor listado em `aliases` ou `alias` no frontmatter YAML

---

## 5. Wikilinks e Embeds

O parser extrai links no estilo Obsidian fora de blocos de código:
- `[[Nota]]` — wikilink simples
- `[[Nota|Texto Exibido]]` — wikilink com alias visual
- `[[Nota#Seção]]` — wikilink apontando para heading específico
- `![[Nota]]` ou `![[Nota#Seção]]` — embed

Links resolvidos alimentam o grafo interno utilizado para:
- Expansão 1-hop em `rag_query` (`expand_graph=true`), trazendo notas conectadas em `related_notes` e aplicando leve reforço no ranking.
- Navegação 1-hop e 2-hop em `get_note_graph`.
- Diagnóstico de `unresolved` e `orphan_notes` em `vault_stats`.

---

## 6. Escopos Multi-Vault (`scope`)

Em `rag_query`, quando `project_path` é informado:
- `scope="both"` *(padrão)*: consulta o vault do projeto e o vault global simultaneamente, aplica multiplicador `1.1x` nos resultados locais do projeto e empacota o resultado final dentro de `max_tokens`.
- `scope="project"`: consulta apenas `<project_path>/obsidian/`.
- `scope="global"`: ignora o vault do projeto e consulta apenas o vault global.

---

## 7. Hook `SessionStart` (Opcional)

O script `hooks/obsidian_context_hook.py` recebe JSON via `stdin` (`workspacePaths` e `cwd`) e injeta uma mensagem de sistema informando se há vault local ativo em `<projeto>/obsidian/`.

Exemplo de registro em `~/.gemini/config/hooks.json`:

```json
{
  "obsidian-project-context": {
    "enabled": true,
    "SessionStart": [
      {
        "type": "command",
        "command": "python3 /path/to/obsidian-rag-mcp/hooks/obsidian_context_hook.py",
        "timeout": 5
      }
    ]
  }
}
```
