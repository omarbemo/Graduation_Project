import json
import os
from pathlib import Path

import pytest

from langchain_core.language_models.fake_chat_models import FakeListChatModel

from ai_service.locator.agent import locate
from ai_service.locator.graph import NullGraph
from ai_service.locator.models import ResourceContext

FIXTURES = Path(__file__).parent / "fixtures"
REPO = FIXTURES / "functions_app"
MONOREPO = FIXTURES / "monorepo"
INTENT = "convert VM to Azure Functions"


class RecordingLLM(FakeListChatModel):
    """FakeListChatModel that records every message list it is sent."""

    received: list[list[str]] = []

    def _call(self, messages, *args, **kwargs):
        self.received.append([str(m.content) for m in messages])
        return super()._call(messages, *args, **kwargs)


class ExplodingLLM(FakeListChatModel):
    def _call(self, *args, **kwargs):
        raise AssertionError("LLM must not be called")


class StubGraph:
    def __init__(self, edges: dict[str, list[tuple[str, str]]]):
        self.edges = edges
        self.batches: list[list[str]] = []

    def available(self) -> bool:
        return True

    def neighbors(self, path: str, depth: int = 1) -> list[tuple[str, str]]:
        raise AssertionError("expand must use neighbors_many (one session)")

    def neighbors_many(self, paths, depth: int = 1) -> dict[str, list[tuple[str, str]]]:
        self.batches.append(list(paths))
        return {p: self.edges.get(p, []) for p in paths}


def _func_resource(name: str = "orders-func") -> ResourceContext:
    raw = json.loads((FIXTURES / "resource_func.json").read_text())
    raw.update(category="function_app", name=name)
    return ResourceContext.from_backend(raw)


def _llm(*replies: object) -> RecordingLLM:
    return RecordingLLM(
        responses=[r if isinstance(r, str) else json.dumps(r) for r in replies],
        received=[],
    )


def _final(*paths: str) -> dict:
    return {"final": [{"path": p, "reason": f"keep {p}"} for p in paths]}


def _all_text(llm: RecordingLLM) -> str:
    return "\n".join(m for call in llm.received for m in call)


def test_no_anchor_short_circuits(tmp_path: Path):
    (tmp_path / "README.md").write_text("nothing relevant\n")
    llm = ExplodingLLM(responses=["unused"])

    result = locate(_func_resource("zz-nonexistent"), tmp_path, NullGraph(), llm, INTENT)

    assert result.reason == "no_anchor"
    assert result.files == []
    assert result.graph_used is False


def _absent_resource(name: str = "zz-nonexistent") -> ResourceContext:
    resource = _func_resource(name)
    return resource.model_copy(update={"resource_group": "zz-rg", "tags": {}})


def test_no_anchor_when_name_absent_despite_glob_hits():
    """Globs (host.json, deploy.yml, ...) hit but the name appears nowhere."""
    llm = ExplodingLLM(responses=["unused"])

    result = locate(_absent_resource(), REPO, NullGraph(), llm, INTENT)

    assert result.reason == "no_anchor"
    assert result.files == []


def test_no_anchor_when_only_resource_group_hits(tmp_path: Path):
    (tmp_path / "host.json").write_text('{"rg": "zz-rg"}\n')
    llm = ExplodingLLM(responses=["unused"])

    result = locate(_absent_resource(), tmp_path, NullGraph(), llm, INTENT)

    assert result.reason == "no_anchor"
    assert result.files == []


def test_empty_name_is_no_anchor(tmp_path: Path):
    (tmp_path / "host.json").write_text('{"rg": "zz-rg"}\n')
    llm = ExplodingLLM(responses=["unused"])

    result = locate(_absent_resource(""), tmp_path, NullGraph(), llm, INTENT)

    assert result.reason == "no_anchor"
    assert result.files == []


def test_name_as_path_segment_counts_as_anchor(tmp_path: Path):
    (tmp_path / "zz-nonexistent").mkdir()
    (tmp_path / "zz-nonexistent" / "host.json").write_text("{}\n")
    llm = _llm({"final": []})

    result = locate(_absent_resource(), tmp_path, NullGraph(), llm, INTENT)

    assert result.reason == "ok"
    assert [f.path for f in result.files] == ["zz-nonexistent/host.json"]


def test_hallucinated_path_dropped():
    llm = _llm(_final("src/ghost.py", "host.json"))

    result = locate(_func_resource(), REPO, NullGraph(), llm, INTENT)

    paths = [f.path for f in result.files]
    assert "src/ghost.py" not in paths
    assert paths == ["host.json"]
    host = result.files[0]
    assert any(e.kind == "agent_read" and e.detail == "keep host.json" for e in host.evidence)


def test_kept_path_read_by_agent_is_allowed():
    llm = _llm(
        {"tool": "read_file", "args": {"path": "helpers/storage.py"}},
        _final("helpers/storage.py"),
    )

    result = locate(_func_resource(), REPO, NullGraph(), llm, INTENT)

    assert [f.path for f in result.files] == ["helpers/storage.py"]
    assert "def save_blob" in _all_text(llm)


def test_step_cap():
    llm = _llm({"tool": "grep", "args": {"term": "func"}})

    result = locate(_func_resource(), REPO, NullGraph(), llm, INTENT, max_steps=3)

    assert result.reason == "step_cap"
    assert len(llm.received) == 3
    assert result.files
    assert all(f.evidence for f in result.files)


def test_unparseable_reply_counts_and_is_corrected():
    llm = _llm("I think host.json is relevant", "```json\n" + json.dumps(_final("host.json")) + "\n```")

    result = locate(_func_resource(), REPO, NullGraph(), llm, INTENT)

    assert result.reason == "ok"
    assert [f.path for f in result.files] == ["host.json"]
    assert "JSON" in llm.received[1][-1]


def test_unparseable_loop_hits_step_cap():
    llm = _llm("no json here")

    result = locate(_func_resource(), REPO, NullGraph(), llm, INTENT, max_steps=2)

    assert result.reason == "step_cap"
    assert len(llm.received) == 2


def test_graph_unavailable_still_returns():
    llm = _llm({"final": []})

    result = locate(_func_resource(), REPO, NullGraph(), llm, INTENT)

    assert result.graph_used is False
    assert result.reason == "ok"
    paths = [f.path for f in result.files]
    assert paths[0] == ".github/workflows/deploy.yml"
    assert {"host.json", "function_app.py"} <= set(paths)


def test_graph_expansion_adds_edges():
    graph = StubGraph({"function_app.py": [("helpers/storage.py", "imports"), (".env", "imports")]})
    llm = _llm({"final": []})

    result = locate(_func_resource(), REPO, graph, llm, INTENT)

    assert result.graph_used is True
    by_path = {f.path: f for f in result.files}
    storage = by_path["helpers/storage.py"]
    assert storage.score == 0.3
    assert storage.evidence[0].kind == "graph_edge"
    assert storage.evidence[0].detail == "imported by function_app.py"
    assert ".env" not in by_path
    assert len(graph.batches) == 1 and "function_app.py" in graph.batches[0]


def test_graph_edge_wording_is_from_the_neighbours_side():
    graph = StubGraph({"function_app.py": [
        ("helpers/storage.py", "imported_by"), ("host.json", "calls"),
    ]})
    result = locate(_func_resource(), REPO, graph, _llm({"final": []}), INTENT)
    by_path = {f.path: f for f in result.files}
    details = [e.detail for e in by_path["helpers/storage.py"].evidence]
    assert details == ["imports function_app.py"]
    assert "linked (calls) to function_app.py" in [e.detail for e in by_path["host.json"].evidence]


def test_graph_neighbors_outside_repo_rejected(tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.py").write_text("print('outside')\n")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "host.json").write_text('{"app": "orders-func"}\n')
    (repo / "link").symlink_to(outside)
    graph = StubGraph(
        {
            "host.json": [
                ("../outside/x.py", "imports"),
                (str(outside / "x.py"), "imports"),
                ("link/x.py", "imports"),
            ]
        }
    )

    result = locate(_func_resource(), repo, graph, _llm({"final": []}), INTENT)

    assert [f.path for f in result.files] == ["host.json"]


def test_monorepo_ranks_specific_service_first():
    llm = _llm({"final": []})

    result = locate(_func_resource(), MONOREPO, NullGraph(), llm, INTENT)

    paths = [f.path for f in result.files]
    assert paths[0] == "services/orders-func/function_app.py"
    assert "services/orders-func/host.json" in paths
    assert not any(p.startswith("services/billing-func/") for p in paths)


def test_path_escape_rejected():
    llm = _llm(
        {"tool": "read_file", "args": {"path": "../../etc/passwd"}},
        {"tool": "read_file", "args": {"path": "/etc/passwd"}},
        {"tool": "list_dir", "args": {"path": ".."}},
        _final("../../etc/passwd", "/etc/passwd", "host.json"),
    )

    result = locate(_func_resource(), REPO, NullGraph(), llm, INTENT)

    assert [f.path for f in result.files] == ["host.json"]
    for call_index in (1, 2, 3):
        assert llm.received[call_index][-1].lower().startswith("error")
    assert "root:" not in _all_text(llm)


def test_symlink_escape_rejected(tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "notes.txt").write_text("outside-secret-text\n")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "host.json").write_text('{"name": "orders-func"}\n')
    (repo / "link").symlink_to(outside)
    llm = _llm(
        {"tool": "read_file", "args": {"path": "link/notes.txt"}},
        {"tool": "list_dir", "args": {"path": "link"}},
        _final("link/notes.txt"),
    )

    result = locate(_func_resource(), repo, NullGraph(), llm, INTENT)

    assert "link/notes.txt" not in [f.path for f in result.files]
    assert "outside-secret-text" not in _all_text(llm)
    assert "notes.txt" not in llm.received[2][-1]


def test_secret_file_never_sent_to_llm():
    secret_value = "fake-not-a-real-connection-string"
    assert secret_value in (REPO / ".env").read_text()
    llm = _llm(
        {"tool": "read_file", "args": {"path": ".env"}},
        {"tool": "grep", "args": {"term": "AzureWebJobsStorage"}},
        {"tool": "list_dir", "args": {"path": "."}},
        _final(".env", "host.json"),
    )

    result = locate(_func_resource(), REPO, NullGraph(), llm, INTENT)

    assert ".env" not in [f.path for f in result.files]
    text = _all_text(llm)
    assert secret_value not in text
    assert "FUNCTION_APP_NAME" not in text
    assert llm.received[1][-1].lower().startswith("error")
    listing = llm.received[3][-1].splitlines()
    assert ".env" not in listing and "host.json" in listing


def test_prompt_contains_intent_resource_and_candidates():
    llm = _llm({"final": []})

    locate(_func_resource(), REPO, NullGraph(), llm, INTENT)

    text = _all_text(llm)
    assert INTENT in text
    assert "orders-func" in text and "Microsoft.Compute/virtualMachines" in text
    assert "function_app" in text
    assert ".github/workflows/deploy.yml" in text
    assert '"tool"' in text and '"final"' in text


def test_prompt_has_no_source_snippets():
    snippet = "HTTP API for order intake"
    assert snippet in (MONOREPO / "services/orders-func/function_app.py").read_text()
    llm = _llm({"final": []})

    locate(_func_resource(), MONOREPO, NullGraph(), llm, INTENT)

    first = "\n".join(llm.received[0])
    assert snippet not in first
    assert "term 'orders-func' (line 1)" in first
    assert "glob 'host.json'" in first


def test_nested_trigger_keeps_app_root_files():
    llm = _llm({"final": []})

    result = locate(_func_resource(), FIXTURES / "nested_app", NullGraph(), llm, INTENT)

    paths = [f.path for f in result.files]
    assert paths[0] == "app/OrdersTrigger/__init__.py"
    assert {"app/host.json", "app/OrdersTrigger/function.json"} <= set(paths)
    assert "other_app/host.json" not in paths


def test_repowise_index_hidden_from_agent_tools(tmp_path: Path):
    (tmp_path / "host.json").write_text('{"app": "orders-func"}\n')
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / "pages.md").write_text("orders-func indexed-page-text\n")
    llm = _llm(
        {"tool": "list_dir", "args": {"path": "."}},
        {"tool": "grep", "args": {"term": "orders-func"}},
        _final("host.json"),
    )

    result = locate(_func_resource(), tmp_path, NullGraph(), llm, INTENT)

    assert [f.path for f in result.files] == ["host.json"]
    assert ".repowise/" not in llm.received[1][-1].splitlines()
    assert "indexed-page-text" not in _all_text(llm)
    assert ".repowise" not in _all_text(llm)


def test_grep_runtime_error_becomes_tool_error(monkeypatch):
    from ai_service.locator import agent

    def broken(*a, **k):
        raise RuntimeError("ripgrep failed: /private/path detail")

    llm = _llm({"tool": "grep", "args": {"term": "x"}}, _final("host.json"))
    monkeypatch.setattr(agent, "_run", broken)

    result = locate(_func_resource(), REPO, NullGraph(), llm, INTENT)

    assert result.reason == "ok"
    assert llm.received[1][-1].lower().startswith("error")


def test_read_file_oserror_becomes_tool_error(monkeypatch):
    real = Path.read_text

    def flaky(self, *a, **k):
        if self.name == "host.json":
            raise OSError("disk gone")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", flaky)
    llm = _llm({"tool": "read_file", "args": {"path": "host.json"}}, _final("host.json"))

    result = locate(_func_resource(), REPO, NullGraph(), llm, INTENT)

    assert result.reason == "ok"
    assert llm.received[1][-1].lower().startswith("error")


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read chmod 000 files")
def test_unreadable_file_does_not_abort(tmp_path: Path):
    (tmp_path / "host.json").write_text('{"app": "orders-func"}\n')
    locked = tmp_path / "locked.py"
    locked.write_text("orders-func\n")
    locked.chmod(0)
    llm = _llm({"tool": "grep", "args": {"term": "orders-func"}}, _final("host.json"))
    try:
        result = locate(_func_resource(), tmp_path, NullGraph(), llm, INTENT)
    finally:
        locked.chmod(0o644)

    assert result.reason == "ok"
    assert [f.path for f in result.files] == ["host.json"]
    assert "host.json:1:" in llm.received[1][-1]


def test_sensitive_config_never_reaches_llm(tmp_path: Path):
    conn = "DefaultEndpointsProtocol=https;AccountKey=fake-not-real"
    (tmp_path / "local.settings.json").write_text(
        f'{{"Values": {{"APP": "orders-func", "AzureWebJobsStorage": "{conn}"}}}}\n'
    )
    (tmp_path / "function_app.py").write_text("APP = 'orders-func'\n")
    llm = _llm(
        {"tool": "read_file", "args": {"path": "local.settings.json"}},
        {"tool": "grep", "args": {"term": "AccountKey"}},
        {"tool": "grep", "args": {"term": "orders-func"}},
        _final("local.settings.json", "function_app.py"),
    )

    result = locate(_func_resource(), tmp_path, NullGraph(), llm, INTENT)

    by_path = {f.path: f for f in result.files}
    settings = by_path["local.settings.json"]
    anchors = [e for e in settings.evidence if e.kind == "anchor_match"]
    assert [e.detail for e in anchors] == ["glob 'local.settings.json'"]
    assert all(e.line is None for e in settings.evidence)
    text = _all_text(llm)
    assert conn not in text and "AccountKey=" not in text
    assert llm.received[1][-1].lower().startswith("error")
    assert llm.received[2][-1] == "no matches"
    assert "local.settings.json:" not in llm.received[3][-1]


def test_model_reason_capped_at_200_chars():
    llm = _llm({"final": [{"path": "host.json", "reason": "x" * 5000}]})

    result = locate(_func_resource(), REPO, NullGraph(), llm, INTENT)

    agent_ev = [e for e in result.files[0].evidence if e.kind == "agent_read"]
    assert len(agent_ev[0].detail) == 200


def _many_files_repo(tmp_path: Path, count: int = 60) -> list[str]:
    paths = []
    for i in range(count):
        (tmp_path / f"m{i:02d}.py").write_text("NAME = 'orders-func'\n")
        paths.append(f"m{i:02d}.py")
    return paths


def test_results_capped_at_50_on_finalize(tmp_path: Path):
    _many_files_repo(tmp_path)

    result = locate(_func_resource(), tmp_path, NullGraph(), _llm({"final": []}), INTENT)

    assert result.reason == "ok"
    assert len(result.files) == 50


def test_results_capped_at_50_when_agent_keeps_all(tmp_path: Path):
    paths = _many_files_repo(tmp_path)

    result = locate(_func_resource(), tmp_path, NullGraph(), _llm(_final(*paths)), INTENT)

    assert len(result.files) == 50


def test_results_capped_at_50_on_step_cap(tmp_path: Path):
    _many_files_repo(tmp_path)
    llm = _llm({"tool": "list_dir", "args": {"path": "."}})

    result = locate(_func_resource(), tmp_path, NullGraph(), llm, INTENT, max_steps=1)

    assert result.reason == "step_cap"
    assert len(result.files) == 50


def test_templated_name_is_inferred():
    templated = FIXTURES / "templated_iac"
    llm = _llm(_final("infra/main.tf"))

    result = locate(_func_resource("orders-func"), templated, NullGraph(), llm, INTENT)

    assert result.reason == "inferred"
    assert "infra/main.tf" in [f.path for f in result.files]
    assert any(e.kind == "name_template" for f in result.files for e in f.evidence)


def test_inferred_step_cap_returns_step_cap():
    llm = _llm({"tool": "list_dir", "args": {"path": "."}})

    result = locate(
        _func_resource("orders-func"), FIXTURES / "templated_iac", NullGraph(), llm, INTENT,
        max_steps=2,
    )

    assert result.reason == "step_cap"
    assert "infra/main.tf" in [f.path for f in result.files]


# ------------------------------------------------ provider errors / inferred search


class RaisingLLM(FakeListChatModel):
    calls: int = 0

    def _call(self, *args, **kwargs):
        self.calls += 1
        raise RuntimeError("provider says secret-detail")


def test_llm_errors_fall_back_to_candidates(caplog):
    llm = RaisingLLM(responses=["unused"])

    result = locate(_func_resource(), REPO, NullGraph(), llm, INTENT)

    assert result.reason == "ok"
    assert result.files
    assert llm.calls <= 3
    assert "secret-detail" not in caplog.text


def _search(llm, **kw):
    return locate(
        _absent_resource(), REPO, NullGraph(), llm, INTENT, allow_inferred=True, **kw
    )


def test_search_keeps_read_file_with_reason():
    llm = _llm(
        {"tool": "read_file", "args": {"path": "host.json"}},
        {"final": [{"path": "host.json", "reason": "name built from prefix var"}]},
    )

    result = _search(llm)

    assert result.reason == "inferred"
    assert [f.path for f in result.files] == ["host.json"]
    ev = result.files[0].evidence
    assert [(e.kind, e.detail) for e in ev] == [("agent_inferred", "name built from prefix var")]


def test_search_keeps_the_models_order_not_alphabetical():
    llm = _llm(
        {"tool": "read_file", "args": {"path": "requirements.txt"}},
        {"tool": "read_file", "args": {"path": "function_app.py"}},
        {"tool": "read_file", "args": {"path": "host.json"}},
        {"final": [
            {"path": "requirements.txt", "reason": "most relevant"},
            {"path": "host.json", "reason": "second"},
            {"path": "function_app.py", "reason": "third"},
        ]},
    )

    result = _search(llm)

    assert [f.path for f in result.files] == ["requirements.txt", "host.json", "function_app.py"]
    assert [f.score for f in result.files] == [1.02, 1.01, 1.0]


def test_search_drops_unread_file():
    result = _search(_llm(_final("host.json")))
    assert result.reason == "no_anchor"
    assert result.files == []


def test_search_drops_empty_reason():
    llm = _llm(
        {"tool": "read_file", "args": {"path": "host.json"}},
        {"final": [{"path": "host.json", "reason": "  "}]},
    )
    result = _search(llm)
    assert result.reason == "no_anchor"
    assert result.files == []


def test_search_empty_final_is_no_anchor():
    result = _search(_llm({"final": []}))
    assert result.reason == "no_anchor"
    assert result.files == []


def test_search_step_cap_is_no_anchor():
    llm = _llm({"tool": "list_dir", "args": {"path": "."}})
    result = _search(llm)
    assert result.reason == "no_anchor"
    assert result.files == []
    assert len(llm.received) == 15


def test_search_provider_errors_are_no_anchor():
    llm = RaisingLLM(responses=["unused"])
    result = _search(llm)
    assert result.reason == "no_anchor"
    assert llm.calls == 3


def test_inferred_disabled_by_default_makes_no_llm_call():
    result = locate(_absent_resource(), REPO, NullGraph(), ExplodingLLM(responses=["x"]), INTENT)
    assert result.reason == "no_anchor"


def test_search_prompt_has_paths_only_and_no_secrets():
    llm = _llm({"final": []})
    _search(llm)
    text = _all_text(llm)
    assert "host.json" in text
    assert "fake-not-a-real-connection-string" not in text
    assert ".env" not in text.replace("Change intent", "")
    assert '"version"' not in text  # host.json content


class StubRetriever:
    def __init__(self, hits):
        self.hits = hits
        self.queries: list[str] = []

    def search(self, repo, query, k=10):
        self.queries.append(query)
        return self.hits


def test_search_seeds_include_retriever_hits():
    from ai_service.locator.retriever import Hit

    retriever = StubRetriever([Hit("helpers/storage.py"), Hit("../outside.py"), Hit(".env")])
    llm = _llm(_final())

    result = _search(llm, retriever=retriever)

    assert retriever.queries == ["zz-nonexistent Microsoft.Compute/virtualMachines function_app"]
    prompt = llm.received[0][1]
    assert "- helpers/storage.py" in prompt
    assert "outside.py" not in prompt and ".env" not in prompt
    assert result.reason == "no_anchor"
    assert result.files == []


def test_retriever_hits_alone_never_become_results():
    from ai_service.locator.retriever import Hit

    llm = _llm({"final": [{"path": "helpers/storage.py", "reason": "looks relevant"}]})
    result = _search(llm, retriever=StubRetriever([Hit("helpers/storage.py")]))
    assert result.reason == "no_anchor"
    assert result.files == []


def test_raising_retriever_is_non_fatal(caplog):
    class Boom:
        def search(self, repo, query, k=10):
            raise RuntimeError("secret-detail")

    result = _search(_llm(_final()), retriever=Boom())

    assert result.reason == "no_anchor"
    assert "secret-detail" not in caplog.text


def test_search_retriever_hits_survive_seed_cap(tmp_path: Path):
    from ai_service.locator.retriever import Hit

    for i in range(60):
        (tmp_path / "infra").mkdir(exist_ok=True)
        (tmp_path / "infra" / f"m{i:02d}.tf").write_text("# x\n")
    (tmp_path / "helpers.py").write_text("x = 1\n")
    llm = _llm(_final())
    locate(
        _absent_resource(), tmp_path, NullGraph(), llm, INTENT, allow_inferred=True,
        retriever=StubRetriever([Hit("helpers.py")]),
    )
    prompt = llm.received[0][1]
    assert "- helpers.py" in prompt
    tf = [line for line in prompt.splitlines() if line.endswith(".tf")]
    assert tf == sorted(tf) and len(tf) < 60


def test_malformed_retriever_hits_are_non_fatal():
    result = _search(_llm(_final()), retriever=StubRetriever([{"path": "a.py"}, 5]))
    assert result.reason == "no_anchor"


# ------------------------------------------------ semantic_retrieve node


def test_semantic_retrieve_runs_only_on_inferred_path():
    anchored = StubRetriever([])
    llm = _llm(_final())
    result = locate(
        _func_resource("orders-func"), REPO, NullGraph(), llm, INTENT,
        allow_inferred=True, retriever=anchored,
    )
    assert anchored.queries == []

    inferred = StubRetriever([])
    _search(_llm(_final()), retriever=inferred)
    assert len(inferred.queries) == 1


def test_semantic_hits_seed_search_prompt(tmp_path: Path):
    from ai_service.locator.retriever import Hit

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "orders_processor.py").write_text("x = 1\n")
    llm = _llm(_final())
    locate(
        _absent_resource(), tmp_path, NullGraph(), llm, INTENT, allow_inferred=True,
        retriever=StubRetriever([Hit("src/orders_processor.py")]),
    )
    assert "- src/orders_processor.py" in llm.received[0][1]


def test_semantic_retrieve_failure_is_non_fatal(caplog):
    class Boom:
        def search(self, repo, query, k=10):
            raise RuntimeError("secret-detail")

    with caplog.at_level("WARNING"):
        result = _search(_llm(_final()), retriever=Boom())

    assert result.reason == "no_anchor"
    assert "RuntimeError" in caplog.text
    assert "secret-detail" not in caplog.text


def test_graph_wires_semantic_retrieve_before_search(monkeypatch):
    from langgraph.graph import StateGraph

    from ai_service.locator import agent

    nodes: list[str] = []
    edges: list[tuple[str, str]] = []

    class Spy(StateGraph):
        def add_node(self, name, *a, **kw):
            nodes.append(name)
            return super().add_node(name, *a, **kw)

        def add_edge(self, start, end):
            edges.append((start, end))
            return super().add_edge(start, end)

    monkeypatch.setattr(agent, "StateGraph", Spy)
    _search(_llm(_final()))

    assert "semantic_retrieve" in nodes
    assert ("semantic_retrieve", "search") in edges
