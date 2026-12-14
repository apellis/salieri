"""The OpenAI-side runner, against a scripted Chat Completions server (no network, no key): it calls the real
salieri MCP server and the app tools, reports usage and tool events, prices usage, and stops at submit."""
import json

import httpx

from salieri.runner import AppTool, OpenAIAgentRunner, RunSpec


def _completion(n: int, message: dict) -> dict:
    return {"id": f"c{n}", "object": "chat.completion", "created": 0, "model": "gpt-5.4",
            "choices": [{"index": 0, "finish_reason": "tool_calls" if message.get("tool_calls") else "stop",
                         "message": {"role": "assistant", **message}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 200, "total_tokens": 1200,
                      "prompt_tokens_details": {"cached_tokens": 400}}}


def _call(n: int, name: str, args: dict) -> dict:
    return {"content": None, "tool_calls": [{"id": f"call{n}", "type": "function",
                                             "function": {"name": name, "arguments": json.dumps(args)}}]}


class Server:
    """Answers each chat completion from a script; records the requests."""

    def __init__(self, script, refuse_reasoning=False):
        self.script, self.requests, self.refuse_reasoning = list(script), [], refuse_reasoning

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        if self.refuse_reasoning and "reasoning_effort" in body:
            return httpx.Response(400, json={"error": {"message": "Unrecognized request argument: reasoning_effort",
                                                       "type": "invalid_request_error"}})
        return httpx.Response(200, json=_completion(len(self.requests), self.script.pop(0)))


def _run(server, effort="medium", budget=None, tools=None):
    submitted = []
    tools = tools or [AppTool("submit", "Finish.", {"type": "object", "properties": {"reply": {"type": "string"}}},
                              lambda a: (submitted.append(a) or "Submitted.", False))]
    runner = OpenAIAgentRunner("sk-test", "http://compat.test/v1", api="chat",
                               http_client=httpx.AsyncClient(transport=httpx.MockTransport(server)))
    events = []
    spec = RunSpec(system="You compose.", prompt="Write.", model="gpt-5.4", effort=effort, mcp_env={},
                   app_tools=tools, budget_usd=budget)
    res = runner.run(spec, lambda k, d: events.append((k, d)))
    return res, events, submitted


def test_calls_mcp_and_app_tools_then_stops_at_submit():
    server = Server([_call(1, "list_instruments", {}), _call(2, "submit", {"reply": "Here."}),
                     {"content": "should never be asked for"}])
    res, events, submitted = _run(server)
    assert res.stop == "completed" and submitted == [{"reply": "Here."}]
    assert len(server.requests) == 2  # submit ends the run
    names = {t["function"]["name"] for t in server.requests[0]["tools"]}
    assert {"list_instruments", "check_score", "submit"} <= names
    assert server.requests[0]["reasoning_effort"] == "medium"
    # the MCP tool's real answer went back to the model
    assert any(m.get("role") == "tool" and "guitar" in str(m.get("content")) for m in server.requests[1]["messages"])
    assert [d["name"] for k, d in events if k == "tool"] == ["list_instruments", "submit"]
    usage = [d for k, d in events if k == "usage"]
    assert usage[0]["usage"] == {"input_tokens": 600, "output_tokens": 200, "cache_read_input_tokens": 400,
                                 "cache_creation_input_tokens": 0}
    # gpt-5.4: 600 x $2.50 + 200 x $15 + 400 x $0.25 per million, twice
    assert abs(res.cost_usd - 2 * (600 * 2.5 + 200 * 15 + 400 * 0.25) / 1e6) < 1e-9


def test_off_is_none_and_no_reasoning_sends_nothing():
    server = Server([_call(1, "submit", {"reply": "x"})])
    _run(server, effort="off")
    assert server.requests[0]["reasoning_effort"] == "none"
    server = Server([_call(1, "submit", {"reply": "x"})])
    _run(server, effort=None)
    assert "reasoning_effort" not in server.requests[0]


def test_server_that_refuses_reasoning_runs_again_without_it():
    server = Server([_call(1, "submit", {"reply": "x"})], refuse_reasoning=True)
    res, _, submitted = _run(server)
    assert res.stop == "completed" and submitted
    assert "reasoning_effort" in server.requests[0] and "reasoning_effort" not in server.requests[1]


def test_stops_at_budget():
    server = Server([_call(n, "list_instruments", {}) for n in range(1, 10)])
    res, _, submitted = _run(server, budget=0.006)
    assert res.stop == "budget" and not submitted
    assert len(server.requests) == 2


def test_app_errors_reach_the_caller():
    class Boom(Exception):
        pass

    def explode(a):
        raise Boom()
    tools = [AppTool("submit", "Finish.", {"type": "object", "properties": {}}, explode)]
    server = Server([_call(1, "submit", {}), {"content": "x"}])
    try:
        _run(server, tools=tools)
    except Boom:
        pass
    else:
        raise AssertionError("an app error (e.g. the user cancelled) must stop the run")


def test_cancel_from_a_progress_event_stops_the_run():
    class Cancelled(Exception):
        pass

    def on_event(kind, data):
        if kind == "tool":
            raise Cancelled()
    server = Server([_call(1, "list_instruments", {}), _call(2, "submit", {})])
    runner = OpenAIAgentRunner("k", "http://compat.test/v1", api="chat",
                               http_client=httpx.AsyncClient(transport=httpx.MockTransport(server)))
    spec = RunSpec(system="s", prompt="p", model="m", effort=None, mcp_env={}, app_tools=[])
    try:
        runner.run(spec, on_event)
    except Cancelled:
        pass
    else:
        raise AssertionError("cancel must stop the run")
    assert len(server.requests) == 1
