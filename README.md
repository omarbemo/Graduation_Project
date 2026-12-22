# Graduation Project

This repository holds the two parts of the project:

| Folder | What it is |
|--------|------------|
| [`resource_locator/`](resource_locator/) | Resource-to-code locator. It takes one Azure resource as JSON and a local checkout of a repo, and returns the files that define, deploy or implement that resource, with evidence for each file. It also answers free-text questions about a repo (`POST /ask`). |
| [`Mini-RAG/`](Mini-RAG/) | Retrieval module: hybrid search (dense embeddings + BM25, fused with RRF, then an ONNX reranker) over uploaded documents, plus `repo_index`, an incremental code indexer for whole repositories. |

## How they connect

When the locator cannot find a resource by its literal name or an IaC name template, an LLM search takes over. With `LOCATOR_RAG=1`, that search is seeded with files Mini-RAG's `repo_index` finds by meaning, so a function app called `ord-proc-fn-prod` can still lead to `orders_processor.py`.

## Getting started

Each project is a separate uv project with its own README and tests:

```bash
cd resource_locator && uv sync && uv run pytest -q
cd Mini-RAG && uv sync && uv run pytest -q
```

To turn on semantic retrieval in the locator, install Mini-RAG into its environment:

```bash
cd resource_locator
uv pip install -e ../Mini-RAG
export LOCATOR_RAG=1
```

then start the server as the locator README describes (a single worker).

See [`resource_locator/README.md`](resource_locator/README.md) (section "Semantic search with Mini-RAG") for the settings.
