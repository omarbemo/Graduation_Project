import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from ai_service.locator import api
from ai_service.locator.review import ReviewResult
from ai_service.main import create_app

FIXTURES = Path(__file__).parent / "fixtures"
REPO = FIXTURES / "functions_app"


def _resource() -> dict:
    raw = json.loads((FIXTURES / "resource_func.json").read_text())
    raw.update(category="function_app", name="orders-func")
    return raw


def _client(monkeypatch, root: Path | None = FIXTURES, replies=('{"final": []}',)) -> TestClient:
    if root is None:
        monkeypatch.delenv("LOCATOR_REPO_ROOT", raising=False)
    else:
        monkeypatch.setenv("LOCATOR_REPO_ROOT", str(root))
    return TestClient(create_app(llm=FakeListChatModel(responses=list(replies))))


def _locate_body(repo: Path | str = REPO, resource: dict | None = None) -> dict:
    return {
        "resource": resource if resource is not None else _resource(),
        "repo_path": str(repo),
        "change_intent": "convert VM to Azure Functions",
    }


def test_locate_ok(monkeypatch):
    resp = _client(monkeypatch).post("/locate", json=_locate_body())

    assert resp.status_code == 200
    assert resp.json()["files"]


def test_locate_name_absent_is_no_anchor(monkeypatch):
    resource = _resource()
    resource.update(name="zz-nonexistent", resourceGroup="zz-rg", tags={})

    resp = _client(monkeypatch, replies=("not json",)).post(
        "/locate", json=_locate_body(resource=resource)
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["reason"] == "no_anchor"
    assert body["files"] == []


def test_locate_empty_name_is_no_anchor(monkeypatch):
    resource = _resource()
    resource.update(name="", tags={})

    resp = _client(monkeypatch).post("/locate", json=_locate_body(resource=resource))

    assert resp.status_code == 200
    assert resp.json()["reason"] == "no_anchor"
    assert resp.json()["files"] == []


def test_path_outside_root_rejected(monkeypatch):
    resp = _client(monkeypatch).post("/locate", json=_locate_body("/etc"))

    assert resp.status_code == 400


def test_dotdot_and_symlink_escape_rejected(monkeypatch, tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "link").symlink_to(REPO)
    client = _client(monkeypatch, root)

    assert client.post("/locate", json=_locate_body(root / ".." / "root" / ".." / "x")).status_code == 400
    assert client.post("/locate", json=_locate_body(root / "link")).status_code == 400


def test_missing_directory_rejected(monkeypatch):
    resp = _client(monkeypatch).post("/locate", json=_locate_body(FIXTURES / "nope"))

    assert resp.status_code == 400


def test_unset_root_rejected(monkeypatch):
    resp = _client(monkeypatch, root=None).post("/locate", json=_locate_body())

    assert resp.status_code == 400


def test_falls_back_to_null_graph(monkeypatch):
    resp = _client(monkeypatch).post("/locate", json=_locate_body())

    assert resp.status_code == 200
    assert resp.json()["graph_used"] is False


def test_malformed_resource_422(monkeypatch):
    resource = _resource()
    del resource["azureResourceId"]

    resp = _client(monkeypatch).post("/locate", json=_locate_body(resource=resource))

    assert resp.status_code == 422
    assert "azureResourceId" in resp.json()["detail"]


def test_invalid_resource_type_422(monkeypatch):
    resource = _resource()
    resource["tags"] = "not-a-dict"

    resp = _client(monkeypatch).post("/locate", json=_locate_body(resource=resource))

    assert resp.status_code == 422
    assert "tags" in resp.json()["detail"]


def test_llm_not_configured_503(monkeypatch):
    monkeypatch.setenv("LOCATOR_REPO_ROOT", str(FIXTURES))

    resp = TestClient(create_app()).post("/locate", json=_locate_body())

    assert resp.status_code == 503
    assert resp.json()["detail"] == "LLM not configured"


def test_locate_runtime_error_503(monkeypatch, caplog):
    def boom(*a, **k):
        raise RuntimeError("ripgrep failed: rg: /srv/private/repo/x.py: Permission denied")

    monkeypatch.setattr(api, "locate", boom)
    with caplog.at_level("ERROR", logger="ai_service.locator.api"):
        resp = _client(monkeypatch).post("/locate", json=_locate_body())

    assert resp.status_code == 503
    assert resp.json()["detail"] == "locator failed: ripgrep unavailable or search error"
    assert "/srv/private" in caplog.text


def test_review_disabled_by_default_503(monkeypatch):
    monkeypatch.delenv("LOCATOR_CRITIQUE_ENABLED", raising=False)

    def no_subprocess(*a, **k):
        raise AssertionError("subprocess must not be spawned")

    monkeypatch.setattr("ai_service.locator.review.subprocess.run", no_subprocess)
    resp = _client(monkeypatch).post("/review", json={"repo_path": str(REPO), "intent": "x"})

    assert resp.status_code == 503
    assert "critique disabled" in resp.json()["detail"]


def test_review_ok(monkeypatch):
    monkeypatch.setattr(
        api, "review_diff", lambda repo, intent: ReviewResult(passed=True, findings=[], raw={"outcome": "verified"})
    )
    resp = _client(monkeypatch).post("/review", json={"repo_path": str(REPO), "intent": "x"})

    assert resp.status_code == 200
    assert resp.json() == {"passed": True, "findings": [], "raw": {"outcome": "verified"}}


def test_review_failure_502(monkeypatch, caplog):
    def fail(repo, intent):
        raise RuntimeError("critique failed: unexpected exit code 9 at /srv/private")

    monkeypatch.setattr(api, "review_diff", fail)
    with caplog.at_level("ERROR", logger="ai_service.locator.api"):
        resp = _client(monkeypatch).post("/review", json={"repo_path": str(REPO), "intent": "x"})

    assert resp.status_code == 502
    assert resp.json()["detail"] == "review failed"
    assert "exit code 9" in caplog.text


def test_review_path_outside_root_rejected(monkeypatch):
    resp = _client(monkeypatch).post("/review", json={"repo_path": "/etc", "intent": "x"})

    assert resp.status_code == 400


class _CountingLLM(FakeListChatModel):
    calls: int = 0

    def _call(self, *args, **kwargs):
        self.calls += 1
        return super()._call(*args, **kwargs)


def _absent_body() -> dict:
    resource = _resource()
    resource.update(name="zz-nonexistent", resourceGroup="zz-rg", tags={})
    return _locate_body(resource=resource)


def _counting_client(monkeypatch, llm) -> TestClient:
    monkeypatch.setenv("LOCATOR_REPO_ROOT", str(FIXTURES))
    return TestClient(create_app(llm=llm))


def test_locate_runs_inferred_search_by_default(monkeypatch):
    llm = _CountingLLM(responses=['{"final": []}'])
    resp = _counting_client(monkeypatch, llm).post("/locate", json=_absent_body())

    assert resp.status_code == 200
    assert resp.json()["reason"] == "no_anchor"
    assert llm.calls == 1


def test_locate_allow_inferred_false_makes_no_llm_call(monkeypatch):
    llm = _CountingLLM(responses=['{"final": []}'])
    body = {**_absent_body(), "allow_inferred": False}
    resp = _counting_client(monkeypatch, llm).post("/locate", json=body)

    assert resp.status_code == 200
    assert resp.json()["reason"] == "no_anchor"
    assert llm.calls == 0


def _ask_body(repo: Path | str = REPO, question: str = "what does this do?") -> dict:
    return {"repo_path": str(repo), "question": question}


def test_ask_ok(monkeypatch):
    replies = ['{"tool": "read_file", "args": {"path": "host.json"}}',
               '{"answer": "config", "sources": [{"path": "host.json"}]}']
    resp = _client(monkeypatch, replies=replies).post("/ask", json=_ask_body())
    assert resp.status_code == 200
    body = resp.json()
    assert body["answer"] == "config"
    assert body["sources"] == [{"path": "host.json", "start": None, "end": None}]
    assert body["steps"] == 2


def test_ask_llm_not_configured_503(monkeypatch):
    monkeypatch.setenv("LOCATOR_REPO_ROOT", str(FIXTURES))
    resp = TestClient(create_app()).post("/ask", json=_ask_body())
    assert resp.status_code == 503


def test_ask_repo_outside_root_400(monkeypatch, tmp_path):
    resp = _client(monkeypatch).post("/ask", json=_ask_body(repo=tmp_path))
    assert resp.status_code == 400


@pytest.mark.parametrize("question", ["", "x" * 2001])
def test_ask_bad_question_422(monkeypatch, question):
    resp = _client(monkeypatch).post("/ask", json=_ask_body(question=question))
    assert resp.status_code == 422


def test_create_app_stores_retriever(monkeypatch):
    sentinel = object()
    assert create_app(retriever=sentinel).state.retriever is sentinel
    assert create_app().state.retriever is None
