"""A model that waits and asks again when its service is overloaded.

Such a service refuses within a second, so that without a wait all the calls of a
review would be gone before the service has recovered.
"""
import logging
import re
import time

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

log = logging.getLogger(__name__)

OVERLOADED = (429, 502, 503, 504)
WAITS = (2, 4, 8, 16)           # seconds before the second to the fifth attempt


class WaitingModel(BaseChatModel):
    """Asks `inner`. Whoever calls it sees one call, however many attempts it took."""
    inner: BaseChatModel

    @property
    def _llm_type(self) -> str:
        return "waiting"

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None,
                  **kwargs) -> ChatResult:
        for wait in WAITS:
            try:
                return self._ask(messages, stop, **kwargs)
            except Exception as error:
                status = _status(error)
                if status not in OVERLOADED:
                    raise
                # Never the error's text, which may repeat a key.
                log.warning("the model service is overloaded (%d); asking again in %d seconds",
                            status, wait)
            time.sleep(wait)
        return self._ask(messages, stop, **kwargs)

    def _ask(self, messages: list[BaseMessage], stop, **kwargs) -> ChatResult:
        reply = self.inner.invoke(messages, stop=stop, **kwargs)
        return ChatResult(generations=[ChatGeneration(message=reply)])


def _status(error: Exception) -> int | None:
    """The HTTP status. NVIDIA's client gives it only at the start of the text.
    OpenRouter can report it in the body of a reply with status 200, which arrives as
    a ValueError with that body's error."""
    for source in (error, getattr(error, "response", None)):
        status = getattr(source, "status_code", None)
        if isinstance(status, int):
            return status
    if isinstance(error, ValueError) and error.args and isinstance(error.args[0], dict):
        code = error.args[0].get("code")
        return code if type(code) is int else None     # a bool is no status
    found = re.match(r"\[(\d{3})\]", str(error))
    return int(found[1]) if found else None
