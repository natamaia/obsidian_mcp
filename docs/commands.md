# Referência de Ferramentas MCP, Recursos e CLI — `obsidian-rag-mcp`

Este documento lista todas as 16 ferramentas MCP, recursos (`obsidian://`) e subcomandos CLI disponíveis no `obsidian-rag-mcp`.

> **Parâmetros comuns de destino:** quase todas as ferramentas aceitam `project_path` (diretório raiz do projeto, apontando automaticamente para `<project_path>/obsidian/`) ou `vault_path` (override explícito de qualquer diretório de vault). Se ambos forem omitidos, o alvo padrão é o vault global (`OBSIDIAN_VAULT_PATH`).

---

## 1. Ferramentas MCP

### Busca RAG e Grafo

| Ferramenta | Parâmetros Principais | Descrição |
| :--- | :--- | :--- |
| `rag_query` | `query` *(obrigatório)*, `scope` (`both` / `project` / `global`), `top_k` *(6)*, `folder`, `tags`, `note_type`, `expand_graph` *(true)*, `max_tokens` *(2500)*, `include_templates` *(false)* | Busca híbrida BM25 + TF-IDF + expansão 1-hop de wikilinks. Com `project_path` e `scope="both"` (padrão), mescla resultados do projeto (peso `1.1x`) e do vault global respeitando `max_tokens`. |
| `get_note_graph` | `note_ref` *(obrigatório)*, `depth` (`1` ou `2`, padrão `1`) | Percorre wikilinks de saída e backlinks ao redor de uma nota e lista notas com tags compartilhadas. |
| `find_by_tag` | `tags` *(obrigatório, array)*, `match_all` *(padrão: `false`)* | Localiza notas que contenham qualquer uma das tags (`OR`) ou todas elas (`AND` quando `match_all=true`). |
| `list_notes` | `folder`, `tag`, `note_type`, `search_title`, `limit` *(50)*, `sort_by` (`updated` / `title`) | Lista notas do vault alvo com filtros por pasta, tag, tipo de frontmatter ou trecho do título/alias. |
| `vault_stats` | `project_path` / `vault_path` | Retorna métricas de saúde do vault: contagem de notas, chunks, palavras, links resolvidos/não resolvidos, pastas, top tags, notas hub e notas órfãs. |
| `reindex_vault` | `force` *(padrão: `false`)* | Sincroniza o índice incrementalmente ou força reconstrução completa do banco SQLite FTS5 + TF-IDF + grafo. |

### Multi-Vault e Registro Contínuo

| Ferramenta | Parâmetros Principais | Descrição |
| :--- | :--- | :--- |
| `init_project_vault` | `project_path` *(obrigatório)*, `project_name`, `register_in_global` *(padrão: `true`)* | Inicializa `<project_path>/obsidian/`, adiciona `obsidian/` ao `.git/info/exclude` e cria ponteiro em `02-Projects/` no vault global. |
| `log_project_activity` | `project_path` *(obrigatório)*, `title` *(obrigatório)*, `summary` *(obrigatório)*, `kind` *(padrão: `analysis`)*, `details`, `findings`, `files_touched`, `decisions`, `next_steps`, `tags`, `related`, `auto_link` *(true)* | Cria nota datada em `02-Activity-Log/`, inicializa o vault local se necessário, sugere wikilinks automáticos e adiciona resumo em `Home.md`. |
| `capture_context` | `kind` *(obrigatório)*, `title` *(obrigatório)*, `content` *(obrigatório)*, `tags`, `project`, `notion_page_id`, `related`, `auto_link` *(true)* | Captura estruturada de decisões, relatórios, aprendizados, troubleshooting ou resumos do Notion na pasta correspondente ao `kind`. |
| `sync_graphify_summary` | `project_path` *(obrigatório)*, `repo_path`, `project_name` | Importa `graphify-out/GRAPH_REPORT.md` de um repositório para `04-Architecture/` (vault de projeto) ou `05-Graphify/` (vault global). |

### Leitura e Escrita de Notas (CRUD)

| Ferramenta | Parâmetros Principais | Descrição |
| :--- | :--- | :--- |
| `read_note` | `note_ref` *(obrigatório)*, `heading`, `include_links` *(true)* | Lê uma nota por caminho, nome do arquivo, título ou alias; pode retornar apenas uma seção específica via `heading`. |
| `create_note` | `path` *(obrigatório)*, `title` *(obrigatório)*, `content` *(obrigatório)*, `note_type` *(note)*, `tags`, `aliases`, `source` *(local)*, `related`, `extra_frontmatter`, `overwrite` *(false)* | Cria uma nota Markdown com frontmatter YAML padronizado e seção `## Relacionados`, reindexando automaticamente. |
| `update_note` | `note_ref` *(obrigatório)*, `content` *(obrigatório)*, `mode` (`append` / `prepend` / `replace` / `append_section`), `heading` | Atualiza o corpo de uma nota existente e o campo `updated` do frontmatter. |
| `update_frontmatter` | `note_ref` *(obrigatório)*, `updates` *(obrigatório, objeto)*, `remove_keys` *(array)* | Mescla/atualiza campos do frontmatter YAML sem alterar o conteúdo Markdown (tags são mescladas e deduplicadas). |

### Anexos Brutos (`99-Attachments/`)

| Ferramenta | Parâmetros Principais | Descrição |
| :--- | :--- | :--- |
| `save_attachment` | `source_path` *(obrigatório)*, `dest_name`, `overwrite` *(false)* | Copia arquivo bruto (JSON, CSV, log, etc.) para `99-Attachments/` com verificação SHA-256, sem poluir o índice Markdown. |
| `read_attachment` | `attachment_name` *(obrigatório)*, `json_path`, `search`, `max_chars` *(20000)* | Lê anexos de texto ou JSON com navegação por dot-path (`json_path`) e filtragem case/accent-insensitive (`search`). |

---

## 2. Recursos MCP (`resources`)

| URI | MIME Type | Conteúdo |
| :--- | :--- | :--- |
| `obsidian://stats` | `application/json` | Estatísticas ao vivo do vault global. |
| `obsidian://note/<caminho-relativo>` | `text/markdown` | Conteúdo bruto da nota indicada no vault global. |

---

## 3. Comandos CLI

### Flags globais

| Flag | Descrição |
| :--- | :--- |
| `--vault <dir>` | Define o caminho do vault global (padrão: `OBSIDIAN_VAULT_PATH` ou `~/vaults/knowledge-base`). |
| `--project <dir>` | Define o projeto alvo (`<dir>/obsidian/`). |
| `--db <arquivo>` | Caminho opcional do banco SQLite para o índice do vault global. |

### Subcomandos

| Comando | Descrição |
| :--- | :--- |
| `python3 server.py serve` | Inicia o servidor MCP em modo `stdio` (padrão se nenhum subcomando for informado). |
| `python3 server.py index [--force]` | Sincroniza ou reconstrói (`--force`) o índice do vault alvo. |
| `python3 server.py query "<texto>" [--top-k 5] [--scope both\|project\|global]` | Executa busca RAG híbrida pelo terminal. |
| `python3 server.py stats` | Imprime estatísticas e saúde do vault alvo. |
| `python3 server.py init-project <dir> [--name <nome>] [--no-global-pointer]` | Inicializa `<dir>/obsidian/` e exclui do Git via `.git/info/exclude`. |
| `python3 server.py read-attachment <arquivo> [--json-path <path>] [--search <termo>]` | Consulta anexo armazenado em `99-Attachments/`. |

### Exemplos

```bash
# Inicializar vault local em um projeto
python3 server.py init-project /path/to/project

# Ver estatísticas do vault local do projeto
python3 server.py --project /path/to/project stats

# Buscar combinando vault do projeto e vault global
python3 server.py --project /path/to/project query "arquitetura de cache" --scope both

# Consultar campo específico de um JSON salvo em 99-Attachments/
python3 server.py --project /path/to/project read-attachment report.json --json-path section.items --search termo
```
