"""The command, with the model, the index, the prices and the pages replaced."""
import json
import shutil
from pathlib import Path

import pytest
import requests
from langchain_core.language_models.fake_chat_models import FakeListChatModel

import optimizer.__main__ as cli
import optimizer.evaluate as evaluate
from builders import Scripted, function_payload, metric, vm_payload, window
from code_samples import APP, repo      # noqa: F401 (`repo` is a fixture)
from mini_rag.doc_index import Passage
from optimizer.calculator import vm_options
from optimizer.code_files import find_files
from optimizer.decision import start_messages
from optimizer.inputs import load_request
from optimizer.knowledge import load_sources
from optimizer.prices import FunctionPrices, NoPrice

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
NAMES = ["web-vm-01", "shop-vm-02", "api-vm-03", "orders-vm-04", "files-vm-05",
         "mail-vm-06", "billing-vm-07"]
SUBSCRIPTION = "00000000-0000-0000-0000-000000000000"
PAGE = "---\ntitle: A page\nupdated_at: 2026-04-01T00:00:00Z\n---\n# A page\nText.\n"
QUOTE = "P95 of CPU and Outbound Network utilization at 40% or lower"
PASSAGE = Passage(id="advisor-resize#4", doc_id="advisor-resize", title="Resize rules",
                  url="https://learn.microsoft.com/x", updated="2026-04-01",
                  heading="Resize recommendations", text=f"- {QUOTE}.", score=1.0)
KEEP = json.dumps({"final": {
    "action": "keep", "option_id": "keep", "risks": [],
    "reasons": [{"text": "Keep it.", "passage_id": PASSAGE.id, "quote": QUOTE}]}})
# vCPUs decide the price, so that a smaller size is cheaper.
PRICES = {"D2": .096, "D4": .192, "D8": .384}


def hourly(size, region, windows, currency):
    series = size.removeprefix("Standard_")[:2]
    if series not in PRICES:
        raise NoPrice(size)
    return PRICES[series]


class Index:
    def __init__(self):
        self.built = []

    def build(self, docs):
        self.built.append([d.id for d in docs])
        return 0

    def search(self, query, tag, k=8, pool=15):
        return [PASSAGE]


class World:
    """Everything outside the command, and what was asked of it."""

    def __init__(self, tmp_path, monkeypatch):
        self.tmp, self.patch = tmp_path, monkeypatch
        self.llm = Scripted(responses=[KEEP] * 30)
        self.index = Index()
        self.priced = []
        self.env_files = []
        self.pages = tmp_path / "home" / "pages"
        monkeypatch.setenv("OPTIMIZER_HOME", str(tmp_path / "home"))
        # The real one would copy the developer's keys into the environment.
        monkeypatch.setattr(cli, "load_dotenv", self.env_files.append)
        monkeypatch.setattr(cli, "make_llm", lambda kind, model=None: self.llm)
        monkeypatch.setattr(cli, "open_index", lambda: self.index)
        monkeypatch.setattr(cli, "vm_hourly", self.hourly)
        monkeypatch.setattr(cli, "function_prices", self.function_prices)

    def hourly(self, *args):
        self.priced.append(args)
        return hourly(*args)

    def function_prices(self, *args):
        self.priced.append(args)
        return FunctionPrices(gb_second=0.000026, execution=0.0000004)

    def have_pages(self):
        self.pages.mkdir(parents=True)
        for source in load_sources():
            (self.pages / f"{source['id']}.md").write_text(PAGE, encoding="utf-8")

    def input(self, payload=None) -> Path:
        path = self.tmp / "vms.json"
        path.write_text(json.dumps(payload or vm_payload()), encoding="utf-8")
        return path

    def run(self, path=None, out="out", *more) -> int:
        return cli.main(["run", str(path or self.input()), "--out", str(self.tmp / out),
                         "--llm", "nvidia", *more])


@pytest.fixture
def world(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch)
    world.have_pages()
    return world


def failed(world, capsys, code) -> str:
    """A setup problem: exit 2, a message on stderr, and no model call."""
    assert code == 2
    assert world.llm.seen == []
    shown = capsys.readouterr()
    assert shown.out == "" and "Traceback" not in shown.err
    return shown.err


# --- a run ---

def test_run_writes_both_files_and_one_line_per_resource(world, capsys):
    world.llm = Scripted(responses=[KEEP])
    assert world.run() == 0
    results = json.loads((world.tmp / "out" / "results.json").read_text())
    assert [r["outcome"] for r in results["results"]] == ["keep"]
    assert (world.tmp / "out" / "report.pdf").read_bytes().startswith(b"%PDF")
    shown = capsys.readouterr().out
    assert shown.count("web-vm-01") == 1 and "web-vm-01: keep" in shown
    assert SUBSCRIPTION not in shown
    assert world.env_files == [cli.ENV_FILE]
    assert world.index.built == [[s["id"] for s in load_sources()]]


def test_the_line_of_a_change_says_what_and_how_much(world, capsys):
    change = json.loads(KEEP)
    change["final"].update(action="modify", option_id="resize:Standard_D2s_v5")
    world.llm = Scripted(responses=[json.dumps(change)])
    assert world.run() == 0
    assert ("web-vm-01: modify, Standard_D4s_v5 to Standard_D2s_v5, "
            "saves 70.08 USD a month") in capsys.readouterr().out


def choose(option_id, action):
    change = json.loads(KEEP)
    change["final"].update(action=action, option_id=option_id)
    return json.dumps(change)


def result_of(world):
    [result] = json.loads((world.tmp / "out" / "results.json").read_text())["results"]
    return result


def test_a_vm_whose_app_can_move_goes_through_the_command(world, repo):
    repo({"requirements.txt": "fastapi\n", "main.py": APP})
    payload = vm_payload(repoPath=str(repo.path))
    payload["metrics"] = [window([metric("Percentage CPU", avg=2, p95=4, max=6),
                                  metric("Available Memory Percentage", min=74)])]
    world.llm = Scripted(responses=[choose("functions:flex-512", "migrate"),
                                    '{"final": {"blockers": []}}'])
    assert world.run(world.input(payload)) == 0
    result = result_of(world)
    assert result["outcome"] == "migrate" and result["code_checked"]
    assert result["scan"]["entry"] == "main.py" and result["move"]["name"] == "web-vm-01-func"
    assert ("eastus", "USD") in world.priced


@pytest.mark.parametrize("option_id, action, target, money", [
    ("memory:512", "modify", "Flex Consumption, 512 MB", "saves 0.00"),
    ("vm:Standard_D4as_v5", "migrate", "Standard_D4as_v5", "saves 59.84")])
def test_a_function_app_goes_through_the_command(world, capsys, repo, option_id, action,
                                                 target, money):
    repo({"function_app.py": "import azure.functions as func\napp = func.FunctionApp()\n\n"
                             "@app.route()\ndef run(x): pass\n"})
    payload = function_payload(repoPath=str(repo.path), userFacing=False)
    payload["costs"][0]["monthlyCost"] = 200
    world.llm = Scripted(responses=[choose(option_id, action), '{"final": []}'])
    assert world.run(world.input(payload)) == 0
    assert result_of(world)["outcome"] == action
    assert (f"orders-func: {action}, Flex Consumption, 2048 MB to {target}, {money} USD "
            "a month") in capsys.readouterr().out


def test_a_result_for_a_person_does_not_change_the_exit_code(world, capsys):
    world.llm = Scripted(responses=["no idea"] * 3)
    assert world.run() == 0
    assert "web-vm-01: needs_review" in capsys.readouterr().out


def test_no_line_gives_away_the_subscription(world, capsys):
    world.llm = Scripted(responses=[KEEP])
    assert world.run(world.input(vm_payload(name=f"vm-{SUBSCRIPTION}"))) == 0
    assert SUBSCRIPTION not in capsys.readouterr().out


def test_the_line_drops_control_characters(world, capsys):
    world.llm = Scripted(responses=[KEEP])
    name = "web\x1b[31m-vm\x07\u200b\n01"
    assert world.run(world.input(vm_payload(name=name))) == 0
    assert "web[31m-vm 01: keep\n" in capsys.readouterr().out


def test_a_control_character_cannot_bring_the_subscription_back(world, capsys):
    world.llm = Scripted(responses=[KEEP])
    name = f"vm-{SUBSCRIPTION[:4]}\u200b{SUBSCRIPTION[4:]}"
    assert world.run(world.input(vm_payload(name=name))) == 0
    shown = capsys.readouterr().out
    assert SUBSCRIPTION not in shown and "(hidden): keep" in shown


MISSING_RG = "ripgrep (rg) is not installed, so related files cannot be searched.\n"


@pytest.mark.parametrize("repo, installed, said", [
    (".", False, True), (".", True, False), (None, False, False)])
def test_missing_ripgrep_is_said_before_the_first_model_call(
        world, capsys, monkeypatch, repo, installed, said):
    said_by_then = []

    class Watching(Scripted):
        def _call(self, messages, *args, **kwargs):
            said_by_then.append(capsys.readouterr().err)
            return super()._call(messages, *args, **kwargs)

    world.llm = Watching(responses=[KEEP])
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/bin/rg" if installed else None)
    assert world.run(world.input(vm_payload(repoPath=repo))) == 0
    assert said_by_then == [MISSING_RG if said else ""]
    assert capsys.readouterr().err == ""


# --- setup problems ---

@pytest.mark.parametrize("text", [None, "{", "[]", '{"resources": [{"name": "x"}]}'])
def test_a_bad_input_file(world, capsys, text):
    path = world.tmp / "bad.json"
    if text is not None:
        path.write_text(text)
    message = failed(world, capsys, world.run(path))
    assert "bad.json" in message or "missing field" in message
    assert "input" in message


def test_a_bad_input_message_hides_the_subscription(world, capsys):
    payload = vm_payload()
    payload["resources"] *= 2
    payload["resources"][1] = {**payload["resources"][1], "id": "vm-2"}
    message = failed(world, capsys, world.run(world.input(payload)))
    assert "duplicate" in message and SUBSCRIPTION not in message


def test_the_output_folder_cannot_be_made(world, capsys):
    (world.tmp / "out").write_text("a file is in the way")
    assert "--out" in failed(world, capsys, world.run())


def test_a_missing_key(world, capsys, monkeypatch):
    def no_key(kind, model=None):
        raise SystemExit("NVIDIA_API_KEY is empty. Put it in .env.")
    monkeypatch.setattr(cli, "make_llm", no_key)
    assert "NVIDIA_API_KEY is empty" in failed(world, capsys, world.run())


def test_a_provider_package_is_not_installed(world, capsys, monkeypatch):
    def no_package(kind, model=None):
        raise ImportError("No module named 'langchain_nvidia_ai_endpoints'")
    monkeypatch.setattr(cli, "make_llm", no_package)
    assert "uv run --extra nvidia" in failed(world, capsys, world.run())


def test_a_model_that_cannot_be_set_up_does_not_print_the_error_text(
        world, capsys, monkeypatch):
    def broken(kind, model=None):
        raise ValueError("key nvapi-secret refused")
    monkeypatch.setattr(cli, "make_llm", broken)
    message = failed(world, capsys, world.run())
    assert "ValueError" in message and "secret" not in message


def test_the_model_name_is_passed_on(world, monkeypatch):
    asked = []
    monkeypatch.setattr(cli, "make_llm",
                        lambda *args: asked.append(args) or Scripted(responses=[KEEP]))
    assert world.run(None, "out", "--model", "some/model") == 0
    assert asked == [("nvidia", "some/model")]


def test_the_index_was_never_built(tmp_path, monkeypatch, capsys):
    world = World(tmp_path, monkeypatch)        # no pages downloaded
    message = failed(world, capsys, world.run())
    assert "python -m optimizer docs" in message
    assert world.priced == []


@pytest.mark.parametrize("error, said", [
    (RuntimeError("Storage folder x is already accessed by another instance of Qdrant"),
     "another run"),
    (OSError("no network"), "no network")])
def test_the_index_cannot_be_opened(world, capsys, monkeypatch, error, said):
    def broken():
        raise error
    monkeypatch.setattr(cli, "open_index", broken)
    assert said in failed(world, capsys, world.run())


def test_prices_cannot_be_reached(world, capsys, monkeypatch):
    def down(*args):
        raise requests.ConnectionError("unreachable")
    monkeypatch.setattr(cli, "vm_hourly", down)
    message = failed(world, capsys, world.run())
    assert "prices.azure.com" in message and "again" in message


def test_a_size_without_a_price_is_left_to_the_review(world, capsys, monkeypatch):
    def none(*args):
        raise NoPrice("no price")
    monkeypatch.setattr(cli, "vm_hourly", none)
    assert world.run() == 0
    assert "web-vm-01: needs_review" in capsys.readouterr().out


def test_no_load_means_no_price_check(world):
    payload = vm_payload()
    payload["metrics"] = []
    assert world.run(world.input(payload)) == 0
    assert world.priced == []


# --- docs ---

def test_docs_downloads_to_where_run_reads(tmp_path, monkeypatch, capsys):
    world = World(tmp_path, monkeypatch)

    def download(sources, pages):
        assert pages == world.pages
        world.have_pages()
    monkeypatch.setattr(cli, "download", download)
    assert cli.main(["docs"]) == 0
    assert world.index.built == [[s["id"] for s in load_sources()]]
    assert str(len(load_sources())) in capsys.readouterr().out


def test_docs_says_why_a_page_could_not_be_downloaded(world, capsys, monkeypatch):
    def download(sources, pages):
        raise RuntimeError("could not download the page 'x'")
    monkeypatch.setattr(cli, "download", download)
    assert cli.main(["docs"]) == 2
    assert "could not download" in capsys.readouterr().err


# --- writing ---

@pytest.mark.parametrize("name, written", [("results.json", False), ("report.pdf", True)])
def test_a_file_that_cannot_be_written(world, capsys, name, written):
    world.llm = Scripted(responses=[KEEP])
    (world.tmp / "out" / name).mkdir(parents=True)      # a folder is in the way
    assert world.run() == 2
    shown = capsys.readouterr()
    assert "web-vm-01: keep" in shown.out       # the answers are not lost
    assert "Written:" not in shown.out
    assert f"could not write {world.tmp / 'out' / name}: " in shown.err
    assert "directory" in shown.err and "Traceback" not in shown.err
    assert ("results.json was written" in shown.err) == written


# --- evaluate ---

def evaluate_command(world, *more) -> int:
    return cli.main(["evaluate", "--llm", "nvidia", "--out", str(world.tmp / "out"), *more])


def copy_examples(world, monkeypatch) -> Path:
    folder = world.tmp / "examples"
    shutil.copytree(EXAMPLES, folder)
    monkeypatch.setattr(evaluate, "EXAMPLES", folder)
    return folder


def test_evaluate_prints_the_count_and_leaves_the_last_run(world, capsys):
    world.llm = Scripted(responses=[KEEP] * 16)
    assert evaluate_command(world, "--runs", "2") == 0      # whatever the count
    shown = capsys.readouterr().out
    assert "run 1 total: 3 of 7 matched, 8 calls" in shown
    assert "run 2 total: 3 of 7 matched, 8 calls" in shown
    results = json.loads((world.tmp / "out" / "results.json").read_text())
    assert [r["item"]["name"] for r in results["results"]] == NAMES
    assert [r["calls"] for r in results["results"]] == [1, 1, 3, 1, 1, 0, 1]
    assert (world.tmp / "out" / "report.pdf").read_bytes().startswith(b"%PDF")
    assert SUBSCRIPTION not in shown and len(world.index.built) == 1


def test_evaluate_runs_once_unless_told_otherwise(world, capsys):
    assert evaluate_command(world) == 0
    shown = capsys.readouterr().out
    assert "run 1 total" in shown and "run 2" not in shown


@pytest.mark.parametrize("runs", ["0", "-1", "two"])
def test_evaluate_needs_at_least_one_run(world, capsys, runs):
    with pytest.raises(SystemExit) as stopped:
        evaluate_command(world, "--runs", runs)
    assert stopped.value.code == 2 and world.llm.seen == []
    assert "--runs" in capsys.readouterr().err


def test_evaluate_without_the_examples(world, capsys, monkeypatch):
    monkeypatch.setattr(evaluate, "EXAMPLES", world.tmp / "nowhere")
    assert "checkout" in failed(world, capsys, evaluate_command(world))


def test_evaluate_with_an_answer_missing(world, capsys, monkeypatch):
    folder = copy_examples(world, monkeypatch)
    expected = json.loads((folder / "expected.json").read_text())
    del expected["api-vm-03"]
    (folder / "expected.json").write_text(json.dumps(expected))
    message = failed(world, capsys, evaluate_command(world))
    assert "no expected answer for api-vm-03" in message


def test_evaluate_with_an_answer_half_written(world, capsys, monkeypatch):
    folder = copy_examples(world, monkeypatch)
    expected = json.loads((folder / "expected.json").read_text())
    del expected["api-vm-03"]["options"]
    (folder / "expected.json").write_text(json.dumps(expected))
    message = failed(world, capsys, evaluate_command(world))
    assert 'api-vm-03 needs "outcome" and "options"' in message


def test_evaluate_makes_the_checks_of_run(world, capsys, monkeypatch):
    def down(*args):
        raise requests.ConnectionError("unreachable")
    monkeypatch.setattr(cli, "vm_hourly", down)
    assert "prices.azure.com" in failed(world, capsys, evaluate_command(world))


# --- the examples ---

def examples():
    items = load_request(EXAMPLES / "vms.json")
    expected = json.loads((EXAMPLES / "expected.json").read_text(encoding="utf-8"))
    return {item.name: item for item in items}, expected


def test_every_example_has_an_expected_answer():
    items, expected = examples()
    assert list(items) == NAMES and sorted(expected) == sorted(NAMES)


def test_no_example_name_hints_at_its_answer():
    """The name is sent to the model, which must decide from the data and documents."""
    items, _ = examples()
    hints = {"standby", "idle", "batch", "new", "spare", "dr", "backup", "test"}
    for name in items:
        assert not hints & set(name.lower().split("-")), name


def test_the_examples_carry_the_figures_of_the_table():
    items, _ = examples()
    figures = {name: (i.vm_size.removeprefix("Standard_"),
                      i.load and (i.load.cpu_p95, i.load.memory_p99),
                      i.monthly_cost, i.user_facing, i.raw.get("tags", {}).get("purpose"))
               for name, i in items.items()}
    assert figures == {
        "web-vm-01": ("D4s_v5", (18, 26), 140.16, None, None),
        "shop-vm-02": ("D4as_v5", (35, 55), None, None, None),
        "api-vm-03": ("D2s_v5", (85, 70), None, None, None),
        "orders-vm-04": ("D8s_v5", (35, 35), None, False, None),
        "files-vm-05": ("D4s_v5", (2, 10), None, None, None),
        "mail-vm-06": ("D4s_v5", None, None, None, None),
        "billing-vm-07": ("D4s_v5", (2, 10), 140.16, None, "disaster-recovery-standby")}
    assert items["mail-vm-06"].missing == [
        "3 hours of data, at least 7 days needed", "only 3 CPU samples, at least 84 needed",
        "no memory data"]
    assert not any(i.unsupported or i.notes or i.windows for i in items.values())
    assert [name for name, i in items.items() if i.repo_path] == ["web-vm-01"]


def test_the_expected_answers_are_those_of_the_table():
    _, expected = examples()
    d2 = ["resize:Standard_D2s_v5", "resize:Standard_D2as_v5"]
    d4 = ["resize:Standard_D4s_v5", "resize:Standard_D4as_v5"]
    assert {n: (e["outcome"], e["options"]) for n, e in expected.items()} == {
        "web-vm-01": ("modify", d2), "shop-vm-02": ("keep", None),
        "api-vm-03": ("modify", None), "orders-vm-04": ("modify", d4),
        "files-vm-05": ("modify", None), "mail-vm-06": ("insufficient_data", None),
        "billing-vm-07": ("keep", None)}


def test_every_expected_change_can_be_chosen():
    items, expected = examples()
    for name, answer in expected.items():
        if answer["outcome"] == "modify":
            fitting = {o.id for o in vm_options(items[name], hourly)
                       if o.action == "modify" and o.fits}
            assert fitting and set(answer["options"] or []) <= fitting, name


def test_the_purpose_tag_reaches_the_model():
    items, _ = examples()
    item = items["billing-vm-07"]
    [_, request] = start_messages(item, vm_options(item, hourly), [PASSAGE])
    assert '"purpose": "disaster-recovery-standby"' in request.content


def test_the_example_repository_is_found_by_the_locator():
    assert shutil.which("rg"), "the locator needs ripgrep"
    items, _ = examples()
    found = find_files(items["web-vm-01"], "resize",
                       FakeListChatModel(responses=['{"final": []}']))
    assert found.status == "found"
    assert {"infra/main.tf", ".github/workflows/deploy.yml"} <= {f.path for f in found.files}
