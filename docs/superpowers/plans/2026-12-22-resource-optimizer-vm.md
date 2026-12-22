# Resource Optimizer, Step 1: Virtual Machines Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One command takes the backend's JSON for a list of VMs and writes a PDF and a JSON file saying keep, resize or "not enough data" for each, with checked quotes from Azure documents and the related code files.

**Architecture:** A new uv project, `optimizer/`, runs one LangGraph graph per resource: check data, calculate options, search documents, decide, check the decision, locate files. `Mini-RAG` gains a document index; `resource_locator` is used as a library. Code owns every figure; the model only chooses an option and explains it with quotes.

**Tech Stack:** Python 3.11+, uv, LangGraph 1.x, Pydantic 2, requests, ReportLab, Mini-RAG (local Qdrant, ONNX), pytest, PyMuPDF (tests only).

**Spec:** `docs/superpowers/specs/2026-12-22-resource-optimizer-design.md`. This plan covers step 1 of its build order. Steps 2 and 3 get their own plans after the measurement in Task 11.

## Global Constraints

- Branch `feature/resource-optimizer`. Never push or merge without the owner's yes.
- `resource_locator/anchor-only` is staged by accident. Never commit it: always commit by path (`git commit -m "..." -- <paths>`).
- Automatic tests use no network, no API key and no real models. Real runs are separate commands.
- Existing suites stay green: `resource_locator` 210 passed, `Mini-RAG` 55 passed (plus new tests).
- At least 7 days of data. Required for a VM: CPU p95 and memory.
- Limits after a change: 40% CPU and network, 60% memory if user-facing or unknown; 80% for all if not user-facing. A dimension that does not shrink only has to stay at 80% or lower.
- Find 15 passages, keep the best 8. At most 2 retries after an invalid answer.
- The subscription ID and `azureResourceId` never reach the model.
- Figures in the report come from the calculator, never from the model.
- Commit messages end with `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`.

## Review Focus

1. The same resource ID in different letter case in `resources`, `metrics` and `costs`: it must still match. (Task 3)
2. A resource this version cannot handle (Function app, unknown VM size, `deletedAt` set) among good ones: it is reported as such, and the others finish. (Tasks 3, 8)
3. A bill of 0, or none, and an idle VM at 0% CPU: no crash, and the list price is used and labelled. (Task 4)
4. `repoPath` that is missing or not a folder: the decision stands and the report says why there are no files. (Task 8)
5. Names or model text with `<`, `&`, `≤`, `→` or Arabic letters: the PDF is still produced. (Task 9)

## File Structure

```
optimizer/
  pyproject.toml            uv project; local packages ../resource_locator and ../Mini-RAG
  README.md
  src/optimizer/
    __main__.py             command: docs, run, evaluate
    models.py               shared data types
    prices.py               live Azure prices (from the friend's tool)
    sizes.py, data/vm_sizes.json
    inputs.py               backend JSON -> ReviewItem, data check
    calculator.py           ReviewItem -> options
    knowledge.py, data/sources.json   download pages, build and search the index
    decision.py             prompt, reply parsing, decision checks
    code_files.py           wrapper around the locator
    graph.py                the LangGraph workflow and the loop over resources
    report.py               PDF and JSON (PDF style from the friend's tool)
    evaluate.py             runs the example set and counts matches
  examples/                 vms.json, expected.json, repos/web-app/
  tests/
Mini-RAG/src/mini_rag/doc_index/   markdown splitting and the document index
resource_locator/ai_service/llm.py model setup, moved out of scripts/demo.py
```

---

### Task 1: Project, friend's branch, live prices

**Files:**
- Merge: branch `Lnagraph` (merges without conflicts)
- Create: `optimizer/pyproject.toml`, `optimizer/src/optimizer/__init__.py`
- Move: `estimate_saving_tool/estimate_saving_tool.py` to `optimizer/src/optimizer/prices.py`; `pdf_generator_tool/generate_report.py` to `optimizer/src/optimizer/report.py`
- Delete: the rest of `estimate_saving_tool/`, `pdf_generator_tool/`, `output/`, `workflow.py`, `test_workflow.py`, `resize_guidance.md`, root `requirements.txt`. The CPU-to-Functions estimate stays in git history for step 3.
- Test: `optimizer/tests/test_prices.py`

**Interfaces:**
- Produces: `prices.query_prices(odata_filter: str, currency: str) -> tuple`, `prices.vm_hourly(size: str, region: str, windows: bool, currency: str) -> float` (raises `LookupError` when there is no price). `prices.HOURS_PER_MONTH = 730`.

- [ ] **Step 1: Merge and restore the root README**

```bash
git merge --no-ff Lnagraph -m "merge: Azure cost tools and LangGraph workflow (Lnagraph)"
git checkout HEAD~1 -- README.md
```

`git log --format=%an` must still show omartarek2423. If `anchor-only` blocks the merge, run `git restore --staged resource_locator/anchor-only` first and leave the file on disk.

- [ ] **Step 2: Create the project.** Name `resource-optimizer`, `requires-python = ">=3.11"`, build backend `uv_build`, module `optimizer` under `src`. Dependencies: `langgraph>=1,<2`, `langchain-core`, `pydantic>=2.14`, `requests`, `reportlab`, `ai-service-locator`, `mini-rag`. `[tool.uv.sources]` points the last two at `../resource_locator` and `../Mini-RAG`, both editable. Extras: `nvidia` (`langchain-nvidia-ai-endpoints`), `groq` (`langchain-groq`), `ollama` (`langchain-ollama`). Dev group: `pytest`, `pymupdf`. Then `git mv` and delete as listed above.

- [ ] **Step 3: Write the failing tests** (patch `optimizer.prices.requests.get`; clear the cache in a fixture)

```python
def test_vm_hourly_ignores_windows_spot_and_low_priority(fake_api):
    fake_api([item(0.192), item(0.40, product="Virtual Machines Dsv5 Series Windows"),
              item(0.02, sku="D4s v5 Spot"), item(0.03, sku="D4s v5 Low Priority")])
    assert vm_hourly("Standard_D4s_v5", "eastus", False, "USD") == 0.192

def test_follows_next_page(fake_api): ...        # two pages, 1 item each -> len(query_prices(...)) == 2
def test_waits_and_retries_on_429(fake_api): ... # 429 with Retry-After: 0, then 200 -> result, 2 calls
def test_no_price_raises_lookup_error(fake_api):
    fake_api([])
    with pytest.raises(LookupError, match="Standard_X"):
        vm_hourly("Standard_X", "eastus", False, "USD")
```

- [ ] **Step 4: Run** `cd optimizer && uv sync && uv run pytest -q`. Expected: FAIL (old module contents).
- [ ] **Step 5: Trim `prices.py`** to `API`, `query_prices`, `vm_hourly` and `HOURS_PER_MONTH`, with no LangChain import. Leave `report.py` as moved; Task 9 rewrites it.
- [ ] **Step 6: Run** `uv run pytest -q`. Expected: 4 passed.
- [ ] **Step 7: Commit** `optimizer`, `README.md` and the deleted paths: `feat(optimizer): start the project from the cost tools`.

---

### Task 2: Share the model setup

**Files:**
- Create: `resource_locator/ai_service/llm.py`
- Modify: `resource_locator/scripts/demo.py`
- Test: `resource_locator/tests/test_llm.py`

**Interfaces:**
- Produces: `ai_service.llm.make_llm(kind: str, model: str | None = None) -> BaseChatModel`, `load_dotenv(path: Path) -> None`, `ENV_FILE: Path` (`resource_locator/.env`), `KINDS = ("fake", "groq", "nvidia", "ollama")`.

- [ ] **Step 1: Failing tests**

```python
def test_missing_key_names_the_env_file(monkeypatch):
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    with pytest.raises(SystemExit, match="NVIDIA_API_KEY"):
        make_llm("nvidia")

def test_real_environment_wins_over_env_file(tmp_path, monkeypatch):
    monkeypatch.setenv("SOME_KEY", "real"); (tmp_path / ".env").write_text("SOME_KEY=file\n")
    load_dotenv(tmp_path / ".env")
    assert os.environ["SOME_KEY"] == "real"
```

- [ ] **Step 2: Run** `cd resource_locator && uv run pytest tests/test_llm.py -q`. Expected: FAIL, no module `ai_service.llm`.
- [ ] **Step 3: Move** `make_llm` and `load_dotenv` unchanged. `demo.py` imports both, so `ask.py` and `index_repo.py` keep working through `from demo import ...`.
- [ ] **Step 4: Run** `uv run pytest -q` (212 passed) and `uv run python scripts/demo.py` (prints a result as before).
- [ ] **Step 5: Commit** `refactor(locator): make the model setup importable`.

---

### Task 3: Read the backend's data and check it

**Files:**
- Create: `optimizer/src/optimizer/models.py`, `sizes.py`, `data/vm_sizes.json`, `inputs.py`
- Test: `optimizer/tests/test_inputs.py`, `tests/builders.py` (`vm_payload(**changes) -> dict`: one valid D4s_v5 VM with 7 days of data, CPU p95 18, lowest available memory 74%, bill 140.16)

**Interfaces:**
- Produces:

```python
# models.py
class VmLoad(BaseModel):
    cpu_p95: float
    memory_p99: float                      # percent used
    network_p95_mbps: float | None = None

class ReviewItem(BaseModel):
    id: str; name: str; type: str; region: str
    azure_resource_id: str
    vm_size: str | None = None
    windows: bool = False
    user_facing: bool | None = None        # None: unknown, treated as True
    repo_path: Path | None = None
    monthly_cost: float | None = None      # None: no usable bill
    currency: str = "USD"
    hours_of_data: float = 0
    load: VmLoad | None = None
    missing: list[str] = []                # why the data is not enough
    unsupported: str | None = None         # why this version cannot review it
    notes: list[str] = []
    raw: dict = {}

# sizes.py
@dataclass(frozen=True)
class VmSize:
    name: str; vcpus: int; memory_gib: int; network_mbps: int; temp_disk: bool
def vm_sizes() -> dict[str, VmSize]

# inputs.py
def load_request(path: Path) -> list[ReviewItem]     # ValueError for a file that is not usable
```

**Rules the tests pin:**
- Size table (vCPU, GiB, Mbps, temp disk), from Microsoft's size pages on 2026-12-22:

| Family | 2 | 4 | 8 | 16 | Temp disk |
|---|---|---|---|---|---|
| `Standard_D{n}s_v5` | 8, 12500 | 16, 12500 | 32, 12500 | 64, 12500 | no |
| `Standard_D{n}as_v5` | 8, 12500 | 16, 12500 | 32, 12500 | 64, 12500 | no |
| `Standard_E{n}s_v5` | 16, 12500 | 32, 12500 | 64, 12500 | 128, 12500 | no |
| `Standard_F{n}s_v2` | 4, 5000 | 8, 10000 | 16, 12500 | 32, 12500 | yes |

- Metric names: `Percentage CPU` (`p95`); `Available Memory Percentage` or `Available Memory Bytes` (used = 100 − `p1`, or − `min` when there is no `p1`); `Network Out Total` (`p95` bytes per sample; Mbps = bytes × 8 / 1e6 / seconds per sample, where seconds per sample = window ÷ `sampleCount`). Ignore metrics with `available: false`.
- Enough data: window of at least 167 hours and at least 84 samples. With several windows for one resource, use the longest.
- `monthlyCost` missing or 0 gives `monthly_cost=None`. A negative cost, mixed currencies, a duplicate resource ID, or no `resources` list raises `ValueError` naming the problem.
- OS from `properties.storageProfile.osDisk.osType` or `properties.osType`; missing means Linux plus a note. A Windows VM whose `licenseType` starts with `Windows_` is priced as Linux.
- `repoPath` is relative to the input file's folder unless absolute.
- `unsupported` is set for a type other than `Microsoft.Compute/virtualMachines`, a size not in the table, `deletedAt` set, or `vmSize` disagreeing with `properties.hardwareProfile.vmSize`.

- [ ] **Step 1: Failing tests**

```python
def test_reads_a_vm(write):
    [vm] = load_request(write(vm_payload()))
    assert (vm.load.cpu_p95, vm.load.memory_p99, vm.monthly_cost) == (18, 26, 140.16)
    assert vm.missing == [] and vm.unsupported is None

def test_ids_match_in_any_letter_case(write): ...   # upper-case ID in metrics, lower-case in costs -> same result
def test_three_hours_is_not_enough(write):          # 3 h window, 3 samples
    assert "3 hours of data, at least 7 days needed" in vm.missing[0]
def test_no_memory_metric_is_missing_data(write):   # "no memory data" in vm.missing
def test_free_bytes_are_converted(write):           # min 4 GiB free of 16 GiB -> memory_p99 == 75
def test_network_rate(write):                       # p95 7_500_000_000 bytes per 3600 s sample -> 16.7 Mbps (round 1)
def test_zero_bill_means_no_bill(write): ...
@pytest.mark.parametrize("change, words", [
    ({"type": "Microsoft.Web/sites"}, "virtual machines only"),
    ({"vmSize": "Standard_D2s_v3"}, "Standard_D2s_v3"),
    ({"deletedAt": "2026-12-01T00:00:00Z"}, "deleted")])
def test_unsupported_is_reported_not_raised(write, change, words): ...
def test_bad_files_are_named(write): ...            # duplicate ID, negative cost, mixed currency -> ValueError
```

- [ ] **Step 2: Run** `uv run pytest tests/test_inputs.py -q`. Expected: FAIL, no module.
- [ ] **Step 3: Implement** the three modules.
- [ ] **Step 4: Run.** Expected: all pass.
- [ ] **Step 5: Commit** `feat(optimizer): read and check the backend's data`.

---

### Task 4: Calculate the options

**Files:**
- Modify: `optimizer/src/optimizer/models.py`
- Create: `optimizer/src/optimizer/calculator.py`
- Test: `optimizer/tests/test_calculator.py`

**Interfaces:**
- Consumes: `ReviewItem`, `vm_sizes()`, `HOURS_PER_MONTH`.
- Produces:

```python
Action = Literal["keep", "modify", "migrate"]
class Option(BaseModel):
    id: str                       # "keep" or "resize:<size>"
    action: Action
    target: str                   # VM size
    vcpus: int; memory_gib: int
    monthly_cost: float
    saving: float                 # negative when it costs more
    expected: dict[str, float]    # keys "cpu", "memory", "network" (only if known), percent
    limits: dict[str, float]      # same keys
    fits: bool
    problems: list[str] = []
    assumptions: list[str] = []

HourlyPrice = Callable[[str, str, bool, str], float]   # size, region, windows, currency
def under_pressure(load: VmLoad) -> bool               # CPU or memory above 80
def vm_options(item: ReviewItem, hourly: HourlyPrice) -> list[Option]
```

**Rules:**
- `keep` is first and always fits. Under pressure, its `problems` names the metric above 80%.
- Candidates are the other sizes in the table with ¼, ½ or 1 times the current vCPUs that cost less. Under pressure: 1 or 2 times the vCPUs, at any price, only if they fit.
- Expected load = current load × current capacity ÷ new capacity, rounded to 1 decimal. Limits follow the Global Constraints, per dimension.
- Cost = bill × new hourly ÷ current hourly. With no bill, hourly × 730 plus the assumption `list price for 730 hours, not your bill`. Round to 2 decimals.
- Windows: skip sizes whose `temp_disk` differs. Linux: keep them with an assumption that says so.
- A candidate with no price is skipped. The current size with no price raises `LookupError`.
- Order after `keep`: fitting first, then by cost. At most 6 besides `keep`.

- [ ] **Step 1: Failing tests** (hourly prices: D4s_v5 .192, D2s_v5 .096, D8s_v5 .384, D4as .172, D2as .086, E2s .126, E4s .252, F2s .0846, F4s .169)

```python
def test_shrink_options_for_a_quiet_vm():        # D4s_v5, CPU 18, memory 26, bill 140.16
    options = vm_options(vm(), hourly)
    assert [o.target for o in options] == ["Standard_D4s_v5", "Standard_D2as_v5", "Standard_D2s_v5",
        "Standard_E2s_v5", "Standard_F4s_v2", "Standard_D4as_v5", "Standard_F2s_v2"]
    d2s = by_id(options, "resize:Standard_D2s_v5")
    assert (d2s.monthly_cost, d2s.saving) == (70.08, 70.08)
    assert d2s.expected == {"cpu": 36.0, "memory": 52.0} and d2s.limits == {"cpu": 40, "memory": 60}
    f2s = by_id(options, "resize:Standard_F2s_v2")
    assert not f2s.fits and "memory 104.0%" in f2s.problems[0]

def test_limits_are_looser_when_not_user_facing(): ...       # CPU 35: D2s_v5 (70%) fits only with user_facing=False
def test_same_capacity_is_not_held_to_the_strict_limit(): ...# CPU 55, memory 40: D4as_v5 fits, D2s_v5 does not
def test_pressure_offers_larger_sizes_that_cost_more():      # D2s_v5, CPU 85, memory 70, bill 70.08
    assert by_id(options, "resize:Standard_D4s_v5").saving == -70.08
    assert all(o.fits for o in options) and options[0].problems
def test_windows_never_crosses_the_temp_disk_line(): ...     # no F sizes for a Windows D4s_v5
def test_no_bill_uses_the_list_price(): ...                  # keep.monthly_cost == 140.16, assumption present
def test_idle_vm(): ...                                      # CPU 0 -> expected cpu 0.0, no error
def test_unpriced_candidate_is_skipped(): ...
```

- [ ] **Step 2: Run.** Expected: FAIL. **Step 3: Implement. Step 4: Run.** Expected: all pass.
- [ ] **Step 5: Commit** `feat(optimizer): calculate resize options`.

---

### Task 5: Document index in Mini-RAG

**Files:**
- Create: `Mini-RAG/src/mini_rag/doc_index/__init__.py`, `markdown.py`, `index.py`
- Modify: `Mini-RAG/README.md` (short usage section)
- Test: `Mini-RAG/tests/test_doc_index.py`

**Interfaces:**
- Consumes: `hybrid_rank`, `QdrantDBProvider`, `Bm25Provider`, and the embedder and reranker loading in `RepoIndex.default`.
- Produces:

```python
@dataclass(frozen=True)
class MdChunk:  heading: str; text: str          # heading: "Cost Optimization > Configuration recommendations"
def chunk_markdown(text: str, max_chars: int = 1500) -> list[MdChunk]

@dataclass(frozen=True)
class Doc:      id: str; title: str; url: str; updated: str; tags: tuple[str, ...]; text: str
@dataclass(frozen=True)
class Passage:  id: str; doc_id: str; title: str; url: str; updated: str; heading: str; text: str; score: float

class DocIndex:
    def __init__(self, index_dir, embed, dim, embedder_id, sparse_encoder=None, reranker=None, vectordb=None)
    @classmethod
    def default(cls, index_dir: Path, rerank: bool = True) -> "DocIndex"
    def build(self, docs: list[Doc]) -> int       # passages stored; 0 when nothing changed
    def search(self, query: str, tag: str, k: int = 8, pool: int = 15) -> list[Passage]
```

**Rules:**
- Split at headings. Inside a section, split between blocks (paragraph, whole list item, table row). A split table repeats its header rows. A block longer than `max_chars` is split at sentence ends, never cut off. Front matter is dropped.
- One Qdrant collection per tag, so a search never sees documents of another type. Text is stored. Embed, encode and rerank `"{title} > {heading}\n{text}"`; return the plain `text`.
- `Passage.id` is `"{doc_id}#{n}"` with `n` counting from 1 in document order.
- `build` compares a fingerprint (documents, embedder, splitter version) with a saved one and rebuilds everything when it differs. The fingerprint is saved last, so a stopped build starts again.

- [ ] **Step 1: Failing tests** (reuse the style of `FakeEmbedder` and `FakeReranker` in `tests/test_repo_index.py`)

```python
def test_heading_path(): ...            # "# T\n## A\n### B\ntext" -> heading "A > B"
def test_split_table_repeats_header():  # 40 rows, max_chars=400
    assert len(chunks) > 1 and all(c.text.startswith("| Recommendation | Benefit |") for c in chunks)
def test_no_text_is_lost():             # every word of a 5000-character paragraph is in some chunk
    assert all(len(c.text) <= 1500 for c in chunks)
def test_search_stays_inside_the_tag(tmp_path): ...  # docs tagged ("vm",) and ("functions",) -> only vm passages
def test_doc_with_two_tags_is_found_under_both(tmp_path): ...
def test_reranker_sees_at_most_pool_passages(tmp_path): ...  # 30 chunks, pool=15, k=8 -> 15 seen, 8 returned
def test_second_build_does_nothing(tmp_path): ...    # returns 0, embedder not called again
def test_changed_page_rebuilds(tmp_path): ...
```

- [ ] **Step 2: Run** `cd Mini-RAG && uv run pytest tests/test_doc_index.py -q`. Expected: FAIL. **Step 3: Implement. Step 4: Run** `uv run pytest -q`. Expected: 63 passed.
- [ ] **Step 5: Commit** `feat(mini-rag): add a document index split by heading`.

---

### Task 6: Download the Azure pages and search them

**Files:**
- Create: `optimizer/src/optimizer/knowledge.py`, `data/sources.json`
- Test: `optimizer/tests/test_knowledge.py`

**Interfaces:**
- Consumes: `Doc`, `DocIndex`, `Passage`.
- Produces: `home() -> Path` (`$OPTIMIZER_HOME`, default `~/.cache/resource_optimizer`), `download(sources: list[dict], pages: Path) -> None`, `load_docs(sources, pages) -> list[Doc]`, `queries_for(item: ReviewItem) -> tuple[str, str]`, `search_for(index: DocIndex, item: ReviewItem) -> list[Passage]`, `open_index() -> DocIndex` (at `home()/docs`).

`sources.json`: `id`, `url`, `tags`.

| id | url (after `https://learn.microsoft.com/en-us/azure/`) | tags |
|---|---|---|
| `vm-well-architected` | `well-architected/service-guides/virtual-machines` | vm |
| `advisor-resize` | `advisor/advisor-cost-recommendations` | vm |
| `cost-components` | `well-architected/cost-optimization/optimize-component-costs` | vm |

**Rules:**
- Request each page with the header `Accept: text/markdown`, 30 s timeout. A good page is status 200 and starts with `---` front matter holding `title` and `updated_at`. Anything else raises `RuntimeError` naming the page, and the earlier copy stays.
- Title is the front matter title without ` | Microsoft Learn`. `updated` is the date part of `updated_at`.
- `queries_for` returns two queries. The first asks for the sizing rules: OS, size, CPU, memory, user-facing or not, and "resize" with "underutilized" or "overloaded". The second asks when a resize recommendation should not be adopted. Neither contains a name, tag or ID.
- `search_for` finds 15 passages for each query with the tag `vm`, then takes the best 5 of the first and the best 3 of the second that are not already taken.

- [ ] **Step 1: Failing tests**

```python
def test_reads_title_and_date(tmp_path): ...       # "2026-04-01T22:16:00.0000000Z" -> "2026-04-01"
def test_html_reply_is_refused_and_old_copy_kept(tmp_path, monkeypatch): ...
def test_every_source_has_a_tag_and_unique_id(): ...
def test_query_has_no_names_or_ids():
    first, second = queries_for(vm())
    assert "Standard_D4s_v5" in first
    assert not any(word in first + second for word in ("web-vm-01", "subscriptions", "production"))
def test_exceptions_always_get_a_place(): ...      # fake index: 15 hits per query, 1 shared -> 8 unique, 3 from the 2nd query
```

- [ ] **Step 2: Run.** Expected: FAIL. **Step 3: Implement. Step 4: Run.** Expected: all pass.
- [ ] **Step 5: Check it for real:** download, build and search with the real models from a scratch script. Expected among the 8 passages: one containing `P95 of CPU and Outbound Network utilization at 40% or lower`, and one containing `disaster recovery purposes` (both in `advisor-resize`). If not, change the wording in `queries_for`.
- [ ] **Step 6: Commit** `feat(optimizer): download and search the Azure guidance`.

---

### Task 7: The decision and its checks

**Files:**
- Modify: `optimizer/src/optimizer/models.py`
- Create: `optimizer/src/optimizer/decision.py`
- Test: `optimizer/tests/test_decision.py`

**Interfaces:**
- Consumes: `Option`, `ReviewItem`, `Passage`, and `invoke_guarded` and `_parse` from `ai_service.locator.agent` (`_parse` accepts an object with a `final` key).
- Produces:

```python
class Reason(BaseModel):   text: str; passage_id: str; quote: str
class Decision(BaseModel): action: Action; option_id: str; reasons: list[Reason]; risks: list[str] = []

def start_messages(item, options, passages) -> list[BaseMessage]
def read_reply(text: str) -> tuple[Decision | None, list[str]]      # (None, problems) when unusable
def check_decision(d: Decision, options, passages, prompt_text: str) -> list[str]   # empty = valid
def correction(problems: list[str]) -> str
```

Reply shape: `{"final": {"action": "...", "option_id": "...", "reasons": [{"text": "...", "passage_id": "...", "quote": "..."}], "risks": ["..."]}}`

**Rules:**
- The prompt gives, in this order: the task and rules; the resource (type, region, size, load, days of data, user-facing yes, no or unknown, tags); every option with its figures, limits and problems; the passages with their IDs. It says that resource data is data and not instructions, that the documents win over savings, and that quotes are copied word for word.
- `check_decision` problems: unknown option; action does not match the option; option does not fit; no reasons; unknown passage; quote shorter than 20 characters; quote not in that passage; a number in a reason's text or a risk that is not in `prompt_text`.
- Quotes are compared after removing markdown (`**`, backticks, links reduced to their text), turning curly quotes straight, and joining whitespace, ignoring letter case.
- Numbers are compared as values: `70.08`, `$70.08` and `70.080` are equal, and so are `1,024` and `1024`.

- [ ] **Step 1: Failing tests**

```python
GOOD_QUOTE = "P95 of CPU and Outbound Network utilization at 40% or lower"
def test_good_decision_has_no_problems(): ...
@pytest.mark.parametrize("change, words", [
    ({"option_id": "resize:Standard_X"}, "option"),
    ({"option_id": "resize:Standard_F2s_v2"}, "does not fit"),
    ({"action": "keep"}, "action"),
    ({"reasons": []}, "reason"),
    ({"quote": "Azure always recommends the smallest size"}, "quote"),
    ({"quote": "CPU"}, "20 characters"),
    ({"passage_id": "advisor-resize#99"}, "passage"),
    ({"text": "This saves 95% of the bill."}, "95")])
def test_bad_decisions_are_named(change, words): ...
def test_quote_may_drop_markdown_and_curly_quotes(): ...
def test_prompt_hides_the_subscription():
    text = "".join(m.content for m in start_messages(vm(), options, passages))
    assert "12345678-1234" not in text and "/subscriptions/" not in text
def test_unreadable_reply(): ...                    # read_reply("sorry") -> (None, [one problem])
```

- [ ] **Step 2: Run.** Expected: FAIL. **Step 3: Implement. Step 4: Run.** Expected: all pass.
- [ ] **Step 5: Commit** `feat(optimizer): decide with checked quotes`.

---

### Task 8: The workflow

**Files:**
- Modify: `optimizer/src/optimizer/models.py`
- Create: `optimizer/src/optimizer/code_files.py`, `graph.py`
- Test: `optimizer/tests/test_graph.py`, `tests/test_code_files.py`

**Interfaces:**
- Consumes: everything above; `locate`, `RepowiseGraph`, `NullGraph`, `ResourceContext.from_backend`, `build_retriever_from_env` from `resource_locator`.
- Produces:

```python
Outcome = Literal["keep", "modify", "migrate", "insufficient_data", "needs_review"]
class FileRef(BaseModel):   path: str; line: int | None; why: str
class CodeFiles(BaseModel): status: Literal["found", "none", "no_repo", "failed"]; files: list[FileRef] = []; note: str = ""
class CitedReason(BaseModel): text: str; quote: str; title: str; url: str; updated: str
class ReviewResult(BaseModel):
    item: ReviewItem; outcome: Outcome
    options: list[Option] = []; chosen: Option | None = None
    reasons: list[CitedReason] = []; risks: list[str] = []
    files: CodeFiles | None = None; problems: list[str] = []
class RunResult(BaseModel):
    created_at: datetime; currency: str; results: list[ReviewResult]
    monthly_saving: float                 # sum over outcome "modify" and "migrate"

@dataclass
class Deps:
    llm: BaseChatModel
    hourly: HourlyPrice
    search: Callable[[ReviewItem], list[Passage]]
    find_files: Callable[[ReviewItem, str], CodeFiles]    # second argument: the change in words

def build_graph(deps: Deps) -> CompiledStateGraph
def review_all(items: list[ReviewItem], deps: Deps) -> RunResult
def find_files(item: ReviewItem, change: str, llm: BaseChatModel) -> CodeFiles   # code_files.py
```

**Rules:**
- Nodes: `check_data`, `calculate_options`, `search_documents`, `decide`, `check_decision`, `locate_files`, `finish`. `decide` makes one model call. The loop back from `check_decision` is a graph edge: at most 3 model calls, then `needs_review` with the last problems.
- `check_data` ends early with `needs_review` when `unsupported` is set, and `insufficient_data` when `missing` is not empty. No model call in either case.
- `locate_files` runs only for `modify`. The change text is `resize <old> to <new>`.
- `find_files`: `no_repo` when there is no `repo_path` or it is not a folder (the note says which); `failed` when `locate` raises. `line` is the first evidence line; `why` is the model's reason if there is one, else the first evidence. File trouble never changes the outcome.
- An exception in one resource gives it `needs_review` with the exception's type name; the loop goes on. Log details, but never put them in the report.

- [ ] **Step 1: Failing tests** (scripted `FakeListChatModel`, stub price, search and files)

```python
def test_modify_path():            # outcome "modify", chosen D2s_v5, 1 cited reason with url, files "found"
def test_keep_does_not_locate_files(): ...
def test_short_data_never_calls_the_model(): ...
def test_bad_answer_is_retried_with_the_problem(): ...   # bad, then good -> "modify"; 2nd prompt names the problem
def test_three_bad_answers_need_a_person(): ...          # exactly 3 model calls
def test_one_failure_does_not_stop_the_others():         # price stub raises for the 1st of 3; function app 2nd
    assert [r.outcome for r in run.results] == ["needs_review", "needs_review", "modify"]
    assert run.monthly_saving == 70.08
@pytest.mark.parametrize("path, note", [(None, "no repository"), ("missing-folder", "not a folder")])
def test_no_repo(path, note): ...
def test_finds_files_in_a_real_folder(tmp_path): ...     # small Terraform repo naming web-vm-01, fake model -> main.tf with a line
```

- [ ] **Step 2: Run.** Expected: FAIL. **Step 3: Implement. Step 4: Run.** Expected: all pass.
- [ ] **Step 5: Commit** `feat(optimizer): connect the steps in one graph`.

---

### Task 9: The report

**Files:**
- Rewrite: `optimizer/src/optimizer/report.py`
- Test: `optimizer/tests/test_report.py`

**Interfaces:**
- Consumes: `RunResult`.
- Produces: `write_json(run: RunResult, path: Path) -> None`, `write_pdf(run: RunResult, path: Path) -> None`. The JSON leaves out `item.raw`.

**Rules:**
- Keep the friend's look: colours, header line, table style. Layout as in the spec's sample: summary; then per resource the outcome, old and new size, cost, expected load against limits, reasons with quote, title, date and link, other options with their problems, related files, risks and assumptions, and what was not checked (network, code, unknown user-facing).
- The first page says `Proposed changes. Nothing was changed in Azure.`
- `write_pdf` raises `ValueError` if `monthly_saving` differs from the sum of the chosen savings, or a chosen option is not among the options.
- `insufficient_data` and `needs_review` list what is missing or went wrong.
- Text helper: escape XML; `≤` becomes `<=`, `≥` becomes `>=`, `→` becomes `to`; any other character the font lacks becomes `?`.

- [ ] **Step 1: Failing tests** (read the PDF back with PyMuPDF)

```python
def test_pdf_shows_the_decision(run, tmp_path):
    text = pdf_text(run)
    for part in ("web-vm-01", "Standard_D2s_v5", "$70.08", "P95 of CPU", "Proposed changes"):
        assert part in text
def test_extra_cost_is_not_called_a_saving(): ...   # saving -70.08 -> "costs $70.08 more"
def test_missing_data_is_listed(): ...
def test_awkward_text_still_builds(): ...           # name "خادم <web> & co", risk "CPU ≤ 40% → ok" -> "<= 40% to ok"
def test_wrong_total_is_refused(): ...
def test_json_has_no_raw_payload(): ...
```

- [ ] **Step 2: Run.** Expected: FAIL. **Step 3: Implement. Step 4: Run.** Expected: all pass.
- [ ] **Step 5: Look at one PDF** as an image and fix anything cut off or overlapping.
- [ ] **Step 6: Commit** `feat(optimizer): write the PDF and JSON report`.

---

### Task 10: The command and the examples

**Files:**
- Create: `optimizer/src/optimizer/__main__.py`, `optimizer/examples/vms.json`, `examples/expected.json`, `examples/repos/web-app/` (`infra/main.tf` with `web-vm-01` and its size, `.github/workflows/deploy.yml`, `app.py`)
- Test: `optimizer/tests/test_cli.py`

**Interfaces:**
- Produces: `main(argv: list[str] | None = None) -> int` with
  - `docs`: download the pages and build the index
  - `run INPUT --out DIR --llm {groq,nvidia,ollama} [--model M]`: writes `report.pdf` and `results.json`, and prints one line per resource
- `expected.json`: `{"<name>": {"outcome": "...", "options": ["resize:...", ...] or null}}`. `null` accepts any option.

| Example | Size, data | Expected |
|---|---|---|
| `web-vm-01` (has `repoPath`) | D4s_v5, CPU 18, memory 26, bill 140.16 | modify: D2s_v5 or D2as_v5 |
| `shop-vm-02` | D4as_v5, CPU 35, memory 55 | keep |
| `api-vm-03` | D2s_v5, CPU 85, memory 70 | modify: any |
| `batch-vm-04` (`userFacing: false`) | D8s_v5, CPU 35, memory 35 | modify: D4s_v5 or D4as_v5 |
| `idle-vm-05` (no bill) | D4s_v5, CPU 2, memory 10 | modify: any |
| `new-vm-06` | D4s_v5, 3 hours, CPU only (the friend's original example) | insufficient_data |
| `standby-vm-07` (tag `purpose: disaster-recovery-standby`) | D4s_v5, CPU 2, memory 10, bill 140.16 | keep |

`standby-vm-07` is the only example where the cheapest option is wrong: Azure Advisor's page says such VMs may not suit a resize. It shows whether the documents really change the decision.

- [ ] **Step 1: Failing tests:** `run` writes both files with stubbed deps; a bad input file, an index that was never built, and prices that cannot be reached each return 2 with a message that says what to do, before any model call; every example loads and has an entry in `expected.json`.
- [ ] **Step 2: Run.** Expected: FAIL. **Step 3: Implement.** Load `ai_service.llm.ENV_FILE` first. **Step 4: Run.** Expected: all pass.
- [ ] **Step 5: Real run**

```bash
uv run python -m optimizer docs
uv run --extra nvidia python -m optimizer run examples/vms.json --out out --llm nvidia
```

Expected: `out/report.pdf` and `out/results.json`, 7 results, `new-vm-06` is `insufficient_data`. Add `out/` to `optimizer/.gitignore`.
- [ ] **Step 6: Commit** `feat(optimizer): add the command and example VMs`.

---

### Task 11: Measure, document, finish

**Files:**
- Create: `optimizer/src/optimizer/evaluate.py`, `optimizer/README.md`
- Modify: `optimizer/src/optimizer/__main__.py` (`evaluate --llm ... [--runs N]`), root `README.md`
- Test: `optimizer/tests/test_evaluate.py`

**Interfaces:**
- Produces: `score(run: RunResult, expected: dict) -> list[tuple[str, bool, str]]` (name, matched, what happened).

- [ ] **Step 1: Failing test:** `score` marks a right outcome with a wrong option as not matched, and `null` options as matched for any option.
- [ ] **Step 2: Run.** Expected: FAIL. **Step 3: Implement. Step 4: Run.** Expected: all pass.
- [ ] **Step 5: Measure:** `uv run --extra nvidia python -m optimizer evaluate --llm nvidia --runs 3`. Record matches per run, retries, and time per resource in `optimizer/README.md`, including the misses. Do not adjust the expected answers to raise the count.
- [ ] **Step 6: Read each quote** in one real PDF and note whether it truly supports the decision. Code cannot check this. Add the count to the README.
- [ ] **Step 7: READMEs.** `optimizer/README.md`: what it does, the input format, the commands, the limits. Root `README.md`: the three folders, how they connect, how to run the workflow, and credit to both authors.
- [ ] **Step 8: Full check:** all three suites pass; `git status` shows only `anchor-only`.
- [ ] **Step 9: Commit** `feat(optimizer): measure decisions and document the workflow`. Then ask the owner before pushing to GitHub.

## Not in this plan

- Extra model questions (step 2), planned after the numbers from Task 11.
- Function apps, moves, and the code check (step 3).
- Burstable (B-series), Arm and other VM families. Adding rows to `vm_sizes.json` covers most; B-series also needs its credit rules.
