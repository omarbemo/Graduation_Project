"""The files of a move. The friend wrote the generator and its first tests."""
import asyncio
import hashlib
import importlib
import json
import shutil
import sys
import zipfile
from pathlib import Path

import pytest

from builders import VM_ID, vm
from optimizer import moves
from optimizer.calculator import vm_options
from optimizer.code_requirements import package_names
from optimizer.code_scan import scan_app
from optimizer.moves import CodeChanged, app_name, build_move, write_move
from optimizer.prices import FunctionPrices, NoPrice

OPTIMIZER = Path(__file__).resolve().parent.parent
EXAMPLE = OPTIMIZER / "examples" / "repos" / "orders-app"
FORM_FILE = OPTIMIZER / "settings_form" / "required_configuration.json"
FUNCTIONS = FunctionPrices(gb_second=0.000026, execution=0.0000004)
SUBSCRIPTION = VM_ID.split("/")[2]
APP = "from fastapi import FastAPI\n\napp = FastAPI()\n"


def hourly(size, region, windows, currency):
    if size != "Standard_D4s_v5":
        raise NoPrice(size)
    return .192


def chosen(repo, option_id="functions:flex-512", **changes):
    """The item, option and scan of a move, as the workflow has them."""
    item = vm(cpu=4, cpu_avg=2, cpu_max=6, repo_path=repo, **changes)
    scan = scan_app(repo, item.app_path)
    assert scan.blockers == []
    options = vm_options(item, hourly, scan, FUNCTIONS)
    [option] = [o for o in options if o.id == option_id]
    return item, option, scan


def moved(repo, option_id="functions:flex-512", **changes):
    """The move of the app in `repo`."""
    return build_move(*chosen(repo, option_id, **changes))


def make_repo(folder, files):
    for path, text in files.items():
        file = folder / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(text if isinstance(text, bytes) else text.encode())
    return folder


def contents(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes()
            for p in folder.rglob("*") if p.is_file()}


def written(move, folder):
    write_move(move, folder)
    return contents(folder)


@pytest.fixture
def repo(tmp_path):
    """A copy of the example app."""
    return Path(shutil.copytree(EXAMPLE, tmp_path / "repo"))


def test_the_new_files_of_the_example(repo):
    move = moved(repo)
    assert (move.name, move.root, move.auth) == ("web-vm-01-func", "backend", "function")
    assert sorted(move.files) == ["backend/function_app.py", "backend/host.json",
                                  "backend/requirements.txt"]
    assert move.files["backend/function_app.py"] == (
        "import azure.functions as func\nfrom main import app as api\n\n"
        "app = func.AsgiFunctionApp(app=api, http_auth_level=func.AuthLevel.FUNCTION)\n")
    assert json.loads(move.files["backend/host.json"]) == {
        "version": "2.0", "extensions": {"http": {"routePrefix": ""}}}
    assert move.files["backend/requirements.txt"] == "fastapi\nazure-functions>=1.21,<2\n"


def test_what_is_written_and_what_is_left_alone(repo, tmp_path):
    before = contents(repo)
    move = moved(repo)
    out = written(move, tmp_path / "moves" / move.name)
    assert contents(repo) == before
    assert sorted(out) == [
        "code_changes/backend/function_app.py", "code_changes/backend/host.json",
        "code_changes/backend/requirements.txt", "execution_plan.json", "move.zip",
        "required_configuration.json"]
    for path, text in move.files.items():
        assert out[f"code_changes/{path}"] == text.encode()
    assert json.loads(out["required_configuration.json"]) == move.configuration
    assert json.loads(out["execution_plan.json"]) == move.plan
    with zipfile.ZipFile(tmp_path / "moves" / move.name / "move.zip") as archive:
        assert {n: archive.read(n) for n in archive.namelist()} == {
            n: data for n, data in out.items() if n != "move.zip"}


def test_a_second_move_is_not_mixed_into_the_first(repo, tmp_path):
    move = moved(repo)
    write_move(move, tmp_path / "out")
    with pytest.raises(FileExistsError):
        write_move(move, tmp_path / "out")


def test_the_settings_are_in_the_shape_that_the_form_reads(repo):
    expected = json.loads(FORM_FILE.read_text())
    assert moved(repo).configuration == expected


def test_a_setting_with_a_default_is_not_required(repo):
    with (repo / "backend" / "main.py").open("a") as file:
        file.write('\nkey = os.getenv("API_KEY", "never-copy")\n'
                   'size = os.getenv("PAGE_SIZE", "17")\n')
    settings = {s["key"]: s for s in moved(repo).configuration["environmentVariables"]}
    assert not settings["API_KEY"]["required"] and settings["API_KEY"]["sensitive"]
    assert not settings["PAGE_SIZE"]["required"] and settings["DATABASE_HOST"]["required"]
    assert settings["DATABASE_PORT"]["validation"] == {"min": 1, "max": 65535}


def test_no_value_and_no_azure_id_reaches_any_output(repo, tmp_path):
    (repo / "backend" / ".env").write_text("DATABASE_PASSWORD=never-copy")
    (repo / "backend" / "settings.py").write_text(
        "from os import getenv\nkey = getenv('API_KEY', 'never-copy')\n")
    with (repo / "backend" / "main.py").open("a") as file:
        file.write("\nimport settings\n")
    move = moved(repo)
    assert "API_KEY" in [s["key"] for s in move.configuration["environmentVariables"]]
    out = written(move, tmp_path / "out")
    with zipfile.ZipFile(tmp_path / "out" / "move.zip") as archive:
        out.update({f"zip/{n}": archive.read(n) for n in archive.namelist()})
    for data in [*(d for n, d in out.items() if n != "move.zip"),
                 move.model_dump_json().encode()]:
        assert b"never-copy" not in data
        assert b"/subscriptions/" not in data and SUBSCRIPTION.encode() not in data


def test_a_name_region_or_id_that_gives_away_the_subscription_is_hidden(repo):
    move = moved(repo, id=VM_ID, name=VM_ID, region=SUBSCRIPTION)
    text = move.model_dump_json()
    assert SUBSCRIPTION not in text and "/subscriptions/" not in text
    assert move.name == "app-func"
    assert move.plan["sourceResourceId"] == "(hidden)"


def test_each_step_waits_only_for_earlier_ones_and_the_vm_goes_last(repo):
    plan = moved(repo).plan
    assert (plan["planVersion"], plan["status"]) == (1, "REVIEW_REQUIRED")
    assert (plan["sourceResourceId"], plan["target"]) == ("vm-1", "web-vm-01-func")
    seen = set()
    for step in plan["steps"]:
        assert set(step["dependsOn"]) <= seen
        seen.add(step["id"])
    last = plan["steps"][-1]
    assert (last["id"], last["requiresApproval"]) == ("DEALLOCATE_VM", True)
    assert last["parameters"]["resourceId"] == "vm-1"


@pytest.mark.parametrize("option_id, memory", [("functions:flex-512", 512),
                                               ("functions:flex-2048", 2048)])
def test_the_plan_names_the_app_and_its_size(repo, option_id, memory):
    steps = {s["id"]: s["parameters"] for s in moved(repo, option_id).plan["steps"]}
    create = steps["PROVISION_FLEX_APP"]
    assert (create["app"], create["region"], create["instanceMemoryMB"]) == (
        "web-vm-01-func", "eastus", memory)


def test_the_plan_checks_the_files_that_were_read_and_written(repo):
    move = moved(repo)
    steps = {s["id"]: s["parameters"] for s in move.plan["steps"]}

    def digest(data):
        return hashlib.sha256(data).hexdigest()

    assert steps["VERIFY_REPOSITORY"]["files"] == {
        path: digest((repo / path).read_bytes())
        for path in ("backend/main.py", "backend/requirements.txt")}
    assert {f["path"]: (f["operation"], f["sha256"])
            for f in steps["CREATE_PULL_REQUEST"]["files"]} == {
        path: ("MODIFY" if path.endswith(".txt") else "CREATE", digest(text.encode()))
        for path, text in move.files.items()}


@pytest.mark.parametrize("auth, level", [("function", "FUNCTION"), ("anonymous", "ANONYMOUS")])
def test_who_may_call_the_app(repo, auth, level):
    move = moved(repo, functions_auth=auth)
    assert move.auth == auth
    assert f"func.AuthLevel.{level})" in move.files["backend/function_app.py"]


def test_a_package_layout_is_imported_with_its_full_name(tmp_path):
    repo = make_repo(tmp_path / "repo", {"app/__init__.py": "", "app/main.py": APP,
                                         "requirements.txt": "fastapi\n"})
    move = moved(repo)
    assert move.root == ""
    assert "from app.main import app as api\n" in move.files["function_app.py"]
    assert sorted(move.files) == ["function_app.py", "host.json", "requirements.txt"]
    assert move.plan["steps"][2]["parameters"]["root"] == "."


@pytest.mark.parametrize("before, after", [
    (b"# web\r\nfastapi==0.115.0  # pinned\r\n\r\nuvicorn\r\n",
     "# web\r\nfastapi==0.115.0  # pinned\r\n\r\nuvicorn\r\nazure-functions>=1.21,<2\r\n"),
    (b"fastapi", "fastapi\nazure-functions>=1.21,<2\n"),
    (b"\xef\xbb\xbffastapi\n# azure-functions is added by the move\n",
     "fastapi\n# azure-functions is added by the move\nazure-functions>=1.21,<2\n"),
    (b"fastapi\nazure-functions-durable\n",
     "fastapi\nazure-functions-durable\nazure-functions>=1.21,<2\n"),
])
def test_requirements_keep_their_lines_and_get_the_package_once(tmp_path, before, after):
    repo = make_repo(tmp_path / "repo", {"main.py": APP, "requirements.txt": before})
    out = written(moved(repo), tmp_path / "out")
    assert out["code_changes/requirements.txt"] == after.encode()


@pytest.mark.parametrize("line", ["azure-functions", "Azure_Functions==1.21.0",
                                  "  azure.functions >= 1.0  # ours"])
def test_requirements_that_have_the_package_are_not_changed(tmp_path, line):
    repo = make_repo(tmp_path / "repo",
                     {"main.py": APP, "requirements.txt": f"fastapi\n{line}\n"})
    assert sorted(moved(repo).files) == ["function_app.py", "host.json"]


def test_no_files_for_code_with_a_blocker(tmp_path):
    repo = make_repo(tmp_path / "repo", {"main.py": APP, "host.json": "{}",
                                         "requirements.txt": "fastapi\n"})
    item = vm(cpu=4, cpu_avg=2, cpu_max=6, repo_path=repo)
    scan = scan_app(repo)
    option = vm_options(item, hourly, scan, FUNCTIONS)[-1]
    with pytest.raises(ValueError, match="blocker"):
        build_move(item, option, scan)


@pytest.mark.parametrize("name, expected", [
    ("web-vm-01", "web-vm-01-func"),
    ("Web VM/01", "web-vm-01-func"),
    ("web vm/01", "web-vm-01-func"),
    ("orders-func", "orders-func"),
    ("..", "app-func"),
    ("1", "app-1-func"),
    ("خادم الويب", "app-func"),
    ("a" * 80, "a" * 55 + "-func"),
    ("a" * 54 + "-b", "a" * 54 + "-func"),
])
def test_app_name(name, expected):
    assert app_name(name) == expected
    assert 2 <= len(expected) <= 60


def test_the_started_example_answers_as_before(repo, tmp_path, monkeypatch):
    # Only our own example is ever run, never a customer's code.
    import azure.functions as func
    from fastapi.testclient import TestClient

    move = moved(repo)
    write_move(move, tmp_path / "out")
    shutil.copytree(tmp_path / "out" / "code_changes", repo, dirs_exist_ok=True)
    monkeypatch.syspath_prepend(str(repo / "backend"))
    for name in ("main", "function_app"):
        monkeypatch.delitem(sys.modules, name, raising=False)

    api = importlib.import_module("main").app
    app = importlib.import_module("function_app").app
    [handler] = app.get_functions()
    handler = handler.get_user_function()

    async def compare():
        for path in ["/health", "/orders", "/missing"]:
            expected = TestClient(api).get(path)
            request = func.HttpRequest("GET", "https://test.local" + path, body=b"")
            response = await handler(request, None)
            assert response.status_code == expected.status_code
            assert json.loads(response.get_body()) == expected.json()

    try:
        asyncio.run(compare())
    finally:
        for name in ("main", "function_app"):
            sys.modules.pop(name, None)


def append(file, text):
    with file.open("a") as out:
        out.write(text)


@pytest.mark.parametrize("change", [
    lambda app: append(app / "main.py",
                       '\n@app.websocket("/ws")\nasync def ws(socket): pass\n'),
    lambda app: append(app / "main.py", '\nkey = os.environ["NEW_KEY"]\n'),
    lambda app: append(app / "main.py", "# only a comment\n"),
    lambda app: append(app / "requirements.txt", "\ntorch\n"),
    lambda app: append(app / "requirements.txt",
                       "\n# https://me:secret@example.com/simple\n"),
    lambda app: (app / "host.json").write_text("{}"),
    lambda app: (app / "main.py").unlink(),
], ids=["websocket", "setting", "comment", "package", "password", "functions file", "deleted"])
def test_no_files_when_the_code_changed_after_the_check(repo, change):
    checked_before = chosen(repo)
    change(repo / "backend")
    with pytest.raises(CodeChanged, match="changed since it was checked"):
        build_move(*checked_before)


def test_no_files_when_the_code_changes_during_the_second_check(repo, monkeypatch):
    checked_before = chosen(repo)

    def scan_then_edit(*args):
        scan = scan_app(*args)
        append(repo / "backend" / "main.py", "\n# edited\n")
        return scan

    monkeypatch.setattr(moves, "scan_app", scan_then_edit)
    with pytest.raises(CodeChanged, match="changed since it was checked"):
        build_move(*checked_before)


@pytest.mark.parametrize("before", ["fastapi \\\n", "fastapi \\", "fastapi \\\r\n"])
def test_a_line_that_goes_on_does_not_swallow_the_new_package(tmp_path, before):
    repo = make_repo(tmp_path / "repo", {"main.py": APP, "requirements.txt": before})
    after = moved(repo).files["requirements.txt"]
    assert after.startswith(before)
    assert list(package_names(after)) == ["fastapi", "azure-functions"]


@pytest.mark.parametrize("line", ['azure-functions; python_version < "3.9"',
                                  'Azure_Functions >= 1.0 ; sys_platform == "win32"  # old'])
def test_a_package_for_some_machines_only_does_not_count_as_listed(tmp_path, line):
    before = f"fastapi\n{line}\n"
    repo = make_repo(tmp_path / "repo", {"main.py": APP, "requirements.txt": before})
    assert moved(repo).files["requirements.txt"] == f"{before}azure-functions>=1.21,<2\n"


@pytest.mark.parametrize("parents", ["", "moves"])
def test_a_move_that_cannot_be_written_leaves_nothing(repo, tmp_path, monkeypatch, parents):
    move = moved(repo)
    out = tmp_path / "out"
    out.mkdir()

    def full(*args, **kwargs):
        raise OSError("no space left")

    monkeypatch.setattr(moves.ZipFile, "write", full)
    with pytest.raises(OSError, match="no space"):
        write_move(move, out / parents / move.name)
    assert list(out.iterdir()) == []


def test_an_empty_folder_in_the_way_is_refused_and_nothing_is_left_beside(repo, tmp_path):
    move = moved(repo)
    out = tmp_path / "out"
    (out / "taken").mkdir(parents=True)
    with pytest.raises(FileExistsError):
        write_move(move, out / "taken")
    write_move(move, out / move.name)
    assert sorted(p.name for p in out.iterdir()) == ["taken", move.name]
    assert list((out / "taken").iterdir()) == []


def test_the_plan_takes_the_memory_from_the_option(repo):
    item, option, scan = chosen(repo)
    move = build_move(item, option.model_copy(update={"id": "functions:other",
                                                      "memory_gib": 4}), scan)
    steps = {s["id"]: s["parameters"] for s in move.plan["steps"]}
    assert steps["PROVISION_FLEX_APP"]["instanceMemoryMB"] == 4096
