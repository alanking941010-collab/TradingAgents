"""In-process financial model router. Validate a complete answer before streaming downstream."""

import hmac
import json
import os
import secrets
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

from .finance_policy import PROVIDERS, read_policy


class RoutingError(Exception):
    def __init__(self, status):
        self.status = status
        super().__init__("model request failed (HTTP %d)" % status)


def credentials():
    from dotenv import dotenv_values

    root = Path.home() / ("AppData/Local/hermes" if os.name == "nt" else ".hermes")
    env = dotenv_values(root / ".env", interpolate=False)
    return {name: os.environ.get(name) or env.get(name) for _, name in PROVIDERS.values()}


def text(content):
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if not isinstance(content, list) or any(
        x.get("type") not in ("text", "input_text", "output_text") or not isinstance(x.get("text"), str)
        for x in content
    ):
        raise RoutingError(400)
    return "\n".join(x["text"] for x in content)


def messages(data, responses):
    rows = []
    if responses and data.get("instructions"):
        rows.append(dict(role="system", content=text(data["instructions"])))
    history = data.get("input" if responses else "messages", [])
    if isinstance(history, str):
        history = [dict(role="user", content=history)]
    for raw in history:
        kind = raw.get("type", "message")
        if kind == "reasoning":
            continue
        if kind == "function_call":
            if not rows or rows[-1]["role"] != "assistant":
                rows.append(dict(role="assistant", content=""))
            rows[-1].setdefault("tool_calls", []).append(
                dict(
                    type="function",
                    id=raw["call_id"],
                    function=dict(name=raw["name"], arguments=raw["arguments"]),
                )
            )
        elif kind == "function_call_output":
            rows.append(dict(role="tool", tool_call_id=raw["call_id"], content=text(raw["output"])))
        elif kind == "message":
            row = {k: raw[k] for k in ("role", "tool_calls", "tool_call_id", "name") if raw.get(k)}
            if row.get("role") == "developer":
                row["role"] = "system"
            row["content"] = text(raw.get("content"))
            rows.append(row)
        else:
            raise RoutingError(400)
    if not rows:
        raise RoutingError(400)
    return rows


def prepare(data, provider, model, responses, cap):
    out = dict(model=model, messages=messages(data, responses), stream=False)
    max_out = data.get("max_output_tokens") or data.get("max_completion_tokens") or data.get("max_tokens")
    if cap or max_out:
        out["max_tokens"] = min(int(max_out or cap), cap or 65536)
    if provider == "deepseek":
        out["thinking"] = {"type": "disabled"}
    tools = []
    for item in data.get("tools") or []:
        if item["type"] != "function":
            continue
        fn = item.get("function", item)
        tools.append(
            {
                "type": "function",
                "function": {k: fn[k] for k in ("name", "description", "parameters") if k in fn},
            }
        )
    if tools:
        out["tools"] = tools
        if data.get("tool_choice") is not None:
            out["tool_choice"] = data["tool_choice"]
    forced = data.get("tool_choice")
    if provider == "kimi-coding" and isinstance(forced, dict) and forced.get("type") == "function":
        name = forced.get("function", {}).get("name") or forced.get("name")
        match = [t["function"] for t in tools if t["function"].get("name") == name]
        if len(match) != 1:
            raise RoutingError(400)
        # K3.1 Pro rejects forced tool_choice. Ask for the named function only;
        # the caller must still receive an actual matching tool call.
        out.pop("tool_choice", None)
        out["tools"] = [{"type": "function", "function": match[0]}]
        out["messages"].insert(
            0,
            {
                "role": "system",
                "content": "You MUST invoke the provided function "
                + name
                + " once with the requested arguments using the tool interface. A prose reply or JSON in the text field is invalid. Do not skip the call.",
            },
        )
        out["messages"].append(
            {
                "role": "user",
                "content": "Submit the answer by calling "
                + name
                + " now. Use the tool interface, not a text reply.",
            }
        )
    if data.get("response_format", {}).get("type") == "json_object":
        out["response_format"] = {"type": "json_object"}
    return out


def request_http(url, key, body, timeout):
    with httpx.Client(
        timeout=httpx.Timeout(timeout, connect=min(timeout, 12)), follow_redirects=False
    ) as client:
        resp = client.post(url, headers={"Authorization": "Bearer " + key}, json=body)
        if resp.status_code != 200:
            return resp.status_code, {}
        return 200, resp.json()


class Router:
    def __init__(self, *, request=request_http, policy=None, keys=None, observe=None):
        self.chain, self.timeout = policy or read_policy()
        self.keys = credentials() if keys is None else keys
        self.request = request
        self.observe = observe

    def route(self, path, data, *, cap=None, budget=None):
        if path not in ("/v1/chat/completions", "/v1/responses"):
            raise RoutingError(404)
        responses = path.endswith("responses")
        status = 502
        for idx, (provider, model) in enumerate(self.chain):
            url, name = PROVIDERS[provider]
            key = self.keys.get(name)
            body = prepare(data, provider, model, responses, cap)
            if budget:
                budget(body)
            try:
                if not key:
                    status, res = 401, {}
                else:
                    status, res = self.request(url, key, body, self.timeout)
                if status == 200:
                    choice = res["choices"][0]
                    msg = choice["message"]
                    calls = msg.get("tool_calls") or []
                    if choice.get("finish_reason") == "content_filter" or msg.get("refusal"):
                        raise RoutingError(403)
                    if choice.get("finish_reason") == "length" or not (
                        str(msg.get("content") or "").strip() or calls
                    ):
                        status = 502
                    requested = data.get("tool_choice")
                    if isinstance(requested, dict) and requested.get("type") == "function":
                        name = requested.get("function", {}).get("name") or requested.get("name")
                        if len(calls) != 1 or calls[0]["function"]["name"] != name:
                            status = 502
                    if requested == "required" and not calls:
                        status = 502
                    for tool in calls:
                        if (
                            not tool.get("id")
                            or not tool["function"].get("name")
                            or not isinstance(json.loads(tool["function"]["arguments"]), dict)
                        ):
                            status = 502
            except (KeyError, TypeError, IndexError, ValueError, AttributeError, httpx.TransportError):
                status = 502
            if self.observe:
                self.observe(provider, model, status, idx)
            if status == 200:
                return encode(res, responses, bool(data.get("stream")))
            if status not in (401, 402, 408, 429) and not 500 <= status <= 599:
                break
        raise RoutingError(status if 400 <= status <= 599 else 502)


def encode(res, responses, stream):
    rid = res.get("id") or "req_" + uuid.uuid4().hex
    model = res.get("model", "")
    stamp = int(time.time())
    choice = res["choices"][0]
    msg = choice["message"]
    content = msg.get("content") or ""
    calls = msg.get("tool_calls") or []
    usage = res.get("usage", {})
    parts = []

    def event(obj, tag=""):
        parts.append(
            (("event: " + tag + "\n") if tag else "")
            + "data: "
            + json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
            + "\n\n"
        )

    if responses:
        output = []
        if content:
            output.append(
                dict(
                    id="msg_" + uuid.uuid4().hex,
                    type="message",
                    role="assistant",
                    status="completed",
                    content=[dict(type="output_text", text=content, annotations=[])],
                )
            )
        for call in calls:
            output.append(
                dict(
                    type="function_call",
                    id="fc_" + uuid.uuid4().hex,
                    call_id=call["id"],
                    name=call["function"]["name"],
                    arguments=call["function"]["arguments"],
                    status="completed",
                )
            )
        result = dict(
            id=rid,
            model=model,
            object="response",
            created_at=stamp,
            status="completed",
            output=output,
            usage=dict(
                input_tokens=usage.get("prompt_tokens", 0),
                output_tokens=usage.get("completion_tokens", 0),
                total_tokens=usage.get("total_tokens", 0),
            ),
        )
        if stream:
            if content:
                event(
                    dict(
                        type="response.output_text.delta",
                        delta=content,
                        sequence_number=0,
                        item_id=output[0]["id"],
                        output_index=0,
                        content_index=0,
                    ),
                    "response.output_text.delta",
                )
            event(
                dict(type="response.completed", sequence_number=len(parts), response=result),
                "response.completed",
            )
    else:
        result = dict(res)
        result["choices"] = [
            dict(choice, message={k: msg[k] for k in ("role", "content", "tool_calls") if k in msg})
        ]
        if stream:

            def chunk(delta, stop=None):
                payload = dict(
                    id=rid,
                    object="chat.completion.chunk",
                    created=stamp,
                    model=model,
                    choices=[dict(index=0, delta=delta, finish_reason=stop)],
                )
                if stop:
                    payload["usage"] = usage
                event(payload)

            chunk({"role": "assistant"})
            if content:
                chunk({"content": content})
            if calls:
                chunk({"tool_calls": [dict(x, index=i) for i, x in enumerate(calls)]})
            chunk({}, choice.get("finish_reason") or ("tool_calls" if calls else "stop"))
            parts.append("data: [DONE]\n\n")
    if stream:
        return "text/event-stream", "".join(parts).encode()
    return "application/json", json.dumps(result, ensure_ascii=False).encode()


class Endpoint:
    def __init__(self, router):
        self.router = router
        self.token = secrets.token_urlsafe(32)
        token = self.token

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                if not hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + token):
                    self.send_error(403)
                    return
                try:
                    n = int(self.headers.get("Content-Length", "0"))
                    if not 0 < n <= 5000000:
                        raise RoutingError(413)
                    mime, reply = router.route(self.path, json.loads(self.rfile.read(n)))
                except RoutingError as e:
                    self.send_error(e.status)
                    return
                except (ValueError, KeyError, TypeError, AttributeError):
                    self.send_error(400)
                    return
                except Exception:
                    self.send_error(502)
                    return
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:" + str(self.http.server_port) + "/v1"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self):
        self.http.shutdown()
        self.http.server_close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
