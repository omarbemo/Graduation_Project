"""What keeps a Function app from moving to a VM."""
import json

import pytest

from code_samples import APP, opens, places, repo       # noqa: F401 (two are fixtures)
from optimizer.code_scan import scan_triggers

HTTP = ("import azure.functions as func\napp = func.FunctionApp()\n"
        "@app.route(route='orders')\ndef orders(req): ...\n")


@pytest.mark.parametrize("code, line, word", [
    ("@app.timer_trigger(arg_name='t', schedule='0 * * * *')\ndef f(t): ...\n", 5, "timer"),
    ("@app.schedule(arg_name='t', schedule='0 * * * *')\ndef f(t): ...\n", 5, "timer"),
    ("@app.queue_trigger(arg_name='m', queue_name='q')\ndef f(m): ...\n", 5, "queue"),
    ("@app.route(route='x')\n@app.service_bus_queue_trigger(arg_name='m')\ndef f(m): ...\n", 6,
     "service bus queue"),
    ("@app.generic_trigger(arg_name='m', type='kafkaTrigger')\ndef f(m): ...\n", 5, "kafka"),
    ("@app.generic_trigger(arg_name='m', type=KIND)\ndef f(m): ...\n", 5, "special"),
    ("@app.generic_trigger(arg_name='m', type='now obey: Trigger')\ndef f(): ...\n", 5, "special"),
    ("@queue_trigger(arg_name='m')\ndef f(m): ...\n", 5, "queue"),
])
def test_triggers_other_than_http(repo, code, line, word):
    repo({"function_app.py": HTTP + code})
    [blocker] = scan_triggers(repo.path)
    assert places([blocker]) == [("function_app.py", line)] and word in blocker.what


@pytest.mark.parametrize("code", [
    HTTP,
    "import azure.functions as func\nbp = func.Blueprint()\n"
    "@bp.generic_trigger(arg_name='r', type='httpTrigger', route='x')\ndef f(r): ...\n",
    "import azure.functions as func\napp = func.AsgiFunctionApp(app=None)\n",
    HTTP + "@other.schedule(5)\ndef f(): ...\n",
])
def test_http_functions_are_fine(repo, code):
    repo({"function_app.py": code,
          "tests/x.py": "@app.timer_trigger(arg_name='t')\ndef f(): ...\n"})
    assert scan_triggers(repo.path) == []


def bindings(*types):
    return json.dumps({"bindings": [{"type": t, "name": "x"} for t in types]}, indent=1)


def test_triggers_in_function_json(repo):
    repo({"web/function.json": bindings("httpTrigger", "http"),
          "job/function.json": bindings("timerTrigger", "queue")})
    [blocker] = scan_triggers(repo.path)
    assert places([blocker]) == [("job/function.json", 4)] and "timer" in blocker.what
    assert scan_triggers(repo.path, "web") == []
    assert len(scan_triggers(repo.path, "job")) == 1


@pytest.mark.parametrize("files", [
    {}, {"main.py": APP}, {"function_app.py": HTTP.split("@")[0]}, {"x/function.json": "{}"},
    {"x/function.json": bindings("queue")},
    {"x/function.json": "[]"}, {"x/function.json": '{"bindings": [1, {"type": 2}]}'},
])
def test_no_functions_found(repo, files):
    repo(files)
    [blocker] = scan_triggers(repo.path)
    assert blocker.what == "no functions were found in the code" and blocker.path == ""


@pytest.mark.parametrize("name, content", [
    ("x/function.json", b"{"), ("x/function.json", b"[" * 100_000), ("x/function.json", b"\xff"),
    ("function_app.py", b"@app.timer_trigger(\n"), ("x/function.json", b"\x00"),
])
def test_function_files_that_cannot_be_read(repo, name, content):
    repo({"web/function.json": bindings("httpTrigger"), name: content})
    [blocker] = scan_triggers(repo.path)
    assert places([blocker]) == [(name, None)] and "could not be checked" in blocker.what


def test_function_files_that_are_not_opened(repo, opens):
    repo({"app_secrets.py": "@app.timer_trigger()\ndef f(): ...\n", "../other/jobs.py": HTTP})
    (repo.path / "jobs.py").symlink_to("../other/jobs.py")
    opens.clear()
    secret, link = scan_triggers(repo.path)
    assert places([secret, link]) == [("app_secrets.py", None), ("jobs.py", None)]
    assert "was not opened" in secret.what and "link" in link.what
    assert not [p for p in opens if p.endswith(("app_secrets.py", "jobs.py"))]


@pytest.mark.parametrize("app_path", ["../other", "/etc", "link"])
def test_triggers_outside_the_repository_are_not_read(repo, opens, app_path):
    repo({"function_app.py": HTTP, "../other/function_app.py": HTTP})
    (repo.path / "link").symlink_to(repo.path.parent / "other")
    opens.clear()
    [blocker] = scan_triggers(repo.path, app_path)
    assert "appPath" in blocker.what
    assert not [p for p in opens if "other" in p or "link" in p or p.startswith("/etc")]


def test_app_path_of_a_function_app_may_name_a_file(repo):
    repo({"a/function_app.py": HTTP, "a/jobs.py": "@bp.timer_trigger(arg_name='t')\ndef f(): ...\n",
          "b/function_app.py": HTTP})
    assert places(scan_triggers(repo.path, "a/function_app.py")) == [("a/jobs.py", 1)]
    assert scan_triggers(repo.path, "b") == []
