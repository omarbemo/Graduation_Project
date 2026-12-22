import copy

import pytest

import optimizer.code_files as code_files
from ai_service.locator.models import Evidence, FileCandidate, LocatorResult
from builders import VM_ID, vm, vm_payload
from optimizer.code_files import find_files
from test_graph import Scripted

CHANGE = "resize Standard_D4s_v5 to Standard_D2s_v5"
TERRAFORM = '''resource "azurerm_linux_virtual_machine" "web" {
  name = "web-vm-01"
  size = "Standard_D4s_v5"
}
'''


@pytest.fixture(autouse=True)
def no_local_settings(monkeypatch):
    monkeypatch.delenv("LOCATOR_RAG", raising=False)
    monkeypatch.delenv("LOCATOR_MAX_PROMPT_TOKENS", raising=False)


def item(repo, **resource):
    return vm(repo_path=repo, raw=vm_payload(**resource)["resources"][0])


def kept(reason="defines the VM"):
    return f'{{"final": [{{"path": "main.tf", "reason": "{reason}"}}]}}'


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "main.tf").write_text(TERRAFORM)
    return tmp_path


@pytest.mark.parametrize("path, note", [(None, "no repository"),
                                        ("missing-folder", "not a folder"),
                                        ("a-file", "not a folder")])
def test_no_repo(tmp_path, path, note):
    (tmp_path / "a-file").write_text("x")
    llm = Scripted(responses=[kept()])
    found = find_files(item(path and tmp_path / path), CHANGE, llm)
    assert found.status == "no_repo" and note in found.note
    assert str(tmp_path) not in found.note and llm.seen == []


def test_finds_files_in_a_real_folder(repo):
    llm = Scripted(responses=[kept()])
    found = find_files(item(repo), CHANGE, llm)
    assert (found.status, found.note) == ("found", "")
    [ref] = found.files
    assert (ref.path, ref.line, ref.why) == ("main.tf", 2, "defines the VM")
    assert CHANGE in llm.seen[0][1].content


def test_first_evidence_explains_when_the_model_gave_no_reason(repo):
    [ref] = find_files(item(repo), CHANGE, Scripted(responses=[kept("")])).files
    assert ref.why.startswith("term 'web-vm-01':") and ref.line == 2


def test_name_in_no_file(tmp_path):
    (tmp_path / "other.tf").write_text('resource "x" "y" {}\n')
    found = find_files(item(tmp_path), CHANGE, Scripted(responses=['{"final": []}']))
    assert (found.status, found.files) == ("none", [])
    assert "found in no file" in found.note


@pytest.mark.parametrize("reason, words", [("inferred", "by meaning"),
                                           ("step_cap", "ran out of steps")])
def test_note_explains_how_the_files_were_found(repo, monkeypatch, reason, words):
    candidate = FileCandidate(path="main.tf", score=1,
                              evidence=[Evidence(kind="agent_inferred", detail="built here")])
    result = LocatorResult(resource_id="vm-1", files=[candidate], graph_used=False,
                           reason=reason)
    monkeypatch.setattr(code_files, "locate", lambda *args, **kwargs: result)
    found = find_files(item(repo), CHANGE, Scripted(responses=["x"]))
    assert found.status == "found" and words in found.note
    assert (found.files[0].why, found.files[0].line) == ("built here", None)


def test_the_locator_gets_a_completed_copy(repo, monkeypatch):
    seen = {}

    def locate(resource, *args, **kwargs):
        seen.update(kwargs, resource=resource)
        return LocatorResult(resource_id="vm-1", files=[], graph_used=False,
                             reason="no_anchor")

    monkeypatch.setattr(code_files, "locate", locate)
    tags = {"env": "prod", "count": 1234, "none": None,
            "link": VM_ID, "sub": VM_ID.split("/")[2]}
    reviewed = item(repo, tags=tags)
    before = copy.deepcopy(reviewed.raw)
    find_files(reviewed, CHANGE, Scripted(responses=["x"]))
    resource = seen["resource"]
    assert (resource.category, resource.resource_group) == ("virtual_machine", "prod-rg")
    assert resource.tags == {"env": "prod", "count": "1234"}
    assert seen["allow_inferred"] is True
    assert reviewed.raw == before


def test_given_category_and_group_are_kept(repo, monkeypatch):
    seen = []
    monkeypatch.setattr(code_files, "locate", lambda resource, *a, **k: seen.append(resource))
    find_files(item(repo, category="compute", resourceGroup="mine", tags=None), CHANGE, None)
    assert (seen[0].category, seen[0].resource_group, seen[0].tags) == ("compute", "mine", {})


@pytest.mark.parametrize("name", ["ResourceContext.from_backend", "RepowiseGraph",
                                  "build_retriever_from_env", "locate"])
def test_any_failure_is_reported_not_raised(repo, monkeypatch, name):
    def fail(*args, **kwargs):
        raise PermissionError(f"{repo}/secret is locked")

    monkeypatch.setattr(f"optimizer.code_files.{name}", fail)
    found = find_files(item(repo), CHANGE, Scripted(responses=[kept()]))
    assert found.status == "failed" and "PermissionError" in found.note
    assert str(repo) not in found.note and "locked" not in found.note
