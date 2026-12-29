"""The API client of the NiceGUI pages when the API does not answer, and the waiting hint both front ends share."""
import asyncio
import re
from pathlib import Path

import httpx
import pytest

from frontends.nicegui import api, theme

REACT = Path(__file__).resolve().parents[1] / "frontends" / "react" / "src"


def _answer_with(monkeypatch, handler) -> None:
    monkeypatch.setattr(api, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                                                  base_url="http://api"))


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ReadTimeout])
def test_an_unreachable_api_is_an_api_error_with_the_same_words_as_in_react(monkeypatch, error):
    def fail(request):
        raise error("technical text", request=request)

    _answer_with(monkeypatch, fail)
    with pytest.raises(api.ApiError) as caught:
        asyncio.run(api.request("GET", "/sign-in-info", anonymous=True))
    assert "technical" not in caught.value.message
    assert caught.value.message in (REACT / "api" / "client.ts").read_text(encoding="utf-8")


def test_an_html_error_page_of_a_proxy_becomes_a_plain_message(monkeypatch):
    _answer_with(monkeypatch, lambda request: httpx.Response(502, text="<html>Bad gateway</html>"))
    with pytest.raises(api.ApiError, match=r"^Request failed \(502\)\.$"):
        asyncio.run(api.request("GET", "/sign-in-info", anonymous=True))


def test_both_front_ends_show_the_waiting_hint_after_15_seconds():
    rule = r"\.dk-slow \{ .*? \}\n@keyframes dk-slow \{ .*? \} \}"
    nicegui = re.search(rule, theme.css())
    react = re.search(rule, (REACT / "styles.css").read_text(encoding="utf-8"))
    assert nicegui and react and nicegui.group() == react.group()
    assert " 15s " in react.group()
