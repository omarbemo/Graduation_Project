"""Each test writes a small app and reads it with the scan. Nothing here is run."""
import hashlib
import os
import time
from pathlib import Path

import pytest

import optimizer.code_reader as code_reader
import optimizer.code_scan as code_scan
from code_samples import (APP, opens, places, repo, scan,        # noqa: F401 (two are fixtures)
                          settings)
from optimizer.code_scan import scan_app, scan_triggers

BASE = "from pydantic_settings import BaseSettings, SettingsConfigDict\n"
FIELD = "from pydantic import AliasChoices, Field\n"
ORDERS = Path(__file__).parents[1] / "examples/repos/orders-app"


# Finding the app

@pytest.mark.parametrize("code, name", [
    ("from fastapi import FastAPI\napp = FastAPI(title='x')\n", "app"),
    ("from fastapi import FastAPI as F\nweb: F = F()\n", "web"),
    ("import fastapi\nif True:\n    api = fastapi.FastAPI()\n", "api"),
    ("import fastapi as fa\napi = other = fa.FastAPI()\n", "api"),
    ("from fastapi import *\napi = FastAPI()\n", "api"),
    ("from fastapi import FastAPI\ndef create():\n    made = FastAPI()\n    return made\n"
     "app = create()\n", "app"),
    ("from fastapi import FastAPI\ndef create(x) -> FastAPI:\n    return FastAPI()\n"
     "app = create(1)\n", "app"),
])
def test_the_app_is_found_through_aliases(repo, code, name):
    repo({"requirements.txt": "fastapi", "main.py": code})
    result = scan_app(repo.path)
    assert (result.entry, result.module, result.app_object) == ("main.py", "main", name)
    assert (result.blockers, result.warnings) == ([], [])


@pytest.mark.parametrize("files", [
    {},
    {"main.py": "print('FastAPI')\n"},
    {"README.md": "app = FastAPI(\n", ".main.py": APP, "large.py": "x = 1\n" * 350_000},
    {"main.py": "from fastapi import FastAPI\ndef create():\n    app = FastAPI()\n"
                "    x = app.title\n    return x\napp = create()\n"},
    {"main.py": "from fastapi import FastAPI\ndef create():\n    app = FastAPI()\n"},
    {"main.py": "class FastAPI: ...\napp = FastAPI()\n"},
    {"main.py": "from fastapi import FastAPI\ndef title(app: FastAPI):\n    FastAPI()\n"
                "    return app.title\nname = title(1)\n"},
    {f"{folder}/main.py": APP for folder in (
        ".hidden", "tests", "test", "venv", "node_modules", "dist", "build",
        "lib/site-packages/x", "__pycache__")},
])
def test_no_app_asks_for_app_path(repo, files):
    repo(files)
    result = scan_app(repo.path)
    [blocker] = result.blockers
    assert result.entry is None and "appPath" in blocker.what
    assert (blocker.path, blocker.line) == ("", None)


@pytest.mark.parametrize("files, name", [
    ({"main.py": "from flask import Flask\napp = Flask(__name__)\n"}, "Flask"),
    ({"shop/wsgi.py": "from django.core.wsgi import get_wsgi_application\n"}, "Django"),
    ({"a.py": "import flask\n", "old.py": "import flask\nprint 'x'\n"}, "Flask"),
])
def test_an_app_that_is_not_made_with_fastapi(repo, files, name):
    repo({"requirements.txt": "flask\ndjango\n", **files})
    result = scan_app(repo.path)
    what = result.blockers[0].what
    assert result.entry is None and name in what and "only FastAPI apps" in what
    assert "appPath" not in "".join(b.what for b in result.blockers)


@pytest.mark.parametrize("files", [
    {"main.py": "from flask import Flask\n", "api.py": "from fastapi import FastAPI\n"},
    {"main.py": "import flask_cors\n"}, {"tests/web.py": "import flask\n"}])
def test_a_repository_that_may_still_have_a_fastapi_app(repo, files):
    repo(files)
    assert "appPath" in scan_app(repo.path).blockers[0].what


def test_several_apps_are_listed_up_to_five(repo):
    repo({f"s{n}/main.py": APP for n in range(7)})
    result = scan_app(repo.path)
    [blocker] = result.blockers
    assert result.entry is None and "appPath" in blocker.what
    assert "s0/main.py" in blocker.what and "s4/main.py" in blocker.what
    assert "s5/main.py" not in blocker.what and "2 more" in blocker.what
    assert "the right file" in blocker.what


def test_several_apps_in_one_file(repo):
    result = scan(repo, "admin = FastAPI()\n", "main.py")
    [blocker] = result.blockers
    assert result.entry is None and "file with one app" in blocker.what
    assert "main.py (app), main.py (admin);" in blocker.what


def test_an_app_mounted_in_another_is_part_of_it(repo):
    result = scan(repo, "admin = FastAPI()\napp.mount('/admin', admin)\n")
    assert (result.app_object, result.blockers) == ("app", [])


@pytest.mark.parametrize("app_path", ["b", "b/", "./b", "b/main.py"])
def test_app_path_names_a_file_or_a_folder(repo, app_path):
    repo({f"{name}/{file}": text for name in "ab"
          for file, text in (("main.py", APP), ("requirements.txt", "fastapi"))})
    result = scan_app(repo.path, app_path)
    assert (result.entry, result.root, result.module) == ("b/main.py", "b", "main")
    assert result.blockers == []


@pytest.mark.parametrize("app_path", ["", ".", None])
def test_an_empty_app_path_means_the_whole_repository(repo, app_path):
    assert scan(repo, app_path=app_path).entry == "main.py"


@pytest.mark.parametrize("app_path", ["../other", "/etc", "link", "link/main.py", "linked.py",
                                      "inside/../../other", "missing", "a\0b", "\ud800",
                                      "requirements.txt", "tests"])
def test_nothing_outside_the_repository_is_read(repo, opens, app_path):
    repo({"requirements.txt": "fastapi", "main.py": APP, "inside/x.py": "", "tests/a.py": APP,
          "../other/main.py": APP, "../other/requirements.txt": "fastapi"})
    (repo.path / "link").symlink_to(repo.path.parent / "other")
    (repo.path / "linked.py").symlink_to(repo.path.parent / "other/main.py")
    opens.clear()
    result = scan_app(repo.path, app_path)
    [blocker] = result.blockers
    assert result.entry is None and result.files == [] and "appPath" in blocker.what
    result.model_dump_json()
    assert not [p for p in opens if "other" in p or "link" in p or p.startswith("/etc")]


def test_an_absolute_app_path_is_refused_even_inside(repo):
    result = scan(repo, app_path=str(repo.path / "main.py"))
    assert result.entry is None and "appPath" in result.blockers[0].what


def test_a_repository_that_is_not_there(tmp_path):
    for path in (tmp_path / "missing", Path(__file__)):
        assert scan_app(path).blockers and scan_triggers(path)


# What was checked

def test_the_digests_of_the_files_that_were_read(repo):
    result = scan(repo, "import a\n", a="x = 1\n", unused="x = 1\n")
    assert result.digests == {
        path: hashlib.sha256((repo.path / path).read_bytes()).hexdigest()
        for path in ("a.py", "main.py", "requirements.txt")}
    before = result.digests
    assert scan(repo, "import a\n", a="x = 1  # new\n").digests["a.py"] != before["a.py"]
    assert scan(repo, "import a\n", a="x = 1\n", unused="y = 1\n").digests == before
    assert scan_app(repo.path, "none").digests == {}


def test_a_digest_is_of_the_text_that_was_checked(repo, monkeypatch):
    # Somebody saves the file again and again while the scan runs.
    read, parse, times, parsed = Path.read_bytes, code_reader._parse, [], []
    monkeypatch.setattr(Path, "read_bytes", lambda path: (
        times.append(path.name) or read(path) + b"# %d\n" % len(times)))
    monkeypatch.setattr(code_reader, "_parse", lambda code: parsed.append(code) or parse(code))
    result = scan(repo)
    assert result.digests["main.py"] == hashlib.sha256(parsed[0]).hexdigest()
    assert len(parsed) == 1 and times.count("requirements.txt") == 1


# The folder that becomes the Function app

def test_app_in_a_package_with_requirements_in_the_main_folder(repo):
    repo({"requirements.txt": "fastapi\n", "app/__init__.py": "",
          "app/main.py": "from fastapi import FastAPI\nfrom app.routes import router\n"
                         "app = FastAPI()\n",
          "app/routes.py": "router = None\n"})
    result = scan_app(repo.path)
    assert (result.entry, result.root, result.module, result.app_object) == (
        "app/main.py", "", "app.main", "app")
    assert result.files == ["app/__init__.py", "app/main.py", "app/routes.py"]
    assert result.blockers == []


def test_requirements_beside_an_app_that_imports_from_above(repo):
    # The case where the original generator made an app that does not start.
    repo({"app/requirements.txt": "fastapi\n",
          "app/main.py": "from fastapi import FastAPI\nfrom app.routes import router\n"
                         "app = FastAPI()\n",
          "app/routes.py": "router = None\n"})
    [blocker] = scan_app(repo.path).blockers
    assert "app.routes" in blocker.what and (blocker.path, blocker.line) == ("app/main.py", 2)


def test_a_folder_that_works_further_up_is_used(repo):
    repo({"requirements.txt": "fastapi", "app/requirements.txt": "fastapi",
          "app/main.py": APP + "from app.routes import router\n", "app/routes.py": ""})
    result = scan_app(repo.path)
    assert (result.root, result.module, result.blockers) == ("", "app.main", [])


@pytest.mark.parametrize("line", ["from .routes import router", "from . import routes",
                                  "from .. import app"])
def test_a_relative_import_needs_the_folder_above(repo, line):
    repo({"app/requirements.txt": "fastapi", "app/main.py": APP + line + "\n",
          "app/routes.py": ""})
    [blocker] = scan_app(repo.path).blockers
    assert places([blocker]) == [("app/main.py", 3)] and "import" in blocker.what


def test_relative_imports_work_from_the_folder_above(repo):
    repo({"requirements.txt": "fastapi",
          "app/main.py": APP + "from .api import users\nfrom .core.db import engine as e\n",
          "app/api/__init__.py": "from ..core import config\n", "app/api/users.py": "",
          "app/core/db.py": "", "app/core/config.py": "", "app/core/unused.py": ""})
    result = scan_app(repo.path)
    assert result.blockers == [] and result.root == ""
    assert result.files == ["app/api/__init__.py", "app/api/users.py", "app/core/config.py",
                            "app/core/db.py", "app/main.py"]


def test_an_app_in_the_init_file_of_a_package(repo):
    repo({"requirements.txt": "fastapi", "app/__init__.py": APP + "from . import routes\n",
          "app/routes.py": "", "app/requirements.txt": "fastapi"})
    result = scan_app(repo.path)
    assert (result.entry, result.module, result.blockers) == ("app/__init__.py", "app", [])
    assert result.files == ["app/__init__.py", "app/routes.py"]


def test_requirements_missing(repo):
    repo({"main.py": APP + "import threading\nthreading.Thread()\n"})
    first, second = scan_app(repo.path).blockers       # the code is scanned all the same
    assert "requirements.txt" in first.what and places([first]) == [("", None)]
    assert places([second]) == [("main.py", 4)]


@pytest.mark.parametrize("folder", ["my-app", "class"])
def test_a_folder_that_python_cannot_import(repo, folder):
    repo({"requirements.txt": "fastapi", f"{folder}/main.py": APP})
    [blocker] = scan_app(repo.path).blockers
    assert folder in blocker.what and blocker.path == f"{folder}/main.py"


def test_a_missing_part_of_a_local_package(repo):
    result = scan(repo, "from app.missing import x\n", **{"app/__init__": ""})
    [blocker] = result.blockers
    assert "app.missing" in blocker.what and blocker.line == 3


def test_a_module_elsewhere_in_the_repository(repo):
    result = scan(repo, "import common.db\n", **{"libs/common/db": ""})
    assert "common" in result.blockers[0].what and places(result.blockers) == [("main.py", 3)]


@pytest.mark.parametrize("code, files", [
    ("import jwt\n", {"core/jwt": ""}),                      # comes from the package pyjwt
    ("from jose import x\n", {"core/jose": ""}),             # from python-jose
    ("import redis\n", {"docker/redis/check": ""}),
    ("import weaviate\n", {"core/weaviate": ""}),            # from weaviate-client
    ("import logging\n", {"core/logging": ""}),              # comes with Python
    ("import alembic.config\n", {"alembic/env": ""}),        # a folder, but no package
    ("import numpy\n", {}),
    ("import faker\n", {"tests/faker": ""}),
    ("try:\n    from app._version import v\nexcept:\n    v = ''\n", {"app/__init__": ""}),
    ("try:\n    from app._version import v\nexcept ImportError:\n    v = ''\n",
     {"app/__init__": ""}),
    ("from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from app.gone import X\n",
     {"app/__init__": ""}),
])
def test_imports_that_are_no_problem(repo, code, files):
    repo({"requirements.txt": "fastapi\npyjwt\npython-jose[cryptography]\nredis>=5\nalembic\n"
                                  "weaviate-client\n",
          "main.py": APP + code, **{f"{name}.py": text for name, text in files.items()}})
    assert scan_app(repo.path).blockers == []


def test_a_package_with_a_similar_name_does_not_hide_a_local_folder(repo):
    repo({"requirements.txt": "fastapi\napi-analytics\n", "api/routes.py": THREAD,
          "main.py": APP + "from api.routes import work\n"})
    result = scan_app(repo.path)
    assert result.files == ["api/routes.py", "main.py"]
    assert places(result.blockers) == [("api/routes.py", 3)]


def test_a_local_file_hides_a_package_of_the_same_name(repo):
    repo({"requirements.txt": "fastapi\nredis", "main.py": APP + "import redis\n",
          "redis.py": THREAD})
    assert places(scan_app(repo.path).blockers) == [("redis.py", 3)]


def test_a_file_wins_over_a_folder_of_the_same_name(repo):
    result = scan(repo, "import routes\n", routes="", **{"routes/old": "import threading\n"})
    assert result.files == ["main.py", "routes.py"] and result.blockers == []


def test_a_circular_import_ends(repo):
    result = scan(repo, "import a\n", a="import b\nimport main\n",
                  b="from a import *\nfrom b import *\nimport b\n")
    assert result.files == ["a.py", "b.py", "main.py"] and result.blockers == []


@pytest.mark.parametrize("line", ["from core import app", "from shop import app",
                                  "import core\napp = core.app"])
def test_a_file_that_adds_to_the_app_from_outside(repo, line):
    # Moved without main.py, the app would start and answer nothing.
    repo({"requirements.txt": "fastapi", "core.py": APP + "import shop\n",
          "shop.py": "from core import app\n",
          "main.py": line + "\n@app.get('/')\ndef home(): ...\napp.include_router(app)\n"})
    result = scan_app(repo.path)
    [blocker] = result.blockers
    assert result.entry == "core.py" and "core.py" in blocker.what
    assert places([blocker]) == [("main.py", 2 + line.count("\n"))]


OUTSIDE = {
    "from another main folder": (
        {"src/core.py": APP, "src/main.py": "from core import app\napp.include_router(1)\n"},
        "src/main.py", 2),
    "by its full name": (
        {"src/core.py": APP, "src/main.py": "from src.core import app\napp.include_router(1)\n"},
        "src/main.py", 2),
    "relative": (
        {"src/core.py": APP, "src/main.py": "from .core import app\napp.include_router(1)\n"},
        "src/main.py", 2),
    "with a star": (
        {"core.py": APP, "main.py": "from core import *\n@app.get('/')\ndef f(): ...\n"},
        "main.py", 2),
    "above the root": (
        {"requirements.txt": "", "app/requirements.txt": "fastapi", "app/main.py": APP,
         "server.py": "from app.main import app as web\n@web.get('/')\ndef f(): ...\n"},
        "server.py", 2),
    "from beside the root": (
        {"src/core.py": APP, "deploy/run.py": "from core import app\napp.mount('/', 1)\n"},
        "deploy/run.py", 2),
    "through a function": (
        {"core.py": APP, "setup_app.py": "def setup(app):\n    app.include_router(1)\n",
         "main.py": "from core import app\nfrom setup_app import setup\nsetup(app)\n"},
        "main.py", 3),
    "through a function, by name": (
        {"core.py": APP, "main.py": "import core\nfrom x import setup\nsetup(api=core.app)\n"},
        "main.py", 3),
    "handed on outside": (
        {"core.py": APP, "a.py": "from core import app\n",
         "main.py": "from a import app\napp.include_router(1)\n"}, "main.py", 2),
    "not readable": (
        {"core.py": APP, "main.py": "from core import app\napp.include_router(\n"},
        "main.py", None),
}


@pytest.mark.parametrize("files, path, line", OUTSIDE.values(), ids=OUTSIDE)
def test_every_way_to_add_to_the_app_from_outside(repo, files, path, line):
    repo({"requirements.txt": "fastapi", **files})
    (repo.path / "requirements.txt").unlink() if files.get("requirements.txt") == "" else None
    [blocker] = scan_app(repo.path).blockers
    assert places([blocker]) == [(path, line)]


@pytest.mark.parametrize("files", [
    # Another service with an app of the same name.
    {"b/main.py": APP, "b/run.py": "from main import app\napp.include_router(1)\n"},
    {"b/main.py": "app = 1\n", "b/run.py": "from .main import app\nsetup(app)\n"},
    {"a/x.py": "from main import helper\nhelper.get(1)\napp = 1\n"},
    {"x.py": "from other.main import app\napp.include_router(1)\n"},
    {"a/main_test.py": "from main import app\nprepare(app)\n",
     "a/test_main.py": "from main import app\nprepare(app)\n",
     "a/conftest.py": "from main import app\nprepare(app)\n"},
    {"a/serve.py": "import uvicorn\nfrom main import app\nprint(app)\nuvicorn.run(app)\n"
                   "uvicorn.run(app=app)\n"},
    {"a/lambda.py": "from mangum import Mangum\nfrom main import app\nh = Mangum(app)\n"},
    {"old.py": "from other import app\nprint 'main'\n"},
])
def test_files_outside_that_do_not_add_to_the_app(repo, files):
    repo({"a/requirements.txt": "fastapi", "a/main.py": APP, **files})
    assert scan_app(repo.path, "a").blockers == []


def test_a_long_line_outside_does_not_hang_the_scan(repo):
    repo({"worker.py": "app (\n" + "import " * 40_000, "other.py": "app (\nimport x, main\n"})
    start = time.perf_counter()
    assert places(scan(repo).blockers) == [("other.py", None)]
    assert time.perf_counter() - start < 3


def test_a_file_that_only_uses_the_app(repo):
    repo({"tests/test_app.py": "from main import app\n@app.get('/')\ndef f(): ...\n",
          "run.py": "import uvicorn\nfrom main import app\nprint(app.title, {}.get(1))\n"
                    "uvicorn.run(app)\n",
          "other.py": "app = object()\n@app.get('/')\ndef f(): ...\n# main\n"})
    assert scan(repo).blockers == []


THREAD = "from threading import Thread\ndef work():\n    Thread(target=print).start()\n"


def test_code_the_app_does_not_use_is_not_scanned(repo):
    result = scan(repo, **{"tools/worker": THREAD})
    assert (result.files, result.blockers) == (["main.py"], [])


@pytest.mark.parametrize("code, path", [
    ("from tools import worker\n", "tools/worker.py"),
    ("def later():\n    from tools.worker import work\n", "tools/worker.py"),
    ("import tests.worker\n", "tests/worker.py"),             # a skipped folder, but used
])
def test_code_the_app_uses_is_scanned(repo, code, path):
    result = scan(repo, code, **{path.removesuffix(".py"): THREAD})
    assert path in result.files and places(result.blockers) == [(path, 3)]


# What would break

BLOCKERS = [
    # background work
    ("import threading\nthreading.Thread(target=print).start()\n", 4,
     "may be stopped at any time after the request"),
    ("from threading import Thread as T\n\nT()\n", 5, "thread"),
    ("import threading as t\nclass Worker(t.Thread): ...\n", 4, "thread"),
    ("import threading\ngetattr(threading, 'Thread')()\n", 4, "thread"),
    ("from threading import *\nTimer(5, print)\n", 4, "timer"),
    ("import threading\nStart = threading.Thread\n", 4, "thread"),
    ("class A:\n    import threading as t\n    t.Thread()\n", 5, "thread"),
    ("def f():\n    def g():\n        import threading\n        threading.Timer(1, f)\n", 6,
     "timer"),
    ("import multiprocessing as mp\nmp.Process(target=print)\n", 4, "process"),
    ("from multiprocessing import Pool\nPool()\n", 4, "process"),
    ("from concurrent.futures import ProcessPoolExecutor\nProcessPoolExecutor()\n", 4, "process"),
    ("import concurrent.futures\nconcurrent.futures.ProcessPoolExecutor()\n", 4, "process"),
    ("import concurrent.futures as cf\ncf.ProcessPoolExecutor()\n", 4, "process"),
    ("import threading\ndef f(threading=threading.Thread): ...\n", 4, "thread"),
    ("import subprocess\nsubprocess.Popen(['x'])\n", 4, "program"),
    *[(f"import {name}\n", 3, name) for name in (
        "apscheduler", "schedule", "celery", "rq", "dramatiq", "huey", "rocketry")],
    ("from apscheduler.schedulers.background import BackgroundScheduler\n", 3, "apscheduler"),
    ("def f():\n    from celery import Celery\n", 4, "celery"),
    ("from fastapi_utils.tasks import repeat_every\n", 3, "fastapi_utils"),
    ("from fastapi_utils import tasks\n", 3, "fastapi_utils"),
    ("import asyncio\nasyncio.create_subprocess_exec('x')\n", 4, "program"),
    ("from arq import create_pool\n", 3, "arq"),
    ("from concurrent.futures import ThreadPoolExecutor\npool = ThreadPoolExecutor()\n", 4,
     "threads"),
    ("from concurrent.futures import *\nclass Jobs:\n    pool = ThreadPoolExecutor(4)\n", 5,
     "threads"),
    ("import concurrent.futures as cf\nclass Jobs:\n    def __init__(self):\n"
     "        self.pool = cf.ThreadPoolExecutor()\njobs = Jobs()\n", 6, "threads"),
    # only on Windows
    *[(f"import {name}\n", 3, "only on Windows") for name in (
        "win32com.client", "win32api", "win32con", "pythoncom", "pywintypes", "winreg", "winsound",
        "msvcrt", "wmi")],
    ("def f():\n    from win32com import client\n", 4, "win32com"),
    # connections and start or stop
    ("import socketio\nsocketio.AsyncServer()\n", 4, "WebSocket"),
    ("app.router.lifespan_context = print\n", 3, "starts or stops"),
    ("from tortoise.contrib.fastapi import register_tortoise as r\nr(app)\n", 4,
     "starts or stops"),
    ("@app.websocket('/ws')\nasync def ws(socket): ...\n", 3, "WebSocket"),
    ("app.add_api_websocket_route('/ws', print)\n", 3, "WebSocket"),
    ("from starlette.routing import WebSocketRoute\nWebSocketRoute('/ws', print)\n", 4,
     "WebSocket"),
    ("@app.on_event('startup')\ndef start(): ...\n", 3, "starts or stops"),
    ("app.add_event_handler('shutdown', print)\n", 3, "starts or stops"),
    ("from fastapi import APIRouter\nAPIRouter(lifespan=print)\n", 4, "starts or stops"),
    ("api = FastAPI\napi(on_startup=[print])\n", 4, "starts or stops"),
    # files
    ("import sqlite3\n", 3, "SQLite"),
    ("import aiosqlite as db\n", 3, "SQLite"),
    ("URL = 'sqlite:///./shop.db'\n", 3, "SQLite"),
    ("name = 'x'\nURL = f'sqlite+aiosqlite:///{name}'\n", 4, "SQLite"),
    ("import os\nos.getenv('URL', 'sqlite://')\n", 4, "keeps data in SQLite"),
    ("from tinydb import TinyDB\nTinyDB('never-copy.json')\n", 4, "TinyDB, in a file"),
    ("import tinydb\ndef f():\n    tinydb.TinyDB('/tmp/never-copy')\n", 5, "TinyDB"),
    ("import shelve\ndef f():\n    with shelve.open('never-copy') as d: ...\n", 5, "shelve"),
    ("import chromadb\nchromadb.PersistentClient(path='never-copy')\n", 4, "Chroma"),
    ("from duckdb import connect\nconnect('never-copy.duckdb')\n", 4, "DuckDB, in a file"),
    ("import duckdb\nduckdb.connect(database='never-copy.duckdb')\n", 4, "DuckDB"),
    ("import duckdb\ndef f(path):\n    duckdb.connect(path)\n", 5, "DuckDB"),
    *[(f"from {name} import *\n{use}('a')\n", 4, "in a file") for name, use in (
        ("tinydb", "TinyDB"), ("shelve", "open"), ("duckdb", "connect"),
        ("chromadb", "PersistentClient"))],
    ("def f(url):\n    a = url.startswith('sqlite')\n    return url == 'sqlite'\n", 4,
     "has code for SQLite"),
    ("def f():\n    with open('a.txt', 'w') as f: ...\n", 4, "file"),
    ("open('a.txt', mode='ab')\n", 3, "file"),
    ("class A:\n    open = 1\nopen('a.txt', 'w')\n", 5, "file"),
    ("open('a.txt', 'r+')\n", 3, "file"),
    ("def f(mode):\n    open('a.txt', mode)\n", 4, "file"),
    ("from pathlib import Path\nPath('a').open('w')\n", 4, "file"),
    ("import aiofiles\naiofiles.open('a', 'wb')\n", 4, "file"),
    ("from pathlib import Path\nPath('a').write_text('x')\n", 4, "file"),
    ("from pathlib import Path\n(Path('a') / 'b').write_bytes(b'x')\n", 4, "file"),
    ("from pathlib import Path\nPath('uploads').mkdir(exist_ok=True)\n", 4, "file"),
    ("import os\nos.makedirs('uploads')\n", 4, "file"),
    ("from shutil import copyfile\ncopyfile('a', 'b')\n", 4, "file"),
    ("from logging.handlers import RotatingFileHandler as R\nR('a.log')\n", 4, "file"),
    ("import logging\nlogging.basicConfig(level=1, filename='/var/log/never-copy')\n", 4, "file"),
    ("LOG = {'handlers': {'f': {\n    'class': 'logging.FileHandler', 'filename': 'a'}}}\n", 3,
     "file"),
    *[(f"def f(name):\n    return {{'filename': name, 'class': '{handler}'}}\n", 4, "file")
      for handler in ("logging.handlers.RotatingFileHandler", "shop.logs.DailyHandler")],
    ("LOG = {'f': {'()': 'shop.logs.make', 'filename': 'a'}}\n", 3, "file"),
    ("from logging.config import dictConfig\n"
     "dictConfig({'handlers': {'f': {'class': 'shop.logs.Daily', 'filename': 'a'}}})\n", 4,
     "file"),
    ("import logging.config\nLOG = {'handlers': {\n    'f': {'class': 'shop.logs.Daily', "
     "'filename': 'a'}}}\nlogging.config.dictConfig(config=LOG)\n", 5, "file"),
    *[(f"def f(x, y):\n    x.{method}('never-copy.x', y)\n", 4, "file") for method in (
        "to_csv", "to_excel", "to_json", "to_parquet", "save", "savefig", "imwrite")],
    ("from cv2 import imwrite\nimwrite('a.png', 1)\n", 4, "file"),
    ("def f(df, name):\n    df.to_csv(f'out/{name}.csv')\n", 4, "file"),
    ("def f(df):\n    df.to_csv(path_or_buf='out.csv')\n", 4, "file"),
    ("OUT = 'out.csv'\ndef f(df):\n    df.to_csv(OUT)\n", 5, "file"),
    ("from pathlib import Path\ndef f(img, name):\n    img.save(Path('out') / name)\n", 5, "file"),
    ("import torch\ntorch.save(app, 'model.pt')\n", 4, "file"),
    *[(f"def f(img, a, b):\n    img.save({path})\n", 4, "file") for path in (
        "f'{a}.png'", "f'{a}.{b}'", "f'out/{a}'", "'out/' + a", "r'C:\\out'", "a, f'{b}.pt'",
        "fp='a.png'")],
    ("def f(df, path):\n    df.to_csv(f'{path}')\n", 4, "file"),
    ("import os\ndef f(img, name):\n    img.save(os.path.join('out', name))\n", 5, "file"),
    # a database on the same machine
    ("URL = 'postgresql+asyncpg://me:never-copy@localhost:5432/shop'\n", 3, "database"),
    ("URL = 'redis://127.0.0.1'\n", 3, "database"),
    ("def f(name):\n    return f'postgresql:///{name}'\n", 4, "database"),     # no host: this one
    ("import redis\nredis.Redis(host='localhost:6379')\n", 4, "localhost"),
    ("URL = 'mongodb://localhost/shop'\n", 3, "database"),
    ("def f(user):\n    return f'mysql://{user}:{user}@localhost/shop'\n", 4, "database"),
    ("def f(user):\n    return 'mysql://' + user + ':x@' + 'localhost/shop'\n", 4, "database"),
    ("import redis\nredis.Redis(host='localhost')\n", 4, "localhost"),
    ("import redis\nredis.Redis(host='127.0.0.1')\n", 4, "localhost"),
    ("HOST = 'localhost'\ndef f(connect):\n    connect(host=HOST)\n", 5, "localhost"),
    ("DB = {'host': 'localhost'}\n", 3, "localhost"),
    ("def f(connect):\n    connect('host=localhost dbname=shop')\n", 4, "localhost"),
    ("HOST = 'localhost'\nPW = 'never-copy'\ndef f():\n"
     "    return f'postgresql://me:{PW}@{HOST}:5432/shop'\n", 6, "database"),
    ("HOST = 'localhost'\nURL = 'postgresql://u:p@' + HOST + '/x'\n", 4, "database"),
    ("HOST = 'localhost'\nURL = 'postgresql://u:p@' + f'{HOST}/x'\n", 4, "database"),
    ("class Config:\n    HOST = 'localhost'\ndef f(connect):\n    connect(host=Config.HOST)\n", 6,
     "localhost"),
    ("class Config:\n    HOST = 'localhost'\nconfig = Config()\ndef f(connect):\n"
     "    connect(host=config.HOST)\n", 7, "localhost"),
    ("def f(connect):\n    host = 'localhost'\n    connect(host=host)\n", 5, "localhost"),
    ("from pymongo import MongoClient\nMongoClient('localhost', 27017)\n", 4, "localhost"),
    ("import redis\nredis.Redis('localhost')\n", 4, "localhost"),
    ("import pika\npika.ConnectionParameters('127.0.0.1:5672')\n", 4, "localhost"),
    ("from qdrant_client import QdrantClient\nQdrantClient('localhost', port=6333)\n", 4,
     "localhost"),
    ("import redis\nHOST = 'localhost'\nredis.Redis(HOST)\n", 5, "localhost"),
    ("import redis\nHOST = None\nif app:\n    HOST = 'localhost'\nredis.Redis(HOST)\n", 7,
     "localhost"),
    ("URL = 'postgresql://localhost/app'\nURL = URL.replace('ql:', 'ql+asyncpg:')\n", 3,
     "database"),
    ("import redis\nHOST = 'localhost'\nHOST = HOST.strip().lower() + ':6379'\n"
     "redis.Redis(HOST)\n", 6, "localhost"),
    ("URL = 'postgres://localhost/app'\nURL = URL.replace('s:', 'sql:') if app else URL\n", 3,
     "database"),
    # data in memory
    ("sessions = {}\ndef login(user):\n    sessions[user] = 1\n", 5, "sessions"),
    ("sessions: dict = dict()\ndef out(user):\n    del sessions[user]\n", 5, "sessions"),
    ("orders = []\n@app.post('/')\nasync def add(o):\n    orders.append(o)\n", 6, "orders"),
    ("users = {1: []}\ndef add(o):\n    users[1].append(o)\n", 5, "users"),
    ("users = {1: []}\ndef add(o):\n    users.get(1).append(o)\n", 5, "users"),
    ("users = app.title\nif not users:\n    users = {}\ndef add(o):\n    users[1] = o\n", 7,
     "users"),
    ("slots = [0] * 10\ndef f(i):\n    slots[i] = 1\n", 5, "slots"),
    ("slots = 10 * [0]\ndef f(i):\n    slots[i] = 1\n", 5, "slots"),
    ("users = {1: {}}\ndef add(o):\n    users[1]['name'] = o\n", 5, "users"),
    ("seen = set()\nclass A:\n    def add(self, o):\n        seen.add(o)\n", 6, "seen"),
    ("seen = set()\nforget = lambda: seen.clear()\n", 4, "seen"),
    ("from collections import defaultdict\nhits = defaultdict(int)\ndef hit(p):\n"
     "    hits[p] += 1\n", 6, "hits"),
    ("a, b = {}, []\ndef f():\n    b.append(1)\n", 5, "b"),
    ("from heapq import heappush\njobs = []\ndef f(x):\n    heappush(jobs, x)\n", 6, "jobs"),
    ("seen = []\ndef f():\n    also = seen\n    also.append(1)\n", 6, "seen"),
    ("app.state.hits = {}\n@app.get('/')\ndef f(ip):\n    app.state.hits[ip] = 1\n", 6, "hits"),
    ("@app.get('/')\ndef f(request):\n    request.app.state.count += 1\n", 5, "count"),
    ("app.state.users: dict = {}\ndef f(request):\n    request.app.state.users.pop(1)\n", 5,
     "users"),
    ("def f(request):\n    request.app.state.users.pop(1)\ndef setup(api):\n"
     "    api.state.users = {}\n", 4, "users"),
    ("def f(request):\n    request.app.state.users[1].append(1)\ndef setup(app):\n"
     "    state = app.state\n    state.users = {1: []}\n", 4, "users"),
    ("def f(request, users):\n    request.app.state.users.append(1)\nusers = []\n"
     "app.state.users = users\n", 4, "users"),
    ("class Store:\n    def __init__(self):\n        self.items = []\n"
     "app.state.store = Store()\ndef f(request):\n"
     "    request.app.state.store.items.append(1)\n", 8, "store"),
    ("import heapq\ndef f(request):\n    heapq.heappush(request.app.state.jobs, 1)\n", 5,
     "jobs"),
    ("def f(request):\n    request.app.state.user = 1\n", 4, "user"),
    ("def f(request):\n    app = request.app\n    app.state.user = 1\n", 5, "user"),
    ("def setup(app):\n    app.state.count += 1\n", 4, "count"),
    ("def setup(app):\n    app.state.sizes['a'] = 1\n", 4, "sizes"),
    ("def setup(app):\n    @app.get('/')\n    def f(user):\n        app.state.user = user\n", 6,
     "user"),
    ("from fastapi import Depends\ndef get(request): return request.app\n"
     "def f(user, app=Depends(get)):\n    app.state.user = user\n", 6, "user"),
    ("class Store:\n    def __init__(self):\n        self._todos = {}\n    def add(self, t):\n"
     "        self._todos[1] = t\nstore = Store()\n", 7, "_todos"),
    ("class Store:\n    def __init__(self):\n        self.next: int = 1\n    def add(self):\n"
     "        self.next += 1\nstore = Store()\n", 7, "next"),
    ("class Store:\n    items = []\n    def add(self, t):\n        self.items.append(t)\n"
     "store = Store()\n", 6, "items"),
    ("class Store:\n    def __init__(self):\n        self.items = []\nstore = Store()\n"
     "def add(t):\n    store.items.append(t)\n", 8, "items"),
    ("class Store:\n    items = {}\n    def add(self, t):\n        mine = self.items\n"
     "        mine[1] = t\nstore = Store()\n", 7, "items"),
    ("def f(request):\n    state = request.app.state\n    state.count += 1\n", 5, "count"),
    ("class Shared: ...\nif app.title:\n    pool = Shared()\nelse:\n    pool = {}\n"
     "def f():\n    pool.pop(1)\n", 9, "pool"),
    ("class Base:\n    def __init__(self):\n        self.items = []\nclass Store(Base):\n"
     "    def add(self, t):\n        self.items.append(t)\nstore = Store()\n", 8, "items"),
    ("class Store:\n    items = {}\n    @classmethod\n    def add(cls, t):\n"
     "        cls.items[1] = t\n", 7, "items"),
    ("class Store:\n    items = {}\ndef add(t):\n    Store.items[1] = t\n", 6, "items"),
    ("class Store:\n    count = 0\n    def add(self):\n        Store.count += 1\n", 6, "count"),
    *[(f"import asyncio\njobs = asyncio.{kind}()\nasync def f():\n    await jobs.put(1)\n", 6,
       "jobs") for kind in ("Queue", "LifoQueue", "PriorityQueue")],
    *[(f"from queue import {kind}\njobs: {kind} = {kind}()\ndef f():\n    jobs.put_nowait(1)\n",
       6, "jobs") for kind in ("Queue", "LifoQueue", "PriorityQueue", "SimpleQueue")],
    ("from asyncio import *\njobs = Queue()\nasync def f():\n    await jobs.put(1)\n", 6, "jobs"),
    ("import queue\napp.state.jobs = queue.Queue()\ndef f(request):\n"
     "    request.app.state.jobs.put(1)\n", 6, "jobs"),
    ("count = 0\ndef f():\n    global count\n    count += 1\n", 6, "count"),
    ("def f():\n    global client\n    client = 1\n", 5, "client"),
]


@pytest.mark.parametrize("code, line, word", BLOCKERS, ids=lambda v: repr(v)[:60])
def test_blockers(repo, code, line, word):
    result = scan(repo, code)
    [blocker] = result.blockers
    assert (blocker.path, blocker.line) == ("main.py", line)
    assert word in blocker.what and not blocker.what.endswith(".")
    assert "never-copy" not in result.model_dump_json()


def test_a_lifespan_blocks(repo):
    repo({"requirements.txt": "fastapi",
          "main.py": "from fastapi import FastAPI\n\napp = FastAPI(\n    lifespan=print)\n"})
    [blocker] = scan_app(repo.path).blockers
    assert "starts or stops" in blocker.what and blocker.line in (3, 4)


@pytest.mark.parametrize("code", [
    "import threading\nlock = threading.Lock()\nlocal = threading.local()\n",
    "import duckdb\nduckdb.connect()\nduckdb.connect(':memory:')\nduckdb.connect(':memory:x')\n"
    "duckdb.connect(database='md:shop')\nduckdb.sql('select 1')\n",
    "from other import TinyDB, connect\nTinyDB('a')\nconnect('b')\n",
    "import asyncio, queue\nasync def f():\n    jobs = asyncio.Queue()\n    await jobs.put(1)\n"
    "    done = queue.Queue()\n    done.put(1)\n",
    "try:\n    import winreg\n    import win32api\nexcept ImportError:\n    winreg = None\n",
    "import multiprocessing\nfrom multiprocessing import cpu_count as c\n"
    "multiprocessing.cpu_count(), c()\n",
    "class Thread: ...\nThread()\n",
    "def f(Thread):\n    Thread()\n",
    "import scheduler\nimport rq_dashboard\n",
    "from starlette.websockets import WebSocket\n",
    "events = 1\ndef on_event(): ...\non_event()\n",
    "app2 = dict(lifespan=None)\n",
    "'''sqlite is not used here'''\ndef f():\n    'sqlite neither'\n",
    "x = 'uses sqlite'\ny = 'uses ' + 'sqlite'\nz = f'{x}sqlite'\n",
    "a, b = divmod(5, 2)\nc: int\n",
    "name = 'x'\ngetattr(app, name)\ngetattr(app)\n",
    "session = object()\ndef f(o):\n    session.add(o)\n    session.x = 1\n    app.title = 'x'\n",
    "x = {'origin': 'localhost'}\n",
    "data = {}\ndef f():\n    data.copy().pop(1)\n",
    # files that are not on the disk
    "import logging\nlogging.basicConfig(level=1)\nlogging.basicConfig(filename=None)\n",
    "def f(file):\n    return {'filename': file.filename, 'size': 1}\n",
    "def f(df, form, img, buffer):\n    df.to_json()\n    df.to_json(orient='records')\n"
    "    df.to_csv(buffer, index=False)\n    df.to_csv(None)\n    form.save()\n"
    "    form.save(commit=False)\n    img.save(buffer, 'PNG')\n    img.save(buffer, format='PNG')\n"
    "    df.to_parquet('s3://bucket/a')\n",
    "def save(name): ...\nsave('x')\n",
    "def f(repo, memory, i):\n    repo.save(f'order:{i}', {})\n    repo.save('order')\n"
    "    repo.save(f'{i}')\n    memory.save(i, 'Done.')\n    memory.save('v1.2', i)\n"
    "    memory.save('s3://bucket/a.png')\n",
    "@app.post('/c')\ndef f(name, kind):\n    return [{'filename': name, 'class': 'cat'},\n"
    "            {'filename': name, 'class': kind}]\n",
    "def f(img, a, b):\n    img.save(a())\n    img.save(a + b)\n    return {'class': 'x'}\n",
    # texts with localhost that are no address of a database
    "def f(url, names):\n    names.append('localhost')\n    url.startswith('localhost')\n"
    "    print('localhost')\n    return url in ('localhost', '127.0.0.1')\n",
    "from ipaddress import ip_address\nip_address('127.0.0.1')\n",
    "def f(show):\n    show(name='localhost')\n",
    "from fastapi.middleware.trustedhost import TrustedHostMiddleware\n"
    "app.add_middleware(TrustedHostMiddleware, allowed_hosts=['localhost', '127.0.0.1'])\n",
    "import uvicorn\nHOST = '127.0.0.1'\nuvicorn.run(app, HOST)\nuvicorn.run(app, '127.0.0.1')\n",
    "from fastapi import Query\ndef f(host: str = Query('localhost')): ...\n",
    "def f(url):\n    return f'postgresql://{url}@{app}/x'\n",
    # data that lives as long as one request
    "@app.middleware('http')\nasync def f(request, call_next):\n    request.state.user = 1\n"
    "    request.state.items.append(1)\n",
    "app.state.limiter = {}\napp.state.limiter['a'] = 1\n",
    "def create():\n    api = FastAPI()\n    api.state.x = 1\n    app = FastAPI()\n"
    "    app.state.limiter = 1\n    return 1\n",
    "def setup(app, limiter):\n    app.state.limiter = limiter\n    app.state.a: int = 1\n"
    "    app.state.b, app.state.c = 1, 2\nsetup(app, 1)\n",
    "class Client:\n    timeout = 3\napp.state.es = Client()\ndef f(request, o):\n"
    "    request.app.state.es.update(index='a')\n    request.app.state.session.add(o)\n"
    "    request.app.state.mongo.users.update({}, {})\n",
    "class Cart:\n    def __init__(self):\n        self.items = []\n    def add(self, t):\n"
    "        self.items.append(t)\ndef f():\n    cart = Cart()\n    cart.add(1)\n",
    "from pydantic import BaseModel\nclass Cart(BaseModel):\n    items: list = []\n"
    "    def add(self, t):\n        self.items.append(t)\n",
    "class Client:\n    def __init__(self):\n        self.token = None\n        self.x = y = {}\n"
    "        self.x['a'] = 1\n        y['b'] = 2\n    def login(self, t):\n        self.token = t\n"
    "        self.tries = 1\n        return self.x['a']\nclient = Client()\n",
    "class State:\n    user = None\n    def f(): ...\n    g = lambda: 1\ndef f(u):\n"
    "    State.user = u\n",
    "class Store:\n    def __init__(self):\n        self.items = {}\n    @staticmethod\n"
    "    def f(items):\n        items.items = 1\nstore = Store()\n",
    "open('a.txt')\nopen('b.txt', 'rb')\nopen('w')\nopen('a', errors=app)\n",
    "from pathlib import Path\nPath('a').open()\nPath('a').read_text()\nPath('a').open('r')\n",
    "import uvicorn\nif __name__ == '__main__':\n    uvicorn.run(app, host='127.0.0.1')\n",
    "import uvicorn as u\nu.run('main:app', host='localhost')\n",
    "app.add_middleware(object, allow_origins=['http://localhost:3000'])\n",
    "URL = 'postgresql://db.example.com/localhost'\n",
    "URL = 'redis://localhost.example.com'\n",
    "import redis\nredis.Redis(host='cache.example.com')\n",
    "sizes = {}\nsizes['a'] = 1\nfor x in 'ab':\n    sizes[x] = 2\n",
    "sizes = {}\ndef f(a):\n    return sizes[a], sizes.get(a), sizes.items()\n",
    "items = []\ndef f():\n    items = []\n    items.append(1)\n",
    "items = []\ndef f(items):\n    items.append(1)\n",
    "items = []\ndef f():\n    items = []\n    def g():\n        items.append(1)\n",
    "x = 1\ndef f(y):\n    return [x for x in y]\n",
    "x = 1\ndef f():\n    global x\n    return x\n",
    "class A:\n    items = []\ndef f(items):\n    items.append(1)\n",
    "def f():\n    x = 1\n    def g():\n        nonlocal x\n        x += 1\n",
])
def test_near_misses_are_not_reported(repo, code):
    result = scan(repo, code)
    assert (result.blockers, result.warnings, result.settings) == ([], [], [])


def test_cors_origins_on_localhost_are_fine(repo):
    result = scan(repo, "from fastapi.middleware.cors import CORSMiddleware\n"
                        "origins = ['http://localhost:3000', 'http://127.0.0.1']\n"
                        "app.add_middleware(CORSMiddleware, allow_origins=origins)\n")
    assert (result.blockers, result.warnings) == ([], [])


def test_a_local_address_is_reported_where_it_is_written(repo):
    result = scan(repo, "URL = 'redis://localhost'\ndef f(connect):\n    connect(URL)\n")
    assert places(result.blockers) == [("main.py", 3)] and result.warnings == []


def test_the_state_of_an_app_with_another_name(repo):
    repo({"requirements.txt": "fastapi", "main.py":
          "from fastapi import FastAPI\nweb = FastAPI()\ndef f():\n    web.state.n = 1\n"})
    assert places(scan_app(repo.path).blockers) == [("main.py", 4)]


def test_an_address_of_a_database_with_an_imported_host(repo):
    for line in ("from config import HOST", "from config import Config\nHOST = Config.HOST",
                 "import config\nHOST = config.HOST"):
        result = scan(repo, line + "\nURL = 'redis://' + HOST\n",
                      config="HOST = 'localhost'\nclass Config:\n    HOST = '127.0.0.1'\n")
        assert places(result.blockers) == [("main.py", 4 + line.count("\n"))]


@pytest.mark.parametrize("use", ["redis.Redis(host=s.db_host)", "redis.Redis(s.db_host)",
                                 "f'redis://{s.db_host}/0'", "redis.Redis(host=S.db_host)"])
def test_the_default_of_a_setting_is_no_fixed_host(repo, use):
    result = scan(repo, BASE + "import redis\nclass S(BaseSettings):\n"
                               f"    db_host: str = 'localhost'\ns = S()\n{use}\n")
    assert result.blockers == [] and places(result.warnings) == [("main.py", 6)]


@pytest.mark.parametrize("code", [
    "import os, redis\nredis.Redis(os.getenv('DB_HOST', 'localhost'))\n",
    BASE + FIELD + "class S(BaseSettings):\n    db_host: str = Field('localhost')\n",
    "from environs import Env\nenv = Env()\nenv.str('DB_HOST', 'localhost')\n",
    "from decouple import config\nconfig('DB_HOST', 'localhost')\n",
])
def test_the_default_of_a_setting_given_by_position(repo, code):
    result = scan(repo, code)
    assert result.blockers == [] and len(result.warnings) == 1


def test_or_and_the_second_argument_are_the_same_warning(repo):
    texts = {scan(repo, f"import os\nURL = {read}\n").warnings[0].what for read in (
        "os.getenv('DB', 'redis://localhost')", "os.getenv('DB') or 'redis://localhost'",
        "os.environ.get('DB') or 'redis://localhost'")}
    assert len(texts) == 1


CONDITION = "os.getenv('SKIP') or redis.Redis(host='localhost').ping()"


@pytest.mark.parametrize("code", [
    "import redis\nredis.Redis(host='localhost')\n",
    "import os, redis\nredis.Redis(host='localhost') or os.getenv('DB_HOST')\n",
    "import os\nURL = os.getenv('DB') and 'redis://localhost'\n",
    "import os\nURL = app.title or 'redis://localhost'\n",
    "import os, redis\nr = print(os.getenv('A')) or redis.Redis(host='localhost')\n",
    *[f"import os, redis\n{code}\n" for code in (
        f"if {CONDITION}: ...", f"if not ({CONDITION}): ...", f"while app and ({CONDITION}): ...",
        f"x = 1 if {CONDITION} else 2", f"assert {CONDITION}", f"x = not ({CONDITION})",
        f"x = [y for y in 'ab' if {CONDITION}]")],
])
def test_an_address_that_no_setting_replaces_stays_a_blocker(repo, code):
    result = scan(repo, code)
    assert places(result.blockers) == [("main.py", 4)] and result.warnings == []


def test_or_without_this_computer_is_no_warning(repo):
    result = scan(repo, "import os\nHOST = os.getenv('DB_HOST') or 'db.example.com'\n")
    assert (result.blockers, result.warnings) == ([], [])
    assert settings(result) == {"DB_HOST": True}


def test_a_repository_object_in_another_module(repo):
    # A todo app as in many tutorials: no global, no dict of a module, and still in memory.
    result = scan(repo, "from store import repository\n@app.post('/')\ndef add(t):\n"
                        "    repository.add(t)\n",
                  store="class Todos:\n    def __init__(self):\n        self._todos = {}\n"
                        "    def add(self, t):\n        self._todos[len(self._todos)] = t\n"
                        "repository = Todos()\n")
    assert places(result.blockers) == [("store.py", 5)] and "_todos" in result.blockers[0].what


def test_an_instance_made_in_another_module(repo):
    result = scan(repo, "from store import Todos\ntodos = Todos()\n",
                  store="class Todos:\n    def __init__(self):\n        self.all = []\n"
                        "    def add(self, t):\n        self.all.append(t)\n")
    assert places(result.blockers) == [("store.py", 5)]


def test_a_local_module_named_like_a_library(repo):
    result = scan(repo, "from schedule import x\nfrom app import celery, own\nimport socketio\n"
                        "socketio.AsyncServer()\n",
                  schedule="x = 1\n", socketio="class AsyncServer: ...\n",
                  **{"app/celery": "y = 2\n", "app/own": "from .celery import y\n"})
    assert result.blockers == [] and len(result.files) == 5


@pytest.mark.parametrize("code, line", [
    ("from store import sessions\ndef f(u):\n    sessions[u] = 1\n", 5),
    ("from store import sessions as s\ndef f(u):\n    s.pop(u)\n", 5),
    ("import store\ndef f(u):\n    store.sessions[u] = 1\n", 5),
    ("import store as st\ndef f(u):\n    st.sessions = {}\n", 5),
    ("from shop import sessions\ndef f(u):\n    sessions[u] = 1\n", 5),     # handed on
    ("from shop import *\ndef f(u):\n    sessions[u] = 1\n", 5),
])
def test_data_kept_in_another_module(repo, code, line):
    result = scan(repo, code, store="sessions = {}\n",
                  **{"shop/__init__": "from store import *\n"})
    [blocker] = result.blockers
    assert "sessions" in blocker.what and places([blocker]) == [("main.py", line)]


def test_a_variable_of_another_module(repo):
    result = scan(repo, "import store\ndef f():\n    store.count = 1\n", store="count = 0\n")
    assert places(result.blockers) == [("main.py", 5)] and "count" in result.blockers[0].what


def test_a_library_handed_on_by_another_module(repo):
    result = scan(repo, "from compat import Thread\nThread()\n",
                  compat="from threading import Thread\n")
    assert places(result.blockers) == [("main.py", 4)]


@pytest.mark.parametrize("method", [
    "append", "extend", "insert", "remove", "pop", "clear", "sort", "reverse", "popitem", "update",
    "setdefault", "add", "discard", "appendleft", "popleft"])
def test_every_way_to_change_data(repo, method):
    result = scan(repo, f"data = list()\ndef f(*x):\n    data.{method}(*x)\n")
    assert places(result.blockers) == [("main.py", 5)]


STORE = ("class Store:\n    def __init__(self):\n        self.items = {}\n"
         "    def keep(self, k):\n        self.items[k] = 1\n")        # it changes in line 7


@pytest.mark.parametrize("fill", [
    "app.state.store = Store()\n",
    "def make():\n    return Store()\napp.state.store = make()\n",
    "def make():\n    made = Store()\n    made.items\n    return made\napp.state.store = make()\n",
    "def make():\n    return Store()\nstore = make()\napp.state.store = store\n",
    "def make():\n    return Store()\ndef again():\n    return make()\napp.state.store = again()\n",
    "async def make():\n    return Store()\n"
    "async def go(app):\n    app.state.store = await make()\n",
    "class Made:\n    @classmethod\n    def make(cls):\n        return Store()\n"
    "app.state.store = Made.make()\n",
    "def go(app):\n    def make():\n        return Store()\n    store = make()\n"
    "    app.state.store = store\n",
])
def test_an_object_that_is_put_into_the_app_is_followed(repo, fill):
    result = scan(repo, STORE + fill + "def f(request):\n    request.app.state.store.keep(1)\n")
    assert places(result.blockers) == [("main.py", 7)] and "items" in result.blockers[0].what


@pytest.mark.parametrize("made, change", [
    ("return Store()", "items['a'] = 1"), ("return Store()", "items.pop(1)"),
    ("return {}", "pop(1)"), ("made = []\n    return made", "append(1)")])
def test_what_a_factory_puts_into_the_app_is_followed_from_outside(repo, made, change):
    result = scan(repo, "from store import make\napp.state.store = make()\ndef f(request):\n"
                        f"    request.app.state.store.{change}\n",
                  store="class Store:\n    def __init__(self):\n        self.items = {}\n"
                        f"def make():\n    {made}\n")
    assert places(result.blockers) == [("main.py", 6)] and "store" in result.blockers[0].what


def test_factories_that_call_each_other_end(repo):
    code = "def a():\n    return b()\ndef b():\n    return a()\napp.state.store = a()\n"
    assert scan(repo, code).blockers == []


def test_changed_data_is_reported_once(repo):
    result = scan(repo, "seen = []\ndef f():\n    seen.append(1)\n    seen.append(2)\n")
    assert places(result.blockers) == [("main.py", 5)]


@pytest.mark.parametrize("code, line", [
    ("@app.on_event('startup')\ndef start():\n    app.x = ThreadPoolExecutor()\n", 6),
    ("def start():\n    app.x = ThreadPoolExecutor()\napp.add_event_handler('startup', start)\n",
     5),
    ("async def life(app):\n    with ThreadPoolExecutor() as pool:\n        yield\n"
     "app.include_router(APIRouter(lifespan=life))\n", 5),
    ("def start():\n    app.x = ThreadPoolExecutor()\nAPIRouter(on_startup=[start])\n", 5),
])
def test_a_pool_of_threads_made_at_the_start(repo, code, line):
    result = scan(repo, "from concurrent.futures import ThreadPoolExecutor\n" + code)
    assert [b.line for b in result.blockers if "threads" in b.what] == [line]
    assert result.warnings == []


PROCESSES = ("from functools import cache, lru_cache\nfrom fastapi import Depends\n"
             "from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor\n"
             "def make():\n    return ProcessPoolExecutor(2)\n")


@pytest.mark.parametrize("code, line", [
    ("POOL = make()\n", 7),
    ("def pool():\n    found = make()\n    return found\nPOOL = pool()\n", 7),
    ("app.state.pool = make()\n", 7),
    ("@app.get('/')\nasync def f(request):\n    request.app.state.pool = await make()\n", 7),
    ("@lru_cache\ndef get_pool():\n    return ThreadPoolExecutor()\n@app.get('/')\n"
     "def f(pool=Depends(get_pool)):\n    pool.submit(print)\n", 10),
    ("@cache\ndef get_pool():\n    pool = make()\n    return pool\n", 7),
    ("@lru_cache(maxsize=1)\ndef get_pool():\n    return make()\n", 7),
    # in a start hook
    ("@app.on_event('startup')\ndef start():\n    app.state.pool = make()\n", 7),
    ("def fill():\n    global POOL\n    POOL = ThreadPoolExecutor()\n"
     "async def life(app):\n    fill()\n    yield\nAPIRouter(lifespan=life)\n", 10),
    # in an object
    ("class Jobs:\n    def __init__(self):\n        self.pool = make()\n"
     "def jobs():\n    return Jobs()\nJOBS = jobs()\n", 7),
    ("class Jobs:\n    def start(self):\n        self.pool = make()\nJOBS = Jobs()\n"
     "@app.on_event('startup')\ndef start():\n    JOBS.start()\n", 7),
])
def test_a_pool_that_a_helper_makes_at_the_start(repo, code, line):
    result = scan(repo, PROCESSES + code)
    assert [b.line for b in result.blockers if "ready for work" in b.what] == [line]
    assert not [w for w in result.warnings if w.line == line]


@pytest.mark.parametrize("code", [
    "@app.get('/')\ndef f():\n    with make() as pool:\n        list(pool.map(print, 'ab'))\n",
    "@app.get('/')\ndef f(pool=Depends(make)):\n    pool.submit(print).result()\n",
    # The result is kept, and the pool is gone.
    "@lru_cache\ndef total():\n    with ThreadPoolExecutor() as pool:\n"
    "        return sum(pool.map(len, 'ab'))\n",
    "def load():\n    with ThreadPoolExecutor() as pool:\n"
    "        return list(pool.map(len, 'ab'))\nSIZES = load()\n",
])
def test_a_pool_for_one_request_or_one_piece_of_work_is_a_warning(repo, code):
    result = scan(repo, PROCESSES + code)
    assert result.blockers == []
    assert [w.line for w in result.warnings if "threads or processes" in w.what] == [7]


def test_a_pool_of_threads_made_with_the_app(repo):
    repo({"requirements.txt": "fastapi", "main.py":
          "from concurrent.futures import ThreadPoolExecutor\nfrom fastapi import FastAPI\n"
          "def create():\n    app = FastAPI()\n    app.pool = ThreadPoolExecutor()\n"
          "    return app\napp = create()\n"})
    assert places(scan_app(repo.path).blockers) == [("main.py", 5)]


def test_the_same_blocker_on_two_lines_is_reported_twice(repo):
    result = scan(repo, "open('a', 'w')\nopen('b', 'w')\n")
    assert places(result.blockers) == [("main.py", 3), ("main.py", 4)]


def test_the_same_warning_is_reported_once_per_file(repo):
    code = "import asyncio\nasync def f():\n    asyncio.create_task(f())\n"
    result = scan(repo, "import a\n" + code * 2, a=code)
    assert places(result.warnings) == [("a.py", 3), ("main.py", 6)]


@pytest.mark.parametrize("files", [["host.json"], ["function_app.py"],
                                   ["host.json", "function_app.py"]])
def test_an_existing_functions_configuration(repo, files):
    repo({name: "{}" for name in files})
    assert places(scan(repo).blockers) == [(name, None) for name in sorted(files)]


def test_functions_configuration_of_another_folder(repo):
    repo({"other/host.json": "{}"})
    assert scan(repo).blockers == []


@pytest.mark.parametrize("name", ["function_app", "azure"])
def test_entry_names_that_functions_needs_itself(repo, name):
    repo({"requirements.txt": "fastapi", f"{name}/main.py": APP})
    blockers = scan_app(repo.path).blockers
    assert places(blockers) == [(f"{name}/main.py", None)] and name in blockers[0].what
    (repo.path / name / "main.py").unlink()
    repo({f"{name}.py": APP})
    assert f"{name}.py" in [b.path for b in scan_app(repo.path).blockers]


# Files that cannot be checked

@pytest.mark.parametrize("content", [
    b"def broken(:\n", b"x = '\xff\xfe'\n", b"x = 1\n" * 350_000, b"x = '\x00'\n",
    b"# coding: no-such-coding\n", b"x = " + b"(" * 5_000 + b")" * 5_000,
    b"x = " + b"-" * 50_000 + b"1", b"x = " + b"1 + " * 50_000 + b"1", b"print 'python 2'\n",
], ids=["syntax", "utf8", "large", "binary", "coding", "nested", "deep", "wide", "python2"])
def test_a_file_that_cannot_be_read_as_python(repo, content):
    repo({"broken.py": content})
    result = scan(repo, "import broken\n")
    [blocker] = result.blockers
    assert places([blocker]) == [("broken.py", None)] and "could not be checked" in blocker.what
    result.model_dump_json()


def test_an_app_file_that_cannot_be_read(repo):
    repo({"main.py": "from fastapi import FastAPI\napp = FastAPI(\n"})
    for app_path in (None, "main.py"):
        result = scan_app(repo.path, app_path)
        assert result.entry is None and "main.py" in [b.path for b in result.blockers]


def test_unusual_text_is_read(repo, recwarn):
    repo({"main.py": b"\xef\xbb\xbf" + APP.replace("\n", "\r\n").encode()
                     + b"x = '\\d \xc3\xa9'\r\n" + b"y = " + b"1 + " * 900 + b"1\r\n",
          "requirements.txt": b"\xef\xbb\xbffastapi\r\n"})
    result = scan_app(repo.path)
    assert (result.entry, result.blockers) == ("main.py", []) and not recwarn.list


@pytest.mark.parametrize("target", ["../other", "real"])
def test_links_are_not_followed(repo, opens, target):
    repo({"../other/shared.py": THREAD, "real/shared.py": THREAD})
    (repo.path / "linked").symlink_to(target)
    (repo.path / "shared.py").symlink_to(f"{target}/shared.py")
    opens.clear()
    result = scan(repo, "import shared\nfrom linked import shared\n")
    assert places(result.blockers) == [("linked", None), ("shared.py", None)]
    assert "link" in result.blockers[0].what and result.files == ["main.py"]
    assert not [p for p in opens if "/other" in p or "/repo/linked" in p or "/repo/shared" in p]


def test_secrets_are_not_opened(repo, opens):
    repo({".env": "KEY=never-copy", "app/secrets.py": "KEY = 'never-copy'\n",
          "requirements.txt": "fastapi", "main.py": APP + "from app.secrets import KEY\n"})
    opens.clear()
    result = scan_app(repo.path)
    assert result.blockers == [] and result.files == ["main.py"]
    assert places(result.warnings) == [("app/secrets.py", None)]
    assert "could not be checked" in result.warnings[0].what
    assert "never-copy" not in result.model_dump_json()
    assert any(p.endswith("main.py") for p in opens)         # the hook does see files
    assert not [p for p in opens if p.endswith((".env", "secrets.py"))]


def test_python_has_a_module_called_secrets_too(repo):
    result = scan(repo, "import secrets\n", **{"app/secrets": ""})
    assert (result.blockers, result.warnings) == ([], [])


def test_a_fault_in_the_scan_is_a_blocker(repo, monkeypatch, caplog):
    def fail(*args):
        raise KeyError("/private/path")

    monkeypatch.setattr(code_scan, "_find_app", fail)
    monkeypatch.setattr(code_scan, "find_triggers", fail)
    result = scan(repo)
    assert result.entry is None and "could not be checked" in result.blockers[0].what
    assert "could not be checked" in scan_triggers(repo.path)[0].what
    assert "KeyError" in caplog.text and "/private/path" not in caplog.text


# Warnings

@pytest.mark.parametrize("code, line, word", [
    ("from fastapi import BackgroundTasks\ndef f(tasks: BackgroundTasks): ...\n", 4, "answer"),
    ("import asyncio\nasync def f():\n    asyncio.create_task(f())\n", 5, "answer"),
    ("from asyncio import create_task as go\nasync def f():\n    go(f())\n", 5, "answer"),
    ("import asyncio\nasyncio.ensure_future(app)\n", 4, "answer"),
    ("import asyncio\nloop = asyncio.get_event_loop()\nloop.create_task(app)\n", 5, "answer"),
    ("import asyncio\nasyncio.get_running_loop().create_task(app)\n", 4, "answer"),
    ("from starlette.background import BackgroundTask\nBackgroundTask(print)\n", 4, "answer"),
    *[(f"from concurrent.futures import {kind}\ndef f():\n    with {kind}() as pool:\n"
       "        return list(pool.map(print, 'ab'))\n", 5, "waits for") for kind in (
        "ThreadPoolExecutor", "ProcessPoolExecutor")],
    ("import asyncio\nasync def f():\n"
     "    await asyncio.get_running_loop().run_in_executor(None, print)\n", 5, "waits for"),
    ("import asyncio\nloop = asyncio.get_event_loop()\ndef f():\n"
     "    loop.run_in_executor(None, print)\n", 6, "waits for"),
    ("import never_listed.part\nfrom never_listed import x\n", 3, "imports never_listed, which"),
    ("def f():\n    import nowhere\n", 4, "requirements.txt"),
    ("from starlette.config import Config\n", 3, "starlette"),
    ("import importlib\nimportlib.import_module('x')\n", 4, "could not be checked"),
    ("__import__('x')\n", 3, "could not be checked"),
    *[(f"import subprocess, os\n{call}('never-copy')\n", 4, "another program") for call in (
        "subprocess.run", "subprocess.call", "subprocess.check_call", "subprocess.check_output",
        "os.system", "os.popen")],
    ("from subprocess import *\nrun('x')\n", 4, "another program"),
    ("import requests\ndef f():\n    requests.post('http://localhost:11434/never-copy')\n", 5,
     "localhost"),
    ("import openai\nopenai.OpenAI(base_url='http://127.0.0.1:8080/v1')\n", 4, "localhost"),
    ("OLLAMA = 'http://localhost:11434/api'\n", 3, "localhost"),
    ("HOST = 'localhost'\nURL = f'http://{HOST}:9200'\n", 4, "localhost"),
    # the host is only the one of this machine when nothing else is given
    ("import os, redis\ndef f():\n    host = os.getenv('REDIS_HOST')\n    if not host:\n"
     "        host = 'localhost'\n    return redis.Redis(host=host)\n", 8, "localhost"),
    ("import redis\ndef f(host=None):\n    if not host:\n        host = 'localhost'\n"
     "    return redis.Redis(host)\n", 7, "localhost"),
    ("import os\ntry:\n    HOST = os.environ['HOST']\nexcept KeyError:\n"
     "    HOST = 'localhost'\nURL = f'redis://{HOST}/0'\n", 8, "localhost"),
    ("import os\nurl = os.getenv('DB')\nif not url:\n"
     "    url = 'postgresql://me:never-copy@localhost/x'\n", 6, "localhost"),
    ("import redis\nclass Config:\n    HOST = 'localhost'\n    HOST = app.title or HOST\n"
     "redis.Redis(Config.HOST)\n", 7, "localhost"),
    ("import os\ndef f(name):\n    return os.getenv(name)\n", 5, "name"),
    ("import os\nos.environ[f'{app}_KEY']\n", 4, "name"),
    ("import os\nos.getenv('DB_HOST', 'localhost')\n", 4, "DB_HOST"),
    ("import os\nos.getenv('DB', 'postgresql://me:never-copy@localhost/x')\n", 4, "DB"),
    # `or` gives a setting a default as well
    ("import os\nHOST = os.getenv('DB_HOST') or 'localhost'\n", 4, "DB_HOST"),
    ("import os, redis\nredis.Redis(host=os.environ.get('DB_HOST') or '127.0.0.1')\n", 4,
     "DB_HOST"),
    ("from os import getenv\nURL = getenv('DB') or 'postgresql://me:never-copy@localhost/x'\n",
     4, "DB"),
    ("import os\nURL = f\"redis://{os.getenv('DB_HOST') or 'localhost'}/0\"\n", 4, "DB_HOST"),
    ("import os\nURL = 'redis://' + (os.getenv('DB_HOST') or 'localhost') + '/0'\n", 4,
     "DB_HOST"),
    ("import os\nHOST = 'localhost'\ndef f():\n    return os.getenv('DB_HOST') or HOST\n", 6,
     "DB_HOST"),
    ("import os\nurl = os.getenv('A') or os.environ.get('B') or 'redis://localhost'\n", 4,
     "setting A is"),
    ("import os, redis\nr = os.getenv('DB') or redis.Redis(host='localhost')\n", 4, "DB"),
    # not in a condition: there it is no default
    ("import os\nif os.getenv('SKIP') or app:\n    HOST = os.getenv('A') or 'localhost'\n", 5,
     "setting A is"),
    ("import decouple\n", 3, "decouple"),
    ("from environs import Env\n", 3, "environs"),
    ("from dynaconf import Dynaconf\n", 3, "dynaconf"),
    ("price_cache = {}\ndef f(k):\n    price_cache[k] = 1\n", 5, "price_cache"),
    ("_CACHED = None\ndef f(k):\n    global _CACHED\n    _CACHED = 1\n", 6, "_CACHED"),
])
def test_warnings(repo, code, line, word):
    result = scan(repo, code)
    [warning] = result.warnings
    assert result.blockers == [] and places([warning]) == [("main.py", line)]
    assert word in warning.what and not warning.what.endswith(".")
    assert "never-copy" not in result.model_dump_json()


@pytest.mark.parametrize("code", [
    "import asyncio\nasyncio.gather()\nasyncio.sleep(1)\n",
    "from importlib.metadata import version\nversion('x')\n",
    "def create_task(x): ...\ncreate_task(1)\n",
    "cache = {}\ndef f(k):\n    return cache.get(k)\n",
    "origins = ['http://localhost:3000']\norigins.append('http://localhost:5173')\n",
    "app.add_middleware(object, allow_origins=('http://localhost',),\n"
    "                   allow_origin='http://localhost')\n",
    "print('http://localhost:8000')\nx = 'see http://localhost:8000'\n",
    "api = FastAPI(servers=[{'url': 'http://localhost'}]) if 0 else 1\n",
    "URL = 'https://localhost.example.com'\n",
])
def test_no_warning(repo, code):
    result = scan(repo, code)
    assert (result.blockers, result.warnings) == ([], [])


# Settings

@pytest.mark.parametrize("code, expected", [
    ("import os\nos.getenv('A')\n", {"A": True}),
    ("import os as o\no.getenv('A', 'x')\no.environ.get('B')\n", {"A": False, "B": True}),
    ("from os import environ as e, getenv as g\ne['A']\ng('B')\ne.get('C', '')\n",
     {"A": True, "B": True, "C": False}),
    ("import os\nenv = os.environ\nenv['A']\nread = os.getenv\nread('B')\n",
     {"A": True, "B": True}),
    ("import os\nos.getenv(key='A', default='x')\n", {"A": False}),
    ("import os\nos.getenv('A', 'x')\nos.environ['A']\nos.getenv('A', 'y')\n", {"A": True}),
    ("import os\nNAME = 'A'\nos.getenv(NAME)\nos.getenv('B' + '_C')\n", {"A": True, "B_C": True}),
    ("import os\nos.getenv('Z')\nos.getenv('B')\n", {"B": True, "Z": True}),
    ("import os\nos.environ['A'] = '1'\ndel os.environ['B']\n", {}),
    ("env = {}\nenv.get('A')\n", {}),
])
def test_settings_from_the_environment(repo, code, expected):
    result = scan(repo, code)
    assert settings(result) == expected and list(settings(result)) == sorted(expected)
    assert (result.blockers, result.warnings) == ([], [])


@pytest.mark.parametrize("code, expected", [
    (BASE + "class S(BaseSettings):\n    a: str\n    b: int = 1\n    c: str = ...\n",
     {"A": True, "B": False, "C": True}),
    ("from pydantic import BaseSettings as B\nclass S(B):\n    a: str\n", {"A": True}),
    ("import pydantic_settings as p\nclass S(p.BaseSettings):\n    a: str\n", {"A": True}),
    ("def get():\n    from pydantic_settings import BaseSettings as B\n"
     "    from pydantic import Field as F\n    class S(B):\n        a: str\n"
     "        b: str = F('x', alias='BB')\n    return S()\n", {"A": True, "BB": False}),
    (BASE + "class S(BaseSettings):\n    model_config = SettingsConfigDict(extra='ignore', "
            "env_prefix='x_')\n"
            "    a: str\n", {"X_A": True}),
    (BASE + "class S(BaseSettings):\n    model_config = {'extra': 'ignore', "
            "'env_prefix': 'x_'}\n    a: str\n",
     {"X_A": True}),
    (BASE + "class S(BaseSettings):\n    a: str\n    class Config:\n"
            "        env_file = 'x'\n        env_prefix = 'X_'\n", {"X_A": True}),
    (BASE + "class S(BaseSettings, env_prefix='X_'):\n    a: str\n", {"X_A": True}),
    (BASE + FIELD + "class S(BaseSettings, env_prefix='X_'):\n"
     "    a: str = Field(alias='AA')\n    b: str = Field('x', validation_alias='BB')\n"
     "    c: str = Field(..., env='CC')\n    d: str = Field(default_factory=str)\n"
     "    e: str = Field(validation_alias=AliasChoices('EE', 'E2'))\n    f: str = Field()\n",
     {"AA": True, "BB": False, "CC": True, "EE": True, "X_D": False, "X_F": True}),
    (BASE + FIELD + "from typing import Annotated\nclass S(BaseSettings):\n"
     "    a: Annotated[str, Field(alias='AA')] = 'x'\n", {"AA": False}),
    (BASE + "class Common(BaseSettings):\n    a: str\nclass S(Common):\n    b: str\n",
     {"A": True, "B": True}),
    (BASE + "from typing import ClassVar\nclass S(BaseSettings):\n    a: ClassVar[str] = 'x'\n"
     "    _b: str = 'x'\n    def c(self): ...\n    @property\n    def d(self): ...\n", {}),
    (BASE + "class S(BaseSettings):\n    model_config = SettingsConfigDict("
            "case_sensitive=True)\n    a: str\n    B: str\n", {"a": True, "B": True}),
    (BASE + "class S(BaseSettings):\n    model_config = SettingsConfigDict("
            "case_sensitive=False)\n    a: str\n", {"A": True}),
    ("from pydantic import BaseModel\nclass S(BaseModel):\n    a: str\n", {}),
    ("from other import BaseSettings\nclass S(BaseSettings):\n    a: str\n", {}),
    ("class A(B):\n    a: str\nclass B(A):\n    b: str\n", {}),
])
def test_settings_from_pydantic(repo, code, expected):
    result = scan(repo, code)
    assert settings(result) == expected
    assert (result.blockers, result.warnings) == ([], [])


def test_settings_classes_in_other_modules(repo):
    result = scan(repo, "from config import Settings\nsettings = Settings()\n",
                  config="from base import Base\nclass Settings(Base):\n    url: str\n",
                  base=BASE + "class Base(BaseSettings):\n    model_config = "
                              "SettingsConfigDict(env_prefix='SHOP_')\n    key: str\n")
    assert settings(result) == {"SHOP_KEY": True, "SHOP_URL": True}


@pytest.mark.parametrize("default", ["'localhost'", "'http://localhost:5173'",
                                     "'postgresql://u:never-copy@localhost/x'",
                                     "Field('127.0.0.1')", "Field(default='localhost')"])
def test_a_field_that_defaults_to_localhost_is_a_warning(repo, default):
    result = scan(repo, BASE + FIELD + f"class S(BaseSettings):\n    db_host: str = {default}\n")
    assert places(result.warnings) == [("main.py", 6)] and result.blockers == []
    assert "DB_HOST" in result.warnings[0].what and settings(result) == {"DB_HOST": False}
    assert "never-copy" not in result.model_dump_json()


def test_a_prefix_worked_out_while_running_is_a_warning(repo):
    result = scan(repo, BASE + "class S(BaseSettings):\n    model_config = SettingsConfigDict("
                               "env_prefix=app.title)\n    a: str\n")
    assert result.settings == [] and "name" in result.warnings[0].what


def test_values_are_never_copied(repo):
    result = scan(repo, "import os\nos.getenv('API_KEY', 'never-copy')\nos.getenv('never-copy')\n"
                        "PASSWORD = 'never-copy'\nos.environ.get('B') == 'never-copy'\n"
                  + BASE + "class S(BaseSettings):\n    c: str = 'never-copy'\n")
    assert settings(result) == {"API_KEY": False, "B": True, "C": False}
    assert "never-copy" not in result.model_dump_json()


def test_findings_are_sorted_and_unique(repo):
    result = scan(repo, "import a\nimport os\nos.getenv(app), os.getenv(app)\n__import__('x')\n",
                  a="import sqlite3, sqlite3\nimport celery\nopen('x', 'w')\n",
                  )
    assert places(result.blockers) == [("a.py", 1), ("a.py", 2), ("a.py", 3)]
    assert places(result.warnings) == [("main.py", 5), ("main.py", 6)]


def test_imports_that_requirements_explain(repo):
    result = scan(repo, "import PIL, bs4, cv2, dateutil.parser, dotenv, jose, jwt, sklearn, yaml\n"
                        "import google.cloud.storage, psycopg2, flask_cors, Crypto\n"
                        "import anyio, pydantic, starlette, typing_extensions, os.path, tomllib\n"
                        "from . import other\nimport other\n"
                        "try:\n    import nowhere\nexcept ImportError: ...\n"
                        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import nobody\n",
                  other="x = 1\n")
    listed = {w.what.split()[1].rstrip(",") for w in result.warnings if "imports" in w.what}
    assert listed == {"PIL", "bs4", "cv2", "dateutil", "dotenv", "jose", "jwt", "sklearn", "yaml",
                      "google", "psycopg2", "flask_cors", "Crypto"}
    repo({"requirements.txt": "fastapi\npillow\nbeautifulsoup4\nopencv-contrib-python\n"
                              "python-dateutil\npython-dotenv\npython-jose[cryptography]\nPyJWT\n"
                              "scikit-learn\nPyYAML\ngoogle-cloud-storage\npsycopg2-binary\n"
                              "Flask-Cors\npycryptodome\n"})
    assert [w.what for w in scan_app(repo.path).warnings if "imports" in w.what] == []


def test_an_import_without_a_list_of_packages(repo):
    repo({"main.py": APP + "import nowhere\n"})
    result = scan_app(repo.path)
    assert result.warnings == [] and "requirements.txt is missing" in result.blockers[0].what


def test_the_example_apps_give_no_other_finding():
    apps = {name: scan_app(ORDERS.parent / name) for name in ("orders-app", "stock-app", "web-app")}
    assert [w for scan in apps.values() for w in scan.warnings] == []
    assert places(apps["stock-app"].blockers) == [("app/main.py", 5)]      # the scheduler
    assert apps["orders-app"].blockers == [] and "appPath" in apps["web-app"].blockers[0].what


def test_our_own_example_is_clear():
    result = scan_app(ORDERS)
    assert (result.entry, result.root, result.module) == ("backend/main.py", "backend", "main")
    assert (result.blockers, result.warnings) == ([], [])
    assert settings(result) == dict.fromkeys(
        ["DATABASE_HOST", "DATABASE_PASSWORD", "DATABASE_PORT", "DATABASE_USER"], True)


def test_file_names_that_are_no_text(repo, monkeypatch):
    # Linux allows them, a Mac does not, so the walk is made up.
    name = os.fsdecode(b"\xff.py")
    monkeypatch.setattr(os, "walk", lambda top: [(str(top), [name], [name, "main.py"])])
    assert scan(repo).entry == "main.py"
    assert code_scan.Repo(repo.path).python == {"main.py"}
