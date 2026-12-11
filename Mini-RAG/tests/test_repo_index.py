"""RepoIndex on a real local Qdrant with a deterministic counting embedder."""

import hashlib
import json
import os

import pytest

from mini_rag.repo_index import RepoIndex, chunk_file, embedding_text


class FakeEmbedder:
    def __init__(self):
        self.calls = []

    @property
    def texts(self):
        return [t for c in self.calls for t in c]

    def __call__(self, texts):
        self.calls.append(list(texts))
        out = []
        for t in texts:
            d = hashlib.sha256(t.encode()).digest()
            out.append([b / 255 + 0.01 for b in d[:8]])
        return out


class FakeReranker:
    def __init__(self, order_key):
        self.order_key = order_key
        self.seen = []

    def score(self, query, texts):
        self.seen.append(list(texts))
        return [self.order_key(t) for t in texts]


A = "\n".join(f"alpha_line_{i} = {i}" for i in range(10)) + "\n"
B = "\n".join(f"beta_line_{i} = {i}" for i in range(10)) + "\n"


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    (r / "a.py").write_text(A)
    (r / "b.py").write_text(B)
    return r


@pytest.fixture
def emb():
    return FakeEmbedder()


def make(tmp_path, emb, embedder_id="e", **kw):
    return RepoIndex(tmp_path / "idx", emb, 8, embedder_id, **kw)


@pytest.fixture
def idx(tmp_path, emb):
    i = make(tmp_path, emb)
    yield i
    i.vectordb.client.close()


def manifest(idx, repo):
    c = idx.collection_for(repo)
    return json.loads((idx.index_dir / "manifests" / f"{c}.json").read_text())


def payloads(idx, repo):
    pts, _ = idx.vectordb.client.scroll(idx.collection_for(repo), limit=1000, with_payload=True)
    return [p.payload for p in pts]


def test_first_sync_indexes_all_files(idx, repo):
    s = idx.sync(repo, ["a.py", "b.py"])
    assert s.indexed_files == 2 and s.chunks >= 2
    assert set(manifest(idx, repo)["files"]) == {"a.py", "b.py"}


def test_second_sync_unchanged_embeds_nothing(idx, repo, emb):
    idx.sync(repo, ["a.py", "b.py"])
    n = len(emb.calls)
    s = idx.sync(repo, ["a.py", "b.py"])
    assert len(emb.calls) == n
    assert s.unchanged_files == 2 and s.indexed_files == 0


def test_changed_file_replaced(idx, repo, emb):
    idx.sync(repo, ["a.py", "b.py"])
    (repo / "a.py").write_text("gamma_only = 1\n")
    emb.calls.clear()
    s = idx.sync(repo, ["a.py", "b.py"])
    assert s.indexed_files == 1 and s.unchanged_files == 1
    assert all(t.startswith("path: a.py\n") for t in emb.texts)
    a_ranges = {(p["metadata"]["start"], p["metadata"]["end"])
                for p in payloads(idx, repo) if p["metadata"]["path"] == "a.py"}
    assert a_ranges == {(1, 1)}
    hits = idx.search(repo, "alpha_line_3", k=10)
    assert all(not (h.path == "a.py" and h.end > 1) for h in hits)


def test_touched_but_identical_file_not_reembedded(idx, repo, emb):
    idx.sync(repo, ["a.py"])
    before = manifest(idx, repo)["files"]["a.py"]
    n = len(emb.calls)
    st = (repo / "a.py").stat()
    os.utime(repo / "a.py", ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    s = idx.sync(repo, ["a.py"])
    assert len(emb.calls) == n and s.unchanged_files == 1
    after = manifest(idx, repo)["files"]["a.py"]
    assert after[1] != before[1] and after[2] == before[2]


def test_removed_file_deleted(idx, repo):
    idx.sync(repo, ["a.py", "b.py"])
    s = idx.sync(repo, ["a.py"])
    assert s.removed_files == 1
    assert "b.py" not in manifest(idx, repo)["files"]
    assert all(h.path != "b.py" for h in idx.search(repo, "beta_line_2", k=20))
    assert all(p["metadata"]["path"] != "b.py" for p in payloads(idx, repo))


def test_binary_file_skipped(idx, repo):
    (repo / "bin.dat").write_bytes(b"ab\x00cd")
    s = idx.sync(repo, ["a.py", "bin.dat"])
    assert s.skipped_binary == 1 and s.indexed_files == 1
    assert "bin.dat" not in manifest(idx, repo)["files"]


def test_non_utf8_file_does_not_crash(idx, repo):
    (repo / "w.txt").write_bytes(b"\xff\xfe abc")
    s = idx.sync(repo, ["w.txt"])
    assert s.indexed_files == 1 and s.chunks == 1


def test_payload_has_no_text(idx, repo):
    idx.sync(repo, ["a.py", "b.py"])
    ps = payloads(idx, repo)
    assert ps
    for p in ps:
        assert set(p) == {"metadata"}
        assert set(p["metadata"]) == {"path", "start", "end", "sha256"}


def test_version_mismatch_rebuilds(tmp_path, repo, emb):
    i1 = make(tmp_path, emb, "a")
    i1.sync(repo, ["a.py", "b.py"])
    i1.vectordb.client.close()
    emb.calls.clear()
    i2 = make(tmp_path, emb, "b")
    s = i2.sync(repo, ["a.py", "b.py"])
    i2.vectordb.client.close()
    assert s.indexed_files == 2 and s.unchanged_files == 0
    assert len(emb.texts) >= 2


def test_search_returns_paths_and_lines(idx, repo):
    idx.sync(repo, ["a.py", "b.py"])
    chunk = chunk_file("b.py", B)[0]
    hit = idx.search(repo, embedding_text(chunk), k=3)[0]
    assert (hit.path, hit.start, hit.end) == ("b.py", chunk.start, chunk.end)


def test_search_uses_read_lines_for_rerank(tmp_path, repo, emb):
    rr = FakeReranker(lambda t: 1.0 if "beta" in t else 0.0)
    i = make(tmp_path, emb, reranker=rr)
    i.sync(repo, ["a.py", "b.py"])
    calls = []

    def read_lines(path, s, e):
        calls.append((path, s, e))
        return (repo / path).read_text()

    hits = i.search(repo, embedding_text(chunk_file("a.py", A)[0]), k=2, read_lines=read_lines)
    i.vectordb.client.close()
    assert ("a.py", 1, 10) in calls and ("b.py", 1, 10) in calls
    assert [h.path for h in hits] == ["b.py", "a.py"]


def test_search_read_lines_none_is_tolerated(tmp_path, repo, emb):
    rr = FakeReranker(lambda t: 0.0)
    i = make(tmp_path, emb, reranker=rr)
    i.sync(repo, ["a.py", "b.py"])
    hits = i.search(repo, "alpha_line_1", k=2, read_lines=lambda p, s, e: None)
    i.vectordb.client.close()
    assert hits and rr.seen and all(t == "" for t in rr.seen[0])


def test_search_unknown_repo_returns_empty(idx, repo):
    assert idx.search(repo, "anything") == []


def test_delete_drops_collection_and_manifest(idx, repo):
    idx.sync(repo, ["a.py"])
    idx.delete(repo)
    assert idx.search(repo, "alpha") == []
    assert not (idx.index_dir / "manifests" / f"{idx.collection_for(repo)}.json").exists()


def test_default_rejects_unknown_embedder(tmp_path):
    with pytest.raises(ValueError):
        RepoIndex.default(tmp_path, embedder="nope")


def test_stale_points_from_crashed_first_sync_removed(tmp_path, repo, emb):
    i = make(tmp_path, emb)
    real = i.vectordb.insert_many
    i.vectordb.insert_many = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
    with pytest.raises(RuntimeError):
        i.sync(repo, ["a.py"])
    i.vectordb.insert_many = real
    # simulate v1 points that landed before the crash
    i.vectordb.create_collection(i.collection_for(repo), 8)
    i.vectordb.insert_many(
        i.collection_for(repo), ["x"], [[0.1] * 8],
        metadata=[{"path": "a.py", "start": 1, "end": 99, "sha256": "old"}],
        record_ids=["00000000-0000-0000-0000-000000000001"], store_text=False,
    )
    (repo / "a.py").write_text("new = 1\n")
    i.sync(repo, ["a.py"])
    ps = payloads(i, repo)
    i.vectordb.client.close()
    assert {(p["metadata"]["start"], p["metadata"]["end"]) for p in ps} == {(1, 1)}


def test_search_uses_embed_query(tmp_path, repo, emb):
    queries = []
    i = make(tmp_path, emb, embed_query=lambda q: queries.append(q) or [0.5] * 8)
    i.sync(repo, ["a.py"])
    emb.calls.clear()
    hits = i.search(repo, "alpha_line_1", k=2)
    i.vectordb.client.close()
    assert queries == ["alpha_line_1"] and emb.calls == [] and hits


def test_many_chunks_batched_in_64s(idx, repo, emb):
    (repo / "big.py").write_text("\n".join(f"v{i} = {i}" for i in range(40 * 100)) + "\n")
    s = idx.sync(repo, ["big.py"])
    assert s.chunks > 64
    assert [len(c) for c in emb.calls][0] == 64 and sum(map(len, emb.calls)) == s.chunks
    assert len(payloads(idx, repo)) == s.chunks


def _spy_deletes(i):
    calls = []
    real = i.vectordb.delete_by_payload

    def spy(collection, key, values):
        calls.append(list(values))
        return real(collection, key, values)

    i.vectordb.delete_by_payload = spy
    return calls


def test_fresh_sync_issues_no_per_file_deletes(idx, repo):
    calls = _spy_deletes(idx)
    idx.sync(repo, ["a.py", "b.py"])
    assert [c for c in calls if c] == []


def test_resync_clears_changed_paths_in_one_delete_per_flush(idx, repo):
    idx.sync(repo, ["a.py", "b.py"])
    (repo / "a.py").write_text("gamma = 1\n")
    (repo / "b.py").write_text("delta = 2\n")
    calls = _spy_deletes(idx)
    idx.sync(repo, ["a.py", "b.py"])
    assert [sorted(c) for c in calls if c] == [["a.py", "b.py"]]
    ranges = {(p["metadata"]["path"], p["metadata"]["start"], p["metadata"]["end"])
              for p in payloads(idx, repo)}
    assert ranges == {("a.py", 1, 1), ("b.py", 1, 1)}


def _big(n_chunks):
    return "\n".join(f"v{i} = {i}" for i in range(32 * n_chunks + 8)) + "\n"


def test_manifest_checkpointed_after_each_flush(tmp_path, repo, emb):
    (repo / "b1.py").write_text(_big(70))
    (repo / "b2.py").write_text(_big(70))
    i = make(tmp_path, emb)
    real = i.vectordb.insert_many

    def failing(collection, **kw):
        if any(m["path"] == "b2.py" for m in kw["metadata"]):
            return False
        return real(collection, **kw)

    i.vectordb.insert_many = failing
    with pytest.raises(RuntimeError):
        i.sync(repo, ["b1.py", "b2.py"])
    assert set(manifest(i, repo)["files"]) == {"b1.py"}
    i.vectordb.insert_many = real
    emb.calls.clear()
    s = i.sync(repo, ["b1.py", "b2.py"])
    i.vectordb.client.close()
    assert s.unchanged_files == 1 and s.indexed_files == 1
    assert emb.texts and all(t.startswith("path: b2.py\n") for t in emb.texts)
    assert set(manifest(i, repo)["files"]) == {"b1.py", "b2.py"}


def test_index_dirs_created_private(tmp_path, repo, emb):
    i = make(tmp_path, emb)
    i.sync(repo, ["a.py"])
    i.vectordb.client.close()
    assert (i.index_dir.stat().st_mode & 0o777) == 0o700
    assert ((i.index_dir / "manifests").stat().st_mode & 0o777) == 0o700


def test_cohere_provider_gets_2000_char_limit(tmp_path, monkeypatch):
    import mini_rag.stores.llm.providers.CohereProvider as cp

    seen = {}

    class FakeProvider:
        def __init__(self, **kw):
            seen.update(kw)

        def set_embedding_model(self, model, dim):
            pass

    monkeypatch.setenv("COHERE_API_KEY", "k")
    monkeypatch.setattr(cp, "CoHereProvider", FakeProvider)
    i = RepoIndex.default(tmp_path / "idx", embedder="cohere", rerank=False)
    i.vectordb.client.close()
    assert seen["default_input_max_characters"] == 2000
