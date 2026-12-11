# Locator: Inferred Search, Semantic Index and /ask — Implementation Plan

**Goal:** When a resource's literal name is not in the repo, still find its files with clearly marked, evidence-backed inference. Add an optional local semantic (embedding) index. Add a free-form `/ask` endpoint for questions about a repo, like Copilot chat.

**Spec:** none written. The source is the conversation with the project owner on 2026-12-11, which approved three features:
1. Name-piece and IaC-variable matching first, then a bounded LLM search, with results returned as `reason: "inferred"`.
2. An optional semantic index that matches by meaning and runs locally, using an on-prem embedding model.
3. A separate `/ask` endpoint for free-form repo questions, kept apart from the strict `/locate`.

**Existing code:** `ai_service/locator/` (see `README.md` section 4 "How it works"). Read `agent.py` before touching it.

## Global Constraints

- Python 3.11+, uv. Run tests with `uv run pytest -q`. All existing tests must still pass unless a task explicitly says a test's expectation changes.
- Tests never use the network or a real model. LLMs are `FakeListChatModel` or the `RecordingLLM`/`_llm` helpers in `tests/locator/test_agent.py`. Embeddings use a deterministic fake embedder (Task 3).
- Safety rules are unchanged and apply to every new code path. Nothing may read, search, index or send to an LLM a file that `safety.is_readable` rejects. Model-supplied paths always go through `agent._resolve` (no absolute paths, no `..`, no symlinks).
- "Never return guessed files": every returned file must carry evidence. Inferred files must be visibly marked with `reason == "inferred"` on the result and an evidence `kind` of `name_template` or `agent_inferred`.
- Agent protocol stays plain-text JSON, one object per reply (no native tool calling).
- New evidence kinds are added to the `Evidence.kind` Literal in `models.py`. The new result reason `"inferred"` is added to the `LocatorResult.reason` Literal.
- Commit messages: conventional (`feat(locator): ...`, `test: ...`) and end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Do not edit `README.md` except in Task 5.

---

## Task 1: Name-template matching (deterministic, no LLM)

**Problem:** IaC often builds names at deploy time, for example Terraform `name = "${var.prefix}-func"` with `prefix = "orders"` in `prod.tfvars`, or Bicep `name: '${prefix}-func'`. The literal `orders-func` never appears, so the locator returns `no_anchor`.

**Files:** create `ai_service/locator/templates.py` and `tests/locator/test_templates.py`; modify `ai_service/locator/models.py`, `ai_service/locator/agent.py`, `tests/locator/test_agent.py`; add fixture repo `tests/locator/fixtures/templated_iac/`.

**Behavior:**
- `find_name_templates(repo: Path, name: str) -> list[FileCandidate]`
  - Scan only readable files matching `*.tf`, `*.bicep`, `azuredeploy*.json`, `.github/workflows/*.yml`, plus `*.tfvars`, `*.tfvars.json`, `*.bicepparam`, `*parameters*.json`. Use ripgrep (`search._rg()`, `search._run`) to list files, reusing the same exclusions as `search.py`.
  - In each IaC file, find string literals that contain interpolation:
    - Terraform: `"...${...}..."`
    - Bicep: `'...${...}...'`
    - ARM: `"[concat(parameters('x'), '-func')]"` and `"[format('{0}-func', parameters('x'))]"`
    - GitHub Actions: `${{ ... }}` inside a value.
  - Turn each literal into a regex: escape the literal parts and replace each interpolation with `(.+?)`. Require at least 3 literal (non-interpolated) characters in total so that `"${var.name}"` alone never matches. If the regex fullmatches `name`, record the file as a template hit.
  - Template-hit evidence: `Evidence(kind="name_template", detail="template '<literal, max 100 chars>' builds '<name>'", line=<line>)`, score `TEMPLATE_SCORE = 1.5`.
  - For each value captured by a matching template (for example `orders`), ripgrep for the captured value as a fixed string in the variable and parameter files (`*.tfvars`, `*.tfvars.json`, `*.bicepparam`, `*parameters*.json`, `variables.tf`, `*.tf`). Each file where the value appears in an assignment or default (a line containing the value and one of `=`, `:`, `default`, `value`) gets `Evidence(kind="name_template", detail="value '<captured>' for template '<literal>'", line=...)`, score `TEMPLATE_VALUE_SCORE = 1.0`. Skip captured values shorter than 3 characters.
  - Return candidates sorted by `(-score, path)`.
- In `agent.locate` `anchors_node`: when there is no literal name hit, call `find_name_templates`. If it returns candidates, merge them into the anchor candidates (add scores, concatenate evidence) and continue the graph with state `reason="inferred"` instead of `no_anchor`. Template candidates count as name hits for `_apply_proximity`, so `_is_name_hit` must also be true for a candidate with `name_template` evidence. A literal name hit keeps `reason="ok"`, and templates are not searched in that case.
- `finalize_node`: when `state["reason"] == "inferred"`, keep that reason on the result unless the agent hit the step cap. Step cap still yields `step_cap`.

**Tests (`test_templates.py`, `test_agent.py`):**
- The fixture `templated_iac/` has `infra/main.tf` with `resource "azurerm_linux_function_app" "fn" { name = "${var.prefix}-func" }`, `infra/prod.tfvars` with `prefix = "orders"`, `infra/variables.tf`, `src/function_app.py`, `host.json`, and an unrelated `infra/storage.tf` whose literal is `"${var.prefix}"` alone.
- `find_name_templates(templated_iac, "orders-func")` returns `infra/main.tf` (name_template, line set) and `infra/prod.tfvars`. It does not return `infra/storage.tf`.
- A template whose literal parts are under 3 characters never matches.
- Bicep `'${prefix}-func'`, ARM `concat` and ARM `format` each match in their own small `tmp_path` repo.
- `locate()` on `templated_iac` for `orders-func` returns `reason == "inferred"` with `infra/main.tf` in the files.
- The existing `no_anchor` tests still pass unchanged: no templates means `no_anchor` and zero LLM calls.
- Secret files (for example `.env` with `prefix=orders`) are never scanned.

---

## Task 2: LLM-provider error handling + LLM inferred search

**Files:** modify `ai_service/locator/agent.py`, `ai_service/locator/models.py`, `ai_service/locator/api.py`, `tests/locator/test_agent.py`, `tests/locator/test_api.py`.

**Part A, provider errors:**
- In `agent_node`, wrap `llm.invoke`. Any `Exception` from the model call counts as one step and appends `HumanMessage(CORRECTION)`. After `MAX_LLM_ERRORS = 3` consecutive errors, stop the loop with `kept=None`. The result falls back to the ranked candidates, and the reason is unchanged (`ok`/`inferred`), not `step_cap`.
- Log each error at warning level with the exception type only, never message contents.
- Test: an LLM whose `_call` raises `RuntimeError` on every call gives a result with the ranked candidates, no exception, and at most 3 LLM calls.

**Part B, LLM inferred search (when Task 1 also found nothing):**
- New parameter `locate(..., allow_inferred: bool = False)`. The library default is `False`, so existing behavior and tests are unchanged.
- When there is no literal name hit, no template hit, and `allow_inferred` is True, route to a new `search_node` instead of END:
  - Seed list: readable files matching IaC globs + category globs + variable/parameter globs from Task 1. If a `semantic_seeds` callable is given (Task 4 wires it), its results are appended. Cap the list at `PROMPT_CANDIDATES` (40), paths only, no file contents.
  - System prompt `SEARCH_PROTOCOL`: same tools and JSON format as `PROTOCOL`. The task text says the literal name was not found, and the model must find files that define or deploy the resource. Each kept file needs a `reason` that quotes how the name is built or referenced (for example a template plus a variable value). The model may keep only files it has read with `read_file`. If it cannot justify any file, it must reply `{"final": []}`.
  - Step cap `SEARCH_MAX_STEPS = 15`. Same provider-error handling as Part A.
  - Keep a file only if it is in the agent's `reads` list (read in this run) and its reason is non-empty. Each kept file gets `Evidence(kind="agent_inferred", detail=<reason>)` and score `AGENT_SCORE`.
  - At least one kept file gives `reason="inferred"` with those files (top 50). None kept (or step cap, or errors) gives `reason="no_anchor"` with `files == []`.
- `LocateRequest` in `api.py` gets `allow_inferred: bool = True`, passed to `locate`.

**Tests:**
- `allow_inferred=True`, no name and no template in the repo, the LLM reads `host.json` then keeps it with a reason: the result is `inferred`, `host.json` carries `agent_inferred` evidence.
- The LLM keeps a file it never read: dropped, giving `no_anchor`.
- The LLM keeps a file with an empty reason: dropped.
- The LLM replies `{"final": []}`: `no_anchor`, no files.
- Step cap in search: `no_anchor`.
- `allow_inferred=False` (default): zero LLM calls (the existing `test_no_anchor_short_circuits` keeps passing).
- The search prompt contains no file contents (only paths), and secret files never appear in it.
- API: the default request runs the search. `allow_inferred: false` in the body gives zero LLM calls. Update `test_locate_name_absent_is_no_anchor` if needed so it still asserts `no_anchor` with a model that keeps nothing.

---

## Task 3: Local semantic index

**Files:** create `ai_service/locator/semantic.py`, `tests/locator/test_semantic.py`; modify `pyproject.toml` (add `numpy>=1.26` to `dependencies`; add an optional extra `[project.optional-dependencies] semantic = ["fastembed>=0.4"]`), `ai_service/locator/search.py` (add `.locator` to `EXCLUDED_DIRS`), `.gitignore` (add `.locator/`).

**Interfaces:**
```python
class Embedder(Protocol):
    name: str                      # model id, stored in the index
    def embed(self, texts: list[str]) -> list[list[float]]: ...

class FastEmbedEmbedder:           # lazy-imports fastembed; model from env LOCATOR_EMBED_MODEL,
    ...                            # default "BAAI/bge-small-en-v1.5"; clear RuntimeError if fastembed missing

@dataclass
class Chunk:
    path: str        # repo-relative posix
    start: int       # 1-based line
    end: int

@dataclass
class Hit:
    path: str
    start: int
    end: int
    score: float     # cosine similarity

def build_index(repo: Path, embedder: Embedder) -> int        # returns chunk count
def load_index(repo: Path) -> "SemanticIndex | None"           # None if missing/corrupt
class SemanticIndex:
    def search(self, query: str, embedder: Embedder, k: int = 10) -> list[Hit]
```
**Behavior:**
- Walk the repo with ripgrep `--files` and the same exclusions as `search.py` (no `.git`, `.repowise`, `.locator`, secret globs, sensitive config). Keep files where `is_readable` is True.
- Chunk each file into windows of `CHUNK_LINES = 60` with `CHUNK_OVERLAP = 10`. Prefix each chunk's embedded text with `path` so file names count. Skip empty chunks. Cap at `MAX_CHUNKS = 20000` and stop with a logged warning if exceeded.
- Store the index in `<repo>/.locator/`: `vectors.npy` (float32, L2-normalised), `chunks.json` (list of `{path,start,end}`), and `meta.json` (`{"model": embedder.name, "dim": d, "commit": <git HEAD sha or null>, "chunks": n}`). Write to a temp dir and rename, so a crash never leaves a half index.
- `search`: embed the query, take cosine (dot product of normalised vectors) and return the top k. Refuse (raise `ValueError`) if `embedder.name != meta["model"]`. Drop hits whose file no longer exists or is no longer readable.
- The index stores no file text, only vectors and line ranges. Text is re-read from disk when needed.
- CLI: `uv run python -m ai_service.locator.semantic build <repo>` builds with `FastEmbedEmbedder` and prints the chunk count. `... search <repo> "<query>"` prints the top 10 hits as `path:start-end score`.

**Tests (use a fake embedder: deterministic hashed bag-of-words of dim 64, `name="fake-bow"`):**
- Build on `functions_app` writes the three files. `meta.json` has the model, dim and chunk count.
- `.env` and `local.settings.json` contents are never embedded. Spy on `embed` and assert no secret text was passed.
- A query containing words from `helpers/storage.py` ranks that file first.
- Model mismatch raises `ValueError`.
- `load_index` on a repo without an index returns None. A corrupt `meta.json` also returns None.
- Chunking: a 130-line file gives chunks `1-60`, `51-110`, `101-130`.
- `anchor_search` and the agent's `list_dir` do not show `.locator`.

---

## Task 4: Wire semantic seeds + `/ask` endpoint

**Files:** create `ai_service/locator/ask.py`, `tests/locator/test_ask.py`, `scripts/ask.py`; modify `ai_service/locator/agent.py` (accept `semantic_seeds`), `ai_service/locator/api.py`, `ai_service/main.py` (embedder on app state), `tests/locator/test_api.py`.

**Semantic seeds in locate:**
- `locate(..., semantic: tuple[SemanticIndex, Embedder] | None = None)`. In `search_node` (Task 2), when `semantic` is given, query it with `f"{resource.name} {resource.type} {resource.category}"` and append the hit paths (deduped) to the seed list before the cap. Semantic hits never create candidates by themselves, and never turn `no_anchor` into a result without the agent keeping a file it read.
- `api.locate_endpoint`: if `app.state.embedder` is set and `load_index(repo)` returns an index, pass `semantic=(index, embedder)`. Otherwise pass None.

**`ask.py`:**
```python
class AskSource(BaseModel): path: str; start: int | None = None; end: int | None = None
class AskResult(BaseModel): answer: str; sources: list[AskSource]; steps: int
def ask(repo: Path, question: str, llm: BaseChatModel,
        semantic: tuple[SemanticIndex, Embedder] | None = None, max_steps: int = 15) -> AskResult
```
- Same tools as the locator agent (`read_file`, `grep`, `list_dir`), reusing the agent's tool functions (import them, don't copy). Add a tool `search` (args `{"query": str}`) when `semantic` is given. It returns the top 10 hits as `path:start-end`, with paths only.
- Protocol: one JSON object per reply. Tools as above, ending with `{"answer": "<text>", "sources": [{"path", "start", "end"}]}`. The system prompt says: answer only from files you read; cite sources; say you don't know if the files don't show it.
- First user message: the question plus the repo's top-level `list_dir` output.
- Keep only sources whose path is in `reads` (read in this run). Cap the answer at `MAX_ANSWER_CHARS = 4000` and the sources at 20.
- Provider errors are handled the same way as Task 2 Part A. At the step cap or after 3 errors, return `answer = "I could not find an answer within the step limit."`, keep the sources read so far, and set `steps`.

**API:** `POST /ask` with body `{repo_path: str, question: str}` returns `AskResult`. It uses `_resolve_repo` (same `LOCATOR_REPO_ROOT` rule) and `get_llm` (503 without LLM). A question that is empty or over 2000 chars gives 422.

**`scripts/ask.py`:** CLI `uv run python scripts/ask.py --repo <path> "question" [--llm fake|groq|ollama] [--model id]`. It reuses `make_llm` and `load_dotenv` from `scripts/demo.py` (import them), and uses the semantic index if one exists and fastembed is installed.

**Tests:**
- The scripted LLM reads `function_app.py` and answers citing it: the answer is returned, and the source is kept.
- A source for a file never read is dropped.
- Path escape and secret file reads return tool errors, and `.env` content never appears in any message (use RecordingLLM).
- `search` tool: available only with semantic. Uses the fake embedder from Task 3.
- Step cap gives the fallback answer.
- Unparseable reply gives the correction message and counts as a step.
- API: 200 happy path. 503 without LLM. 400 for repo outside root. 422 for an empty question.
- `locate` with `semantic` seeds: a seed path appears in the search prompt. With no agent keep, the result is still `no_anchor`.

---

## Task 5: Docs

**Files:** modify `README.md` and `scripts/demo.py`.
- `scripts/demo.py`: add `--no-inferred` (passes `allow_inferred=False`). The default is on. Print the `reason`.
- README:
  - Update section 4 "How it works": templates step, inferred LLM search, the new `inferred` reason, and the evidence kinds `name_template` and `agent_inferred`.
  - Update section 3 "Getting good results": `no_anchor` now only happens when templates and the LLM search both fail.
  - New section on the semantic index: install with `uv sync --extra semantic`, build and search commands, the `LOCATOR_EMBED_MODEL` env var, and the fact that the first run downloads the embedding model from Hugging Face. For fully on-prem use, point it at a local model.
  - New section on `/ask` and `scripts/ask.py`, with examples.
  - Update the endpoints and environment-variable tables.
  - Update "What's missing": remove item 1 (provider errors, now done), and note that semantic seeds are used only for the inferred search and `/ask`.
- Run `uv run python scripts/demo.py` and `uv run python scripts/ask.py --repo tests/locator/fixtures/functions_app "what does this app do"` with the fake LLM. Both must run without errors (the fake model's answer content doesn't matter).
