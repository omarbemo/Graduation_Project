import json
import shutil
from pathlib import Path

import pytest

from ai_service.locator import search
from ai_service.locator.anchors import Anchors, derive_anchors
from ai_service.locator.models import ResourceContext
from ai_service.locator.search import anchor_search

FIXTURES = Path(__file__).parent / "fixtures"
REPO = FIXTURES / "functions_app"


def _func_resource(name: str) -> ResourceContext:
    raw = json.loads((FIXTURES / "resource_func.json").read_text())
    raw.update(category="function_app", name=name)
    return ResourceContext.from_backend(raw)


def test_finds_host_json():
    anchors = derive_anchors(_func_resource("orders-func"))
    paths = {c.path for c in anchor_search(REPO, anchors)}

    assert "host.json" in paths
    assert "function_app.py" in paths


def test_scoring_iac_bonus_and_order():
    anchors = derive_anchors(_func_resource("orders-func"))
    result = anchor_search(REPO, anchors)
    by_path = {c.path: c for c in result}

    wf = by_path[".github/workflows/deploy.yml"]
    # name term hit (1.0) + IaC glob hit (0.5) + IaC bonus (1.0)
    assert wf.score == 2.5
    assert any(e.line == 10 and "orders-func" in e.detail for e in wf.evidence)
    assert by_path["host.json"].score == 0.5
    assert by_path["host.json"].evidence[0].line is None
    assert all(e.kind == "anchor_match" for c in result for e in c.evidence)
    scores = [(-c.score, c.path) for c in result]
    assert scores == sorted(scores)


def test_iac_bonus_uses_explicit_name_not_first_term():
    wf = ".github/workflows/deploy.yml"
    by_name = {
        c.path: c
        for c in anchor_search(
            REPO, Anchors(name="orders-func", terms=["ubuntu-latest", "orders-func"], file_globs=[])
        )
    }
    # name hit (1.0) + IaC bonus (1.0) + 'ubuntu-latest' term hit (1.0); no bonus for the first term
    assert by_name[wf].score == 3.0
    no_name = {
        c.path: c
        for c in anchor_search(REPO, Anchors(terms=["orders-func"], file_globs=[]))
    }
    assert no_name[wf].score == 1.0


def test_no_anchor_empty():
    anchors = Anchors(terms=["zz-nonexistent"], file_globs=[])

    assert anchor_search(REPO, anchors) == []


def test_env_file_never_returned():
    assert "orders-func" in (REPO / ".env").read_text()
    anchors = derive_anchors(_func_resource("orders-func"))

    assert ".env" not in {c.path for c in anchor_search(REPO, anchors)}


def test_symlink_to_secret_not_returned(tmp_path: Path):
    (tmp_path / ".env").write_text("NAME=orders-func\n")
    (tmp_path / "config.txt").symlink_to(tmp_path / ".env")
    anchors = Anchors(terms=["orders-func"], file_globs=[])

    assert anchor_search(tmp_path, anchors) == []


def test_long_snippet_trimmed(tmp_path: Path):
    (tmp_path / "a.txt").write_text("orders-func " + "x" * 500 + "\n")
    result = anchor_search(tmp_path, Anchors(terms=["orders-func"], file_globs=[]))

    assert len(result[0].evidence[0].detail) <= len("term 'orders-func': ") + 200


def test_missing_rg_raises(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda _name: None)

    with pytest.raises(RuntimeError, match="ripgrep not found"):
        anchor_search(REPO, Anchors(terms=["x"], file_globs=[]))
