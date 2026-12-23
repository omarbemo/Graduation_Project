# Resource-to-Code Locator

Given one Azure resource (as JSON from our backend) and a local checkout of a customer repo, the locator returns the files in that repo that define, deploy or implement that resource. Every file comes with evidence explaining why it was picked.

Example: for the Function App `orders-func`, it returns the GitHub workflow that deploys it, `function_app.py`, `host.json`, and the helpers they import. Each file has a score and the reasons behind it.

This feeds the next step of the product, where an AI edits those files (for example "convert this VM to Azure Functions") and a human approves the diff.

---

## 1. Quick start (5 minutes, no Azure, no API key)

You don't need an Azure account or a real customer repo. The resource is just JSON, and the test fixtures include a sample repo.

### Prerequisites

| Tool | Why | Install (macOS) |
|------|-----|-----------------|
| Python 3.11+ | runtime | `brew install python@3.12` |
| [uv](https://docs.astral.sh/uv/) | dependencies and running everything | `brew install uv` |
| ripgrep (`rg`) | the anchor search shells out to it | `brew install ripgrep` |
| git | | already installed |

Check: `rg --version` must print a version. Without `rg`, every locate call fails with a 503 "ripgrep unavailable".

### Install and test

```bash
git clone https://github.com/omarbemo/Graduation_Project.git
cd Graduation_Project/resource_locator  # the locator is one of the folders in this repository
uv sync                 # creates .venv and installs app + dev dependencies
uv run pytest -q        # expect: 215 passed, 2 skipped, 2 deselected
```

The deselected tests are the integration tests: one needs a real Repowise index (see section 6), the other real Mini-RAG models (see section 6b).

### Run the demo

```bash
uv run python scripts/demo.py
```

This copies `tests/locator/fixtures/functions_app` to a temp folder, pretends the resource is a Function App named `orders-func`, and prints the result as JSON. It uses a fake LLM, so it runs offline and costs nothing.

The output starts with a `(resource: ...)` line and, if there is no Repowise index, a notice about it. The `(reason: ok)` line and the JSON come after that, and the JSON has `"reason": "ok"`. You should see `.github/workflows/deploy.yml` ranked first, then `function_app.py` and `host.json`.

Try a name that doesn't exist:

```bash
uv run python scripts/demo.py --name nothing-here
# -> "files": [], "reason": "no_anchor"
```

---

## 2. Running with a real LLM

The fake LLM keeps the ranked anchor results unchanged. A real model reads files through tools and keeps only the files it can justify, adding a one-line reason to each.

### Option A: Groq (free tier, hosted)

1. Create a key at https://console.groq.com, under API Keys.
2. Put the key in a `.env` file at the project root:
   ```bash
   cp .env.example .env
   # edit .env so the line reads: GROQ_API_KEY=gsk_your_key
   ```
   `.env` is gitignored. Never commit it, paste it in chat, or put it on the command line.
3. See which models your key can use, then run:
   ```bash
   uv run --with langchain-groq python scripts/demo.py --list-models
   uv run --with langchain-groq python scripts/demo.py --llm groq --model qwen/qwen3.8-27b
   ```

Model notes from testing:
- `qwen/qwen3.8-27b` works.
- `openai/gpt-oss-120b` and `gpt-oss-20b` fail with `tool_use_failed`. They try native tool calls, which our plain-text protocol doesn't use (see section 9).
- The script's default Groq model is `qwen/qwen3.8-27b`. Pass `--model` to use another one from `--list-models`.
- A free account allows 8,000 tokens a minute, 200,000 tokens a day and 100 requests a day for each model (seen on 2026-12-23). Long files (for example notebooks) go over it and Groq answers `413 Request too large`. `LOCATOR_MAX_PROMPT_TOKENS` (section 5) keeps each call smaller, and the script waits out `429` rate limits, but a long file can still need more room than that allows. Use Option B for those.

### Option B: NVIDIA API catalog (hosted, larger limits)

1. Create a key at https://build.nvidia.com (it starts with `nvapi-`).
2. Put it in `.env` on the line `NVIDIA_API_KEY=` (see `.env.example`). Same rules as the Groq key.
3. Run:
   ```bash
   uv run --with langchain-nvidia-ai-endpoints python scripts/demo.py --llm nvidia
   uv run --with langchain-nvidia-ai-endpoints python scripts/ask.py --repo <folder> --llm nvidia "your question"
   ```

Model notes from testing (December 2026; NVIDIA retires models often, so list the current ones with `curl -H "Authorization: Bearer $NVIDIA_API_KEY" https://integrate.api.nvidia.com/v1/models`):
- The default is `nvidia/nemotron-3-ultra-550b-a55b`. It follows the JSON protocol and answered a test question about a notebook correctly, with sources. It takes about 15 s per reply. On 2026-12-23 it needed minutes.
- `z-ai/glm-5.3-flash` also follows the protocol.
- `mistralai/mistral-large-4-1t-a52b` does not work: it puts its reply in a reasoning field and leaves the content empty.
- Older ids such as `meta/llama-3.3-70b-instruct` and the NVIDIA-hosted `openai/gpt-oss-120b` are retired (`410 Gone`).

### Option C: Ollama (local, no key, nothing leaves your machine)


```bash
brew install ollama && ollama serve &   # or install the desktop app
ollama pull llama3.1
uv run --with langchain-ollama python scripts/demo.py --llm ollama
```

This path has not been tested yet.

### Option D: OpenRouter (hosted, many models)

OpenRouter serves models of many companies behind one address. Some of them are free.

1. Create a key at https://openrouter.ai.
2. Put it in `.env` on the line `OPENROUTER_API_KEY=` (see `.env.example`). Same rules as the Groq key.
3. Run:
   ```bash
   uv run --with langchain-openai python scripts/demo.py --llm openrouter
   uv run --with langchain-openai python scripts/ask.py --repo <folder> --llm openrouter "your question"
   ```

Good to know:
- The default is the free model `nvidia/nemotron-3.5-super-vl:free`. It was the only one of four free models that answered when we tried them on 2026-12-23. It took 110 seconds for one decision.
- A free account allows 50 requests a day and 20 a minute ([limits](https://openrouter.ai/docs/api/reference/limits)). Failed requests count too ([pricing](https://openrouter.ai/pricing)).
- The free models may be overloaded.
- A free service may keep what it is sent. Use only made-up data there.
- `--model <id>` picks another model, for example a paid one such as `z-ai/glm-5.3`.

### Demo flags

| Flag | Default | Meaning |
|------|---------|---------|
| `--llm fake\|groq\|nvidia\|ollama\|openrouter` | `fake` | which model |
| `--model <id>` | per provider | model id |
| `--list-models` | | Groq only: print model ids and exit |
| `--resource <file.json>` | sample Function App | resource JSON: our backend shape or raw `az resource show` output |
| `--repo <path>` | sample repo copy | run on your own folder |
| `--name <name>` | from the resource | override the resource name |
| `--intent "<text>"` | `convert VM to Azure Functions` | change intent passed to the agent |
| `--no-inferred` | off (inferred search on) | skip the template and LLM search when the name is not found (see section 4) |

To try it on any project of yours without Azure, put an invented resource name into a config, workflow or Terraform file, then run `--repo ~/path/to/project --name that-name`.

---

## 3. Using a real Azure resource and its real repo

### Step 1: export the resource from Azure

Install the Azure CLI (`brew install azure-cli`) and sign in with `az login`. Then save the resource's JSON. Reading resources only needs the **Reader** role.

```bash
# list resources in a resource group to find the one you want
az resource list -g <resource-group> --query "[].{name:name, type:type, kind:kind}" -o table

# save one resource
az resource show -g <resource-group> -n <resource-name> \
  --resource-type <type, e.g. Microsoft.Web/sites> > resource.json
# or, if you have its full ID:
az resource show --ids "<azure resource id>" > resource.json
```

`resource.json` holds resource metadata (name, type, tags, settings), not secrets. Still keep it out of the repo.

### Step 2: get the repo on your machine

```bash
mkdir -p ~/checkouts && cd ~/checkouts
git clone <the repo that deploys/implements this resource>
```

Use the branch that actually deploys to Azure (often `main` or `production`).

### Step 3 (recommended): index the repo for the code graph

See section 6. Without an index you still get results, but files that are only related through imports won't be added.

### Step 4: run the locator

```bash
cd /path/to/resource_locator
uv run python scripts/demo.py --resource resource.json --repo ~/checkouts/<repo>
# with a real model:
uv run --with langchain-groq python scripts/demo.py --llm groq \
  --resource resource.json --repo ~/checkouts/<repo> --intent "convert VM to Azure Functions"
```

The first line of output shows how the resource was read, for example `(resource: orders-func  type=Microsoft.Web/sites  category=function_app)`. Check that it looks right.

How the Azure type becomes a category, which decides the extra file globs:

| Azure type | `kind` | Category |
|------------|--------|----------|
| `Microsoft.Web/sites` | contains `functionapp` | `function_app` |
| `Microsoft.Web/sites` | anything else | `app_service` |
| `Microsoft.Compute/virtualMachines` | | `virtual_machine` |
| anything else | | last part of the type (for example `storageaccounts`); only IaC globs and the name search apply |

### Getting good results

The locator can only find files that mention the resource. Its one hard requirement is that the **resource name appears in the repo**, in file contents or as a folder name.

- **Names built at deploy time** (Terraform `name = "${var.prefix}-func"`, Bicep `'${prefix}-func'`, ARM `concat`/`format`, GitHub Actions `${{ }}`) are handled by the inferred search. The locator matches the template against the resource name, and also returns the files that hold the variable values. The result then has `reason: "inferred"`. Check the evidence on those files, because inferred results are less certain than a literal name match.
- **`no_anchor` with a real repo** now only happens when the literal name is absent, no name template matches, and the LLM search (section 4, step 3) also finds nothing it can justify. It also happens when the resource name is empty, or with `--no-inferred`. Check with `rg -F '<resource-name>' ~/checkouts/<repo>`. If that finds nothing and the name comes from a pipeline variable or another system, use `--name` with a literal piece that does appear (for example the folder name `orders-func`), and tell us: that is a case to add to the evaluation set.
- **Too many files** usually means the resource group name or a tag value (both are search terms) appears all over the repo. Look at each file's `evidence` to see which term matched.
- **Wrong repo or branch** is the most common reason for empty or odd results. Make sure the checkout is what deploys this resource.
- **Real LLM vs fake.** The fake LLM returns every ranked candidate, and the LLM search finds nothing, so inferred results need a real model (except template matches, which are deterministic). A real model trims that list to the files it can justify, so compare both on the same resource.
- **Score is a ranking, not a probability.** Name matches in IaC files and files near them rank highest.

Please keep a note of every resource you try: the files that should have been found, and what the locator returned. Those notes are what we need to build the evaluation set (section 9, item 1).

---

## 4. How it works

```
resource JSON ──► anchors ──► ripgrep search ──► graph expand ──► LLM agent ──► finalize ──► files + evidence
                 (names,      (deterministic,    (Repowise,       (read-only,
                  globs)       scored)            optional)        ≤25 steps)
                                  │
                      name not found? ──► name templates ──► LLM search (≤15 steps)
                                          (deterministic)     (only if no template hit)
```

The pipeline is a LangGraph `StateGraph` defined in `ai_service/locator/agent.py` (`locate()`).

1. **Anchors** (`anchors.py`). From the resource we build:
   - search **terms**: the resource name, the resource group, and tag values longer than 3 characters;
   - file **globs** for its category (`function_app`, `app_service`, `virtual_machine`) plus IaC globs (`*.tf`, `*.bicep`, `azuredeploy*.json`, `.github/workflows/*.yml`).
2. **Anchor search** (`search.py`). ripgrep finds term matches (+1.0 per term, with an extra bonus when the name appears in an IaC file) and glob matches (+0.5).
   - **Hard rule:** glob or tag hits alone are guesses. If the resource *name* is not found anywhere (in file contents or a folder name), the locator does not run the normal agent on those guesses. It goes to the inferred search below instead.
3. **Inferred search**, only when the literal name is not found (`templates.py` and `agent.py`). `locate(..., allow_inferred=False)` is off by default in the library. The API's `allow_inferred` field defaults to true, and `scripts/demo.py` turns it on unless you pass `--no-inferred`.
   - **Name templates.** `find_name_templates` looks for IaC name templates that would produce the resource name: Terraform `"${var.prefix}-func"`, Bicep `'${prefix}-func'`, ARM `concat`/`format`, GitHub Actions `${{ }}`. Matching is case-insensitive and lines over 2000 characters are skipped. It also returns the files that hold the captured variable values (for example the `.tfvars` or parameters file). Evidence kind is `name_template`, and the result `reason` is `inferred`.
   - **LLM search.** If no template matches, a bounded search runs (15 steps). The model first sees only file paths (plus retriever hits, if a `Retriever` is plugged in, see section 5). It reads files with the same read-only tools and may keep only files it read in this run, each with a reason. Evidence kind is `agent_inferred`, and the `reason` is `inferred`. The model lists the files it keeps most relevant first, and that order is kept: the first file scores 1.0 plus 0.01 for each file after it, the last one exactly 1.0. If it keeps nothing, the result is `no_anchor`.
   - If the LLM provider fails 3 times in a row during the inferred search, the loop stops and the result is `no_anchor` with no files. (The fallback to ranked candidates applies only to the normal agent in step 6.) Only the exception type is logged.
   - The LLM search is skipped when the resource name is empty.
4. **Graph expand** (`graph.py`). If the repo has a Repowise index, we add the files that import, or are imported by, the top 10 candidates (+0.3 each). Without an index we skip this step and report `graph_used: false`.
5. **Proximity** (in `agent.py`). In monorepos, files near a name hit get +1.0. Unrelated glob-only files are dropped when the name is clearly localised to one service folder.
6. **Agent.** The LLM sees the top 40 candidates (paths, scores and short evidence labels, never file contents). It can call `read_file` (max 200 lines), `grep` and `list_dir`, all read-only and confined to the repo. It replies in plain JSON, one object per turn, and ends with `{"final": [{"path", "reason"}]}`.
7. **Finalize.** If the agent kept files, those are the result, each with +1.0 and an `agent_read` evidence item. If it kept nothing or hit the 25-step cap, we return the ranked candidates (`reason: step_cap` in the cap case). At most 50 files are returned.

### Output

```json
{
  "resource_id": "res-001",
  "graph_used": false,
  "reason": "ok",
  "files": [
    {
      "path": ".github/workflows/deploy.yml",
      "score": 3.5,
      "evidence": [
        {"kind": "anchor_match", "detail": "term 'orders-func': app-name: orders-func", "line": 12}
      ]
    }
  ]
}
```

`reason` is one of `ok`, `inferred`, `no_anchor` or `step_cap`. `inferred` means the name was not found literally, and the files come from a name template or the LLM search. Evidence `kind` is one of `anchor_match`, `graph_edge`, `agent_read`, `name_template` or `agent_inferred`.

### Safety rules

Customer code is sensitive, so these rules exist on purpose. Don't loosen them without discussing it first.

- Never read: `.env*`, `*.pem`, `*.key`, `*.pfx`, `*secret*`, binaries, files over 1 MB, or symlinks (`safety.py`).
- `local.settings.json` and `appsettings*.json` are never searched or read. They can still be returned on a file-name match alone.
- Agent tools reject absolute paths, `..` and symlinked paths.
- The Repowise subprocess gets an allowlisted environment, so no credentials leak into it.
- `/locate` and `/ask` only accept repos under `LOCATOR_REPO_ROOT`.
- LLM provider errors are logged by exception type only, never the message.

---

## 5. Running the HTTP service

The FastAPI app lives in `ai_service/main.py` (`create_app(llm=..., retriever=...)`). If you leave out `retriever`, the app uses the Mini-RAG retriever when `LOCATOR_RAG=1` (section 6b), built once per process and shared by every app. Pass `retriever=None` for no retriever. **The app does not build an LLM by itself.** The host service passes one in. Without one, `/locate` and `/ask` return 503 "LLM not configured".

For local testing, create `server.py` in the project root (don't commit it):

```python
from ai_service.main import create_app
from scripts.demo import make_llm

app = create_app(llm=make_llm("fake"))          # or make_llm("groq", "qwen/qwen3.8-27b")
```

```bash
export LOCATOR_REPO_ROOT=$HOME/checkouts      # repo_path must be inside this folder
uv run --with uvicorn uvicorn server:app --reload
# for groq: uv run --with uvicorn --with langchain-groq uvicorn server:app --reload
```

Open http://localhost:8000/docs for a clickable form, or use curl:

```bash
curl -s -X POST localhost:8000/locate -H 'content-type: application/json' -d '{
  "resource": {
    "id": "res-001",
    "azureResourceId": "/subscriptions/000/resourceGroups/prod-rg/providers/Microsoft.Web/sites/orders-func",
    "name": "orders-func",
    "type": "Microsoft.Web/sites",
    "category": "function_app",
    "resourceGroup": "prod-rg",
    "region": "westeurope",
    "tags": {}
  },
  "repo_path": "'"$HOME"'/checkouts/my-repo",
  "change_intent": "convert VM to Azure Functions"
}'
```

`/locate` also takes an optional `"allow_inferred"` (default `true`). Set it to `false` to get the old behaviour: no name hit means `no_anchor`, with no templates and no LLM search.

The `resource` shape is our backend's resource JSON (see `tests/locator/fixtures/resource_func.json`). Required fields: `id`, `azureResourceId`, `name`, `type`, `category`, `resourceGroup`, `region`. `tags` and `properties` are optional. Other fields such as `metrics` are ignored.

### Endpoints

| Endpoint | Body | Success | Errors |
|----------|------|---------|--------|
| `POST /locate` | `resource`, `repo_path`, `change_intent`, optional `allow_inferred` (default true) | `LocatorResult` | 400 repo outside root, not a directory, or `LOCATOR_REPO_ROOT` unset · 422 bad resource · 503 no LLM or ripgrep failure |
| `POST /ask` | `repo_path`, `question` (1 to 2000 chars) | `{answer, sources, steps}` | 400 repo outside root, not a directory, or `LOCATOR_REPO_ROOT` unset · 422 empty or too long question · 503 no LLM |
| `POST /review` | `repo_path`, `intent` | `{passed, findings, raw}` | 503 Critique disabled · 502 Critique failed |

### Environment variables

| Variable | Used by | Meaning |
|----------|---------|---------|
| `LOCATOR_REPO_ROOT` | API (`/locate`, `/ask`, `/review`) | required; allowed parent folder for `repo_path` |
| `LOCATOR_CRITIQUE_ENABLED` | `/review` | must be `1` to enable Critique (off by default, see section 7) |
| `LOCATOR_CRITIQUE_BIN` | `/review` | optional path to the `critique` binary |
| `GROQ_API_KEY`, `NVIDIA_API_KEY`, `OPENROUTER_API_KEY` | `scripts/demo.py`, `scripts/ask.py` and the optimizer | read from `.env`; only the one for the chosen `--llm` is needed |
| `LOCATOR_MAX_PROMPT_TOKENS` | `/locate`, `/ask`, `scripts/*` | optional cap on input tokens per model call (estimated at 3 characters per token). Older tool output is replaced by a short note, oldest first, and the newest one is cut if still too big. Set it for small rate limits, for example `3500` on Groq's free tier (8,000 tokens a minute). Unset means no cap |
| `LOCATOR_RAG` | API, `scripts/*` | `1` turns on the Mini-RAG semantic retriever (off by default, see section 6b) |
| `LOCATOR_RAG_INDEX_DIR` | Mini-RAG | index folder, default `~/.cache/ai_service_locator/rag` |
| `LOCATOR_RAG_EMBEDDER` | Mini-RAG | `onnx` (default, local) or `cohere` |
| `LOCATOR_RAG_RERANK` | Mini-RAG | `1` (default) or `0` to skip the reranker |
| `LOCATOR_RAG_WAIT_SECONDS` | Mini-RAG | how long a request waits for the index, default `20` |

### Asking questions about a repo (`/ask`)

`/ask` answers a free-form question about a repo. It uses the same read-only tools as the locator (`read_file`, `grep`, `list_dir`), plus `search` when a retriever is plugged in. It runs at most 15 steps, answers only from files it read in this run, and returns those files as `sources`.

```bash
curl -s -X POST localhost:8000/ask -H 'content-type: application/json' -d '{
  "repo_path": "'"$HOME"'/checkouts/my-repo",
  "question": "how is the orders function deployed?"
}'
# -> {"answer": "...", "sources": [{"path": ".github/workflows/deploy.yml", "start": 10, "end": 30}], "steps": 4}
```

If the model does not answer within the step limit, `answer` is a fixed "could not find an answer" message and `sources` lists the files it read.

From the command line, without the server:

```bash
uv run python scripts/ask.py --repo tests/locator/fixtures/functions_app "what does this app do"
uv run --with langchain-groq python scripts/ask.py --repo ~/checkouts/my-repo \
  "where is the storage account configured?" --llm groq --model qwen/qwen3.8-27b
```

Flags: `--repo <path>` (required), `--llm fake|groq|nvidia|ollama|openrouter` (default `fake`), `--model <id>`, `--rag`. The fake LLM never answers, so the output is only a fallback message. Use a real model to see answers.

The model must read at least one file with `read_file` before it may answer. An answer given before any read is refused and the model is told to read first, so it cannot answer from memory. A search result alone does not count as reading.

### The Retriever hook

A `Retriever` is how an external semantic search (the planned "mini rag" module, which lives outside this repo) can feed the locator. The protocol is in `ai_service/locator/retriever.py`:

```python
@dataclass
class Hit:
    path: str            # repo-relative
    start: int | None = None
    end: int | None = None
    score: float = 0.0

class Retriever(Protocol):
    def search(self, repo: Path, query: str, k: int = 10) -> list[Hit]: ...
```

Pass it in with `create_app(llm=..., retriever=...)` or `locate(..., retriever=...)`. Retriever hits only seed the prompt of the inferred LLM search and the `search` tool of `/ask`. They never become results on their own: a file is returned only if the model reads it and keeps it with a reason. Hits are filtered first (they must resolve inside the repo, pass `is_readable`, and are deduplicated). If the retriever raises, the exception type is logged and the hits are skipped. The Mini-RAG implementation of this hook is described in section 6b.

---

## 6. Optional: the code graph (Repowise)

Repowise indexes a repo's imports so the locator can add related files. It's installed as a dev dependency. Indexing runs offline and needs no LLM, but the repo must be a git repo:

```bash
cd /path/to/repo
REPOWISE_OFFLINE=1 REPOWISE_TELEMETRY_DISABLED=1 uv run --project /path/to/resource_locator repowise init . \
  --no-prose --no-editor-setup --no-hook --no-distill-hook \
  --no-claude-md --no-agents --no-codex --no-workspace -y
```

This creates `.repowise/` in that repo. The locator detects it (`.repowise/wiki.db`) and sets `graph_used: true`. To run the integration test:

```bash
uv run pytest -m integration
```

See `spikes/repowise_spike.md` for the details we found while evaluating it.

---

## 6b. Optional: semantic search with Mini-RAG

When a resource name is not found literally, the inferred search can be seeded with files found by meaning instead of by text. This uses the owner's Mini-RAG module (the sibling folder `../Mini-RAG` in this repository) as a `Retriever`. It only suggests files to the LLM. It never adds results on its own (see section 5).

### Install

Mini-RAG is not published and is not declared in `pyproject.toml` (a path dependency would break `uv sync` for anyone without the sibling folder). Install it into this project's venv by hand:

```bash
uv pip install -e ../Mini-RAG
```

A plain `uv sync` removes it again. Use `uv sync --inexact` to keep it. `uv run --no-sync ...` also leaves it alone.

### Turn it on

```bash
export LOCATOR_RAG=1
```

`--rag` has no effect together with `--no-inferred`, because retriever hits only seed the inferred search. The other variables are in the table in section 5. In code, `build_retriever_from_env()` (in `ai_service/locator/mini_rag_retriever.py`) reads them. It builds the retriever once per process and caches it, failures included, and `create_app()` uses it unless you pass `retriever=` yourself. For the scripts, add `--rag` to `scripts/ask.py` or `scripts/demo.py`. If Mini-RAG is not installed, the models cannot load, or the index lock is taken, a warning with the exception type is logged and the app runs without a retriever. `/locate` and `/ask` keep working.

### First run downloads

The default local embedder (ONNX, bge-small) downloads about 130 MB the first time, and the reranker about 570 MB. `LOCATOR_RAG_RERANK=0` skips the reranker, but it substantially lowers retrieval quality: on the `semantic_app` test fixture, `orders_processor.py` ranks 1st with the reranker and 7th of 13 without it, which misses the top-5 cutoff. Use it for quick pipeline checks only. Cohere is used only when you set `LOCATOR_RAG_EMBEDDER=cohere`, and there is no fallback between embedders.

### The index

- It lives in `LOCATOR_RAG_INDEX_DIR` (default `~/.cache/ai_service_locator/rag`), never inside the indexed repo.
- Only text is embedded. Files that fail the safety rules (section 4) are never indexed. The index stores only `path`, line range and a content hash per chunk, so no repo text is stored there. Text for reranking is read back from the repo at search time.
- Caps per repo: 5,000 files and 50 MB of text, in sorted path order. The rest is skipped with a warning.
- **First request on a repo:** the service indexes it in the background and the request waits up to 20 s (`LOCATOR_RAG_WAIT_SECONDS`). If indexing is not done by then, that request runs without semantic hints and later requests use the index once it is ready. After that, a re-sync runs at most once per 60 s per repo, and only changed files are re-embedded. A request on an indexed repo never waits for a re-sync: it searches the existing index first and then starts the re-sync in the background. A request that arrives while that re-sync is still running gets no semantic hints, instead of waiting.
- **First index time:** the local embedder does about 21 chunks/s on a laptop CPU. A repo at the 50 MB cap is about 45k chunks, so the first index takes roughly 35 to 45 minutes. Mini-RAG saves its progress after every batch, so a killed run resumes where it stopped. For large repos, run `scripts/index_repo.py` (below) before serving.
- **Pre-build it** so the first request is fast:

  ```bash
  uv run --no-sync python scripts/index_repo.py --repo ~/checkouts/my-repo
  # prints: files indexed / removed / unchanged / chunks / seconds
  uv run --no-sync python scripts/index_repo.py --repo ~/checkouts/my-repo --delete   # drop a repo from the index
  ```

  Flags: `--embedder onnx|cohere` and `--delete`. The script never loads the reranker, because indexing does not use it. If Mini-RAG is missing or the models cannot load, it prints a one-line message and exits with code 1. The script needs the index lock, so if a server is running it prints `index is in use by a running server; it will index automatically` and exits with code 2. On Windows (no file locking) it prints `index locking needs macOS/Linux` and exits with code 1.

### Run one worker

The index folder is protected by a lock file (`locator.lock`) held by the process that serves requests. Run the service as a **single worker** (for example `uvicorn server:app` without `--workers`) when Mini-RAG is on. A second process cannot take the lock, so it runs without a retriever.

### Real-model test

```bash
uv run --no-sync pytest -q -m integration tests/locator/test_mini_rag_integration.py
```

It indexes `tests/locator/fixtures/semantic_app` and checks that a query for an unknown resource name (`ord-proc-fn-prod`) still returns `orders_processor.py` among the top 5. It needs the network for the first model download.

---

## 7. Optional: diff review (Critique)

`/review` runs the [Critique](https://critique.sh) CLI on the AI-edited diff before a human approves it.

**Warning:** Critique sends the diff and repo files to critique.sh. That breaks our "customer code stays on-prem" rule, so it is **off by default** and stays off until the team decides. To try it on your own code only:

```bash
npm i -g @critiquedotsh/cli      # then sign in to Critique
export LOCATOR_CRITIQUE_ENABLED=1
```

The output parser was written against a hand-made sample marked ASSUMED (`tests/locator/fixtures/critique_finish_sample.json`). It needs checking against real output.

---

## 8. Project layout

```
ai_service/
  main.py               FastAPI app factory: create_app(llm=..., retriever=...)
  llm.py                the model providers: make_llm()
  locator/
    models.py           ResourceContext, Evidence, FileCandidate, LocatorResult
    anchors.py          resource -> search terms + file globs
    safety.py           is_readable(): secret/binary/size/symlink filter
    search.py           ripgrep anchor search + scoring
    graph.py            RepoGraph protocol, NullGraph, RepowiseGraph (MCP over stdio)
    agent.py            locate(): LangGraph pipeline, agent tools, ranking, inferred search
    templates.py        find_name_templates(): IaC name templates (Terraform, Bicep, ARM, Actions)
    retriever.py        Hit, Retriever protocol, filter_hits()
    mini_rag_retriever.py  Mini-RAG adapter, index lock, build_retriever_from_env()
    ask.py              ask(): read-only Q&A over a repo
    review.py           Critique wrapper
    api.py              /locate, /ask and /review routes
scripts/demo.py         try the locator locally with a fake or a real model
scripts/ask.py          ask a question about a repo from the command line
scripts/index_repo.py   build or delete the Mini-RAG index for a repo
spikes/repowise_spike.md  research notes: Repowise + Critique
tests/locator/          tests + fixture repos (functions_app, monorepo, nested_app, semantic_app)
```

Notes for working on the code:
- Tests use LangChain's `FakeListChatModel` with scripted replies, so they never need a network or a key. Follow that pattern in new agent tests.
- `tests/locator/fixtures/functions_app/.env` is a deliberately committed fake secret. It checks that the safety filter skips `.env` files.
- Scoring constants sit at the top of `search.py` and `agent.py`. Change them together with the tests.

---

## 9. What's missing (next work)

In priority order:

1. **Evaluate on real repos.** All tests use tiny fixtures, so we don't know real precision and recall yet. Build a labeled set (3–5 real IaC + app repos, about 20 resources with hand-picked correct files) and a `scripts/eval.py` that reports precision, recall and the `no_anchor` rate. Tune scoring from that.
2. **Support native tool-calling.** Use `llm.bind_tools(...)` when the model supports it, and keep the plain-JSON protocol as a fallback for on-prem models.
3. **Host integration.**
   - Build the LLM from config (provider, model, key).
   - Clone or update the customer repo under `LOCATOR_REPO_ROOT` (shallow vs full clone is still undecided).
   - Repowise index lifecycle: index on clone, re-index on a new commit SHA.
4. **Critique decision.** Either accept the egress and verify against real output, or replace it with an on-prem LLM review.
5. **Production basics:** auth on the endpoints, structured logging and tracing of agent steps, tokens and latency, a Dockerfile (it must include `rg`), CI, and timing tests on large monorepos.
