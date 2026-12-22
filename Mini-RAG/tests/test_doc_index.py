"""Markdown splitting, and DocIndex on a real local Qdrant with fake models."""

import hashlib
from dataclasses import replace

import pytest

from mini_rag.doc_index import Doc, DocIndex, chunk_markdown


class FakeEmbedder:
    def __init__(self):
        self.calls = []

    @property
    def texts(self):
        return [t for c in self.calls for t in c]

    def __call__(self, texts):
        self.calls.append(list(texts))
        return [[b / 255 + 0.01 for b in hashlib.sha256(t.encode()).digest()[:8]] for t in texts]


class FakeReranker:
    def __init__(self, order_key=len):
        self.order_key = order_key
        self.seen = []

    def score(self, query, texts):
        self.seen.append(list(texts))
        return [self.order_key(t) for t in texts]


def table(rows, cell="text"):
    lines = ["| Recommendation | Benefit |", "| --- | --- |"]
    lines += [f"| row {i} {cell} | benefit {i} |" for i in range(rows)]
    return "\n".join(lines)


def doc(id, tags, text, title="Title"):
    return Doc(id, title, f"https://example.com/{id}", "2026-01-01", tags, text)


VM = doc("vm-page", ("vm",), "## Size\nResize the virtual machine when it is idle.\n")
FN = doc("fn-page", ("functions",), "## Plan\nResize the function plan when it is idle.\n")


@pytest.fixture
def emb():
    return FakeEmbedder()


@pytest.fixture
def make(tmp_path, emb):
    made = []

    def _make(embedder_id="e", **kw):
        if made:
            made[-1].vectordb.client.close()  # local Qdrant allows one client per folder
        made.append(DocIndex(tmp_path / "idx", emb, 8, embedder_id, **kw))
        return made[-1]

    yield _make
    made[-1].vectordb.client.close()


def collections(idx):
    return {c.name for c in idx.vectordb.list_all_collections().collections}


# -- splitting ---------------------------------------------------------------


def test_heading_path():
    chunks = chunk_markdown("# T\n## A\n### B\ntext")
    assert [(c.heading, c.text) for c in chunks] == [("A > B", "text")]


def test_heading_path_goes_back_up_and_intro_has_no_heading():
    chunks = chunk_markdown("# T\nintro\n## A\n### B\nb\n## C\nc")
    assert [(c.heading, c.text) for c in chunks] == [("", "intro"), ("A > B", "b"), ("C", "c")]


def test_hash_in_fenced_code_is_not_a_heading():
    text = "## A\n```bash\n# not a heading\n\n## nor this\n```\nafter"
    chunks = chunk_markdown(text)
    assert [(c.heading, c.text) for c in chunks] == [("A", text[len("## A\n"):])]


def test_front_matter_is_dropped():
    chunks = chunk_markdown("---\ntitle: x\n# not a heading\n---\n\n# T\nbody")
    assert [(c.heading, c.text) for c in chunks] == [("", "body")]


def test_chunk_is_the_page_text_unchanged():
    body = "First  line.\nSecond line.\n\n\n- one\n- two\n\n    - nested"
    assert [c.text for c in chunk_markdown(f"## A\n\n{body}\n")] == [body]


def test_list_item_stays_whole():
    item = "- Criteria for item {}:\n\n    - a nested point that goes with its parent"
    items = [item.format(i) for i in range(6)]
    chunks = chunk_markdown("\n".join(items), max_chars=200)
    assert len(chunks) > 1
    assert "\n".join(c.text for c in chunks) == "\n".join(items)
    assert all(c.text.startswith("- Criteria") and c.text.endswith("parent") for c in chunks)


def test_split_table_repeats_header():
    chunks = chunk_markdown(table(40), max_chars=400)
    assert len(chunks) > 1
    assert all(c.text.startswith("| Recommendation | Benefit |\n| --- | --- |\n| row") for c in chunks)
    assert all(len(c.text) <= 400 for c in chunks)
    for i in range(40):
        assert sum(f"| row {i} text | benefit {i} |" in c.text for c in chunks) == 1


def test_header_is_not_left_behind_without_rows():
    chunks = chunk_markdown("p" * 340 + "\n\n" + table(5), max_chars=400)
    assert chunks[0].text == "p" * 340
    assert chunks[1].text == table(5)


def test_long_table_row_is_split_under_the_header():
    chunks = chunk_markdown(table(2, cell="A sentence here. " * 60), max_chars=300)
    header = "| Recommendation | Benefit |\n| --- | --- |\n"
    assert all(c.text.startswith(header) and len(c.text) <= 300 for c in chunks)
    body = " ".join(c.text[len(header):] for c in chunks)
    assert body.split() == table(2, cell="A sentence here. " * 60)[len(header):].split()


def test_header_stays_with_the_start_of_a_long_first_row():
    header = "| Recommendation | Benefit |\n| --- | --- |\n"
    # The paragraph leaves room for the header alone, but not for any of the row.
    page = "p" * 250 + "\n\n" + table(1, cell="A sentence here. " * 30)
    chunks = chunk_markdown(page, max_chars=300)
    assert chunks[0].text == "p" * 250
    assert all(c.text.startswith(header) and len(c.text) <= 300 for c in chunks[1:])


def test_hash_that_belongs_to_a_heading_is_kept():
    chunks = chunk_markdown("## Using C#\na\n## Closed ##\nb")
    assert [c.heading for c in chunks] == ["Using C#", "Closed"]


def test_inline_backticks_do_not_open_a_code_block():
    chunks = chunk_markdown("## A\n```az vm resize``` changes the size.\n## B\nb")
    assert [c.heading for c in chunks] == ["A", "B"]


def test_code_block_opened_on_a_list_item_line():
    code = "1. ```bash\n   # list the VMs\n   az vm list\n   ```"
    chunks = chunk_markdown(f"## A\n{code}\n\n## B\nbody\n## C\nmore")
    assert [(c.heading, c.text) for c in chunks] == [("A", code), ("B", "body"), ("C", "more")]


def test_list_item_line_does_not_close_a_code_block():
    code = "```\n- ```\n# inside\n```"
    chunks = chunk_markdown(f"## A\n{code}\n## B\nb")
    assert [(c.heading, c.text) for c in chunks] == [("A", code), ("B", "b")]


def test_indented_first_row_stays_within_the_limit():
    header = "| a | b |\n|---|---|\n"
    chunks = chunk_markdown(header + "  |" + "x" * 50, max_chars=40)
    assert [c.text for c in chunks] == [
        header + "  |" + "x" * 17,
        header + "x" * 18,
        header + "x" * 15,
    ]


def test_divider_at_the_top_is_not_front_matter():
    chunks = chunk_markdown("---\n\n## A\nkept?\n\n---\n\nmore")
    assert [(c.heading, c.text) for c in chunks] == [("", "---"), ("A", "kept?\n\n---\n\nmore")]


@pytest.mark.parametrize(
    "page, expected",
    [
        (
            "---\n## A\nkept?\n\n---\n\nmore",
            [("", "---"), ("A", "kept?\n\n---\n\nmore")],
        ),
        (
            "---\nIntro paragraph.\n\n---\n\nmore",
            [("", "---\nIntro paragraph.\n\n---\n\nmore")],
        ),
        ("---\n\ntitle: x\n---\nbody", [("", "body")]),
    ],
    ids=["divider-then-heading", "divider-then-text", "blank-line-in-front-matter"],
)
def test_front_matter_is_told_from_a_divider_by_its_content(page, expected):
    assert [(c.heading, c.text) for c in chunk_markdown(page)] == expected


@pytest.mark.parametrize(
    "front",
    [
        "title: Resize a VM - Azure | Microsoft Learn\n"
        "description: Learn how to resize.\n"
        "canonicalUrl: https://learn.microsoft.com/en-us/azure/resize\n"
        "updated_at: 2026-11-04T18:03:00.0000000Z\n"
        "platformId: af2e85ca-a04b-be83-9ab0-d0472eb2e255",
        "title: x\nms.topic: how-to\nauthors:\n- one\n  - nested\n# a comment\nextra:\n  key: v",
    ],
    ids=["real-page", "nested-list"],
)
def test_yaml_front_matter_is_dropped(front):
    chunks = chunk_markdown(f"---\n{front}\n---\n\n# T\nbody")
    assert [(c.heading, c.text) for c in chunks] == [("", "body")]


def test_long_block_is_split_at_sentence_ends():
    sentences = [f"Sentence number {i} is here." for i in range(50)]
    chunks = chunk_markdown(" ".join(sentences), max_chars=120)
    assert all(c.text.startswith("Sentence") and c.text.endswith("here.") for c in chunks)
    assert " ".join(c.text for c in chunks) == " ".join(sentences)


def test_no_text_is_lost():
    words = [f"w{i}" for i in range(1200)]
    paragraph = " ".join(words)  # over 5000 characters and not one sentence end
    chunks = chunk_markdown(paragraph)
    assert len(paragraph) > 5000
    assert all(len(c.text) <= 1500 for c in chunks)
    assert " ".join(c.text for c in chunks).split() == words


def test_word_longer_than_the_limit_is_cut_not_dropped():
    word = "".join(str(i) for i in range(100))
    chunks = chunk_markdown(word, max_chars=50)
    assert all(len(c.text) <= 50 for c in chunks)
    assert "".join(c.text for c in chunks) == word


def test_heading_without_text_gives_no_chunk():
    assert chunk_markdown("# T\n## Empty\n\n## Also empty\n") == []


# -- index -------------------------------------------------------------------


def test_search_stays_inside_the_tag(make):
    idx = make()
    assert idx.build([VM, FN]) == 2
    hits = idx.search("resize when idle", "vm")
    assert [(h.id, h.doc_id, h.heading) for h in hits] == [("vm-page#1", "vm-page", "Size")]
    assert hits[0].text == "Resize the virtual machine when it is idle."
    assert (hits[0].title, hits[0].url, hits[0].updated) == (VM.title, VM.url, VM.updated)


def test_passage_numbers_count_in_document_order(make):
    idx = make()
    idx.build([doc("d", ("vm",), "## A\nfirst\n## B\nsecond")])
    assert {h.id: h.text for h in idx.search("q", "vm")} == {"d#1": "first", "d#2": "second"}


def test_doc_with_two_tags_is_found_under_both(make, emb):
    idx = make()
    assert idx.build([replace(VM, tags=("vm", "functions"))]) == 1
    assert len(emb.texts) == 1
    for tag in ("vm", "functions"):
        assert [h.id for h in idx.search("resize", tag)] == ["vm-page#1"]


def test_title_and_heading_are_embedded_and_reranked_but_not_returned(make, emb):
    reranker = FakeReranker()
    idx = make(reranker=reranker)
    idx.build([doc("d", ("vm",), "intro\n## A\nbody", title="Page")])
    assert emb.texts == ["Page\nintro", "Page > A\nbody"]
    hits = idx.search("q", "vm")
    assert sorted(reranker.seen[0]) == sorted(emb.texts[:2])
    assert sorted(h.text for h in hits) == ["body", "intro"]


def test_reranker_sees_at_most_pool_passages(make):
    reranker = FakeReranker(lambda t: int(t.rsplit(" ", 1)[1]))
    idx = make(reranker=reranker)
    idx.build([doc("d", ("vm",), "".join(f"## S{i}\nidle machine {i}\n" for i in range(30)))])
    hits = idx.search("idle machine", "vm", k=8, pool=15)
    assert [len(seen) for seen in reranker.seen] == [15]
    assert len(hits) == 8
    assert [h.score for h in hits] == sorted((h.score for h in hits), reverse=True)


def test_search_unknown_tag_or_unbuilt_index_returns_empty(make):
    idx = make()
    assert idx.search("resize", "vm") == []
    idx.build([VM])
    assert idx.search("resize", "storage") == []


def test_second_build_does_nothing(make, emb):
    make().build([VM, FN])
    calls = len(emb.calls)
    idx = make()  # a new process reads the saved fingerprint
    assert idx.build([FN, VM]) == 0
    assert len(emb.calls) == calls
    assert idx.search("resize", "vm")


def test_changed_page_rebuilds(make):
    idx = make()
    idx.build([VM])
    assert idx.build([replace(VM, text="## Size\nDelete it.")]) == 1
    assert [h.text for h in idx.search("resize", "vm")] == ["Delete it."]


@pytest.mark.parametrize(
    "change",
    [{"id": "x"}, {"title": "x"}, {"url": "x"}, {"updated": "x"}, {"tags": ("x",)}],
)
def test_any_changed_field_rebuilds(make, change):
    idx = make()
    idx.build([VM])
    assert idx.build([replace(VM, **change)]) == 1


def test_other_embedder_rebuilds(make):
    make("a").build([VM])
    assert make("b").build([VM]) == 1


def test_rebuild_leaves_nothing_old_behind(make):
    idx = make()
    idx.build([VM, FN])
    assert len(collections(idx)) == 2
    idx.build([VM])
    assert len(collections(idx)) == 1
    assert idx.search("resize", "functions") == []


def test_stopped_build_starts_again(make):
    idx = make()
    idx.build([VM])
    real = idx.vectordb.insert_many
    idx.vectordb.insert_many = lambda *a, **k: False
    with pytest.raises(RuntimeError):
        idx.build([FN])
    assert idx.search("resize", "functions") == []
    idx.vectordb.insert_many = real
    assert idx.build([VM]) == 1  # the old fingerprint must not survive the stopped build
    assert idx.search("resize", "vm")


def test_passages_are_embedded_in_batches(make, emb):
    idx = make()
    assert idx.build([doc("d", ("vm",), "".join(f"## S{i}\ntext {i}\n" for i in range(70)))]) == 70
    assert [len(c) for c in emb.calls] == [64, 6]


def test_default_uses_the_repo_index_models(tmp_path, monkeypatch):
    from mini_rag.stores.llm.providers import OnnxProvider
    from mini_rag.stores.reranker.providers.OnnxRerankerProvider import OnnxRerankerProvider

    monkeypatch.setattr(OnnxProvider, "_load_embedder", lambda: "embedder")
    monkeypatch.setattr(OnnxRerankerProvider, "from_pretrained", lambda: "reranker")
    for rerank, expected in ((True, "reranker"), (False, None)):
        idx = DocIndex.default(tmp_path / str(rerank), rerank=rerank)
        idx.vectordb.client.close()
        assert (idx.reranker, idx.dim, idx.embedder_id) == (expected, 384, "BAAI/bge-small-en-v1.5")


def test_duplicate_ids_are_rejected(make):
    with pytest.raises(ValueError, match="vm-page"):
        make().build([VM, replace(FN, id="vm-page")])
