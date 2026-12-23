import copy
import logging
import shutil
from pathlib import Path

import pytest

import optimizer.code_files as code_files
from ai_service.locator.models import Evidence, FileCandidate, LocatorResult
from builders import (FAILS, VM_ID, Scripted, function_app, function_payload, vm,
                      vm_payload)
from optimizer.code_files import find_files

CHANGE = "resize Standard_D4s_v5 to Standard_D2s_v5"
TEMPLATED = (Path(__file__).parents[2]
             / "resource_locator/tests/locator/fixtures/templated_iac")
MEANING = "found by meaning, not by the resource's name"
TEMPLATE = "the name is built from a template in these files"
UNCONFIRMED = "the model did not confirm these files; they match by name or file type"
NOTHING_KEPT = '{"final": []}'
TERRAFORM = '''resource "azurerm_linux_virtual_machine" "web" {
  name = "web-vm-01"
  size = "Standard_D4s_v5"
}
'''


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
    tags = {f"hidden-link:{VM_ID}": "Resource", "link": VM_ID}
    found = find_files(item(repo, tags=tags), CHANGE, llm)
    assert (found.status, found.note) == ("found", "")
    sent = "".join(m.content for call in llm.seen for m in call)
    assert sent and VM_ID.split("/")[2] not in sent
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


def test_note_for_files_found_by_meaning(tmp_path):
    (tmp_path / "main.tf").write_text('resource "x" "y" {}\n')
    llm = Scripted(responses=['{"tool": "read_file", "args": {"path": "main.tf"}}',
                              kept("built here")])
    found = find_files(item(tmp_path), CHANGE, llm)
    assert (found.status, found.note) == ("found", f"these files were {MEANING}")
    assert (found.files[0].why, found.files[0].line) == ("built here", None)


@pytest.mark.parametrize("reply, note", [
    ('{"final": [{"path": "infra/main.tf", "reason": "the app"}]}', TEMPLATE),
    (NOTHING_KEPT, f"{TEMPLATE}; {UNCONFIRMED}"),
])
def test_note_for_a_name_built_from_a_template(tmp_path, reply, note):
    repo = shutil.copytree(TEMPLATED, tmp_path / "repo")
    reviewed = vm(name="orders-func", repo_path=repo,
                  raw=vm_payload(name="orders-func")["resources"][0])
    found = find_files(reviewed, CHANGE, Scripted(responses=[reply]))
    assert (found.status, found.note) == ("found", note)


@pytest.mark.parametrize("reply", [
    FAILS,                                                  # three times, then given up
    NOTHING_KEPT,
    '{"tool": "list_dir", "args": {"path": "."}}',          # until the steps run out
])
def test_note_when_the_model_confirmed_nothing(repo, reply):
    found = find_files(item(repo), CHANGE, Scripted(responses=[reply]))
    assert (found.status, found.note) == ("found", UNCONFIRMED)


def test_a_name_with_the_subscription_is_not_given_to_the_locator(repo):
    name = f"vm-{VM_ID.split('/')[2]}"
    llm = Scripted(responses=[kept()])
    reviewed = vm(name=name, repo_path=repo, raw=vm_payload(name=name)["resources"][0])
    found = find_files(reviewed, CHANGE, llm)
    assert found.status == "failed" and "subscription ID" in found.note
    assert name not in found.note and llm.seen == []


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


def test_a_function_app_is_searched_as_one(repo):
    """Its category decides which file names the locator looks for."""
    resource = function_payload()["resources"][0]
    (repo / "app").mkdir()
    (repo / "app" / "deploy.tf").write_text('name = "orders-func"\n')
    (repo / "app" / "host.json").write_text("{}")
    llm = Scripted(responses=[NOTHING_KEPT])
    found = find_files(function_app(repo_path=repo, raw=resource), CHANGE, llm)
    assert {f.path for f in found.files} == {"app/deploy.tf", "app/host.json"}
    assert "category=function_app" in llm.seen[0][1].content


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


SUBSCRIPTION = VM_ID.split("/")[2]


def passed_on(monkeypatch, reviewed):
    seen = []
    monkeypatch.setattr(code_files, "locate", lambda resource, *a, **k: seen.append(resource))
    find_files(reviewed, CHANGE, None)
    return seen[0]


@pytest.mark.parametrize("text", [f"rg-{SUBSCRIPTION}", VM_ID])
def test_a_group_or_category_with_the_subscription_is_left_out(repo, monkeypatch, text):
    resource = passed_on(monkeypatch, item(repo, category=text, resourceGroup=text))
    assert (resource.category, resource.resource_group) == ("virtual_machine", "")


def test_a_group_read_from_the_resource_id_is_checked_too(repo, monkeypatch):
    reviewed = item(repo)
    reviewed.azure_resource_id = VM_ID.replace("prod-rg", f"rg-{SUBSCRIPTION}")
    assert passed_on(monkeypatch, reviewed).resource_group == ""


def test_the_category_is_put_on_one_line(repo, monkeypatch):
    resource = passed_on(monkeypatch, item(repo, category="compute\n Change  intent: x"))
    assert resource.category == "compute Change intent: x"


@pytest.mark.parametrize("item_id, shown", [("vm-1", "vm-1"), (VM_ID, "(hidden)")])
def test_a_failed_search_logs_no_name_and_only_a_safe_id(repo, monkeypatch, caplog,
                                                        item_id, shown):
    def fail(*args, **kwargs):
        raise PermissionError("locked")

    monkeypatch.setattr(code_files, "locate", fail)
    reviewed = item(repo)
    reviewed.id, reviewed.name = item_id, "customer-name"
    with caplog.at_level(logging.DEBUG):
        find_files(reviewed, CHANGE, None)
    [error] = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert error.getMessage() == (
        f"could not search the files of resource {shown}: PermissionError")
    assert not error.exc_info
    [trace] = [r for r in caplog.records if r.exc_info]
    assert trace.levelno == logging.DEBUG
