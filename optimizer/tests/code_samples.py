"""Small made-up repositories for the tests of the code scan. Nothing in them is run."""
import sys

import pytest

from optimizer.code_scan import scan_app

APP = "from fastapi import FastAPI\napp = FastAPI()\n"       # `code` starts at line 3
opened: list[str] | None = None


def _note_opened(event, arguments):
    if opened is not None and event in ("open", "os.scandir", "os.listdir"):
        opened.append(str(arguments[0]))


sys.addaudithook(_note_opened)      # cannot be removed; does nothing while `opened` is None


@pytest.fixture
def opens(monkeypatch):
    """Every file and folder that Python opens during the test."""
    monkeypatch.setattr(sys.modules[__name__], "opened", [])
    return opened


@pytest.fixture
def repo(tmp_path):
    """Call it with {path: text}. The repository is `repo.path`."""
    def write(files):
        for name, text in files.items():
            file = repo_path / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(text if isinstance(text, bytes) else text.encode())

    repo_path = write.path = tmp_path / "repo"
    repo_path.mkdir()
    return write


def scan(repo, code="", app_path=None, **files):
    """An app in main.py with `code` below it, and more files by name without `.py`."""
    repo({"requirements.txt": "fastapi\n", "main.py": APP + code,
          **{f"{name}.py": text for name, text in files.items()}})
    return scan_app(repo.path, app_path)


def places(findings):
    return [(f.path, f.line) for f in findings]


def settings(result):
    return {s.name: s.required for s in result.settings}
