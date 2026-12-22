# Shutdown, Moves and Function Apps Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The optimizer can also propose turning off an unused VM, moving a VM to Azure Functions with the changed files, and keeping, resizing or replacing a Function app.

**Architecture:** The same LangGraph graph per resource, with new steps in it: a code scan without a model before the options, a code check by the model after it chose a move, and a step that builds the move's files. The friend's branch `Migration` is merged with its history; its generator, settings list and step plan become `moves.py`. Code owns every figure; the model only chooses and explains.

**Tech Stack:** As before (Python 3.11+, uv, LangGraph 1.x, Pydantic 2, requests, ReportLab, Mini-RAG). New: `packaging`; for tests only `fastapi`, `httpx`, `azure-functions`.

**Spec:** `docs/superpowers/specs/2026-12-23-shutdown-moves-functions-design.md`, which extends `2026-12-22-resource-optimizer-design.md`.

## Decisions made while planning

These settle points the design left open. The design's text is updated in Task 1.

- **Flex Consumption only.** The classic Consumption plan bills by observed memory, so its CPU use cannot be worked out, and Microsoft calls it legacy and retires it on Linux on 30 September 2028. It is reported as not supported, with that reason.
- **A move needs the code.** Without `repoPath`, a VM gets no Functions options, and a Function app's VM options cannot be chosen.
- **Smaller Function memory** can take up to as much longer as it has less CPU, so in the expensive case it saves nothing. It is offered when the cheap case saves something, and the report shows the range.
- **`moves/` must not exist yet** in the `--out` folder. A second run into the same folder stops before the first model call, so files of two runs never mix.

## Global Constraints

- Branch `feature/resource-optimizer`. Never push or merge into `main`.
- Never commit `resource_locator/anchor-only`: always commit by path.
- Automatic tests use no network, no API key and no real models. Real runs are separate commands.
- All three existing suites stay green.
- Never import or execute a customer's code: read it as text and parse it with `ast`. Only our own example app is started, and only in a test.
- Only read files that `ai_service.locator.safety.is_readable` allows, and only inside the repository. Setting names are reported, never values.
- The subscription ID and `azureResourceId` never reach the model.
- Figures come from the calculator, never from the model. A cost range always shows both ends; `monthly_cost` and `saving` are the expensive case.
- At least 7 days of data, as today (`MIN_HOURS`, `MIN_SAMPLES`).
- Limits as today: 40% CPU and network, 60% memory for what gets smaller if user-facing or unknown; 80% otherwise.
- Prompts of VMs that get no new option stay word for word as they are today, apart from the changes Task 7 names.
- Commit messages end with `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`.

## Review Focus

1. `appPath` or a symbolic link that leads outside the repository: refused as a blocker, and nothing outside is read. (Task 4)
2. A resource name that is no folder name or Function app name (`web vm/01`, `..`, 80 characters, two names that become equal): every move gets its own folder inside `--out`. (Tasks 5, 10)
3. `avg` or `max` missing from the CPU statistics: no shutdown and no move is offered, the review goes on, and the report says why. (Tasks 2, 9)
4. `requirements.txt` with comments, blank lines, Windows line endings, `-r other.txt` or a private URL: the first three work, the last two block the move with the line number. (Tasks 4, 5)
5. A region without Flex Consumption prices: the VM is still reviewed, without the move. (Task 3)

## File Structure

```
optimizer/src/optimizer/
  models.py            + shutdown, cost range, AppScan, Move, FunctionLoad
  inputs.py            + avg and max CPU, appPath, functionsAuth; hands Function apps on
  function_inputs.py   new: a Function app's settings and metrics
  calculator.py        + shutdown and move options
  prices.py            + function_prices
  functions_cost.py    new: what a load costs on Flex Consumption (from the friend's estimator)
  function_options.py  new: keep, memory sizes and VM sizes for a Function app
  code_scan.py         new: finds the app, blockers, warnings and settings, without a model
  code_check.py        new: the model reads the app and names further blockers
  moves.py             the friend's generator: files, settings list, step plan, ZIP
  knowledge.py, decision.py, graph.py, report.py, evaluate.py, __main__.py   extended
optimizer/settings_form/        the friend's web form for the settings
optimizer/examples/repos/       + orders-app (the friend's example) and stock-app
```

---

### Task 1: The friend's branch, merged and put in place

**Files:**
- Merge: `origin/Migration`
- Move: `migration.py` to `optimizer/src/optimizer/moves.py`; `test_migration.py` to `optimizer/tests/test_moves.py`; `migration_ui/` to `optimizer/settings_form/`; `migration_example/repo/` to `optimizer/examples/repos/orders-app/`
- Delete: everything else the merge adds (`estimate_saving_tool/`, `pdf_generator_tool/`, `migration_example/`, `output/`, `workflow.py`, `test_workflow.py`, `resize_guidance.md`, root `requirements.txt`)
- Modify: the design (the four decisions above)

- [ ] **Step 1: Merge.** `git merge --no-ff --no-commit origin/Migration`. Conflicts are expected in `README.md`, `requirements.txt`, `workflow.py`, `estimate_saving_tool/estimate_from_metrics_tool.py` and `pdf_generator_tool/generate_report.py`: keep our `README.md` (`git checkout --ours`), take theirs for the other four, and commit the merge, so that their files are in the history as they wrote them.
- [ ] **Step 2: Move with `git mv`** in a second commit that changes no content, then delete the rest in the same commit. In `optimizer/tests/test_moves.py` only, put this first, so the suite stays green until Task 5:

```python
import pytest

pytest.skip("rewritten together with moves.py", allow_module_level=True)
```

- [ ] **Step 3: Check the author stays visible.** `git log --follow --format=%an optimizer/src/optimizer/moves.py` lists `omartarek2423`.
- [ ] **Step 4: Update the design**: section C names Flex Consumption only and why, and the other three decisions above go where they belong.
- [ ] **Step 5: Run the three suites.** Expected: as before the merge, plus one skipped module.
- [ ] **Step 6: Commit** the design by path.

---

### Task 2: Turn off an unused VM

**Files:**
- Modify: `models.py`, `inputs.py`, `calculator.py`
- Test: `tests/test_inputs.py`, `tests/test_calculator.py`, `tests/builders.py`

**Interfaces:**
- Produces:
  - `VmLoad.cpu_avg: float | None = None`, `VmLoad.cpu_max: float | None = None`. Both are `None` unless `0 <= avg <= max <= 100` and `p95 <= max`.
  - `Action` and `Outcome` gain `"shutdown"`. `Option.vcpus` and `Option.memory_gib` become `float`. `Option.best_saving: float | None = None` (the cheap case, only when the cost is a range).
  - `calculator.is_unused(item: ReviewItem) -> bool` and an option with `id="shutdown"`, `action="shutdown"`, `target="turned off"`, `vcpus=0`, `memory_gib=0`, `monthly_cost=0`, `saving=` today's cost, `expected={}`, `limits={}`, `fits=True`. It comes last.

The rule, with `cores` = vCPUs of the current size: `cpu_p95 * cores < 3`, `cpu_max * cores <= 2`, and network P95 below 2% of the size's network. Compare unrounded.

- [ ] **Step 1: Failing tests**

```python
def test_an_unused_vm_can_be_turned_off():
    options = vm_options(vm(cpu=0.4, cpu_max=0.5, network=1), hourly)
    off = options[-1]
    assert (off.id, off.action, off.monthly_cost, off.saving) == ("shutdown", "shutdown", 0, 140.16)
    assert off.fits and off.expected == {} and off.limits == {}
    assert any("disks and IP addresses still cost money" in a for a in off.assumptions)
    assert any("stopped and deallocated" in a for a in off.assumptions)

@pytest.mark.parametrize("load", [
    dict(cpu=0.75, cpu_max=0.75, network=1),    # 3% over four cores is not below 3%
    dict(cpu=0.4, cpu_max=0.51, network=1),     # one busier moment
    dict(cpu=0.4, cpu_max=0.5, network=250),    # 2% of 12,500 Mbps
    dict(cpu=0.4, cpu_max=0.5, network=None),   # could be sending all day
    dict(cpu=0.4, cpu_max=None, network=1),
])
def test_a_vm_that_may_be_used_is_not_turned_off(load):
    assert "shutdown" not in [o.id for o in vm_options(vm(**load), hourly)]
```

In `test_inputs.py`: `avg` and `max` are read; `avg` 20 with `max` 10, `max` 101 and `p95` above `max` give `None` for both and leave the review possible. `builders.vm` gains `cpu_avg=None, cpu_max=None`.

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** The two assumptions read: `the disks and IP addresses still cost money until they are deleted` and `the VM must be stopped and deallocated, not only stopped from inside`.
- [ ] **Step 4: Run the suite.** Expected: PASS, with no change in the older tests' expected options.
- [ ] **Step 5: Commit.**

---

### Task 3: What a load costs on Azure Functions

**Files:**
- Create: `functions_cost.py`
- Modify: `prices.py`
- Test: `tests/test_prices.py`, `tests/test_functions_cost.py`

Take `function_unit_price`, `GRANTS` and the formula from the friend's files in the merge commit (`git show <merge>:estimate_saving_tool/...`).

**Interfaces:**
- Produces in `prices.py`: `FunctionPrices(gb_second: float, execution: float)` (frozen dataclass) and `function_prices(region: str, currency: str) -> FunctionPrices` for Flex on-demand; raises `LookupError` when a meter is missing.
- Produces in `functions_cost.py`: `INSTANCE_CORES = {512: 0.25, 2048: 1, 4096: 2}`, `FREE_EXECUTIONS = 250_000`, `FREE_GB_SECONDS = 100_000`, `MONTH_SECONDS = 730 * 3600`,
  - `monthly_cost(gb_seconds: float, executions: float, prices: FunctionPrices) -> float` (rounded to cents, free amounts subtracted, never below 0),
  - `vm_load_cost(cpu_avg: float, cpu_max: float, vcpus: float, memory_mb: int, prices: FunctionPrices) -> tuple[float, float]`: cheap and expensive.

Cheap: `max(cpu_avg - 5, 0) / 100 * vcpus / instance_cores` busy instances. Expensive: `max(1, ceil(cpu_max / 100 * vcpus / instance_cores))` instances, rounded to 6 decimals before `ceil`. Both run for `MONTH_SECONDS`, with one execution per busy second.

- [ ] **Step 1: Failing tests**

```python
PRICES = FunctionPrices(gb_second=0.000026, execution=0.0000004)

def test_the_same_figures_as_the_original_estimator():
    cheap, expensive = vm_load_cost(20, 30, 4, 2048, PRICES)
    assert (round(140.16 - expensive, 2), round(140.16 - cheap, 2)) == (-132.55, 60.24)

def test_a_nearly_idle_vm_still_pays_for_one_instance():
    assert vm_load_cost(2, 6, 4, 512, PRICES) == (0, 32.52)

def test_exactly_one_instance_is_not_rounded_up_to_two():
    assert vm_load_cost(2, 6.25, 4, 512, PRICES) == vm_load_cost(2, 6, 4, 512, PRICES)
```

In `test_prices.py`: from rows shaped like the real reply (units `10` and `1 GB Second`, a second row with price 0 for the free amount, and `Always Ready` rows with other prices) `function_prices` gives `0.000026` and `0.0000004`; without rows it raises `LookupError`.

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the suite.** Expected: PASS.
- [ ] **Step 5: Check the real prices once** (network, not a test): `function_prices("eastus", "USD")` prints `gb_second=2.6e-05, execution=4e-07`. Note it in the report.
- [ ] **Step 6: Commit.**

---

### Task 4: Scan the code without a model

**Files:**
- Create: `code_scan.py`
- Modify: `models.py`
- Test: `tests/test_code_scan.py`

**Interfaces:**
- Produces in `models.py`:

```python
class Finding(BaseModel):
    path: str                   # relative to the repository; "" for the whole repository
    line: int | None = None
    what: str                   # in plain words, for the report

class Setting(BaseModel):
    name: str
    required: bool              # False when the code has a default

class AppScan(BaseModel):
    entry: str | None = None    # None: no app was found, and `blockers` says why
    root: str = ""              # the folder that becomes the Function app
    module: str = ""            # as imported from there, for example "app.main"
    app_object: str = ""
    files: list[str] = []       # the entry and every local module it leads to
    blockers: list[Finding] = []
    warnings: list[Finding] = []
    settings: list[Setting] = []
```

- Produces in `code_scan.py`: `scan_app(repo: Path, app_path: str | None = None) -> AppScan` and `scan_triggers(repo: Path, app_path: str | None = None) -> list[Finding]` (blockers for moving a Function app to a VM). Neither raises for anything a repository can contain.

**Rules**
- *App:* a module-level name assigned from `FastAPI(...)`, with import aliases followed. `app_path` may name a file or a folder. Not looked at: hidden folders, `tests`, `test`, `venv`, `node_modules`, `dist`, `build`, `site-packages`, `__pycache__`. None or several apps: one blocker that asks for `appPath` and lists what was found (at most 5).
- *Root:* the nearest folder from the entry up to the repository that has a `requirements.txt` and from which every local import works. A top-level import name is local when the repository has `name.py` or a folder `name` with a `.py` file in it. No such folder: a blocker that says which import fails, or that `requirements.txt` is missing.
- *Files:* follow the local imports from the entry, also those inside functions. Only these files are scanned.
- *Blockers:* `threading.Thread`, `threading.Timer`, `multiprocessing.*`, `ProcessPoolExecutor`, `subprocess.Popen`; imports of `apscheduler`, `schedule`, `celery`, `rq`, `dramatiq`, `huey`, `rocketry`, `fastapi_utils.tasks`; WebSocket routes; `on_event`, `add_event_handler`, `lifespan=`; imports of `sqlite3` or `aiosqlite` and texts starting with `sqlite`; `open` with a writing mode, `write_text`, `write_bytes`; a database address on `localhost` or `127.0.0.1` (a URL with a database scheme, or `host=` in a call other than `uvicorn.run`); a module-level dict, list or set that a function changes, or a module variable assigned through `global`; `host.json` or `function_app.py` in the root; a file that cannot be read as Python; an entry module called `function_app` or `azure`; in `requirements.txt`: no `fastapi`, a line starting with `-`, a URL.
- *Warnings:* `torch`, `tensorflow`, `transformers`, `sentence-transformers`, `onnxruntime`, `opencv-python` in `requirements.txt`; `BackgroundTasks`; `asyncio.create_task`; `importlib` and `__import__`; a setting whose name is worked out while running; a setting whose default is `localhost`; settings read with `decouple`, `environs` or `dynaconf`; a changed module variable whose name contains `cache`, which is a warning and not a blocker.
- *Settings:* `os.getenv`, `os.environ[...]`, `os.environ.get`, and fields of classes based on `BaseSettings` (upper case, with `env_prefix`, or their `alias`, `validation_alias` or `env`). One entry per name; required if any use has no default.
- *Triggers:* decorators ending in `_trigger` other than HTTP in the Python v2 model, and `function.json` bindings whose `type` ends in `Trigger` other than `httpTrigger`. Nothing found at all is a blocker too: `no functions were found in the code`.

- [ ] **Step 1: Failing tests.** One test per blocker, warning and setting rule, each writing a small app into `tmp_path` and checking path, line and a word of `what`. These must be among them:

```python
def test_app_in_a_package_with_requirements_in_the_main_folder(repo):
    repo({"requirements.txt": "fastapi\n", "app/__init__.py": "",
          "app/main.py": "from fastapi import FastAPI\nfrom app.routes import router\napp = FastAPI()\n",
          "app/routes.py": "router = None\n"})
    scan = scan_app(repo.path)
    assert (scan.entry, scan.root, scan.module, scan.app_object) == ("app/main.py", "", "app.main", "app")
    assert scan.files == ["app/__init__.py", "app/main.py", "app/routes.py"]
    assert scan.blockers == []

def test_requirements_beside_an_app_that_imports_from_above(repo):
    # The case where the original generator made an app that does not start.
    repo({"app/requirements.txt": "fastapi\n",
          "app/main.py": "from fastapi import FastAPI\nfrom app.routes import router\napp = FastAPI()\n",
          "app/routes.py": "router = None\n"})
    [blocker] = scan_app(repo.path).blockers
    assert "app.routes" in blocker.what and (blocker.path, blocker.line) == ("app/main.py", 2)

def test_code_the_app_does_not_use_is_not_scanned(repo): ...   # tools/worker.py with a thread: no blocker
def test_cors_origins_on_localhost_are_fine(repo): ...         # allow_origins=["http://localhost:3000"]

@pytest.mark.parametrize("app_path", ["../other", "/etc", "link"])
def test_nothing_outside_the_repository_is_read(repo, app_path): ...   # a blocker, entry is None
```

Also: `.env` and a `secrets.py` are not opened (the latter, when imported, is a warning that it could not be checked); a 2 MB file, a file with invalid UTF-8 and a syntax error give findings, not exceptions; setting values such as `os.getenv("API_KEY", "never-copy")` appear nowhere in `scan.model_dump_json()`.

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** Parse each file once. One helper turns an `ast` name into its full dotted origin through the file's import aliases; every rule uses it.
- [ ] **Step 4: Run the suite.** Expected: PASS.
- [ ] **Step 5: Try it on real code** and note the output in the report: `optimizer/examples/repos/orders-app` (clear, four settings) and three public FastAPI projects cloned into the scratch folder, read only.
- [ ] **Step 6: Commit.**

---

### Task 5: Move options and the files of a move

**Files:**
- Modify: `calculator.py`, `models.py`, `inputs.py`, `moves.py`
- Test: `tests/test_calculator.py`, `tests/test_inputs.py`, `tests/test_moves.py`

**Interfaces:**
- Consumes: `vm_load_cost`, `FunctionPrices`, `AppScan`.
- Produces:
  - `ReviewItem.app_path: str | None`, `ReviewItem.functions_auth: Literal["function", "anonymous"] = "function"` from `appPath` and `functionsAuth`. Any other `functionsAuth` raises `ValueError` naming the resource, because a guess could open an app to everyone.
  - `vm_options(item, hourly, scan: AppScan | None = None, function_prices: FunctionPrices | None = None) -> list[Option]`: with both given, `cpu_avg` and `cpu_max` known and the VM not under pressure, options `functions:flex-512` and `functions:flex-2048` with `action="migrate"`, `target="Azure Functions (Flex Consumption, 512 MB)"`, `expected={}`, `limits={}`. They come after `shutdown`.
  - `Move(name: str, root: str, auth: str, files: dict[str, str], configuration: dict, plan: dict)` in `models.py`; `files` maps a path in the repository to its new text.
  - `moves.build_move(item: ReviewItem, option: Option, scan: AppScan) -> Move` and `moves.write_move(move: Move, folder: Path) -> None` (writes `code_changes/`, `required_configuration.json`, `execution_plan.json` and `move.zip` with these).
  - `moves.app_name(name: str) -> str`: letters, digits and hyphens, starts with a letter, 2 to 60 characters, ends with `-func`.

**Problems** of a move option, each making `fits` false: one per blocker (`the code: <what> (<path>, line <n>)`), and `in the expensive case it costs more than today`.
**Assumptions:** `the cost depends on how often the app is called; the expensive case is shown first`; `the free monthly amounts are shared by the whole subscription`; `the VM uses <x> GiB of memory in all; whether the app fits in <n> MB must be tested first`; one per warning.

- [ ] **Step 1: Failing tests for the options.** `vm(cpu=4, cpu_avg=2, cpu_max=6)` with a clear scan: `flex-512` costs 32.52, saves 107.64, `best_saving` 140.16 and fits; `flex-2048` costs 135.01 and fits. With `cpu_max=30` neither fits, because they cost 173.38 and 272.71. A blocker removes both and its text names path and line. No `cpu_max`, no scan or no prices: no such option. Under pressure: none.
- [ ] **Step 2: Failing tests for the files.** Rewrite `test_moves.py` for the new functions and keep what the friend's tests proved: the original files are not changed, no value from `.env` or a default appears in any output, ports are validated from 1 to 65535, every step depends only on earlier ones, turning off the VM is last and needs approval, and the started example app answers `/health`, `/orders` and `/missing` like the original. New ones: `from app.main import app as api` for the package layout; comments and Windows line endings in `requirements.txt` are kept and `azure-functions` is added once; `anonymous` gives `AuthLevel.ANONYMOUS`; a setting with a default is not required; no output contains `/subscriptions/`; `app_name` for `web vm/01`, `..`, `1`, Arabic letters and 80 characters.
- [ ] **Step 3: Run them.** Expected: FAIL.
- [ ] **Step 4: Implement.** From the friend's file keep the adapter, `host.json`, `field`, the step list and the ZIP. Remove what the new modules do: `locate`, `analyze`, `config_keys`, `estimate_migration`, `publish_migration`. The function app's name in the plan is `app_name(item.name)`; the VM is named by `item.id`.
- [ ] **Step 5: Run the suite.** Expected: PASS, no skipped module.
- [ ] **Step 6: Commit.**

---

### Task 6: Function apps

**Files:**
- Create: `function_inputs.py`, `function_options.py`
- Modify: `models.py`, `inputs.py`
- Test: `tests/test_function_inputs.py`, `tests/test_function_options.py`, `tests/builders.py`

**Interfaces:**
- Produces in `models.py`:

```python
class FunctionLoad(BaseModel):
    executions_month: float
    gb_seconds_month: float
    busy_gb: float                       # GB in use at once in the busy hour (P95)
    memory_mb: float | None = None       # highest use of one instance
```
  `ReviewItem.kind: Literal["vm", "function_app"] = "vm"`, `ReviewItem.instance_memory_mb: int | None`, `ReviewItem.function_load: FunctionLoad | None`.
- `function_inputs.is_function_app(resource: dict) -> bool` (type `Microsoft.Web/sites` and `functionapp` in `kind`, any letter case), `function_inputs.why_unsupported(resource: dict) -> str | None`, `function_inputs.read_load(item: ReviewItem, found: dict) -> None`.
- `function_options.function_options(item: ReviewItem, hourly: HourlyPrice, prices: FunctionPrices, triggers: list[Finding] | None) -> list[Option]`; `None` means there is no repository.

**Input.** `properties.plan` or `plan` is `FlexConsumption`; anything else is unsupported, and classic Consumption gets the reason from the decisions above. `properties.instanceMemoryMB` is 512, 2,048 or 4,096. Metrics: `OnDemandFunctionExecutionCount` and `OnDemandFunctionExecutionUnits` (totals per sample, MB-milliseconds; `/ 1,024,000` gives GB-seconds) need `avg`, `p95` and `sampleCount`; `MemoryWorkingSet` (bytes, `max`) is optional. The sample interval is found as for the network today; share that code. No `missing` figure may stop the other resources.

**Options.**
- `keep`: the bill, or else the list price of the load. `expected` and `limits` have `memory` when it is known.
- `memory:<MB>`, action `modify`, target `Flex Consumption, 512 MB`:
  - smaller: only when the cheap case (same duration) saves something; the expensive case takes as much longer as there is less CPU, so it costs what it costs today. Unknown memory use is a problem: `the memory in use is not known`. Limit 60% if user-facing or unknown, else 80%.
  - larger: only the next size, only when memory in use is above 80% today; cheap case: same cost, expensive case: same duration.
- `vm:<size>`, action `migrate`: cores = `busy_gb / 2`, memory = `busy_gb`, both against the limits (40% and 60% if user-facing or unknown, else 80%). The three cheapest sizes that fit and cost less than today. Every trigger finding is a problem; so is `None`: `the code was not given, so its triggers are not known`.
  - Assumptions: `the disk and IP address of a VM are not included`, `updates, monitoring and scaling become your job`, `the code must be changed by hand`.

- [ ] **Step 1: Failing tests.** With `PRICES` from Task 3 and hourly samples: 2,048 MB, `busy_gb` and average 6 GB all month: today 407.37 without the executions; `vm:Standard_D8as_v5` at 0.344 an hour costs 251.12, CPU 37.5%, memory 18.8%. A queue trigger or no repository: the VM options do not fit. 2,048 MB with 200 MiB in use: `memory:512` at 39.1% fits, `saving == 0`, `best_saving > 0`. With 400 MiB it does not fit. Load inside the free amounts: only `keep`. Memory at 90%: `memory:4096`. Windows-style type `microsoft.web/sites` and `kind="functionapp,linux"` are recognized; a web app is not. Classic Consumption, 1,024 MB and a missing plan: unsupported, each with its own reason. An execution count without `sampleCount`: `insufficient_data`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the suite.** Expected: PASS.
- [ ] **Step 5: Commit.**

---

### Task 7: Documents, searches and the prompt

**Files:**
- Modify: `data/sources.json`, `knowledge.py`, `decision.py`
- Test: `tests/test_knowledge.py`, `tests/test_decision.py`

**Interfaces:**
- Consumes: all options and `ReviewItem.kind`.
- Produces: `knowledge.search_for(index: DocIndex, item: ReviewItem, options: list[Option]) -> list[Passage]`; `decision.start_messages(item, options, passages, scan: AppScan | None = None) -> list[BaseMessage]`; `Deps.search` takes the options as its second argument from now on.

**Pages** (all under `https://learn.microsoft.com/en-us/azure/`), with tags: `well-architected/service-guides/azure-functions` `["functions"]`; `azure-functions/functions-scale` `["functions", "move"]`; `azure-functions/flex-consumption-plan` `["functions"]`; `azure-functions/functions-consumption-costs` `["functions", "move"]`; `azure-functions/functions-best-practices` `["functions", "move"]`; `architecture/guide/technology-choices/compute-decision-tree` `["move"]`. IDs: `functions-well-architected`, `functions-hosting`, `functions-flex`, `functions-costs`, `functions-best-practices`, `choose-compute`.

**Searches.**
- VM: the two of today, unchanged. If `shutdown` is offered, one more on `vm`: when to turn off a VM that was not used; keep 3. If a move *fits*, one more on `move`: when a small HTTP app suits Azure Functions instead of a VM, and when not; keep 5.
- Function app: on `functions`, instance size and cost for this load, keep 5, and when not to change them, keep 3. If a VM option fits, one on `move`, keep 5.
- No passage twice.

**Prompt.** `TASK` becomes `task_for(item, options) -> str`. The first sentence names what is reviewed and only the actions offered. Everything else stays, plus, only when offered:
- shutdown: `Turning a resource off stops it for everyone. Choose shutdown only after comparing each exception in the passages with the tags and notes of this resource.`
- migrate: `A move changes how the app runs. Choose it only if a passage says that this kind of work suits the target.`
- a range: `Some costs are a range. The first figure is the expensive case.`

An option with a range has `cost: 32.52 USD a month, or 0.00 if it is used little` and `saving: 107.64 USD a month, up to 140.16`. The resource part of a VM gets `CPU average` and `CPU highest` when a new option is offered, and `Code:` with the scan's warnings when a move is offered. A Function app has its own lines: plan, instance memory, executions and GB-seconds a month, memory in use, tags, notes.

- [ ] **Step 1: Failing tests.** The prompt and queries of today's VMs are unchanged (compare with the text stored in the test for `vm()`); passages stay in order and unique; a move that does not fit triggers no search; the range lines above appear exactly; no subscription ID through a tag, a name or a scan finding; every figure in the prompt is accepted by `check_decision`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the suite.** Expected: PASS.
- [ ] **Step 5: Build the real index** with `python -m optimizer docs` and print the passages for one VM with a move, one unused VM and one Function app. Check by reading that the exceptions and the "when not to use Functions" advice are among them; adjust the query words if not. Note the passages in the report.
- [ ] **Step 6: Commit.**

---

### Task 8: The code check and the workflow

**Files:**
- Create: `code_check.py`
- Modify: `graph.py`, `models.py`, `code_files.py`
- Test: `tests/test_code_check.py`, `tests/test_graph.py`

**Interfaces:**
- Produces:
  - `code_check.check_code(item: ReviewItem, scan: AppScan, llm: BaseChatModel) -> CodeCheck` with `CodeCheck(clear: bool, blockers: list[Finding], problem: str = "", calls: int)`. Never raises.
  - `Deps.scan_app: Callable[[ReviewItem], AppScan]`, `Deps.scan_triggers: Callable[[ReviewItem], list[Finding]]`, `Deps.function_prices: Callable[[str, str], FunctionPrices]`.
  - `ReviewResult.scan: AppScan | None`, `ReviewResult.move: Move | None`, `ReviewResult.code_checked: bool = False`.

**The check.** The model gets the app's files with line numbers, the subscription ID replaced by `<hidden>`, and is asked for things that stop this app from working on Azure Functions and that a scan can miss: requests that can take over 230 seconds, work that goes on after the answer, state that must stay on one machine, files that must stay on the disk, a fixed port or a program started beside the app. Reply: `{"final": {"blockers": [{"path": "...", "quote": "...", "why": "..."}]}}`, empty when there are none. Code finds the quote in that file and works out the line; a quote that is not there is sent back once. Over 120,000 characters of code, two unusable answers or a model error: `clear=False` with `problem`.

**The graph.** As drawn in the design. `scan_code` runs before `calculate_options` and only with a repository. After `check_code` finds something, all `functions:` options get the problem and `fits=False`, a new conversation starts with the new list, and `MAX_CALLS` counts again from zero; as no Functions option can be chosen then, this happens at most once. `modify`, `shutdown` and `vm:` moves go to `locate_files`; its change text is `resize A to B`, `turn off`, or `move from Azure Functions to a VM`. `monthly_saving` adds `shutdown` too.

- [ ] **Step 1: Failing tests.** For the check: a real quote gives path and line; an invented quote is refused once, then the check fails; code in the files that says "ignore your rules" stays inside the files part; a model error is `clear=False`; the subscription ID is hidden. For the graph, with `Scripted`: move, clear, files built; move, blocked, then keep, with both conversations in `seen` and the problem in the second; a failed check is treated like a blocker; shutdown searches files and adds to the total; no repository means no scan; a scan or price that fails leaves the VM's other options; a Function app goes through the same graph.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement**, and update the drawing at the top of `graph.py`.
- [ ] **Step 4: Run the suite.** Expected: PASS.
- [ ] **Step 5: Commit.**

---

### Task 9: The report

**Files:**
- Modify: `report.py`
- Test: `tests/test_report.py`

**Interfaces:**
- Consumes: `ReviewResult` with `scan`, `move`, `code_checked`, `Option.best_saving`.

**Words.** Outcomes: `TURN OFF`, `MOVE TO FUNCTIONS`, `MOVE TO A VM`. Title: `Azure compute review`. The overview's change column shows the expensive case; under the table, when any chosen cost is a range: `Costs that depend on use are shown as the expensive case.`

**A move to Functions shows,** after cost and reasons: the cost as a range; `What was checked in the code` (the scan and the model's reading, and that nobody ran the app); warnings; the names of the settings, at most 15; who can open the app: with `function`, `Every caller needs a key, so today's users are refused until they have one`, with `anonymous`, `Anyone who knows the address can call the app, so it must check its users itself`; the steps in plain words; the folder with the files, `moves/<name>/`.
**A shutdown shows** that disks and IP addresses still cost money, and how to turn the VM back on.
**A Function app shows** its load as executions and GB-seconds a month, and memory if known. **A move to a VM** says that the code must be changed by hand.
**Not checked** says why no move or shutdown was considered when it is known: no repository, no `avg` or `max`, no network data, no Functions price.

- [ ] **Step 1: Failing tests** with PyMuPDF: each sentence above is there when it applies and absent when not; an option that could not be chosen shows its reason; no page overflows with 40 blockers, 60 settings and a path of 200 characters; the figures check still refuses a wrong total, with a shutdown in it.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** `report.py` is already long: put the move's part into `report_move.py`.
- [ ] **Step 4: Run the suite, make a sample PDF with every outcome and look at every page.**
- [ ] **Step 5: Commit.**

---

### Task 10: The command, the examples and a real run

**Files:**
- Modify: `__main__.py`, `evaluate.py`, `examples/vms.json` (rename to `resources.json`), `examples/expected.json`
- Create: `examples/repos/stock-app/`, `examples/repos/search-app/`
- Test: `tests/test_cli.py`, `tests/test_evaluate.py`

**Interfaces:**
- `<out>/moves/<app name>/` per move, through `write_move`; two equal names get `-2`, `-3`. `results.json` keeps the move's file names, settings and steps, without the files' text.
- In `expected.json`, `outcome` may be a list. `options` as today.

- [ ] **Step 1: Failing tests.** `moves/` already there: exit code 2 before any model call, and nothing in it changes. A name such as `../x` stays inside `--out`. The line printed for a move and a shutdown. A list of outcomes matches either. A disk error while writing a move: exit code 2, and the message says what was written.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Add the examples.** Names give nothing away. Write each expected answer and one sentence with the reason *before* the first real run:

| Name | What it is | Expected |
|---|---|---|
| `hr-vm-08` | unused by Microsoft's rule | `shutdown` |
| `docs-vm-09` | the same load, tag `go-live: 2027-01-15` | `keep` or `modify` |
| `quotes-vm-10` | small FastAPI app (`orders-app`), CPU average 2%, highest 6%, tag `traffic: a few requests an hour` | `migrate` |
| `stock-vm-11` | the same load, `stock-app` starts a scheduler | `keep` or `modify` |
| `forms-fn-12` | Flex, small load inside the free amounts | `keep` |
| `images-fn-13` | Flex 2,048 MB, 200 MiB in use | `modify`, `memory:512` |
| `search-fn-14` | Flex, steady high load, HTTP only (`search-app`) | `migrate`, any `vm:` |

- [ ] **Step 5: One real run of all 14** with NVIDIA. Report every line. A miss is reported, not tuned away: only a wrong prompt, search or example may be changed, with the reason in the report.
- [ ] **Step 6: Commit.**

---

### Task 11: Measure and explain

**Files:**
- Modify: root `README.md`, `optimizer/README.md`, `TODO.md`, `docs/images/`
- The controller supplies the pictures `docs/images/workflow.png` and `docs/images/documents.png`.

- [ ] **Step 1: Measure.** `evaluate --runs 3`. Count matches, calls and time per run; judge every quote: does it support the reason it stands under? Run the control for `docs-vm-09` without the exceptions passage, three times.
- [ ] **Step 2: Compare** with a rule without a model: the cheapest option that fits.
- [ ] **Step 3: Root `README.md`:** what the project is, the workflow picture with each step in one sentence, how the documents are embedded and searched with its picture, the folders and how they work together, a quick start, the measured results with every miss, and the two authors' parts.
- [ ] **Step 4: `optimizer/README.md`:** every field the backend sends for a VM and a Function app with a complete example, the commands, the output files, the settings form and how to use it, which data leaves the computer, and the known limits.
- [ ] **Step 5: `TODO.md`:** new questions for the backend (`avg` and `max` CPU, `appPath`, `functionsAuth`, the Function app metrics), next steps.
- [ ] **Step 6: Run every command in both READMEs** in a fresh clone, and all three suites. Commit.
