"""Network-free tests for retry boundaries, exact model selection and one-shot tool delivery."""

import json
import pytest
from tradingagents.finance_policy import read_policy
from tradingagents.finance_router import Router, RoutingError

POLICY = ((("deepseek", "deepseek-flash"), ("kimi-coding", "k3.1-pro")), 10)
KEYS = {"DEEPSEEK_API_KEY": "local-a", "KIMI_API_KEY": "local-b"}
CHAT = "/v1/chat/completions"
PROMPT = dict(messages=[{"role": "user", "content": "local fixture"}])


def result(body, why="stop", **kwargs):
    return 200, {
        "model": body["model"],
        "choices": [{"index": 0, "finish_reason": why, "message": dict(role="assistant", **kwargs)}],
    }


@pytest.mark.parametrize("status", [401, 402, 408, 429, 500, 502, 503, 504])
def test_one_backup_then_primary_again(status):
    seen = []

    def send(url, key, payload, timeout):
        seen.append((key, payload["model"]))
        if len(seen) == 1:
            return status, {}
        return result(payload, content="ok")

    r = Router(request=send, policy=POLICY, keys=KEYS)
    assert json.loads(r.route(CHAT, PROMPT)[1])["model"] == "k3.1-pro"
    assert json.loads(r.route(CHAT, PROMPT)[1])["model"] == "deepseek-flash"
    assert seen == [("local-a", "deepseek-flash"), ("local-b", "k3.1-pro"), ("local-a", "deepseek-flash")]


@pytest.mark.parametrize("reason", ["bad", "denied", "content_filter", "refusal"])
def test_no_replay_for_refusal_or_bad_request(reason):
    calls = []

    def send(url, key, body, timeout):
        calls.append(body["model"])
        if reason in ("bad", "denied"):
            return (400 if reason == "bad" else 403), {}
        if reason == "refusal":
            return result(body, content="", refusal="denied")
        return result(body, why=reason, content="")

    with pytest.raises(RoutingError):
        Router(request=send, policy=POLICY, keys=KEYS).route(CHAT, PROMPT)
    assert calls == ["deepseek-flash"]


def test_tool_delivery_once_after_invalid_response():
    seen = []

    def send(url, key, body, timeout):
        seen.append(body)
        arguments = "{" if len(seen) == 1 else "{}"
        return result(
            body,
            why="tool_calls",
            content="",
            tool_calls=[
                dict(id="only_once", type="function", function=dict(name="word", arguments=arguments))
            ],
        )

    mime, data = Router(request=send, policy=POLICY, keys=KEYS).route(
        "/v1/responses",
        dict(
            input="hello",
            tools=[{"type": "function", "name": "word", "parameters": {"type": "object"}}],
            stream=True,
        ),
    )
    assert (
        mime == "text/event-stream"
        and len(seen) == 2
        and data.count(b"only_once") == 1
        and data.count(b"event: response.completed") == 1
    )
    assert "thinking" not in seen[-1]


def test_no_fallback_when_disabled_and_validate_user_setting(tmp_path):
    f = tmp_path / "policy.json"
    f.write_text(json.dumps(dict(primary="kimi-coding/k3.1-pro", fallback=None, timeout_seconds=10)))
    calls = []

    def send(url, key, body, timeout):
        calls.append(key)
        return 503, {}

    with pytest.raises(RoutingError):
        Router(request=send, policy=read_policy(f), keys=KEYS).route(CHAT, PROMPT)
    assert calls == ["local-b"]
    f.write_text(json.dumps(dict(primary="unsupported/x", fallback=None, timeout_seconds=10)))
    with pytest.raises(ValueError):
        read_policy(f)


def test_named_function_fallback_rejects_plain_text_and_wrong_tool():
    data = dict(
        PROMPT,
        tool_choice={"type": "function", "function": {"name": "Answer"}},
        tools=[
            {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}
            for name in ("Answer", "Other")
        ],
    )

    def send(url, key, body, timeout):
        if key == "local-a":
            return 429, {}
        assert "tool_choice" not in body and [t["function"]["name"] for t in body["tools"]] == ["Answer"]
        return result(body, content="not a tool call")

    with pytest.raises(RoutingError):
        Router(request=send, policy=POLICY, keys=KEYS).route(CHAT, data)

    def wrong(url, key, body, timeout):
        return result(
            body,
            why="tool_calls",
            content="",
            tool_calls=[dict(id="id", type="function", function=dict(name="Other", arguments="{}"))],
        )

    with pytest.raises(RoutingError):
        Router(request=wrong, policy=POLICY, keys=KEYS).route(CHAT, data)
