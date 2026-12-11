# Design: Mini-RAG as the locator's semantic retriever

Date: 2026-12-11. Owner: project owner (both repos). Status: draft for approval.

## Intent

The resource locator (`resoure_locater/`) finds the code that defines or deploys an Azure resource. When the resource's literal name is not in the repo and no IaC name template builds it, an LLM search takes over. Today that search starts from file-pattern seeds only (`*.tf`, `host.json`, …), so it misses files that are related by meaning, such as an `orders_processor.py` for a function app called `ord-proc-fn-prod`.

The owner already built a RAG module, Mini-RAG (`GP/Mini-RAG/`), with hybrid search (dense embeddings + BM25, RRF fusion, ONNX cross-encoder reranker). The owner wants the locator to use it as a LangGraph node that embeds the repo and retrieves from it, rather than building a second RAG stack. The owner allows changes to Mini-RAG to make it work with any file type.

## Goals

1. Mini-RAG can index a whole code repository directly from Python, with any text file type, and return results as repo-relative path + line range.
2. The locator uses it through the `Retriever` protocol already on branch `feature/search-and-ask` (`ai_service/locator/retriever.py`: `search(repo, query, k=10) -> list[Hit(path, start, end, score)]`).
3. A new explicit LangGraph node, `semantic_retrieve`, runs Mini-RAG before the LLM inferred search; `/ask` gets Mini-RAG as its `search` tool (already wired through the protocol).
4. Indexing is automatic: first use builds the index; later uses re-embed only changed files. A CLI can pre-build it.

## Non-goals

- No change to Mini-RAG's existing PDF/TXT upload flow, Mongo models or HTTP API. Existing Mini-RAG behavior and its 17 tests stay as they are.
- No new HTTP endpoint in Mini-RAG for repo indexing (can come later).
- No Mini-RAG answer generation in the locator. The locator's own agent and `/ask` stay the only places that call an LLM.
- No code-specific embedding model yet. The existing bge-small-en-v1.5 ONNX embedder is used; a code model is a later swap.

## Anti-goals (would make this a failure even if it works)

- A secret file (`.env`, keys, anything `safety.is_readable` rejects) gets embedded, stored in the index, or sent to an embedding API.
- Retriever results become located files on their own. They must only seed the LLM search / `/ask`; the existing "never return guessed files" rule stays.
- A broken, missing or slow Mini-RAG makes `/locate` fail. Retriever failures must degrade to "no semantic seeds" (behavior already in place on the branch).
- The locator test suite starts needing model downloads, network, Qdrant server or Mongo.

## Constraints

- Mini-RAG: Python ≥3.10, uv project at `GP/Mini-RAG`, package `mini_rag` under `src/`. It is **not a git repository** today.
- Locator: Python ≥3.11, uv, package `ai_service`. 163 tests pass on `feature/search-and-ask`. Tests never use network or real models.
- Mini-RAG's `models/` package and controllers import `helpers.config.settings`, which requires a `.env` at import time. The new repo-index code must import without a Mini-RAG `.env` (the locator won't have one).
- bge-small-en-v1.5 truncates input at 512 tokens, so code chunks must stay under that (roughly ≤1,500 characters).
- Embedding default must be local (ONNX) so code never leaves the machine. Cohere stays possible only as an explicit opt-in.

## Approaches considered

1. **Mini-RAG as an in-process library (chosen).** Add a `RepoIndex` class to Mini-RAG that reuses its embedder, BM25 encoder, Qdrant (local file mode) and reranker, bypassing Mongo and the upload API. The locator depends on Mini-RAG as a local path package and wraps `RepoIndex` in a small adapter. Trade-off: the locator inherits Mini-RAG's heavy dependencies (onnxruntime, qdrant-client, tokenizers) — handled by making it an optional extra.
2. **Locator calls the running Mini-RAG server over HTTP.** Needs Mongo and the server running, bulk upload of every repo file, and Mini-RAG API changes; repo text travels to another process. Rejected: more moving parts, slower, and the secret filter would have to be duplicated on the upload side.
3. **Rebuild RAG inside the locator.** Rejected by the owner: duplicates Mini-RAG.

Owner's direction: Mini-RAG as a LangGraph node / retriever, Mini-RAG may change. Builder (Claude) picked approach 1 and the indexing policy below; the owner delegated those calls ("do what is best for the project").

## Design

### Part A — Mini-RAG changes (`GP/Mini-RAG`)

Before any change: `git init` + initial commit of the current state, so Mini-RAG changes are reviewable and revertible (`.gitignore` must already exclude `.env`, `.venv`, `assets/database`, `assets/files`; check and extend).

New module `src/mini_rag/repo_index/` (name is the builder's call), importable without `.env`:

- **Loader / chunker**: reads any UTF-8-decodable text file (skip binary: NUL byte in the first 8 KB, or decode failure). Splits by lines into chunks of about 40 lines with 8 lines overlap, also capped at ~1,500 characters (split further if a chunk is longer). Each chunk carries metadata `{"path": <repo-relative posix path>, "start": <1-based line>, "end": <line>}`. The chunk text sent to the embedder is prefixed with the path (`"path: infra/main.tf\n" + lines`) so file names carry meaning in search.
- **File selection is not Mini-RAG's job.** `RepoIndex` takes the list of files to index from the caller (the locator passes only files that pass its safety filter). Mini-RAG never walks the repo on its own.
- **`RepoIndex`** (constructor takes `index_dir`, plus injectable `embedder`, `sparse_encoder`, `reranker`, `vectordb` for tests; defaults build the ONNX embedder, BM25, ONNX reranker if enabled, local Qdrant at `index_dir`):
  - `sync(repo_root: Path, files: list[str]) -> SyncStats`: incremental indexing. Keeps a manifest (JSON in `index_dir`) of `path -> (size, mtime_ns, sha256)` per repo collection. New or changed files (size/mtime changed and hash differs) are re-chunked and re-embedded; their old points are deleted first (by payload filter on `path`). Files missing from `files` are deleted from the index. Point ids are stable (uuid5 of collection + path + start + end).
  - `search(repo_root: Path, query: str, k: int = 10) -> list[dict(path, start, end, score)]`: reuses `NLPController`'s hybrid logic (dense + BM25 lists, `rrf_fuse`, optional rerank of the top pool). Refactor the fusion/rerank into a shared function so `NLPController` and `RepoIndex` use the same code; `NLPController` behavior unchanged.
  - One Qdrant collection per repo: name derived from a hash of the resolved repo root path (`repo_<12 hex>`).
- The vector DB layer needs a `delete_by_path` (payload-filter delete) added to `QdrantDBProvider`.
- Tests in Mini-RAG with a fake embedder (deterministic small vectors) and a temp local Qdrant: chunk boundaries and metadata, binary skip, incremental sync (unchanged file not re-embedded, changed file replaced, removed file deleted), search returns path/lines, no `.env` needed to import.

### Part B — Locator changes (`resoure_locater`, branch off `feature/search-and-ask`)

- **Dependency**: `mini-rag` as a local path dependency in an optional extra `rag` (`uv sync --extra rag`). Without the extra, everything works as today (no retriever).
- **Adapter** `ai_service/locator/mini_rag_retriever.py`: `MiniRagRetriever` implements the `Retriever` protocol.
  - On `search(repo, query, k)`: list candidate files with the locator's own machinery (ripgrep file listing with the same exclusions as `search.py`, then `safety.is_readable` on each), call `RepoIndex.sync(repo, files)` (cheap when nothing changed), then `RepoIndex.search`, and convert to `Hit`. All results still pass through the existing `filter_hits`.
  - Sync is throttled per repo: at most once every N seconds (default 60) per process, so a burst of `/ask` search calls doesn't rescan the repo each time.
  - Index location: `LOCATOR_RAG_INDEX_DIR` env var, default `~/.cache/ai_service_locator/rag`. Never inside the repo being indexed.
- **Graph node**: new `semantic_retrieve` node between `anchors` and `search`, on the inferred path only (see decision 4 below). It calls the retriever and stores filtered hits in state; the retriever call currently inside `search_node` moves here; `_seed_paths` takes seeds from state (hits first, as now). Behavior is otherwise identical to the current branch: hits only seed, failures log the exception type and continue.
- **Wiring**: `create_app()` builds a `MiniRagRetriever` when `LOCATOR_RAG=1` (env) and the `rag` extra is installed; otherwise `retriever=None`. `scripts/ask.py` and `scripts/demo.py` get `--rag` to use it.
- **Pre-build CLI**: `scripts/index_repo.py --repo <path>` runs one full sync and prints stats (files indexed, chunks, seconds).
- **Tests**: locator tests use a stub `RepoIndex` (no Mini-RAG import needed): adapter passes only readable files to `sync` (secret files never reach it), converts results to `Hit`, sync throttling, failures non-fatal, `semantic_retrieve` node seeds the search prompt. One optional integration test marked like the existing Repowise one (deselected by default) runs the real Mini-RAG end to end.
- **Docs**: README section on enabling Mini-RAG (`uv sync --extra rag`, `LOCATOR_RAG=1`, first-run model download ~130 MB embedder + ~570 MB reranker, index location, pre-build CLI). Mini-RAG README gets a short "Repo index (library use)" section.

### Indexing policy (builder's call)

Automatic and incremental: first search on a repo indexes it (slow once: about a minute or more depending on size and CPU); later searches re-embed only files whose content changed. A pre-build CLI exists for big repos or demos. Reason: the locator is pointed at real customer repos that change over time; a manual-only index goes stale silently, and full re-indexing on every request is too slow.

## Decisions after builder check (builder's calls, owner delegated the how)

1. **First request on an un-indexed repo: wait with a time budget, then continue without seeds.** The adapter starts the sync in a background thread and waits up to `LOCATOR_RAG_WAIT_SECONDS` (default 20). If the sync finishes, search runs normally. If not, the request continues with no semantic seeds (logged), and the sync keeps running in the background so later requests use the index. `/locate` and `/ask` never block longer than the budget on indexing. Tests cover "sync slower than budget -> no seeds, no error".
2. **Size caps per repo:** at most 5,000 files and 50 MB of text are indexed per repo. On hitting the cap, files are taken in sorted path order, the rest are skipped, and a warning is logged with the counts. Constants in the adapter.
3. **Deployment shape: one process.** The service runs as a single uvicorn worker (the current setup). One shared `RepoIndex` per process (Qdrant local mode locks its folder), and a per-repo `threading.Lock` so concurrent requests never sync the same repo at once; a request that finds a sync in progress waits within its budget instead of starting another. `scripts/index_repo.py` takes a cross-process file lock on the index folder and exits with a clear message ("index is in use by a running server; it will index automatically") if the server holds it. README states: single worker only while Mini-RAG is enabled.
4. **Graph: `semantic_retrieve` replaces the retriever call inside `search_node`.** It is a separate node on the inferred path only: `anchors -> (no name hit, no template hit, allow_inferred, non-empty name) -> semantic_retrieve -> search`. Hits are stored in `State` and `_seed_paths` reads them from state (hits first, as now). The anchored path (`ok`) never calls the retriever, so normal `/locate` gets no extra latency. `/ask` keeps using the retriever through its `search` tool.
5. **No chunk text stored in the index.** Qdrant payload holds only `path`, `start`, `end` (and the content hash). For reranking, `search` re-reads the chunk lines from the repo file at query time (the caller passes `repo_root`; the adapter re-checks `is_readable` before reading). So no copy of repo text lives under `~/.cache`; only vectors do. Content-level secret scanning is out of scope: the index follows the same policy as the existing agent, which may already read any file `is_readable` allows.
6. **Embedding backend opt-in:** `LOCATOR_RAG_EMBEDDER` = `onnx` (default) or `cohere`. Cohere needs that variable set explicitly plus `COHERE_API_KEY`; there is no fallback from ONNX to Cohere.
7. **Index versioning and cleanup:** the manifest stores an index version (embedder id + dimension + chunker version). A mismatch rebuilds that repo's collection. Collection name stays a hash of the resolved repo path (repos live under `LOCATOR_REPO_ROOT` and are reused). No automatic eviction; `scripts/index_repo.py --delete --repo <path>` drops one repo's index, and the README names the cache folder.
8. **Acceptance bar:** stubbed unit tests in both repos (required, default suite), plus one opt-in integration test (deselected by default, like the Repowise one) on a small fixture repo where the resource name is absent and a file like `orders_processor.py` must appear in the top 5 retriever hits for a function app resource. The reranker is on by default (Mini-RAG's own default), with `LOCATOR_RAG_RERANK=0` to skip the 570 MB download.

## Left to the builder

- Exact module and class names inside Mini-RAG, manifest format, chunk sizes within the stated bounds.
- How to make the new Mini-RAG code import without `.env` (e.g. not importing `mini_rag.models` package `__init__`, or moving `RetrievedDocument` import).
- Whether the reranker is on by default in `RepoIndex` (it is a 570 MB download; default on if Mini-RAG's `RERANKER_ENABLED` default is followed, with a constructor flag to turn it off).
- Throttle interval and index directory default within the stated intent.
