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
)
from builders import vm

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

    assert len({s["id"] for s in sources}) == len(sources) == 3
    assert all(s["tags"] == ["vm"] for s in sources)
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

    ids = [p.id for p in search_for(index, vm())]

    assert ids == rules[:5] + exceptions[1:4]
    assert [call[1:] for call in index.calls] == [("vm", 15, 15)] * 2
    assert [call[0] for call in index.calls] == list(queries_for(vm()))


def test_a_small_index_gives_what_it_has():
    assert [p.id for p in search_for(FakeIndex(["a", "b"], ["b", "c"]), vm())] == ["a", "b", "c"]
    assert search_for(FakeIndex([], []), vm()) == []


def test_home_can_be_moved(monkeypatch, tmp_path):
    monkeypatch.delenv("OPTIMIZER_HOME", raising=False)
    assert home() == Path.home() / ".cache" / "resource_optimizer"
    monkeypatch.setenv("OPTIMIZER_HOME", str(tmp_path))
    assert home() == tmp_path


def test_index_is_kept_under_home(monkeypatch, tmp_path):
    monkeypatch.setenv("OPTIMIZER_HOME", str(tmp_path))
    monkeypatch.setattr(knowledge.DocIndex, "default", lambda folder: folder)

    assert open_index() == tmp_path / "docs"
