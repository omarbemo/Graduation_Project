"""Downloading the guidance pages and choosing passages, with no network or models."""
from pathlib import Path

import pytest
import requests

from mini_rag.doc_index import Passage
from optimizer import knowledge
from optimizer.knowledge import (
    download,
    home,
    load_docs,
    load_sources,
    open_index,
    queries_for,
    search_for,
    searches_for,
)
from optimizer.models import Option
from builders import function_app, vm

SOURCE = {"id": "advisor-resize", "url": "https://learn.microsoft.com/page", "tags": ["vm"]}
PAGE = """---
title: Resize VMs - Azure Advisor | Microsoft Learn
updated_at: 2026-04-01T22:16:00.0000000Z
---

# Resize VMs

Use 40% or lower — not “more”.
"""


class Reply:
    def __init__(self, text, status=200):
        self.status_code = status
        self.content = text.encode("utf-8")


def reply_with(monkeypatch, reply):
    """Answer every request with `reply`, raising it if it is an error."""
    calls = []

    def get(url, **options):
        calls.append((url, options))
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(knowledge.requests, "get", get)
    return calls


def test_reads_title_and_date(tmp_path):
    (tmp_path / "advisor-resize.md").write_text(PAGE, encoding="utf-8")

    [doc] = load_docs([SOURCE], tmp_path)

    assert doc.id == "advisor-resize"
    assert doc.title == "Resize VMs - Azure Advisor"
    assert doc.updated == "2026-04-01"
    assert doc.url == SOURCE["url"]
    assert doc.tags == ("vm",)
    assert doc.text == PAGE


def test_missing_page_says_how_to_get_it(tmp_path):
    with pytest.raises(RuntimeError, match="advisor-resize.*python -m optimizer docs"):
        load_docs([SOURCE], tmp_path)


def test_download_saves_the_page_as_sent(tmp_path, monkeypatch):
    calls = reply_with(monkeypatch, Reply(PAGE))
    pages = tmp_path / "new" / "pages"

    download([SOURCE], pages)

    assert (pages / "advisor-resize.md").read_bytes() == PAGE.encode("utf-8")
    assert [p.name for p in pages.iterdir()] == ["advisor-resize.md"]
    assert calls == [(SOURCE["url"], {"headers": {"Accept": "text/markdown"}, "timeout": 30})]


@pytest.mark.parametrize("reply", [
    Reply("<!DOCTYPE html><html></html>"),
    Reply(PAGE, status=404),
    Reply("---\ntitle: No date\n---\ntext\n"),
    Reply("---\nupdated_at: 2026-04-01T00:00:00Z\n---\ntext\n"),
    Reply("---\ntitle: Never closed\nupdated_at: 2026-04-01T00:00:00Z\n"),
    requests.Timeout("too slow"),
    requests.ConnectionError("no network"),
], ids=["html", "404", "no-date", "no-title", "unclosed", "timeout", "offline"])
def test_html_reply_is_refused_and_old_copy_kept(tmp_path, monkeypatch, reply):
    old = tmp_path / "advisor-resize.md"
    old.write_text("earlier copy")
    reply_with(monkeypatch, reply)

    with pytest.raises(RuntimeError, match="advisor-resize"):
        download([SOURCE], tmp_path)

    assert old.read_text() == "earlier copy"
    assert list(tmp_path.iterdir()) == [old]


def test_every_source_has_a_tag_and_unique_id():
    sources = load_sources()

    tags = {s["id"]: s["tags"] for s in sources}
    assert len(tags) == len(sources) == 10
    assert tags == {
        "vm-well-architected": ["vm"],          # the vm collection stays as it was
        "advisor-resize": ["vm"],
        "cost-components": ["vm"],
        "functions-well-architected": ["functions", "move"],
        "functions-hosting": ["functions", "move"],
        "functions-flex": ["functions"],
        "functions-costs": ["functions", "move"],
        "functions-reliability": ["functions", "move"],
        "vm-overview": ["move"],                # why a VM
        "functions-overview": ["move"],         # why Functions
    }
    assert all(s["url"].startswith("https://learn.microsoft.com/en-us/azure/") for s in sources)


def test_query_has_no_names_or_ids():
    first, second = queries_for(vm())
    assert "Standard_D4s_v5" in first
    assert not any(word in first + second for word in ("web-vm-01", "subscriptions", "production"))


@pytest.mark.parametrize("item, words", [
    (vm(), ["Linux", "18", "26", "unknown", "underutilized"]),
    (vm(windows=True, user_facing=True), ["Windows", "a user-facing"]),
    (vm(user_facing=False), ["not user-facing"]),
    (vm(cpu=85, memory=70), ["85", "70", "overloaded"]),
])
def test_query_describes_the_vm(item, words):
    first, second = queries_for(item)

    assert "resize" in first.lower()
    assert all(word in first for word in words)
    assert "not be adopted" in second


def test_only_an_overloaded_vm_asks_about_capacity():
    assert "not undersized" in queries_for(vm(cpu=85, memory=70))[0]
    assert "not undersized" not in queries_for(vm())[0]


class FakeIndex:
    """Gives the listed passage IDs to the first and then the second query."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls = []

    def search(self, query, tag, k=8, pool=15):
        self.calls.append((query, tag, k, pool))
        ids = self.results.pop(0)
        return [Passage(i, "d", "t", "u", "2026-04-01", "h", "x", 0.0) for i in ids[:k]]


def test_exceptions_always_get_a_place():
    rules = [f"rule{n}" for n in range(15)]
    exceptions = ["rule0"] + [f"exception{n}" for n in range(14)]      # 1 shared
    index = FakeIndex(rules, exceptions)

    ids = [p.id for p in search_for(index, vm(), [])]

    assert ids == rules[:5] + exceptions[1:4]
    assert [call[1:] for call in index.calls] == [("vm", 15, 15)] * 2
    assert [call[0] for call in index.calls] == list(queries_for(vm()))


def test_a_small_index_gives_what_it_has():
    index = FakeIndex(["a", "b"], ["b", "c"])
    assert [p.id for p in search_for(index, vm(), [])] == ["a", "b", "c"]
    assert search_for(FakeIndex([], []), vm(), []) == []


def test_the_queries_of_todays_vms_are_unchanged():
    assert queries_for(vm()) == (
        "Resize recommendation for an underutilized Linux virtual machine "
        "Standard_D4s_v5 running an unknown, maybe user-facing, workload: CPU P95 18%, "
        "memory 26% used. Which utilization limits apply?",
        "When should a virtual machine resize recommendation not be adopted? "
        "Scenarios where low utilization is by design.")


def option(option_id, action="modify", fits=True):
    return Option(id=option_id, action=action, target="x", vcpus=1, memory_gib=1,
                  monthly_cost=1, saving=1, expected={}, limits={}, fits=fits)


KEEP = option("keep", "keep")
OFF = option("shutdown", "shutdown")
TO_FUNCTIONS = option("functions:flex-512", "migrate")
TO_VM = option("vm:Standard_B2s", "migrate")


def asked(item, choices):
    return [(tag, keep) for _, tag, keep in searches_for(item, choices)]


@pytest.mark.parametrize("choices, extra", [
    ([KEEP, option("resize:x")], []),
    ([KEEP, OFF], [("vm", 3)]),
    ([KEEP, TO_FUNCTIONS], [("move", 3), ("move", 3)]),
    ([KEEP, OFF, TO_FUNCTIONS], [("vm", 3), ("move", 3), ("move", 3)]),
    ([KEEP, TO_FUNCTIONS.model_copy(update={"fits": False})], []),
])
def test_a_vm_is_searched_for_what_it_is_offered(choices, extra):
    assert asked(vm(), choices) == [("vm", 5), ("vm", 3), *extra]
    queries = [query for query, _, _ in searches_for(vm(), choices)]
    assert tuple(queries[:2]) == queries_for(vm())


@pytest.mark.parametrize("choices, extra", [
    ([KEEP, option("memory:512")], []),
    ([KEEP, TO_VM], [("move", 3), ("move", 3)]),
    ([KEEP, TO_VM.model_copy(update={"fits": False})], []),
])
def test_a_function_app_is_searched_in_its_own_pages(choices, extra):
    item = function_app()
    assert asked(item, choices) == [("functions", 5), ("functions", 3), *extra]


@pytest.mark.parametrize("memory", [200, None])
def test_no_query_names_the_resource(memory):
    made = [*searches_for(function_app(memory=memory), [KEEP, TO_VM]),
            *searches_for(vm(), [KEEP, OFF, TO_FUNCTIONS])]
    text = " ".join(query for query, _, _ in made)
    assert not any(word in text for word in
                   ("orders-func", "web-vm-01", "subscriptions", "None"))


@pytest.mark.parametrize("item, choice, for_it, against_it", [
    (vm(), TO_FUNCTIONS,
     ["web API", "infrequent", "unpredictable", "idle"],
     ["Long running", "background tasks", "stateless", "memory", "Steady", "control"]),
    (function_app(), TO_VM,
     ["steady", "predictable", "control"],
     ["maintain", "patching", "idle", "scaling"]),
], ids=["to-functions", "to-a-vm"])
def test_a_move_is_searched_for_and_against(item, choice, for_it, against_it):
    """Two searches, so that the warnings cannot be crowded out."""
    found = [query for query, tag, _ in searches_for(item, [KEEP, choice]) if tag == "move"]
    first, second = found
    assert all(word.lower() in first.lower() for word in for_it)
    assert all(word.lower() in second.lower() for word in against_it)


def test_every_search_adds_only_passages_not_taken_yet():
    index = FakeIndex([f"a{n}" for n in range(15)], ["a0", "b1", "b2", "b3", "b4"],
                      ["b1", "off1", "a1", "off2", "off3", "off4"],
                      ["off1", "a0", "m1", "m2", "m3", "m4"],
                      ["m1", "n1", "a2", "n2", "n3", "n4"])

    ids = [p.id for p in search_for(index, vm(), [KEEP, OFF, TO_FUNCTIONS])]

    assert ids == ["a0", "a1", "a2", "a3", "a4", "b1", "b2", "b3",
                   "off1", "off2", "off3", "m1", "m2", "m3", "n1", "n2", "n3"]
    assert [call[1:] for call in index.calls] == [
        ("vm", 15, 15), ("vm", 15, 15), ("vm", 15, 15), ("move", 15, 15), ("move", 15, 15)]


def test_home_can_be_moved(monkeypatch, tmp_path):
    monkeypatch.delenv("OPTIMIZER_HOME", raising=False)
    assert home() == Path.home() / ".cache" / "resource_optimizer"
    monkeypatch.setenv("OPTIMIZER_HOME", str(tmp_path))
    assert home() == tmp_path


def test_index_is_kept_under_home(monkeypatch, tmp_path):
    monkeypatch.setenv("OPTIMIZER_HOME", str(tmp_path))
    monkeypatch.setattr(knowledge.DocIndex, "default", lambda folder: folder)

    assert open_index() == tmp_path / "docs"
