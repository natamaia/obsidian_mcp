# obsidian-rag-mcp

Servidor MCP (Model Context Protocol, JSON-RPC 2.0 via `stdio`) e utilitário CLI em Python 3 para usar vaults do **Obsidian** como base de conhecimento **RAG** local e 100% offline.

> **Nota:** Este projeto foi desenvolvido com auxílio de Inteligência Artificial.

## Arquitetura

O servidor opera em arquitetura **Multi-Vault (Projeto + Global)**:

- **Vault por projeto (`<projeto>/obsidian/`):** isolado e não versionado (adicionado automaticamente ao `.git/info/exclude`).
- **Vault global (`~/vaults/knowledge-base` por padrão):** memória cross-project, decisões arquiteturais (ADRs), ponteiros de projetos e sínteses.

Componentes internos:
- **Parser (`parser.py`):** YAML frontmatter, tags, aliases, `[[wikilinks]]`, `![[embeds]]`, normalização de acentos e chunking hierárquico por headings.
- **Motor Híbrido (`indexer.py`):** busca combinando SQLite FTS5 (BM25 com remoção de diacríticos) + similaridade de cosseno TF-IDF (NumPy) via Reciprocal Rank Fusion (RRF), expansão 1-hop no grafo de wikilinks/backlinks e sincronização incremental por `mtime` + `sha256`.
- **Operações e MCP (`vault_ops.py` e `server.py`):** 16 ferramentas nativas e 2 tipos de recursos MCP (`obsidian://stats` e `obsidian://note/<path>`).
- **Hook opcional (`hooks/obsidian_context_hook.py`):** script `SessionStart` para detectar automaticamente projetos abertos e injetar contexto do vault local.

## Requisitos e Instalação

Instale as dependências listadas em [requirements.txt](requirements.txt):

```bash
pip install -r requirements.txt
```

### Variáveis de ambiente suportadas

| Variável | Padrão | Descrição |
| :--- | :--- | :--- |
| `OBSIDIAN_VAULT_PATH` | `~/vaults/knowledge-base` | Caminho do vault global padrão. |
| `OBSIDIAN_INDEX_PATH` | `<vault>/.obsidian-rag/index.db` | Caminho opcional para o banco SQLite do índice do vault global. |
| `OBSIDIAN_WORKSPACE_ROOT` | `~/workspace` | Diretório base usado pelo hook `obsidian_context_hook.py` para detecção de projetos. |
| `OBSIDIAN_IGNORED_WORKSPACES` | *(vazio)* | Lista de diretórios ignorados pelo hook, separados por `:` (Linux/macOS) ou `;` (Windows). |

### Configuração em clientes MCP

Adicione a entrada abaixo ao arquivo de configuração do seu cliente MCP:

```json
{
  "mcpServers": {
    "obsidian": {
      "command": "python3",
      "args": ["/path/to/obsidian-rag-mcp/server.py", "serve"],
      "env": {
        "OBSIDIAN_VAULT_PATH": "/path/to/your/vault"
      }
    }
  }
}
```

## Documentação

- [Referência de Ferramentas MCP, Recursos e CLI](docs/commands.md)
- [Convenções de Vault, Frontmatter, Tags, Aliases e Scopes](docs/vault-conventions.md)

## Licença

Este projeto é distribuído sob a **Licença MIT**, permitindo uso, cópia, modificação e redistribuição abertos. Consulte o arquivo [LICENSE](LICENSE) para detalhes.
