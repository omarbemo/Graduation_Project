import json
from pathlib import Path

from langchain_core.language_models.fake_chat_models import FakeListChatModel

from ai_service.locator import ask as ask_mod
from ai_service.locator.ask import ASK_CORRECTION, FALLBACK_ANSWER, ask
from ai_service.locator.retriever import Hit

REPO = Path(__file__).parent / "fixtures" / "functions_app"


class RecordingLLM(FakeListChatModel):
    received: list[list[str]] = []

    def _call(self, messages, *args, **kwargs):
        self.received.append([str(m.content) for m in messages])
        return super()._call(messages, *args, **kwargs)


def _llm(*replies) -> RecordingLLM:
    return RecordingLLM(
        responses=[r if isinstance(r, str) else json.dumps(r) for r in replies], received=[]
    )


def _read(path: str) -> dict:
    return {"tool": "read_file", "args": {"path": path}}


def _answer(*paths: str, text: str = "It saves blobs.") -> dict:
    return {"answer": text, "sources": [{"path": p, "start": 1, "end": 5} for p in paths]}


def _all(llm: RecordingLLM) -> str:
    return "\n".join(m for call in llm.received for m in call)


class StubRetriever:
    def __init__(self, hits):
        self.hits = hits

    def search(self, repo, query, k=10):
        return self.hits


def test_answer_keeps_read_source():
    llm = _llm(_read("function_app.py"), _answer("function_app.py"))
    result = ask(REPO, "what does this do?", llm)
    assert result.answer == "It saves blobs."
    assert [(s.path, s.start, s.end) for s in result.sources] == [("function_app.py", 1, 5)]
    assert result.steps == 2
    assert "function_app.py" in llm.received[0][1]  # top-level list_dir in first message


def test_unread_source_dropped():
    result = ask(REPO, "q", _llm(_answer("host.json", "../x")))
    assert result.sources == []


def test_answer_capped():
    result = ask(REPO, "q", _llm(_read("host.json"), _answer(text="x" * 5000)))
    assert len(result.answer) == ask_mod.MAX_ANSWER_CHARS


def test_sources_capped_at_20(tmp_path: Path):
    names = [f"f{i}.txt" for i in range(25)]
    for n in names:
        (tmp_path / n).write_text("hi\n")
    llm = _llm(*[_read(n) for n in names], _answer(*names))
    result = ask(tmp_path, "q", llm, max_steps=30)
    assert len(result.sources) == 20


def test_escape_and_secret_reads_are_tool_errors(tmp_path: Path):
    (tmp_path / ".env").write_text("TOPSECRET=hunter2\n")
    (tmp_path / "a.txt").write_text("ok\n")
    llm = _llm(_read("../etc/passwd"), _read(".env"), _answer(".env"))
    result = ask(tmp_path, "q", llm)
    text = _all(llm)
    assert "error:" in text
    assert "hunter2" not in text and "TOPSECRET" not in text
    assert result.sources == []


def test_search_tool_only_with_retriever():
    without = _llm(_answer())
    ask(REPO, "q", without)
    assert '"search"' not in without.received[0][0]

    with_r = _llm(_answer())
    ask(REPO, "q", with_r, retriever=StubRetriever([]))
    assert '"search"' in with_r.received[0][0]

    no_r = _llm({"tool": "search", "args": {"query": "blob"}}, _answer())
    ask(REPO, "q", no_r)
    assert "unknown tool" in _all(no_r)


def test_search_filters_untrusted_hits(tmp_path: Path):
    (tmp_path / ".env").write_text("TOPSECRET=hunter2\n")
    (tmp_path / "a.py").write_text("x\n")
    hits = [Hit("a.py", 1, 3), Hit("../out.py"), Hit(".env", 1, 1), Hit("/etc/passwd")]
    llm = _llm({"tool": "search", "args": {"query": "q"}}, _answer())
    ask(tmp_path, "q", llm, retriever=StubRetriever(hits))
    tool_result = llm.received[1][-1]
    assert "a.py:1-3" in tool_result
    assert "out.py" not in tool_result and ".env" not in tool_result and "passwd" not in tool_result


def test_step_cap_fallback_keeps_reads():
    llm = _llm(_read("function_app.py"), _read("host.json"), _read("requirements.txt"))
    result = ask(REPO, "q", llm, max_steps=2)
    assert result.answer == FALLBACK_ANSWER
    assert result.steps == 2
    assert [s.path for s in result.sources] == ["function_app.py", "host.json"]


def test_unparseable_reply_gets_correction_and_counts():
    llm = _llm("not json at all", _read("host.json"), _answer())
    result = ask(REPO, "q", llm)
    assert result.steps == 3
    assert llm.received[1][-1] == ASK_CORRECTION
    assert '"answer"' in ASK_CORRECTION and '"final"' not in ASK_CORRECTION


class RaisingLLM(FakeListChatModel):
    def _call(self, *args, **kwargs):
        raise RuntimeError("provider says secret-detail")


def test_three_provider_errors_fall_back(caplog):
    result = ask(REPO, "q", RaisingLLM(responses=["x"]))
    assert result.answer == FALLBACK_ANSWER
    assert result.steps == 3
    assert "secret-detail" not in caplog.text


def test_provider_error_appends_ask_correction():
    class FlakyLLM(RecordingLLM):
        n: int = 0

        def _call(self, messages, *args, **kwargs):
            self.n += 1
            if self.n == 1:
                raise RuntimeError("boom")
            return super()._call(messages, *args, **kwargs)

    llm = FlakyLLM(responses=[json.dumps(_read("host.json")), json.dumps(_answer())], received=[])
    result = ask(REPO, "q", llm)
    assert llm.received[0][-1] == ASK_CORRECTION
    assert result.steps == 3


def test_dot_slash_cited_path_kept_and_bool_lines_dropped():
    llm = _llm(
        _read("function_app.py"),
        {"answer": "ok", "sources": [{"path": "./function_app.py", "start": True, "end": 3}]},
    )
    result = ask(REPO, "q", llm)
    assert [(s.path, s.start, s.end) for s in result.sources] == [("function_app.py", None, 3)]


def test_answer_before_any_read_is_refused():
    llm = _llm(_answer(text="made up"), _read("function_app.py"), _answer("function_app.py"))
    result = ask(REPO, "q", llm)
    assert llm.received[1][-1] == ask_mod.READ_FIRST
    assert result.answer == "It saves blobs."
    assert result.steps == 3


def test_answer_never_backed_by_a_read_falls_back():
    llm = _llm(_answer(text="made up"))
    result = ask(REPO, "q", llm, max_steps=3)
    assert result.answer == FALLBACK_ANSWER
    assert result.sources == []


def test_search_alone_does_not_count_as_reading(tmp_path: Path):
    (tmp_path / "a.py").write_text("x\n")
    llm = _llm({"tool": "search", "args": {"query": "q"}}, _answer("a.py"), _read("a.py"), _answer("a.py"))
    result = ask(tmp_path, "q", llm, retriever=StubRetriever([Hit("a.py", 1, 1)]))
    assert llm.received[2][-1] == ask_mod.READ_FIRST
    assert [s.path for s in result.sources] == ["a.py"]
