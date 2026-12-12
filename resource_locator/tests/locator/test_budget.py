from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from ai_service.locator import agent
from ai_service.locator.agent import CUT, TRIMMED, fit_budget, invoke_guarded, prompt_budget


def _tok(messages) -> int:
    return sum(agent._tokens(m) for m in messages)


def _conversation():
    return [
        SystemMessage("rules"),
        HumanMessage("question"),
        AIMessage('{"tool": "read_file"}'),
        HumanMessage("a" * 3000),
        AIMessage('{"tool": "read_file"}'),
        HumanMessage("b" * 3000),
    ]


def test_no_budget_returns_copy_unchanged():
    msgs = _conversation()
    out = fit_budget(msgs, None)
    assert out == msgs and out is not msgs


def test_under_budget_unchanged():
    msgs = _conversation()
    assert fit_budget(msgs, 10_000) == msgs


def test_old_tool_output_trimmed_first_and_original_untouched():
    msgs = _conversation()
    out = fit_budget(msgs, 1200)
    assert out[3].content == TRIMMED
    assert out[5].content == "b" * 3000  # newest kept whole
    assert out[0].content == "rules" and out[1].content == "question"
    assert msgs[3].content == "a" * 3000
    assert _tok(out) <= 1200


def test_newest_cut_when_trimming_is_not_enough():
    msgs = _conversation()
    out = fit_budget(msgs, 500)
    assert out[5].content.endswith(CUT)
    assert isinstance(out[5], HumanMessage)
    assert _tok(out) <= 500


def test_prompt_budget_env(monkeypatch):
    monkeypatch.delenv("LOCATOR_MAX_PROMPT_TOKENS", raising=False)
    assert prompt_budget() is None
    for bad in ("", "abc", "0", "-5"):
        monkeypatch.setenv("LOCATOR_MAX_PROMPT_TOKENS", bad)
        assert prompt_budget() is None
    monkeypatch.setenv("LOCATOR_MAX_PROMPT_TOKENS", "4000")
    assert prompt_budget() == 4000


class _Recorder:
    def __init__(self):
        self.seen = []

    def invoke(self, messages):
        self.seen.append(messages)
        return AIMessage("{}")


def test_invoke_guarded_sends_trimmed_messages(monkeypatch):
    monkeypatch.setenv("LOCATOR_MAX_PROMPT_TOKENS", "1200")
    llm, msgs = _Recorder(), _conversation()
    invoke_guarded(llm, msgs, 0)
    assert _tok(llm.seen[0]) <= 1200
    assert msgs[3].content == "a" * 3000  # history kept in full


class _Empty:
    def invoke(self, messages):
        return AIMessage("")


def test_empty_reply_counts_as_error_and_is_not_appended():
    msgs = [SystemMessage("rules"), HumanMessage("question")]
    reply, errors = invoke_guarded(_Empty(), msgs, 0, "fix it")
    assert reply is None and errors == 1
    assert [m.content for m in msgs] == ["rules", "question", "fix it"]
