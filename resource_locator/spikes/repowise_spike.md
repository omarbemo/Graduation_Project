# Spike: Repowise + Critique (throwaway findings)

Date: 2026-12-11. Everything below was run locally against fixtures only (no customer repo).
Scratch dirs (not committed): `/private/tmp/claude-501/s/853468571899/scratchpad/{py_app,csharp_functions,dirty_repo,critique_install}`.

## Install commands

- Repowise: real PyPI package `repowise` 0.64.0 (home: github.com/repowise-dev/repowise). Installed as a dev dependency:
  `uv add --dev repowise` (adds `repowise>=0.64.0` to `[dependency-groups].dev`; it also bumps `websockets` 17.4 -> 16.1.1 in the lock).
- Critique: real npm package `@critiquedotsh/cli` 0.3.0 (repo github.com/repath500/critique; latest dist-tag). Installed locally, not globally:
  `mkdir critique_install && cd critique_install && npm init -y && npm install @critiquedotsh/cli` (binary: `node_modules/.bin/critique`).
  Note: `~/.npm` cache is root-owned on this machine, so a scratch cache was used (`npm_config_cache=<scratch>/npmcache`). npm skipped 2 install scripts (opencode-ai postinstall, msgpackr-extract); `critique doctor` still reports the bundled reviewer runtime (opencode 1.18.15) as available.

## Repowise: indexing with no API key, no LLM calls

Indexing is done on a git copy of the fixture (Repowise needs a git repo; the fixture lives inside the main repo):

```
cp -R tests/locator/fixtures/functions_app <scratch>/py_app && cd <scratch>/py_app && git init && git add -A && git commit -m init
REPOWISE_OFFLINE=1 REPOWISE_TELEMETRY_DISABLED=1 \
  repowise init . --no-prose --no-editor-setup --no-hook --no-distill-hook \
  --no-claude-md --no-agents --no-codex --no-workspace -y
```
- Result: "Index ready, documentation built from code", 4 files, 6 symbols. Writes only `.repowise/` (gitignored in this repo).
- `--no-prose` = "makes no model calls, whatever keys are set". Do not pass bare `-y` without `--no-editor-setup`: `-y` otherwise writes a user-level MCP entry into `~/.claude.json`.
- No LLM key was set or exported. Proof of no network: the same `init` succeeded inside `sandbox-exec -p '(version 1)(allow default)(deny network*)'` (rc 0, 2.4s).
- Non-LLM outbound calls observed when MCP runs without opt-outs: `GET https://pypi.org/pypi/repowise/json` (update check) and `POST https://api.repowise.dev/telemetry/events`. Env `REPOWISE_OFFLINE=1` and `REPOWISE_TELEMETRY_DISABLED=1` removed both (no HTTP lines in the log). Use both in the adapter's subprocess env.
- Index is `.repowise/` inside the repo; `get_answer` (LLM) is not usable keyless (`keyless_note`), the graph tools are.

## Repowise MCP launch command

stdio, one process per repo (path is the repo root):

```
repowise mcp <repo_path> --tools core,+get_dependency_path
```
- Env: `REPOWISE_OFFLINE=1 REPOWISE_TELEMETRY_DISABLED=1`.
- IMPORTANT: for non-Claude-Code clients the default tool list is the 5-tool `core` profile: `get_answer, get_context, get_symbol, get_why, search_codebase`. `get_dependency_path` is NOT listed by default (calling it returns "Unknown tool"); it needs `--tools core,+get_dependency_path` (or `--all`, which lists 15 tools: generate_refactoring_code, get_answer, get_change_risk, get_context, get_dead_code, get_dependency_path, get_execution_flows, get_health, get_overview, get_risk, get_symbol, get_why, search_codebase, set_finding_status, ...).
- Verified with the Python `mcp` client (`StdioServerParameters` + `ClientSession`), tool results come back as one text content block containing JSON.

## Repowise MCP tools and argument schemas

There is no dedicated "importers of file" or "dependencies of file" tool. They are served by `get_context` and `get_dependency_path`.

### (a) File context: `get_context`
Args: `targets: string[]` (required; paths like `"function_app.py"`, `"path::Symbol"`, `component:<n>`...), `include: string[]` (callers | callees | references | skeleton | files | symbols | decisions | full_doc | ownership | last_change | health | doc_drift | changes | suspects | errors), `repo: string` (omit), `symptom: string`, `rename_to: string`.
Result: `{"targets": {"<path>": {type, path, docs:{summary, symbols:[{name,kind,signature,line}], content_md (with include full_doc)}, hotspot, callers, callees, ..., skeleton (with include skeleton)}}, "_meta": {...}}`.

### (b) Importers of a file: `get_context` with `include: ["callers"]`
Call: `get_context(targets=["helpers/storage.py"], include=["callers","callees"])`.
Observed: `targets["helpers/storage.py"].callers == [{"file": "function_app.py", "imports": true, "inbound_calls": 1}]`. Each entry = importing file (+ `imports` flag for Python, + cross-file call count). File-level rollup. The response also has `callers_basis`/`callees_basis` (`language`, `resolved_call_edges`, `guessed_share`); an empty list means "no resolved edge", not proof of no importers.

### (c) Dependencies of a file (three usable routes)
1. `get_context(targets=["function_app.py"], include=["full_doc"])`: `docs.content_md` has a `## Depends on` bullet list (`- \`helpers/storage.py\``) and text "It imports `helpers/storage.py`". Markdown, must be parsed. Observed working for Python and C#.
2. `get_dependency_path(source: str, target: str, repo?: str)` (opt-in tool): returns `{"path":[{"node":"function_app.py","relationship":"imports"},{"node":"helpers/storage.py"}],"distance":1,...}` ; `distance: -1` and `path: []` when no forward path (it adds `visual_context.reverse_path`). Pairwise only, cannot enumerate.
3. Symbol level: `get_context(targets=["function_app.py::upload"], include=["callees"])` returns `callees:[{symbol_id:"helpers/storage.py::save_blob", file, line, confidence:0.9, edge_type:"calls", via:"import_scoped"}]`.
Caveat: FILE-level `callees` was `[]` for both fixtures even though imports exist, so do not use file-level `callees` as the dependency list.

Other tools seen: `get_symbol(symbol_id, depth)`, `search_codebase(query, limit, kind, mode, symbol_kind)`, `get_overview(include)`, `get_risk(targets)` (returns `dependents_count`), `get_health(targets)`.

## Importers: Python vs C#

- Python (`functions_app`): YES. `helpers/storage.py` callers = `function_app.py`, `imports: true`.
- C# (tiny Functions project: `CsharpFunctions.csproj`, `BlobStorage.cs`, `UploadFunction.cs` using `BlobStorage`): YES. Indexed as `csharp 100%`, 2 files, 7 symbols. `get_context("BlobStorage.cs", include=["callers"])` -> `callers:[{"file":"UploadFunction.cs","inbound_calls":2}]` (no `imports` key; C# edges are partly guessed: `guessed_share: 0.5`). Dependencies: `UploadFunction.cs` full_doc has `## Depends on - BlobStorage.cs`; `get_dependency_path(UploadFunction.cs, BlobStorage.cs)` returns 1 hop with `relationship: "reads"` (not "imports"). `dotnet` is not installed; Repowise parses C# with tree-sitter, no build needed.
- Caveat: the C# fixture is tiny and in one namespace. Cross-namespace/project behavior is untested.

## Critique: commands run

All with `HOME` pointed at an empty scratch dir (so no existing sign-in/config could be used), in a scratch git repo with one uncommitted change (`helpers/storage.py` gained `delete_blob`, which returns a value though annotated `-> None`):

```
critique doctor --json      # ready: true, reviewer_runtime available (bundled opencode 1.18.15), critique_cloud.configured: false
critique quick --json       # exit 5
critique finish --intent "test" --json   # exit 5
```
- Both runs returned `outcome: "infrastructure_error"`: `quick` -> limitation "Unexpected server error. Check server logs for details."; `finish` -> "Every selected Critique specialist failed.". No model could be called. No provider key was present in the environment and none was searched for.
- What the local engine needs (from source, not from a prompt): managed local billing requires Critique sign-in (`critique login`, or env `CRITIQUE_API_KEY` starting `crt_`) -> inference via Critique. Source strings: "Managed local billing requires Critique sign-in." and "BYOK keys stay in the web app and are available only through the server-side proxy." (`byokAvailable: false` locally). So **a DeepSeek / Azure OpenAI / other provider key cannot be supplied to the local engine** in 0.3.0; the only credentials path is a Critique account (or a ChatGPT Codex session via an internal `chatgpt-local` engine that has no public flag). This answers "does it work with a non-DeepSeek key": no, not as a BYO key; untested with a Critique account.
- `critique --help` does not list `quick`/`finish`; `critique quick --help` errors "Unknown option --help". `quick` and `finish` exist (`quick` = `finish --repair none --max-seconds 180` + a "Quick pass" constraint). `critique review "..."` = `finish --repair none`.

## Critique: local-engine flag

**There is no flag to select the local engine.** Local is the default (`--engine` omitted = `auto` -> pinned bundled reviewer runtime "opencode-local"). In 0.3.0 `--engine` accepts only `cloud` ("Reviewer engines are not selectable... remove --engine"). So: never pass `--engine`, never use `critique cloud ...`. `--env local` (or `auto`/`none`) selects where validation commands run, not the reviewer engine. The wrapper must refuse `--engine cloud` and the `cloud` subcommand.

## Critique: JSON output shape (`finish.v1`)

Observed top-level keys (real run, failure case; saved as `tests/locator/fixtures/critique_finish_observed_failure.json`):
`schema_version` ("finish.v1"), `run_id`, `state` (queued|running|succeeded|needs_input|failed|cancelled), `outcome`, `summary`, `issues`, `patch_artifact`, `proof_artifact`, `repair_package_artifact`, `changed_paths`, `applied`, `resume_token`, `limitations` ([{code, message}]), `usage` ({seconds, cost_cents, critique_checks, critique_check_cost_cents, model_billing, optional model_id...}), `review_focus`, `review_methodologies` ([{id, status}]), `account_sync` ({state, detail}).
- **Findings field: `issues`** (max 10). Per-issue fields (from source schema, not observed): `id, title, impact, violated_criterion, evidence_level (counterfactual|executable_reproduction|invariant|validation|inspection_only), confidence (0..1), evidence_artifact?, repair_state (not_requested|package_ready|applied|unresolved)`.
- **Pass/fail field: `outcome`** (plus process exit code). Outcome -> exit code: verified 0, no_proven_defect 0, repaired_verified 0, repair_ready 2, partially_repaired 3, decision_required 3, unverified 4, repair_rejected 4, infrastructure_error 5. Treat `outcome in {verified, no_proven_defect}` (exit 0) as pass; `unverified` (with issues) as defects found; `infrastructure_error`/exit 5 as tool failure, not a verdict. `quick`/`finish` print the JSON to stdout even on non-zero exit; progress goes to stderr.
- `tests/locator/fixtures/critique_finish_sample.json` is **ASSUMED, NOT OBSERVED**: hand-written from the source zod schema (`finishResultSchema`), carries a `_fixture_note` key saying so. The exact `outcome` Critique emits when it finds a defect, and real issue text, are unverified.

## Critique: Data egress (on-prem constraint)  -- READ BEFORE ADOPTING

Determined from the installed package source (`dist/cli.js`, `dist/chunk-*.js`) only. No run reached a model, I did not sign in, and I did not obtain keys, so nothing below was observed on the wire.

- **Inference is NOT local.** The "local engine" only means the review agent (bundled opencode 1.18.15) runs on this machine. For its model calls, the CLI writes an opencode config whose provider `baseURL` is `<api_url>/api/v1` (OpenAI-compatible chat completions), with `api_url` defaulting to `https://critique.sh` (config `api_url`, overridable by env `CRITIQUE_API_URL`) and the bearer being the `crt_` key. So every prompt is sent to Critique's hosted inference service (`critique.sh`), which then calls a model such as DeepSeek.
- **What goes into the prompts (from source):**
  - `critique quick` ("Quick pass", tool-free): the change capsule only = the git diff against the base ref (`git diff --binary`, size-capped) plus the content of safe untracked files (count and size caps), plus changed paths, intent and constraints. The quick prompt says "Do not call tools, read repository files".
  - `critique finish` / `review` (tool-enabled stages): the same capsule, AND the reviewer agent can read the rest of the repository with tools in an isolated reconstruction of the whole repo ("The diff locates change; it does not limit inspection", README). Any file the agent reads is returned to the model, so file contents beyond the diff can reach `critique.sh`. Webfetch/websearch are denied in the managed local config.
  - The capsule also records `git remote get-url origin` and the branch name. Known secret values are redacted from some outputs (`redactSecrets`), which is not a guarantee.
- **Account sync:** `account_sync` ("Run `critique login` to show local reviews in Account") implies run metadata/results can be uploaded to the user's Critique account once logged in. Details UNKNOWN.
- **Cloud engine** (`--engine cloud`, `critique cloud`) uploads a workspace archive to a remote sandbox. Must never be used.
- **UNKNOWN (could not be determined without signing in):** retention/training policy of `critique.sh`; whether `CRITIQUE_API_URL` can be pointed at a self-hosted, OpenAI-compatible gateway that honours the managed-inference contract (model ids come from Critique's own catalog `resolveInferenceModel`, so a generic on-prem endpoint is unlikely to work unmodified); whether anything is sent besides the prompts (telemetry). Checked: config defaults, provider routing (`resolveFinishProvider`), managed config builder, capsule builder, README.
- **"No BYO key (DeepSeek / Azure OpenAI)" is a SOURCE-BASED conclusion, not an observed run.** Source says local runs use managed (Critique sign-in) billing, `byokAvailable: false`, and "BYOK keys stay in the web app and are available only through the server-side proxy." I never tried a provider key.
- **Implication:** Critique 0.3.0 in this form conflicts with "whole repo never goes to an LLM / everything on-prem" unless (a) it is restricted to `quick` on non-sensitive diffs, or (b) the team confirms an on-prem inference endpoint with the vendor. Flag for the controller before building the wrapper.

## Guidance for the wrapper task

- Parse the JSON tolerantly: ignore unknown keys (including `_fixture_note` and `account_sync`), treat missing optional keys as defaults, never fail on extra fields.
- Derive pass/fail from process exit code AND `outcome` together (exit 0 + `verified`/`no_proven_defect` = pass; 2-4 = findings/unverified; 5 or `infrastructure_error` = tool failure, not a verdict). Do not infer a pass from an empty `issues` alone (the observed failure run also had `issues: []`).
- Never pass `--engine` and never invoke the `cloud` subcommand.
- Revalidate the schema and `critique_finish_sample.json` against a real run once credentials and the data-egress question are resolved; until then the sample is ASSUMED.

## Fixture

`tests/locator/fixtures/functions_app/`: `host.json`, `function_app.py` (HTTP `upload` + timer `cleanup`, imports `helpers.storage.save_blob`), `helpers/__init__.py`, `helpers/storage.py`, `requirements.txt`. No `.env`.

## Gate verdict for Task 5

**PASS (conditional).** Repowise returns both importers and dependencies keylessly, for Python and C#, through MCP, so Task 5 does NOT need to fall back to `NullGraph` only. Conditions the adapter must respect:
1. Launch with `--tools core,+get_dependency_path` (default tool list lacks it) and `REPOWISE_OFFLINE=1 REPOWISE_TELEMETRY_DISABLED=1`.
2. Importers = `get_context(include=["callers"])` -> `targets[path].callers[].file`. Dependencies = parse `## Depends on` from `get_context(include=["full_doc"]).docs.content_md` (and/or `get_dependency_path` for pairwise checks); file-level `callees` is empty and unreliable.
3. C# edges are heuristic (`guessed_share`), and entries lack the `imports` flag.
4. Index must exist first (`repowise init ... --no-prose`); the repo must be a git repo.
Critique caveat (affects Task on the CLI wrapper, not the Task 5 gate): the local engine could not be exercised end to end without a Critique sign-in; the findings fixture is assumed.
