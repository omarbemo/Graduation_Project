# Mini-RAG Retriever Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let the resource locator use the owner's Mini-RAG as a semantic retriever: Mini-RAG indexes a code repo (any text file, path + line ranges, incremental), and the locator calls it from a new `semantic_retrieve` LangGraph node and from `/ask`.

**Architecture:** Mini-RAG gains a library-level `repo_index` package (chunker, shared hybrid ranking, `RepoIndex` with incremental sync over local Qdrant) that needs no Mongo, no server and no `.env`. The locator gains `MiniRagRetriever`, an adapter implementing its existing `Retriever` protocol (safety-filtered file list, size caps, wait budget, background sync, per-repo locks), a `semantic_retrieve` graph node, env-based wiring and an index CLI.

**Tech Stack:** Python, uv, LangGraph, qdrant-client (local mode), onnxruntime (bge-small-en-v1.5, bge-reranker-v2-m3), BM25 (Mini-RAG's `Bm25Provider`), pytest.

**Spec:** `docs/superpowers/specs/2026-12-11-mini-rag-retriever-design.md` (approved by owner 2026-12-11). Read it before any task.

**Repos:**
- **MR** = `/Users/omarbassam/Documents/GP/Mini-RAG` (package `src/mini_rag`, tests `tests/`, run `uv run pytest -q`; currently 17 passed). Not a git repo until Task 1.
- **LOC** = `/Users/omarbassam/Documents/GP/resoure_locater` (package `ai_service`, run `uv run pytest -q`; currently 163 passed). Work on branch `feature/mini-rag-retriever`, created from `feature/search-and-ask`.

## Global Constraints

- MR: Python ≥3.10. LOC: Python ≥3.11. uv in both.
- Tests in both repos never use network, real model downloads, Mongo or a Qdrant server. Real models only in tests marked `integration` (LOC already deselects them: `addopts = "-m 'not integration'"`).
- Nothing `ai_service.locator.safety.is_readable` rejects is ever passed to Mini-RAG, embedded, or read back. Mini-RAG never walks a repo on its own: it indexes only the file list the caller gives it.
- No chunk text is stored in the Qdrant payload. Payload is exactly `{"path", "start", "end", "sha256"}`. Text for reranking is read back through a caller-supplied `read_lines` callback.
- Default embedder is local ONNX (bge-small-en-v1.5, dim 384). Cohere only when `LOCATOR_RAG_EMBEDDER=cohere`; no fallback between them.
- Chunks: 40 lines, 8 lines overlap, at most 1,500 characters (split further when longer). Embedded text is `"path: <path>\n" + chunk text`.
- Per repo caps: 5,000 files, 50 MB of text; sorted path order; skip the rest with a warning.
- Wait budget default 20 s (`LOCATOR_RAG_WAIT_SECONDS`); sync throttle 60 s per repo per process.
- Index dir: `LOCATOR_RAG_INDEX_DIR`, default `~/.cache/ai_service_locator/rag`. Never inside the indexed repo.
- Retriever failures are non-fatal: log `type(exc).__name__` only, continue with no seeds. Retriever hits only seed the LLM search / `/ask`; they never become results.
- Mini-RAG's existing upload/process/push/search/answer flow, Mongo models and HTTP API keep working unchanged; its 17 existing tests keep passing.
- Commits: conventional (`feat(repo-index): ...`, `feat(locator): ...`, `docs: ...`), ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

**Ruling (plan vs spec, dependency):** the spec says "mini-rag as a local path dependency in an optional extra `rag`". A `[tool.uv.sources]` path entry makes `uv lock`/`uv sync` fail for anyone who clones LOC without `../Mini-RAG` beside it (Mini-RAG is not published). So LOC does **not** declare Mini-RAG in `pyproject.toml`. It is installed into LOC's venv with `uv pip install -e ../Mini-RAG`, the adapter imports it lazily, and the README documents this (including that a plain `uv sync` removes it; use `uv sync --inexact`). Cost if wrong: one manual install step; switch to a git dependency once Mini-RAG is on GitHub.

## Review Focus

1. A repo containing secret files (`.env`, `*.pem`, `local.settings.json`): nothing from them reaches `RepoIndex.sync` or `read_lines`. Covered in Task 5.
2. A file that changes between sync and search (shorter now, or deleted): `read_lines` returns `None` or fewer lines and search still returns without error, ranking that hit with empty text. Covered in Task 3 and Task 5.
3. Two concurrent requests on the same un-indexed repo: exactly one sync runs; both return within the budget. Covered in Task 5.
4. Mini-RAG installed but its model download fails (offline): building the retriever logs a warning and the app runs with `retriever=None`; `/locate` still works. Covered in Task 6.
5. Non-UTF-8 or binary-looking text files: decoded with `errors="replace"` or skipped as binary; never crash a sync. Covered in Task 1 and Task 3.

---

### Task 1 (MR): Put Mini-RAG under git, add the chunker

**Files:**
- Modify/verify: `MR/.gitignore` (must exclude `.env`, `.env copy`, `.venv/`, `__pycache__/`, `src/mini_rag/assets/database/`, `src/mini_rag/assets/files/`, `docker/mongodb/`)
- Create: `MR/src/mini_rag/repo_index/__init__.py`, `MR/src/mini_rag/repo_index/chunking.py`
- Test: `MR/tests/test_repo_chunking.py`

**Interfaces:**
- Produces: `CHUNK_LINES = 40`, `OVERLAP_LINES = 8`, `MAX_CHUNK_CHARS = 1500`, `CHUNKER_VERSION = 1`, `BINARY_SNIFF_BYTES = 8192`; `@dataclass(frozen=True) class CodeChunk: path: str; start: int; end: int; text: str` (lines 1-based inclusive); `looks_binary(data: bytes) -> bool`; `chunk_file(path: str, text: str) -> list[CodeChunk]`; `embedding_text(chunk: CodeChunk) -> str` returns `f"path: {chunk.path}\n{chunk.text}"`.

- [ ] **Step 1: Initialize git.** In MR: check `.gitignore` covers every entry above (add missing ones), make sure `.env` and `.env copy` are ignored, then `git init -b main`, `git add -A`, check `git status` lists no `.env`, CV PDFs or Qdrant files, then commit `chore: initial commit of existing Mini-RAG`. Then `git switch -c feature/repo-index`.
- [ ] **Step 2: Write failing tests** in `tests/test_repo_chunking.py`:
  - `test_chunks_cover_file_with_overlap`: 100 lines `"line i"` → chunks `(1,40),(33,72),(65,100)`; each `text` equals the joined source lines of its range.
  - `test_small_file_single_chunk`: 3 lines → one chunk `(1,3)`.
  - `test_empty_file_no_chunks`: `""` and `"\n\n"` → `[]` (whitespace-only content gives no chunks).
  - `test_long_lines_split_under_max_chars`: 40 lines of 100 chars → every chunk `len(text) <= 1500`, ranges contiguous and covering 1..40.
  - `test_single_line_longer_than_max_is_truncated_not_dropped`: one 5,000-char line → one chunk `(1,1)` with `len(text) == 1500`.
  - `test_looks_binary`: `b"abc\x00def"` True, `b"plain"` False, NUL after byte 8192 → False.
  - `test_embedding_text_has_path_prefix`: `embedding_text(CodeChunk("infra/main.tf",1,1,"x"))` → `"path: infra/main.tf\nx"`.
  - `test_import_needs_no_env`: run `subprocess.run([sys.executable, "-c", "import mini_rag.repo_index"], env={k: v for k, v in os.environ.items() if k not in SETTINGS_KEYS})` where `SETTINGS_KEYS` is the key list from `tests/conftest.py`; assert returncode 0.
- [ ] **Step 3: Run** `uv run pytest -q tests/test_repo_chunking.py`. Expected: FAIL (module not found).
- [ ] **Step 4: Implement** `chunking.py`. Window of 40 lines advancing by 32. When a window's text exceeds 1,500 chars, shrink its end line until it fits, then start the next window at `max(end - 8 + 1, start + 1)`. A single over-long line is truncated to 1,500 chars. `__init__.py` re-exports the public names and must not import `mini_rag.helpers` settings or `mini_rag.controllers`.
- [ ] **Step 5: Run** the focused tests (PASS), then the full MR suite: `uv run pytest -q`. Expected: 17 old + new pass.
- [ ] **Step 6: Commit** `feat(repo-index): line-based code chunker`.

### Task 2 (MR): Shared hybrid ranking and Qdrant support for text-free payloads

**Files:**
- Create: `MR/src/mini_rag/repo_index/hybrid.py`
- Modify: `MR/src/mini_rag/controllers/NLPController.py` (`rrf_fuse`, `search_vector_db_collection` use `hybrid.py`; behavior unchanged)
- Modify: `MR/src/mini_rag/stores/vectordb/providers/QdrantDB.py` (`_to_document`, new `delete_by_payload`)
- Modify: `MR/src/mini_rag/stores/vectordb/VectorDBInterface.py` (declare `delete_by_payload`)
- Test: `MR/tests/test_repo_hybrid.py`; existing `MR/tests/test_hybrid_search.py` must still pass unchanged.

**Interfaces:**
- Produces: `rrf_fuse(rankings: list[list], k: int = 60) -> list[tuple]` (moved from `NLPController`; `NLPController.rrf_fuse` stays as a staticmethod delegating to it); `hybrid_rank(vectordb, collection_name: str, vector: list[float], sparse_vector, limit: int, pool: int = 30, query: str | None = None, reranker=None, text_of: Callable[[RetrievedDocument], str] = lambda d: d.text) -> list[RetrievedDocument]` (dense + BM25 lists via `vectordb.search_lists`, RRF, then rerank the top `pool` with `reranker.score(query, [text_of(d) ...])` when `reranker` and `query` are given; returns at most `limit`; `[]` when the collection has no points); `QdrantDBProvider.delete_by_payload(collection_name: str, key: str, values: list[str]) -> None` (filter delete, no-op for empty `values` or missing collection); `_to_document` uses `point.payload.get("text", "")`.

- [ ] **Step 1: Write failing tests** in `tests/test_repo_hybrid.py` using a real `QdrantDBProvider(db_path=str(tmp_path), distance_method="cosine")`, a fake 4-dim embedder and `Bm25Provider`:
  - `test_hybrid_rank_returns_fused_order_without_reranker`
  - `test_hybrid_rank_reranks_with_text_of`: a fake reranker that scores by `text_of` output; points stored with payload lacking `"text"`; assert the order follows the fake scores and `text_of` was called with the documents.
  - `test_delete_by_payload_removes_only_matching_paths`
  - `test_to_document_tolerates_missing_text`
- [ ] **Step 2: Run** `uv run pytest -q tests/test_repo_hybrid.py`. Expected: FAIL.
- [ ] **Step 3: Implement** `hybrid.py`, refactor `NLPController.search_vector_db_collection` to call `hybrid_rank` (same results, same `False` on missing collection or empty result), add `delete_by_payload` and the `_to_document` change.
- [ ] **Step 4: Run** the focused tests, then the full MR suite. Expected: all pass, `test_hybrid_search.py` untouched and green.
- [ ] **Step 5: Commit** `feat(repo-index): shared hybrid ranking, payload delete`.

### Task 3 (MR): `RepoIndex` with incremental sync and search

**Files:**
- Create: `MR/src/mini_rag/repo_index/index.py` (export from `__init__.py`)
- Test: `MR/tests/test_repo_index.py`

**Interfaces:**
- Consumes: Task 1 `chunk_file`, `embedding_text`, `looks_binary`, `CHUNKER_VERSION`; Task 2 `hybrid_rank`, `QdrantDBProvider.delete_by_payload`; `Bm25Provider`.
- Produces:
  - `@dataclass class SyncStats: indexed_files: int; removed_files: int; unchanged_files: int; chunks: int; skipped_binary: int; seconds: float`
  - `@dataclass class SearchHit: path: str; start: int; end: int; score: float`
  - `class RepoIndex:`
    - `__init__(self, index_dir: Path, embed: Callable[[list[str]], list[list[float]]], dim: int, embedder_id: str, sparse_encoder=None, reranker=None, vectordb=None)`. Defaults: `Bm25Provider()`, no reranker, `QdrantDBProvider(str(index_dir / "qdrant"), "cosine")` connected.
    - `@classmethod default(cls, index_dir: Path, embedder: str = "onnx", rerank: bool = True) -> "RepoIndex"`: `"onnx"` uses `OnnxProvider`'s `_load_embedder()` (`embed = lambda texts: [v.tolist() for v in e.embed(texts)]`, dim 384, id `"BAAI/bge-small-en-v1.5"`); `"cohere"` uses `CohereProvider` with key from `COHERE_API_KEY` (dim and model from the provider's defaults); any other value raises `ValueError`. `rerank=True` loads `OnnxRerankerProvider.from_pretrained()`.
    - `collection_for(self, repo_root: Path) -> str`: `"repo_" + sha256(str(repo_root.resolve())).hexdigest()[:12]`
    - `sync(self, repo_root: Path, files: list[str]) -> SyncStats`
    - `search(self, repo_root: Path, query: str, k: int = 10, read_lines: Callable[[str, int, int], str | None] | None = None) -> list[SearchHit]`
    - `delete(self, repo_root: Path) -> None` (drops collection and manifest)
  - Manifest: `index_dir / "manifests" / f"{collection}.json"` = `{"version": {"embedder": embedder_id, "dim": dim, "chunker": CHUNKER_VERSION}, "files": {path: [size, mtime_ns, sha256]}}`. A version mismatch deletes the collection and the manifest, then syncs from scratch.
  - Point id: `uuid5(NAMESPACE_URL, f"{collection}/{path}/{start}/{end}/{sha256}")`. Payload exactly `{"path", "start", "end", "sha256"}`.

- [ ] **Step 1: Write failing tests** in `tests/test_repo_index.py` with a counting fake embedder (`embed(texts)` returns deterministic 8-dim vectors from a hash of each text and records every call), `tmp_path` as the index dir and a small repo in `tmp_path / "repo"`:
  - `test_first_sync_indexes_all_files`: 2 files → `indexed_files == 2`, `chunks >= 2`, manifest exists.
  - `test_second_sync_unchanged_embeds_nothing`: the embedder call count does not grow; `unchanged_files == 2`.
  - `test_changed_file_replaced`: edit one file → `indexed_files == 1`; search no longer returns its old line ranges that no longer exist; only the changed file's text is embedded.
  - `test_touched_but_identical_file_not_reembedded`: same content, new mtime → not embedded (hash equal); manifest mtime updated.
  - `test_removed_file_deleted`: drop one path from `files` → `removed_files == 1`; search never returns it.
  - `test_binary_file_skipped`: a file containing NUL → `skipped_binary == 1`, not indexed.
  - `test_non_utf8_file_does_not_crash`: bytes `b"\xff\xfe abc"` (no NUL) → indexed with replacement characters.
  - `test_payload_has_no_text`: scroll the collection; every payload's keys == `{"path","start","end","sha256"}`.
  - `test_version_mismatch_rebuilds`: build with `embedder_id="a"`, then a new `RepoIndex` with `"b"` on the same dir → everything re-embedded.
  - `test_search_returns_paths_and_lines`: the hit for the file whose text matches the query (the fake embedder returns identical vectors for identical text) has the right `path/start/end`.
  - `test_search_uses_read_lines_for_rerank`: fake reranker plus `read_lines` stub; assert `read_lines` was called with `(path, start, end)` and the order follows the reranker.
  - `test_search_read_lines_none_is_tolerated`: `read_lines` returns `None` → no error, hit text treated as `""`.
  - `test_search_unknown_repo_returns_empty`: → `[]`.
- [ ] **Step 2: Run** `uv run pytest -q tests/test_repo_index.py`. Expected: FAIL.
- [ ] **Step 3: Implement** `index.py`. In sync: for each file, `stat` it; when size or mtime differ from the manifest, hash it; only a hash change re-chunks it. Batch all new chunks into one `embed` call per 64 texts. Before inserting a changed file's points, `delete_by_payload(collection, "path", [path])`. Removed paths are deleted the same way. Create the collection with `dim` when it is missing. Write the manifest atomically (temp file plus `os.replace`). In search: embed the query, `hybrid_rank(..., text_of=lambda d: read_lines(d.metadata path/start/end) or "")` when `read_lines` is given, otherwise no rerank. Return `SearchHit` from the metadata.
- [ ] **Step 4: Run** the focused tests, then the full MR suite. Expected: all pass.
- [ ] **Step 5: Add** a "Repo index (library use)" section to `MR/README.md`: what it is, `RepoIndex.default(...)`, `sync`, `search`, and that it stores no text. Commit `feat(repo-index): incremental RepoIndex over local Qdrant`.

### Task 4 (LOC): `semantic_retrieve` graph node

**Files:**
- Modify: `LOC/ai_service/locator/agent.py` (`State`, `search_node`, new `semantic_node`, graph wiring)
- Test: `LOC/tests/locator/test_agent.py`

**Interfaces:**
- Consumes: the existing `Retriever`, `Hit`, `filter_hits`, `_seed_paths(repo, anchors, hits)`.
- Produces: `State.semantic_hits: list[Hit]`; graph `anchors -> (no_anchor and allow_inferred and name) -> semantic_retrieve -> search -> END`; the anchored path does not touch the retriever. `search_node` no longer calls the retriever and reads `state.get("semantic_hits", [])`.

- [ ] **Step 0:** In LOC: `git switch feature/search-and-ask && git switch -c feature/mini-rag-retriever`. Commit the spec and this plan first: `docs: design and plan for Mini-RAG retriever`.
- [ ] **Step 1: Write failing tests** (use the existing stub-retriever helpers in `test_agent.py`):
  - `test_semantic_retrieve_runs_only_on_inferred_path`: a counting stub retriever; for a repo where the name is found (`reason == "ok"`) its call count is 0; on the inferred path it is exactly 1.
  - `test_semantic_hits_seed_search_prompt`: the stub hit `src/orders_processor.py` appears in the search prompt (RecordingLLM).
  - `test_semantic_retrieve_failure_is_non_fatal`: a raising stub → no exception, `no_anchor`, log contains `RuntimeError` but not the message text.
  - Existing retriever tests in `test_agent.py` keep passing (adjust only their expectation of where the call happens, if any test asserts it).
- [ ] **Step 2: Run** `uv run pytest -q tests/locator/test_agent.py`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement**: move the retriever block from `search_node` into `semantic_node`, which returns `{"semantic_hits": hits}`; `after_anchors` returns `"semantic_retrieve"` instead of `"search"`; add the edge `semantic_retrieve -> search`. When `retriever` is None, the node returns `{"semantic_hits": []}`.
- [ ] **Step 4: Run** the focused tests, then the full LOC suite (163 + new). Expected: all pass.
- [ ] **Step 5: Commit** `feat(locator): semantic_retrieve graph node`.

### Task 5 (LOC): `MiniRagRetriever` adapter

**Files:**
- Create: `LOC/ai_service/locator/mini_rag_retriever.py`
- Test: `LOC/tests/locator/test_mini_rag_retriever.py`

**Interfaces:**
- Consumes: `search._rg`, `search._run`, `search.RG_PATH_ARGS`, `search._clean`, `safety.is_readable`, `agent._resolve`, `agent.ToolError`, `retriever.Hit`. Duck-typed index with Task 3's `sync(repo_root, files)`, `search(repo_root, query, k, read_lines)` returning objects with `.path .start .end .score`. This module must not import `mini_rag` at top level.
- Produces:
  - `MAX_INDEX_FILES = 5000`, `MAX_INDEX_BYTES = 50_000_000`, `SYNC_INTERVAL_SECONDS = 60.0`, `DEFAULT_WAIT_SECONDS = 20.0`
  - `list_index_files(repo: Path) -> list[str]`: `rg --files` with `RG_PATH_ARGS`, cleaned, `is_readable` filtered, sorted, capped by count then by cumulative size (warning logged with counts when capped).
  - `make_read_lines(repo: Path) -> Callable[[str, int, int], str | None]`: resolves through `_resolve`, returns `None` on `ToolError`, on `not is_readable`, or on `OSError`; otherwise lines `start..end` (1-based inclusive) joined with `\n`.
  - `class MiniRagRetriever:` `__init__(self, index, wait_seconds: float = DEFAULT_WAIT_SECONDS, sync_interval: float = SYNC_INTERVAL_SECONDS, clock: Callable[[], float] = time.monotonic)`; `search(self, repo: Path, query: str, k: int = 10) -> list[Hit]`.
- Behavior of `search`: per resolved repo, keep `{lock, last_sync, thread}`. If no sync is running and `last_sync` is missing or older than `sync_interval`, start a daemon thread running `index.sync(repo, list_index_files(repo))` under the repo lock. Then join it for at most `wait_seconds`. If it is still running, log `"index not ready"` at info level and return `[]`. If the repo has never finished a sync, return `[]`. Otherwise return `index.search(repo, query, k, make_read_lines(repo))` converted to `Hit`. A sync exception is logged by type only and recorded so the next call can retry after `sync_interval`.

- [ ] **Step 1: Write failing tests** with a fake index (records calls; configurable sync delay through a `threading.Event`):
  - `test_secret_files_never_reach_sync`: repo holding `.env`, `key.pem`, `local.settings.json`, `src/app.py` → the files passed to `sync` == `["src/app.py"]`.
  - `test_file_cap_by_count`: with `MAX_INDEX_FILES` monkeypatched to 2 and 3 files → the first 2 in sorted order are kept, warning logged.
  - `test_file_cap_by_bytes`: same, by size.
  - `test_read_lines_rejects_escape_and_secrets`: `../x`, `/etc/passwd`, `.env` → `None`; a normal file `2..3` → those two lines.
  - `test_read_lines_file_changed_shorter`: range past EOF → returns the available lines, no error.
  - `test_slow_first_sync_returns_empty_within_budget`: sync blocks on an Event; `wait_seconds=0.05` → `search` returns `[]` in under 1 s; release the Event; the next `search` returns hits.
  - `test_concurrent_searches_single_sync`: two threads call `search` on an un-indexed repo → `sync` was called exactly once.
  - `test_throttle`: with a fake clock, two searches 10 s apart → one sync; 61 s apart → two syncs.
  - `test_sync_failure_non_fatal`: sync raises → `search` returns `[]`, log has the type only.
  - `test_results_converted_to_hits`.
- [ ] **Step 2: Run** `uv run pytest -q tests/locator/test_mini_rag_retriever.py`. Expected: FAIL.
- [ ] **Step 3: Implement** the module.
- [ ] **Step 4: Run** the focused tests, then the full LOC suite. Expected: all pass.
- [ ] **Step 5: Commit** `feat(locator): MiniRagRetriever adapter`.

### Task 6 (LOC): Wiring, index lock, CLI, docs, integration test

**Files:**
- Modify: `LOC/ai_service/locator/mini_rag_retriever.py` (add `acquire_index_lock`, `build_retriever_from_env`)
- Modify: `LOC/ai_service/main.py` (`app = create_app(retriever=build_retriever_from_env())`)
- Modify: `LOC/scripts/ask.py`, `LOC/scripts/demo.py` (`--rag` flag)
- Create: `LOC/scripts/index_repo.py`
- Create: `LOC/tests/locator/fixtures/semantic_app/` (`orders_processor.py` processing an orders queue and writing order records, `billing.py`, `utils/strings.py`, `README.md`; the string `ord-proc-fn-prod` appears nowhere)
- Test: `LOC/tests/locator/test_mini_rag_retriever.py` (wiring tests), `LOC/tests/locator/test_mini_rag_integration.py` (marked `integration`)
- Modify: `LOC/README.md`

**Interfaces:**
- Consumes: Task 3 `RepoIndex.default(index_dir, embedder, rerank)`, `RepoIndex.sync`, `RepoIndex.delete`; Task 5 `MiniRagRetriever`, `list_index_files`.
- Produces:
  - `acquire_index_lock(index_dir: Path) -> IO | None`: creates `index_dir`, opens `index_dir / "locator.lock"` and takes `fcntl.flock(LOCK_EX | LOCK_NB)`; returns the open handle (the caller keeps it alive) or `None` when another process holds it.
  - `build_retriever_from_env() -> MiniRagRetriever | None`: returns `None` unless `LOCATOR_RAG == "1"`. Reads `LOCATOR_RAG_INDEX_DIR` (default `~/.cache/ai_service_locator/rag`), `LOCATOR_RAG_EMBEDDER` (default `onnx`), `LOCATOR_RAG_RERANK` (default `1`; `0` disables), `LOCATOR_RAG_WAIT_SECONDS` (default 20). It imports `mini_rag.repo_index` lazily. On `ImportError`, a lock that cannot be taken, or any exception while building `RepoIndex.default` (for example an offline model download), it logs a warning naming the cause (exception type only) and returns `None`. It keeps the lock handle on the retriever object.
  - `scripts/index_repo.py --repo PATH [--delete] [--embedder onnx|cohere] [--no-rerank]`: takes the lock. If the lock is held, it prints `index is in use by a running server; it will index automatically` and exits 2. Otherwise it runs one `sync` (or `delete`) and prints `files indexed / removed / unchanged / chunks / seconds`.
  - `--rag` on `scripts/ask.py` and `scripts/demo.py` sets `LOCATOR_RAG=1` for the process and passes `build_retriever_from_env()` as `retriever`. If it returns `None`, the script prints a one-line notice and continues.

- [ ] **Step 1: Write failing tests** (no Mini-RAG import needed; monkeypatch the lazy import):
  - `test_build_retriever_disabled_by_default`: `LOCATOR_RAG` unset → `None`.
  - `test_build_retriever_import_error_returns_none`: `LOCATOR_RAG=1`, import fails → `None`, warning logged.
  - `test_build_retriever_model_load_failure_returns_none`: the fake `RepoIndex.default` raises `OSError` → `None`, log has `OSError` only.
  - `test_index_lock_exclusive`: the first `acquire_index_lock` returns a handle; a second call from a subprocess returns `None`.
  - `test_create_app_without_rag_has_no_retriever`: `create_app().state.retriever is None`.
  - Integration (`@pytest.mark.integration`) `test_semantic_app_retrieves_orders_processor`: real `RepoIndex.default(tmp_path, rerank=False)`, a `MiniRagRetriever` with `wait_seconds=600` over a copy of `fixtures/semantic_app`; query `"ord-proc-fn-prod Microsoft.Web/sites function_app"` → `orders_processor.py` is among the top 5 hit paths.
- [ ] **Step 2: Run** the focused wiring tests. Expected: FAIL.
- [ ] **Step 3: Implement** the lock, the factory, the `main.py` change, `--rag`, and `scripts/index_repo.py` (reuse `load_dotenv` from `scripts/demo.py` the same way `scripts/ask.py` does).
- [ ] **Step 4: Run** the focused tests, then the full LOC suite. Expected: all pass, the integration test deselected.
- [ ] **Step 5: Manual end-to-end check** (real models, network for the first download): `uv pip install -e ../Mini-RAG`, then `uv run --no-sync pytest -q -m integration tests/locator/test_mini_rag_integration.py`. Expected: PASS. Also run `uv run --no-sync python scripts/index_repo.py --repo tests/locator/fixtures/semantic_app --no-rerank` → stats printed. Record the outputs in the report. If the network is unavailable, report that instead of claiming a pass.
- [ ] **Step 6: README**: a new section "Semantic search with Mini-RAG". Cover: installing (`uv pip install -e ../Mini-RAG`; a plain `uv sync` removes it, so use `uv sync --inexact`); `LOCATOR_RAG=1` and the other env vars; first-run downloads (~130 MB embedder, ~570 MB reranker; `LOCATOR_RAG_RERANK=0`); index location and `scripts/index_repo.py` (pre-build, `--delete`); that the service must run as a single worker with Mini-RAG on; that no repo text is stored in the index; what happens on the first request (20 s budget). Update the env-var table and remove "write the mini-rag Retriever adapter" from "What's missing".
- [ ] **Step 7: Commit** `feat(locator): wire Mini-RAG retriever, index CLI, docs`.
