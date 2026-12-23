"""Asking an overloaded model service again, with a made-up model and no real waiting."""
import logging

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import HumanMessage

import optimizer.waiting as waiting
from optimizer.waiting import WaitingModel

SECRET = "nvapi-secret"
OVERLOADED = f"[503] Service temporarily overloaded\n{SECRET}"


class WithStatus(Exception):
    """How most providers report an error."""

    def __init__(self, status):
        super().__init__(SECRET)
        self.status_code = status


class WithResponse(Exception):
    """How the HTTP libraries report one."""

    def __init__(self, status):
        super().__init__(SECRET)
        self.response = WithStatus(status)


class Failing(FakeListChatModel):
    """Raises the errors in turn, then answers "done"."""
    errors: list
    responses: list = ["done"]
    seen: list = []

    def _call(self, messages, *args, **kwargs):
        self.seen.append(messages)
        if self.errors:
            raise self.errors.pop(0)
        return super()._call(messages, *args, **kwargs)


@pytest.fixture
def slept(monkeypatch):
    seconds = []
    monkeypatch.setattr(waiting.time, "sleep", seconds.append)
    return seconds


def test_a_model_that_answers_is_asked_once(slept):
    model = Failing(errors=[])
    assert WaitingModel(inner=model).invoke("hello").content == "done"
    assert slept == [] and model.seen == [[HumanMessage("hello")]]


@pytest.mark.parametrize("error", [
    Exception(OVERLOADED), Exception("[429] Too Many Requests"), Exception("[502] Bad"),
    Exception("[504] Gateway"), WithStatus(503), WithStatus(429), WithResponse(502)])
def test_an_overloaded_service_is_asked_again(slept, error):
    model = Failing(errors=[error, error])
    assert WaitingModel(inner=model).invoke("hello").content == "done"
    assert slept == [2, 4] and len(model.seen) == 3


def test_it_gives_up_after_five_attempts(slept):
    model = Failing(errors=[Exception(OVERLOADED) for _ in range(9)])
    with pytest.raises(Exception, match="overloaded"):
        WaitingModel(inner=model).invoke("hello")
    assert slept == [2, 4, 8, 16] and len(model.seen) == 5


@pytest.mark.parametrize("error", [
    TimeoutError("timed out"), ConnectionError("no network"), Exception("[401] Unauthorized"),
    Exception("[500] Internal error"), WithStatus(400), WithStatus(None),
    Exception("the answer had [503] in it"), ValueError("503")])
def test_any_other_error_is_raised_at_once(slept, error):
    model = Failing(errors=[error])
    with pytest.raises(type(error)):
        WaitingModel(inner=model).invoke("hello")
    assert slept == [] and len(model.seen) == 1


def in_the_body(code):
    """What langchain_openai raises when a reply with status 200 holds only an error,
    as OpenRouter's can."""
    return ValueError({"code": code, "message": SECRET})


@pytest.mark.parametrize("code", [429, 502, 503, 504])
def test_an_overload_in_the_body_of_a_reply_is_waited_for(slept, caplog, code):
    model = Failing(errors=[in_the_body(code)])
    assert WaitingModel(inner=model).invoke("hello").content == "done"
    assert slept == [2] and len(model.seen) == 2
    assert f"overloaded ({code})" in caplog.text and SECRET not in caplog.text


@pytest.mark.parametrize("error", [
    in_the_body(True), in_the_body("429"), in_the_body(None), ValueError({"message": SECRET}),
    ValueError(429), ValueError(), Exception({"code": 429})])
def test_no_status_is_read_from_any_other_argument(error):
    assert waiting._status(error) is None


def test_the_log_says_that_it_waits_but_not_the_text_of_the_error(slept, caplog):
    caplog.set_level(logging.INFO)
    WaitingModel(inner=Failing(errors=[Exception(OVERLOADED)])).invoke("hello")
    assert "overloaded (503)" in caplog.text and "2 seconds" in caplog.text
    assert SECRET not in caplog.text
