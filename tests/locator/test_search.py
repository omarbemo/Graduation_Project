import json
import os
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


def _recording_run(monkeypatch) -> list:
    outputs: list = []
    real = search.subprocess.run

    def run(argv, **kwargs):
        proc = real(argv, **kwargs)
        outputs.append((argv, proc.stdout))
        return proc

    monkeypatch.setattr(search.subprocess, "run", run)
    return outputs


def test_repowise_index_never_searched(tmp_path: Path):
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / "pages.md").write_text("orders-func lives here\n")
    (tmp_path / ".repowise" / "deploy.tf").write_text('name = "orders-func"\n')
    (tmp_path / "main.tf").write_text('name = "orders-func"\n')

    result = anchor_search(tmp_path, Anchors(name="orders-func", terms=["orders-func"], file_globs=["*.tf"]))

    assert [c.path for c in result] == ["main.tf"]


def test_secret_files_never_read_by_rg(tmp_path: Path, monkeypatch):
    (tmp_path / ".ENV").write_text("NAME=orders-func\n")
    (tmp_path / "db.PEM").write_text("orders-func\n")
    (tmp_path / "my_Secret.txt").write_text("orders-func\n")
    (tmp_path / "app.py").write_text("NAME = 'orders-func'\n")
    outputs = _recording_run(monkeypatch)

    result = anchor_search(tmp_path, Anchors(name="orders-func", terms=["orders-func"], file_globs=["*"]))

    assert [c.path for c in result] == ["app.py"]
    rg_output = "".join(out for _, out in outputs)
    for name in (".ENV", "db.PEM", "my_Secret.txt"):
        assert name not in rg_output


def test_exclusions_built_from_safety_globs():
    from ai_service.locator.safety import SECRET_GLOBS, SENSITIVE_CONFIG_GLOBS

    args = search.RG_CONTENT_ARGS
    for glob in (*SECRET_GLOBS, *SENSITIVE_CONFIG_GLOBS):
        assert ["--iglob", f"!{glob}"] in [args[i : i + 2] for i in range(len(args) - 1)]
    for glob in SENSITIVE_CONFIG_GLOBS:
        assert f"!{glob}" not in search.RG_PATH_ARGS
    for args in (search.RG_CONTENT_ARGS, search.RG_PATH_ARGS):
        assert "!.git" in args and "!.repowise" in args


def test_sensitive_config_glob_evidence_only(tmp_path: Path):
    conn = "DefaultEndpointsProtocol=https;AccountKey=fake-not-real"
    (tmp_path / "local.settings.json").write_text(
        f'{{"Values": {{"APP": "orders-func", "AzureWebJobsStorage": "{conn}"}}}}\n'
    )
    (tmp_path / "function_app.py").write_text("APP = 'orders-func'\n")
    anchors = Anchors(
        name="orders-func", terms=["orders-func"], file_globs=["local.settings.json"]
    )

    by_path = {c.path: c for c in anchor_search(tmp_path, anchors)}

    settings = by_path["local.settings.json"]
    assert [e.detail for e in settings.evidence] == ["glob 'local.settings.json'"]
    assert all(e.line is None for e in settings.evidence)
    assert settings.score == 0.5


def test_sensitive_config_symlink_not_returned(tmp_path: Path):
    (tmp_path / "real.json").write_text("{}\n")
    (tmp_path / "local.settings.json").symlink_to(tmp_path / "real.json")

    anchors = Anchors(name="x", terms=[], file_globs=["local.settings.json"])

    assert anchor_search(tmp_path, anchors) == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read chmod 000 files")
def test_unreadable_file_keeps_partial_results(tmp_path: Path, caplog):
    (tmp_path / "ok.py").write_text("NAME = 'orders-func'\n")
    locked = tmp_path / "locked.py"
    locked.write_text("NAME = 'orders-func'\n")
    locked.chmod(0)
    try:
        with caplog.at_level("WARNING", logger="ai_service.locator.search"):
            result = anchor_search(tmp_path, Anchors(name="orders-func", terms=["orders-func"], file_globs=[]))
    finally:
        locked.chmod(0o644)

    assert [c.path for c in result] == ["ok.py"]
    assert "partial" in caplog.text


def test_rg_error_without_output_raises(tmp_path: Path, monkeypatch):
    def run(argv, **kwargs):
        return search.subprocess.CompletedProcess(argv, 2, "", "boom")

    monkeypatch.setattr(search.subprocess, "run", run)

    with pytest.raises(RuntimeError, match="ripgrep failed"):
        anchor_search(tmp_path, Anchors(terms=["x"], file_globs=[]))
