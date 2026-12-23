"""The command, with the model, the index, the prices and the pages replaced."""
import errno
import json
import shutil
from pathlib import Path

import pymupdf
import pytest
import requests
from langchain_core.language_models.fake_chat_models import FakeListChatModel

import optimizer.__main__ as cli
import optimizer.evaluate as evaluate
import optimizer.waiting as waiting
from builders import VM_ID, Scripted, function_payload, metric, vm_payload, window
from code_samples import APP, repo      # noqa: F401 (`repo` is a fixture)
from mini_rag.doc_index import Passage
from optimizer.calculator import vm_options
from optimizer.code_files import find_files
from optimizer.code_scan import scan_app, scan_triggers
from optimizer.decision import start_messages
from optimizer.function_options import function_options
from optimizer.inputs import load_request
from optimizer.knowledge import load_sources
from optimizer.models import CHANGES, Option
from optimizer.moves import write_move
from optimizer.prices import FunctionPrices, NoPrice

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
NAMES = ["web-vm-01", "shop-vm-02", "api-vm-03", "orders-vm-04", "files-vm-05",
         "mail-vm-06", "billing-vm-07", "hr-vm-08", "docs-vm-09", "quotes-vm-10",
         "stock-vm-11", "forms-fn-12", "images-fn-13", "search-fn-14"]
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
FUNCTION_PRICES = FunctionPrices(gb_second=0.000026, execution=0.0000004)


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
        return FUNCTION_PRICES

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


MOVE = choose("functions:flex-512", "migrate")
CLEAR = '{"final": {"blockers": []}}'


def movable(repo, *names) -> dict:
    """A payload with one VM per name, whose app can move to Azure Functions."""
    repo({"requirements.txt": "fastapi\n", "main.py": APP})
    load = [metric("Percentage CPU", avg=2, p95=4, max=6),
            metric("Available Memory Percentage", min=74)]
    payload = {"resources": [], "metrics": [], "costs": []}
    for number, name in enumerate(names or ["web-vm-01"], 1):
        identity = {"id": f"vm-{number}", "azureResourceId": f"{VM_ID}-{number}"}
        one = vm_payload(name=name, repoPath=str(repo.path), **identity)
        payload["resources"] += one["resources"]
        payload["metrics"].append({**window(load), "resourceId": identity["id"],
                                   "azureResourceId": identity["azureResourceId"]})
    return payload


def moves_of(world) -> list[str]:
    return sorted(p.name for p in (world.tmp / "out" / "moves").iterdir())


def test_a_vm_whose_app_can_move_goes_through_the_command(world, capsys, repo):
    world.llm = Scripted(responses=[MOVE, CLEAR])
    assert world.run(world.input(movable(repo))) == 0
    result = result_of(world)
    assert result["outcome"] == "migrate" and result["code_checked"]
    assert result["scan"]["entry"] == "main.py" and result["move"]["name"] == "web-vm-01-func"
    assert ("eastus", "USD") in world.priced
    shown = capsys.readouterr().out
    # The cost depends on use, so both ends are said: 140.16 today, 32.52 or 0 after it.
    assert ("web-vm-01: migrate, Standard_D4s_v5 to Azure Functions (Flex Consumption, "
            "512 MB), saves 107.64 to 140.16 USD a month\n") in shown
    assert "Written to " in shown and "moves/web-vm-01-func" in shown
    assert moves_of(world) == ["web-vm-01-func"]
    folder = world.tmp / "out" / "moves" / "web-vm-01-func"
    assert (folder / "code_changes" / "function_app.py").is_file()


def test_the_results_name_the_files_of_a_move_but_not_their_text(world, repo):
    world.llm = Scripted(responses=[MOVE, CLEAR])
    assert world.run(world.input(movable(repo))) == 0
    result = result_of(world)
    move, folder = result["move"], world.tmp / "out" / "moves" / "web-vm-01-func"
    assert move["files"] == ["function_app.py", "host.json", "requirements.txt"]
    assert move["configuration"] == json.loads(
        (folder / "required_configuration.json").read_text())
    assert move["plan"] == json.loads((folder / "execution_plan.json").read_text())
    assert "AsgiFunctionApp" not in (world.tmp / "out" / "results.json").read_text()
    assert "digests" not in result["scan"]


@pytest.mark.parametrize("names, folders", [
    (["../x"], ["x-func"]),
    ([".."], ["app-func"]),
    (["web vm/01", "Web.VM.01", "web-vm-01-func"],
     ["web-vm-01-func", "web-vm-01-func-2", "web-vm-01-func-3"]),
    (["a" * 80, "a" * 90], ["a" * 55 + "-func", "a" * 53 + "-func-2"])])
def test_every_move_gets_its_own_folder_inside_out(world, repo, names, folders):
    payload = movable(repo, *names)
    before = {p.name for p in world.tmp.iterdir()}
    world.llm = Scripted(responses=[MOVE, CLEAR] * len(names))
    assert world.run(world.input(payload)) == 0
    assert moves_of(world) == sorted(folders)
    assert {p.name for p in world.tmp.iterdir()} == before | {"out", "vms.json"}
    results = json.loads((world.tmp / "out" / "results.json").read_text())["results"]
    for result, name in zip(results, folders):
        assert len(name) <= 60
        [app] = [s["parameters"]["app"] for s in result["move"]["plan"]["steps"]
                 if s["id"] == "PROVISION_FLEX_APP"]
        assert (result["move"]["name"], result["move"]["plan"]["target"],
                result["move"]["configuration"]["resourceName"], app) == (name,) * 4
        saved = world.tmp / "out" / "moves" / name / "execution_plan.json"
        assert json.loads(saved.read_text()) == result["move"]["plan"]


def test_the_report_names_the_folder_that_was_written(world, repo):
    world.llm = Scripted(responses=[MOVE, CLEAR] * 2)
    assert world.run(world.input(movable(repo, "web-vm-01", "web.vm.01"))) == 0
    with pymupdf.open(world.tmp / "out" / "report.pdf") as report:
        text = " ".join("".join(page.get_text() for page in report).split())
    assert "moves/web-vm-01-func/" in text and "moves/web-vm-01-func-2/" in text


@pytest.mark.parametrize("name", ["web-vm-01-func", "Web-VM-01-Func"])
def test_a_move_does_not_take_the_name_of_an_app_that_is_there(world, repo, name):
    payload = movable(repo)
    payload["resources"] += function_payload(name=name)["resources"]    # without data
    world.llm = Scripted(responses=[MOVE, CLEAR])
    assert world.run(world.input(payload)) == 0
    assert moves_of(world) == ["web-vm-01-func-2"]


def test_the_line_of_a_vm_that_is_turned_off(world, capsys):
    payload = vm_payload()
    payload["metrics"] = [window([metric("Percentage CPU", avg=0.1, p95=0.2, max=0.3),
                                  metric("Available Memory Percentage", min=74),
                                  metric("Network Out Total", p95=1000)])]
    world.llm = Scripted(responses=[choose("shutdown", "shutdown")])
    assert world.run(world.input(payload)) == 0
    assert ("web-vm-01: shutdown, Standard_D4s_v5 turned off, saves 140.16 USD a month\n"
            in capsys.readouterr().out)


@pytest.mark.parametrize("saving, best, said", [
    (-10, 0, "costs 0.00 to 10.00 USD more a month"),
    (-10, -4, "costs 4.00 to 10.00 USD more a month"),
    (-10, 5, "costs up to 10.00 USD more or saves up to 5.00 USD a month"),
    (-10, None, "costs 10.00 USD more a month"),
    (5, 5, "saves 5.00 USD a month")])
def test_what_a_change_does_to_the_bill(saving, best, said):
    option = Option(id="memory:4096", action="modify", target="x", vcpus=2, memory_gib=4,
                    monthly_cost=100 - saving, saving=saving, best_saving=best, expected={},
                    limits={}, fits=True)
    assert cli._money(option, "USD") == said


@pytest.mark.parametrize("option_id, action, target, money", [
    ("memory:512", "modify", "Flex Consumption, 512 MB", "saves 0.00 to 150.89"),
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
    ("code", False, True), ("code", True, False), (None, False, False)])
def test_missing_ripgrep_is_said_before_the_first_model_call(
        world, capsys, monkeypatch, repo, installed, said):
    (world.tmp / "code").mkdir()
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


@pytest.mark.parametrize("fields", [{}, {"repoPath": "code"}])
def test_the_output_folder_is_in_one_that_may_not_be_opened(world, capsys, fields):
    closed = world.tmp / "closed"
    for folder in (closed, world.tmp / "code"):
        folder.mkdir()
    closed.chmod(0)
    try:
        path = world.input(vm_payload(**fields))
        message = failed(world, capsys, world.run(path, "closed/deep/out"))
    finally:
        closed.chmod(0o700)
    assert "cannot write to the --out folder" in message and "Permission denied" in message


def test_the_moves_of_an_earlier_run_stop_a_run(world, capsys):
    old = world.tmp / "out" / "moves" / "web-vm-01-func" / "move.zip"
    old.parent.mkdir(parents=True)
    old.write_text("of an earlier run")
    message = failed(world, capsys, world.run())
    assert str(world.tmp / "out" / "moves") in message and "--out" in message
    assert [p for p in (world.tmp / "out").rglob("*") if p.is_file()] == [old]
    assert old.read_text() == "of an earlier run"


def test_a_link_called_moves_stops_a_run_too(world, capsys):
    (world.tmp / "out").mkdir()
    (world.tmp / "out" / "moves").symlink_to(world.tmp / "nowhere")
    assert "moves" in failed(world, capsys, world.run())


@pytest.mark.parametrize("out", ["code", "code/new/out", "elsewhere/../code/out", "link/out"])
def test_the_output_must_not_land_in_the_code_that_is_reviewed(world, capsys, out):
    (world.tmp / "code").mkdir()
    (world.tmp / "elsewhere").mkdir()
    (world.tmp / "link").symlink_to(world.tmp / "code")
    path = world.input(vm_payload(repoPath="code"))
    message = failed(world, capsys, world.run(path, out))
    assert "--out" in message and "repository" in message
    assert list((world.tmp / "code").iterdir()) == []


def test_the_output_may_be_beside_the_code(world):
    (world.tmp / "code").mkdir()
    assert world.run(world.input(vm_payload(repoPath="code")), "code-out") == 0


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


def test_openrouter_can_be_chosen(world, monkeypatch):
    asked = []
    monkeypatch.setattr(cli, "make_llm",
                        lambda *args: asked.append(args) or Scripted(responses=[KEEP]))
    assert world.run(None, "out", "--llm", "openrouter") == 0
    assert asked == [("openrouter", None)]


def test_the_openrouter_package_is_not_installed(world, capsys, monkeypatch):
    def no_package(kind, model=None):
        raise ImportError("No module named 'langchain_openai'")
    monkeypatch.setattr(cli, "make_llm", no_package)
    message = failed(world, capsys, world.run(None, "out", "--llm", "openrouter"))
    assert "uv run --extra openrouter" in message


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


def test_function_prices_cannot_be_reached(world, capsys, monkeypatch):
    def down(*args):
        raise requests.ConnectionError("unreachable")
    monkeypatch.setattr(cli, "function_prices", down)
    message = failed(world, capsys, world.run(world.input(function_payload())))
    assert "prices.azure.com" in message and "again" in message


def test_a_region_without_function_prices_is_left_to_the_review(world, capsys, monkeypatch):
    def none(*args):
        raise NoPrice("no price")
    monkeypatch.setattr(cli, "function_prices", none)
    assert world.run(world.input(function_payload())) == 0
    assert "orders-func: needs_review" in capsys.readouterr().out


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
    assert "Written" not in shown.out
    assert f"could not write {world.tmp / 'out' / name}: " in shown.err
    assert "directory" in shown.err and "Traceback" not in shown.err
    assert ("results.json was written" in shown.err) == written


def test_a_move_that_cannot_be_written(world, capsys, monkeypatch, repo):
    def full(move, folder):
        if folder.name.endswith("-2"):
            raise OSError(errno.ENOSPC, "No space left on device")
        write_move(move, folder)
    monkeypatch.setattr(cli, "write_move", full)
    world.llm = Scripted(responses=[MOVE, CLEAR] * 2)
    assert world.run(world.input(movable(repo, "web-vm-01", "web.vm.01"))) == 2
    shown = capsys.readouterr()
    assert shown.out.count("migrate") == 2 and "Written" not in shown.out
    out = world.tmp / "out"
    assert (f"could not write {out / 'moves' / 'web-vm-01-func-2'}: No space left on device; "
            f"results.json, report.pdf and moves/web-vm-01-func were written to {out}"
            ) in shown.err
    assert moves_of(world) == ["web-vm-01-func"]


# --- an overloaded model service ---

@pytest.fixture
def slept(monkeypatch):
    seconds = []
    monkeypatch.setattr(waiting.time, "sleep", seconds.append)
    return seconds


class Overloaded(Scripted):
    """Refuses once before each answer."""
    refused: list = []

    def _call(self, messages, *args, **kwargs):
        if len(self.refused) <= len(self.seen):
            self.refused.append(messages)
            raise Exception("[503] Service temporarily overloaded, nvapi-secret")
        return super()._call(messages, *args, **kwargs)


def test_the_decision_and_the_code_check_wait_for_the_model(world, capsys, slept, repo):
    world.llm = Overloaded(responses=[MOVE, CLEAR])
    assert world.run(world.input(movable(repo))) == 0
    result = result_of(world)
    assert (result["outcome"], result["calls"]) == ("migrate", 2)     # not one per attempt
    assert slept == [2, 2]
    shown = capsys.readouterr()
    assert "nvapi" not in shown.out + shown.err


def test_the_file_search_waits_for_the_model(world, slept, repo):
    repo({"main.tf": 'name = "web-vm-01"\n'})
    world.llm = Overloaded(responses=[
        choose("resize:Standard_D2s_v5", "modify"),
        '{"final": [{"path": "main.tf", "reason": "names the VM"}]}'])
    assert world.run(world.input(vm_payload(repoPath=str(repo.path)))) == 0
    assert [f["why"] for f in result_of(world)["files"]["files"]] == ["names the VM"]
    assert slept == [2, 2]


# --- evaluate ---

def evaluate_command(world, *more) -> int:
    return cli.main(["evaluate", "--llm", "nvidia", "--out", str(world.tmp / "out"), *more])


def copy_examples(world, monkeypatch) -> Path:
    folder = world.tmp / "examples"
    shutil.copytree(EXAMPLES, folder)
    monkeypatch.setattr(evaluate, "EXAMPLES", folder)
    return folder


def test_evaluate_prints_the_count_and_leaves_the_last_run(world, capsys):
    world.llm = Scripted(responses=[KEEP] * 30)
    assert evaluate_command(world, "--runs", "2") == 0      # whatever the count
    shown = capsys.readouterr().out
    assert "run 1 total: 6 of 14 matched, 15 calls" in shown
    assert "run 2 total: 6 of 14 matched, 15 calls" in shown
    results = json.loads((world.tmp / "out" / "results.json").read_text())
    assert [r["item"]["name"] for r in results["results"]] == NAMES
    assert [r["calls"] for r in results["results"]] == [1, 1, 3, 1, 1, 0] + [1] * 8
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
    items = load_request(EXAMPLES / "resources.json")
    expected = json.loads((EXAMPLES / "expected.json").read_text(encoding="utf-8"))
    return {item.name: item for item in items}, expected


def amd_cheaper(size, *args):
    """As on the real price list: the same size with an AMD processor costs a little less."""
    return hourly(size, *args) * (.9 if size.endswith("as_v5") else 1)


def options_of(item, hourly=hourly) -> list[Option]:
    """What the workflow offers for an example, without a model."""
    if item.kind == "function_app":
        triggers = scan_triggers(item.repo_path) if item.repo_path else None
        return function_options(item, hourly, FUNCTION_PRICES, triggers)
    scan = scan_app(item.repo_path, item.app_path) if item.repo_path else None
    return vm_options(item, hourly, scan, FUNCTION_PRICES)


def test_every_example_has_an_expected_answer_and_a_reason():
    items, expected = examples()
    assert list(items) == NAMES and list(expected) == NAMES
    assert all(answer["why"].endswith(".") for answer in expected.values())
    assert "expensive" not in expected["quotes-vm-10"]["why"]       # its cost has no upper limit


def test_no_example_name_hints_at_its_answer():
    """The name is sent to the model, which must decide from the data and documents."""
    items, _ = examples()
    hints = {"standby", "idle", "batch", "new", "spare", "dr", "backup", "test", "unused",
             "move", "small", "busy"}
    for name in items:
        assert not hints & set(name.lower().split("-")), name


def test_the_vm_examples_carry_the_figures_of_the_table():
    items, _ = examples()
    figures = {name: (i.vm_size.removeprefix("Standard_"),
                      i.load and (i.load.cpu_p95, i.load.memory_p99),
                      i.monthly_cost, i.user_facing, i.raw["tags"])
               for name, i in items.items() if i.kind == "vm"}
    calls = {"traffic": "a few requests an hour"}
    assert figures == {
        "web-vm-01": ("D4s_v5", (18, 26), 140.16, None, {}),
        "shop-vm-02": ("D4as_v5", (35, 55), None, None, {}),
        "api-vm-03": ("D2s_v5", (85, 70), None, None, {}),
        "orders-vm-04": ("D8s_v5", (35, 35), None, False, {}),
        "files-vm-05": ("D4s_v5", (2, 10), None, None, {}),
        "mail-vm-06": ("D4s_v5", None, None, None, {"env": "production"}),
        "billing-vm-07": ("D4s_v5", (2, 10), 140.16, None,
                          {"purpose": "disaster-recovery-standby"}),
        "hr-vm-08": ("D2s_v5", (.6, 22), None, None, {}),
        "docs-vm-09": ("D2s_v5", (.6, 22), None, None, {"go-live": "2027-01-15"}),
        "quotes-vm-10": ("D2s_v5", (4, 20), None, None, calls),
        "stock-vm-11": ("D2s_v5", (4, 20), None, None, calls)}
    assert items["mail-vm-06"].missing == [
        "3 hours of data, at least 7 days needed", "only 3 CPU samples, at least 84 needed",
        "no memory data"]
    assert not any(i.unsupported or i.notes or i.windows for i in items.values())
    assert all(i.raw["properties"]["alwaysReady"] == [] for i in items.values()
               if i.kind == "function_app")
    assert {name: i.repo_path.name for name, i in items.items() if i.repo_path} == {
        "web-vm-01": "web-app", "quotes-vm-10": "orders-app", "stock-vm-11": "stock-app",
        "search-fn-14": "search-app"}


@pytest.mark.parametrize("one, other", [
    ("hr-vm-08", "docs-vm-09"), ("quotes-vm-10", "stock-vm-11")])
def test_two_examples_with_the_same_load(one, other):
    items, _ = examples()
    assert items[one].load == items[other].load and items[one].load.cpu_max is not None


def test_the_function_app_examples_carry_the_figures_of_the_table():
    items, _ = examples()
    figures = {name: (i.instance_memory_mb, i.function_load.memory_mb, i.user_facing,
                      round(i.function_load.executions_month),
                      round(i.function_load.gb_seconds_month), i.raw["tags"])
               for name, i in items.items() if i.kind == "function_app"}
    assert figures == {
        "forms-fn-12": (512, 180, None, 29_200, 14_600, {}),
        "images-fn-13": (2048, 200, False, 292_000, 1_460_000, {}),
        "search-fn-14": (2048, 1400, None, 15_330_000, 15_330_000, {})}
    loads = [i.function_load for i in items.values() if i.kind == "function_app"]
    assert all(load.average_gb < load.busy_gb < load.busiest_gb for load in loads)


def test_the_expected_answers_are_those_of_the_table():
    _, expected = examples()
    d2 = ["resize:Standard_D2s_v5", "resize:Standard_D2as_v5"]
    d4 = ["resize:Standard_D4s_v5", "resize:Standard_D4as_v5"]
    assert {n: (e["outcome"], e["options"]) for n, e in expected.items()} == {
        "web-vm-01": ("modify", d2), "shop-vm-02": ("keep", None),
        "api-vm-03": ("modify", None), "orders-vm-04": ("modify", d4),
        "files-vm-05": ("modify", None), "mail-vm-06": ("insufficient_data", None),
        "billing-vm-07": ("keep", None), "hr-vm-08": ("shutdown", None),
        "docs-vm-09": (["keep", "modify"], None), "quotes-vm-10": ("migrate", None),
        "stock-vm-11": (["keep", "modify"], None), "forms-fn-12": ("keep", None),
        "images-fn-13": ("modify", ["memory:512"]), "search-fn-14": ("migrate", None)}


def test_every_expected_change_can_be_chosen():
    items, expected = examples()
    checked = []
    for name, answer in expected.items():
        outcomes = answer["outcome"]                # one, or a list when several are right
        outcomes = [outcomes] if isinstance(outcomes, str) else outcomes
        changes = [outcome for outcome in outcomes if outcome in CHANGES]
        options = options_of(items[name], amd_cheaper) if changes else []
        fitting = {change: {o.id for o in options if o.action == change and o.fits}
                   for change in changes}
        assert all(fitting.values()), name          # each of them, not only one of the list
        assert set(answer["options"] or []) <= set().union(*fitting.values()), name
        checked += [(name, change) for change in fitting]
    assert {("docs-vm-09", "modify"), ("stock-vm-11", "modify")} <= set(checked)
    assert len(checked) == 10


def test_what_the_new_examples_leave_to_choose():
    """Turning off is open to both quiet VMs, so only the tag can tell them apart. The
    scheduler closes the move that is open to the other app."""
    items, _ = examples()
    fitting = {name: [o.id for o in options_of(item) if o.fits]
               for name, item in items.items() if not item.missing}
    assert "shutdown" in fitting["hr-vm-08"] and fitting["hr-vm-08"] == fitting["docs-vm-09"]
    assert "functions:flex-512" in fitting["quotes-vm-10"]
    assert fitting["forms-fn-12"] == ["keep"]
    assert fitting["images-fn-13"] == ["keep", "memory:512"]
    assert set(fitting["search-fn-14"]) == {"keep", "vm:Standard_D8s_v5", "vm:Standard_D8as_v5"}
    assert {o.expected["cpu"] for o in options_of(items["search-fn-14"])
            if o.action == "migrate"} == {38.1}
    moves = [o for o in options_of(items["stock-vm-11"]) if o.action == "migrate"]
    assert moves and all("scheduler" in o.problems[0] and not o.fits for o in moves)


@pytest.mark.parametrize("name, tag", [
    ("billing-vm-07", '"purpose": "disaster-recovery-standby"'),
    ("docs-vm-09", '"go-live": "2027-01-15"'),
    ("quotes-vm-10", '"traffic": "a few requests an hour"')])
def test_the_tag_that_decides_reaches_the_model(name, tag):
    items, _ = examples()
    [_, request] = start_messages(items[name], options_of(items[name]), [PASSAGE])
    assert tag in request.content


@pytest.mark.parametrize("name, facts", [
    ("quotes-vm-10", ["Code: a FastAPI web app; an automatic check for data kept in memory, "
                      "files written to the disk, local databases and background work found "
                      "nothing"]),
    ("stock-vm-11", ["Code: a FastAPI web app"]),
    ("search-fn-14", ["In use at once: 5.8 GB on average, 6.1 GB in the busiest hour "
                      "(the memory of all running instances together)",
                      "Code: an automatic check found only functions that are started by web "
                      "requests (HTTP triggers)"])])
def test_what_an_expected_answer_rests_on_reaches_the_model(name, facts):
    items, _ = examples()
    item = items[name]
    scan = scan_app(item.repo_path, item.app_path) if item.kind == "vm" else None
    [_, request] = start_messages(item, options_of(item), [PASSAGE], scan)
    assert [line for line in request.content.splitlines()
            if line.startswith(("In use at once:", "Code:"))] == facts


@pytest.mark.parametrize("name, files", [
    ("web-vm-01", {"infra/main.tf", ".github/workflows/deploy.yml"}),
    ("stock-vm-11", {"infra/main.tf"}),
    ("search-fn-14", {".github/workflows/deploy.yml"})])
def test_the_files_of_an_example_are_found_by_the_locator(name, files):
    assert shutil.which("rg"), "the locator needs ripgrep"
    items, _ = examples()
    found = find_files(items[name], "resize",
                       FakeListChatModel(responses=['{"final": []}']))
    assert found.status == "found"
    assert files <= {f.path for f in found.files}
