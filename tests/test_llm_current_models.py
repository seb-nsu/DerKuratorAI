"""The model catalog without the models that end in January 2027, what the current models need (reasoning effort for
tools, room for thinking, refusals, Gemini's thought signature) and Claude's prompt cache with its cost."""
from __future__ import annotations

import json
from types import SimpleNamespace as NS

import pytest
from pydantic import BaseModel

from app.core import cost_tracker, logs, model_registry
from app.core.config import PROJECT_ROOT, get_settings
from app.llm import agent as llm_agent
from app.llm.agent import Agent, AgentTimeout, Task
from app.llm.client import MAX_TOKENS, AnthropicClient, LLMRefusal, OpenAIClient
from app.llm.tools import tool
from tests.llm_fakes import FakeClient, install

ENDED = {"gpt-4o", "gpt-4o-mini", "claude-haiku-4-5", "gemini/gemini-2.5-flash"}
MARK = {"type": "ephemeral"}


@tool("look_up")
def look_up(project_id: str) -> str:
    """Looks a project up."""
    return f"RESULT {project_id}"


def _openai(model: str, message=None, usage=None) -> tuple[OpenAIClient, list[dict]]:
    client, sent = OpenAIClient(model, "test-key", base_url="http://localhost:9/v1"), []
    message = message or NS(content="ok", tool_calls=None)
    client._sdk.chat.completions.create = lambda **kw: sent.append(kw) or NS(choices=[NS(message=message)], usage=usage)
    return client, sent


def _claude(responses: list) -> tuple[AnthropicClient, list[dict]]:
    """Every request is recorded as JSON text, so a later change of the history cannot hide in it."""
    client, sent = AnthropicClient("claude-haiku-5-5", "test-key"), []
    queue = list(responses)
    client._sdk.messages.create = lambda **kw: sent.append(json.loads(json.dumps(kw))) or queue.pop(0)
    return client, sent


def _text(text="done", usage=None, stop_reason="end_turn"):
    return NS(content=[NS(type="text", text=text)], usage=usage, stop_reason=stop_reason)


def _tool_use(call_id: str):
    raw = {"type": "tool_use", "id": call_id, "name": "look_up", "input": {"project_id": "P-1"}}
    return NS(content=[NS(**raw, model_dump=lambda exclude_none: raw)], usage=None, stop_reason="tool_use")


class TestCatalog:
    def test_no_ended_model_and_every_default_is_listed(self, monkeypatch):
        for name in ("ORCHESTRATOR_MODEL", "ANALYST_MODEL", "SIMULATOR_MODEL", "ADVISORY_MODEL"):
            monkeypatch.delenv(name, raising=False)
        get_settings.cache_clear()
        settings = get_settings()
        entries = json.loads((PROJECT_ROOT / "data" / "supported_models.json").read_text(encoding="utf-8"))["models"]
        listed = {e["model_id"] for e in entries}
        used = {settings.orchestrator_model, settings.analyst_model, settings.simulator_model, settings.advisory_model}
        for env in ("dev", "test", "prod"):
            config = json.loads((PROJECT_ROOT / "data" / f"env_{env}.json").read_text(encoding="utf-8"))
            used |= {m for a in config["agents"].values() for m in a.values() if m}
        assert not listed & ENDED and used <= listed
        assert all(e["input_cost_per_1m"] and e["output_cost_per_1m"] for e in entries)

    def test_adding_a_model_again_keeps_what_the_console_does_not_edit(self, monkeypatch, tmp_path):
        path = tmp_path / "models.json"
        entry = {"model_id": "m-1", "provider": "openai", "input_cost_per_1m": 1.0, "output_cost_per_1m": 2.0,
                 "cache_read_cost_per_1m": 0.1, "cache_write_cost_per_1m": 1.25, "tool_reasoning_effort": "none"}
        path.write_text(json.dumps({"prices_checked_on": "2026-12-29", "models": [entry]}), encoding="utf-8")
        monkeypatch.setattr(model_registry, "registry_path", lambda: path)
        model_registry.add_model("m-1", True, "openai")
        saved = json.loads(path.read_text(encoding="utf-8"))
        assert saved["prices_checked_on"] == "2026-12-29"
        assert saved["models"] == [{**entry, "is_thinking_model": True}]


class TestReasoningModels:
    def test_tools_are_sent_with_the_effort_the_chat_endpoint_accepts(self):
        client, sent = _openai("gpt-6-luna")
        client.chat("s", [client.user("q")], tools=[look_up])
        client.chat("s", [client.user("q")])
        assert sent[0]["reasoning_effort"] == "none" and "reasoning_effort" not in sent[1]
        assert sent[0]["max_completion_tokens"] == 4 * MAX_TOKENS and "temperature" not in sent[0]

    def test_claude_gets_room_for_thinking(self):
        client, sent = _claude([_text()])
        client.chat("s", [client.user("q")])
        assert sent[0]["max_tokens"] == 4 * MAX_TOKENS

    def test_the_time_limit_also_ends_a_structured_task(self, monkeypatch):
        class Plan(BaseModel):
            title: str

        fake = install(monkeypatch, FakeClient(["no tool call"]))
        with pytest.raises(AgentTimeout, match="exceeded"):
            llm_agent.run_task(Task("plan", "a plan", Agent("P", "g", "b", "m", max_execution_time=-0.001),
                                    output_pydantic=Plan))
        assert not fake.calls

    def test_gemini_gets_its_thought_signature_back(self):
        signature = {"google": {"thought_signature": "abc"}}
        call = NS(id="c1", function=NS(name="look_up", arguments="{}"), extra_content=signature)
        client, _ = _openai("gemini/gemini-3.5-flash-lite", NS(content=None, tool_calls=[call]))
        reply, messages = client.chat("s", [client.user("q")], tools=[look_up]), []
        client.add_turn(messages, reply, [(reply.tool_calls[0], "RESULT")])
        assert messages[0]["tool_calls"][0]["extra_content"] == signature


class TestRefusal:
    def test_a_refused_answer_is_an_error_and_logged_as_one(self):
        client, _ = _claude([_text("", stop_reason="refusal")])
        with pytest.raises(LLMRefusal):
            client.chat("s", [client.user("q")])
        assert json.loads(logs.LLM_CALLS_LOG.read_text(encoding="utf-8"))["outcome"] == "error:LLMRefusal"

    def test_a_refusal_in_the_middle_of_a_stream(self):
        class Stream:
            text_stream = ["half a sen"]

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def get_final_message(self):
                return _text("half a sen", stop_reason="refusal")

        client = AnthropicClient("claude-haiku-5-5", "test-key")
        client._sdk.messages.stream = lambda **kw: Stream()
        with pytest.raises(LLMRefusal):
            client.stream("s", [client.user("q")], lambda text: None)


class TestPromptCache:
    def test_each_turn_marks_the_system_prompt_and_the_end_of_the_conversation(self, monkeypatch):
        client, sent = _claude([_tool_use("t1"), _tool_use("t2"), _text()])
        monkeypatch.setattr("app.llm.client.client_for", lambda model, purpose="": client)
        llm_agent.run_task(Task("x", "y", Agent("R", "g", "b", "m", tools=[look_up], max_iter=5)))
        for request in sent:
            assert request["system"][0]["cache_control"] == MARK
            assert request["messages"][-1]["content"][-1]["cache_control"] == MARK
            # exactly two marks: earlier ones do not pile up (the API allows four)
            assert json.dumps(request).count("cache_control") == 2

    def test_the_last_turn_without_tools_writes_no_conversation_that_nobody_reads(self):
        client, sent = _claude([_text()])
        client.chat("s", [client.user("q")], tools=[look_up], no_tools=True, cache=True)
        assert sent[0]["messages"] == [{"role": "user", "content": "q"}]
        assert sent[0]["system"][0]["cache_control"] == MARK

    def test_a_single_question_is_not_cached(self):
        client, sent = _claude([_text()])
        client.chat("s", [client.user("q")])
        assert "cache_control" not in json.dumps(sent[0])


class TestCachedTokensAndCost:
    def test_claude_counts_cached_tokens_apart_and_they_are_added(self):
        usage = NS(input_tokens=100, output_tokens=10, cache_read_input_tokens=4000, cache_creation_input_tokens=500)
        assert cost_tracker.usage_tokens(usage) == (4600, 10) and cost_tracker.cache_tokens(usage) == (4000, 500)

    def test_openai_reports_them_inside_the_prompt_tokens(self):
        usage = NS(prompt_tokens=4600, completion_tokens=10, prompt_tokens_details=NS(cached_tokens=4000))
        assert cost_tracker.usage_tokens(usage) == (4600, 10) and cost_tracker.cache_tokens(usage) == (4000, 0)

    @pytest.mark.parametrize("usage", [None, {}, NS(input_tokens=5, output_tokens=1, cache_read_input_tokens=None)])
    def test_no_cache_fields(self, usage):
        assert cost_tracker.cache_tokens(usage) == (0, 0)

    def test_each_kind_of_token_has_its_price(self):
        cost = cost_tracker.estimate_cost("claude-haiku-5-5", 4600, 10, 4000, 500)
        assert cost == pytest.approx((100 * 0.1 + 4000 * 0.01 + 500 * 0.125 + 10 * 0.5) / 1_000_000)
        # Gemini has no price for writing: those tokens cost as much as any other input
        assert cost_tracker.estimate_cost("gemini/gemini-3.5-flash-lite", 100, 0, 0, 100) == \
            cost_tracker.estimate_cost("gemini/gemini-3.5-flash-lite", 100, 0)

    def test_the_call_reaches_the_usage_table_and_the_log(self):
        usage = NS(input_tokens=100, output_tokens=10, cache_read_input_tokens=4000, cache_creation_input_tokens=500)
        client, _ = _claude([_text(usage=usage)])
        cost_tracker.reset()
        client.chat("s", [client.user("q")])
        row = cost_tracker.snapshot()["by_model"]["claude-haiku-5-5"]
        entry = json.loads(logs.LLM_CALLS_LOG.read_text(encoding="utf-8"))
        assert (row["prompt_tokens"], row["cache_read_tokens"], row["cache_write_tokens"]) == (4600, 4000, 500)
        assert (entry["prompt_tokens"], entry["cache_read_tokens"], entry["cache_write_tokens"]) == (4600, 4000, 500)
