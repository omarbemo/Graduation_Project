how to run the main app
uv run uvicorn mini_rag.main:app --app-dir src --reload

## flow

1. `POST /api/v1/data/upload/{project_id}` (form `file`) -> `file_id`
2. `POST /api/v1/data/process/{project_id}` `{"file_id": "...", "do_reset": 0, "do_push": 1}`
   -> chunks saved in Mongo **and** embedded into Qdrant (`do_push: 0` = Mongo only)
3. `POST /api/v1/nlp/index/push/{project_id}` `{"do_reset": 1}` -> re-index all Mongo chunks
4. `POST /api/v1/nlp/index/search/{project_id}` `{"text": "...", "limit": 5, "rerank": true}`
5. `POST /api/v1/nlp/index/answer/{project_id}` -> LLM answer from the top chunks

## search

Hybrid: dense vectors (embedding backend) + BM25 keyword vectors (English
stemming), fused with RRF, then reranked by bge-reranker-v2-m3 (ONNX, local).
`EMBEDDING_BACKEND="ONNX"` embeds locally with bge-small-en-v1.5 instead of Cohere.
Collections made before this need one push with `do_reset: 1` to get BM25.

## tests

    uv run pytest

## Repo index (library use)

`mini_rag.repo_index.RepoIndex` is an incremental hybrid (dense + BM25, RRF) index
of a code repo over local Qdrant. It needs no Mongo, server or `.env`, and it never
walks a repo: it indexes only the file list you pass to `sync`.

    from pathlib import Path
    from mini_rag.repo_index import RepoIndex

    idx = RepoIndex.default(Path("~/.cache/rag").expanduser(), embedder="onnx", rerank=True)
    idx.sync(repo_root, ["src/a.py", "src/b.py"])   # re-embeds only changed files
    hits = idx.search(repo_root, "where is auth handled", k=10,
                      read_lines=lambda path, start, end: ...)  # text for reranking

- `default(embedder="onnx" | "cohere")`: local bge-small-en-v1.5 (dim 384), or Cohere
  with `COHERE_API_KEY` (`COHERE_EMBEDDING_MODEL` / `COHERE_EMBEDDING_SIZE` override).
- `sync` chunks files (40 lines, 8 overlap), skips binary files, and tracks size,
  mtime and SHA-256 in a manifest so unchanged files cost nothing. A change of
  embedder, dimension or chunker version rebuilds the index.
- First index time: the local ONNX embedder does about 21 chunks/s on a laptop CPU,
  so a 50 MB repo (about 45k chunks) takes roughly 35 to 45 minutes. Later syncs
  re-embed only changed files.
- Progress is checkpointed: the manifest is saved after every embedded batch, so a
  sync that is killed resumes with the files it had not finished.
- The index folder and its `manifests/` folder are created with mode 0700.
- `search` returns `SearchHit(path, start, end, score)` with 1-based inclusive lines.
- It stores no text: Qdrant holds only `{path, start, end, sha256}` per chunk. The
  reranker gets its text from your `read_lines` callback (without it, no rerank).
- Not thread-safe; serialise calls per repo.

## Document index (library use)

`mini_rag.doc_index.DocIndex` searches Markdown guidance pages (hybrid + rerank) and
returns passages in the page's own words, so a quote can be checked against them.

    from pathlib import Path
    from mini_rag.doc_index import Doc, DocIndex

    idx = DocIndex.default(Path("~/.cache/docs").expanduser())  # same local models as RepoIndex
    idx.build([Doc(id="resize", title="Resize a VM", url="https://...", updated="2026-04-01",
                   tags=("vm",), text=markdown)])
    passages = idx.search("when should a VM be resized", tag="vm", k=8, pool=15)

- `chunk_markdown` splits at headings, then between paragraphs, list items and table
  rows, into at most 1500 characters. A split table repeats its header rows; a longer
  block is split at sentence ends. Front matter is dropped.
- One collection per tag: a search never sees pages of another tag.
- The page title and heading path are embedded and reranked with each passage, but
  `Passage.text` is only the page's text. `Passage.heading` leaves out the `#` title.
- `build` returns the number of passages stored, or 0 when documents, embedder and
  splitter are unchanged. Any change rebuilds everything.
- Not thread-safe; serialise calls per index folder.
