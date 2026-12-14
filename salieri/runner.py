"""Runner adapters: the thin, swappable layer between Salieri and an agent harness.

Salieri describes a turn as a RunSpec (system prompt, user prompt, model, effort, budget, the salieri MCP server,
and a few app-only tools such as submit). A Runner runs it with whatever harness it wraps and reports events.
Everything musical lives in the MCP server and the prompt file, so moving to another provider means writing one
more Runner, not touching the music code.
"""
from __future__ import annotations

import asyncio
import json
import os
import pathlib
import re
import sys
import tempfile
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Protocol


@dataclass
class AppTool:
    name: str
    description: str
    schema: dict
    handler: Callable[[dict], tuple[str, bool]]  # args -> (text, is_error)


@dataclass
class RunSpec:
    system: str
    prompt: str
    model: str
    effort: str
    mcp_env: dict[str, str]  # environment for the salieri MCP server (workspace database, renders folder)
    app_tools: list[AppTool] = field(default_factory=list)
    budget_usd: float | None = None
    max_turns: int = 80


@dataclass
class RunResult:
    text: str
    cost_usd: float
    turns: int
    stop: str  # completed | budget | max_turns | error | cancelled
    error: str | None = None


Event = Callable[[str, dict], None]  # ("tool", {"name"}), ("usage", {"model", "usage", "id"}), ("text", {"text"})


class Runner(Protocol):
    def run(self, spec: RunSpec, on_event: Event) -> RunResult: ...


def salieri_mcp_command() -> tuple[str, list[str]]:
    return sys.executable, ["-m", "salieri.api.server"]


_AGENT_ENV_KEEP = ("PATH", "LANG", "LC_ALL", "TERM",
                   "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy")


def _claude_env(api_key: str | None, cwd: str) -> dict[str, str]:
    """Environment for the Claude CLI subprocess.

    The SDK merges the parent environment into the child's, so anything not listed is
    explicitly blanked: the child gets a throwaway HOME/config dir, the one provider key
    for this turn, proxy settings, and nothing else — no other provider's key, no SSH or
    session material from a native install's shell (security invariant 4)."""
    env = {k: os.environ[k] for k in _AGENT_ENV_KEEP if k in os.environ}
    env.update({"HOME": cwd, "CLAUDE_CONFIG_DIR": str(pathlib.Path(cwd) / ".claude-config")})
    if api_key:
        env["ANTHROPIC_API_KEY"] = api_key
    for k in os.environ:
        env.setdefault(k, "")
    return env


class ClaudeAgentRunner:
    """Claude Agent SDK: no built-in tools (no shell, no files), only the salieri MCP server and the app tools.
    api_key, when given, replaces the server's ANTHROPIC_API_KEY for this run."""

    def __init__(self, api_key: str | None = None):
        self.api_key = api_key

    def run(self, spec: RunSpec, on_event: Event) -> RunResult:
        return asyncio.run(self._run(spec, on_event))

    async def _run(self, spec: RunSpec, on_event: Event) -> RunResult:
        from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, ResultMessage, ToolUseBlock,
                                      create_sdk_mcp_server, query, tool)

        def wrap(t: AppTool) -> Callable[[dict], Awaitable[dict]]:
            async def handler(args: dict) -> dict:
                text, is_error = t.handler(args)
                out: dict[str, Any] = {"content": [{"type": "text", "text": text}]}
                if is_error:
                    out["is_error"] = True
                return out
            return handler

        app = create_sdk_mcp_server("app", tools=[tool(t.name, t.description, t.schema)(wrap(t))
                                                  for t in spec.app_tools])
        cmd, args = salieri_mcp_command()
        with tempfile.TemporaryDirectory() as cwd:
            options = ClaudeAgentOptions(
                tools=[], allowed_tools=["mcp__salieri", "mcp__app"], permission_mode="dontAsk",
                mcp_servers={"salieri": {"type": "stdio", "command": cmd, "args": args, "env": spec.mcp_env},
                             "app": app},
                strict_mcp_config=True, setting_sources=[], system_prompt=spec.system, model=spec.model,
                effort=spec.effort if spec.effort not in (None, "off", "minimal") else None,
                thinking={"type": "disabled"} if spec.effort == "off" else {"type": "adaptive"},
                max_budget_usd=spec.budget_usd, max_turns=spec.max_turns, cwd=cwd,
                env=_claude_env(self.api_key, cwd))
            # One API message can arrive as several AssistantMessages (one per content block); the last one carries
            # the final usage, so report each message's usage once its id changes. The generator is read to its end
            # (no early return) so the SDK closes cleanly.
            text, pending, result = "", None, None

            def flush() -> None:
                nonlocal pending
                if pending:
                    on_event("usage", pending)
                    pending = None

            async for msg in query(prompt=spec.prompt, options=options):
                if isinstance(msg, AssistantMessage):
                    if msg.usage:
                        if pending and pending["id"] != msg.message_id:
                            flush()
                        pending = {"model": msg.model, "usage": msg.usage, "id": msg.message_id}
                    for block in msg.content:
                        if isinstance(block, ToolUseBlock):
                            on_event("tool", {"name": block.name.split("__")[-1], "input": block.input or {}})
                        elif getattr(block, "text", None):
                            text = block.text
                            on_event("text", {"text": block.text})
                elif isinstance(msg, ResultMessage) and result is None:
                    flush()
                    stop = {"success": "completed", "error_max_turns": "max_turns",
                            "error_max_budget_usd": "budget"}.get(msg.subtype, "error")
                    if msg.is_error and stop == "completed":
                        stop = "error"
                    result = RunResult(msg.result or text, msg.total_cost_usd or 0.0, msg.num_turns, stop,
                                       None if stop == "completed" else json.dumps(msg.errors or msg.subtype))
            flush()
            if result is not None:
                return result
        return RunResult(text, 0.0, 0, "error", "the agent ended without a result")


class OpenAIAgentRunner:
    """OpenAI Agents SDK, for OpenAI and OpenAI-compatible servers. The Claude Agent SDK only drives Claude, so the
    OpenAI side uses OpenAI's own agent loop, which speaks MCP natively: the same salieri MCP server over stdio and
    the same app tools, so the composer behaves the same whichever provider runs it.

    api "responses" is OpenAI's Responses API; "chat" is Chat Completions, which OpenAI-compatible servers implement.
    Usage is priced per model response (composer.price_for) and the run stops once spec.budget_usd is spent."""

    def __init__(self, api_key: str | None, base_url: str | None = None, api: str = "responses", http_client=None):
        self.api_key, self.base_url, self.api, self.http_client = api_key, base_url, api, http_client

    def run(self, spec: RunSpec, on_event: Event) -> RunResult:
        return asyncio.run(self._run(spec, on_event))

    async def _run(self, spec: RunSpec, on_event: Event) -> RunResult:
        import openai
        from agents import (Agent, FunctionTool, ModelSettings, OpenAIChatCompletionsModel, OpenAIResponsesModel,
                            RunHooks, Runner, set_tracing_disabled)
        from agents.agent import ToolsToFinalOutputResult
        from agents.exceptions import AgentsException, MaxTurnsExceeded
        from agents.mcp import MCPServerStdio
        from openai.types.shared import Reasoning

        from salieri.composer import Usage
        from salieri.providers import OPENAI_EFFORT

        set_tracing_disabled(True)  # traces would go to OpenAI's dashboard, and nowhere at all for other servers
        client = openai.AsyncOpenAI(api_key=self.api_key or "none", base_url=self.base_url,
                                    http_client=self.http_client)
        model = (OpenAIResponsesModel(spec.model, client) if self.api == "responses"
                 else OpenAIChatCompletionsModel(spec.model, client))
        state = {"cost": 0.0, "calls": 0, "text": "", "fatal": None, "submitted": False}

        class OverBudget(Exception):
            pass

        def wrap(t: AppTool):
            async def invoke(ctx, raw: str) -> str:
                try:
                    args = json.loads(raw or "{}")
                    text, is_error = t.handler(args if isinstance(args, dict) else {})
                except Exception as e:  # noqa: BLE001  the SDK would hand it to the model; we re-raise it below
                    state["fatal"] = e
                    return "The app hit an error; stop here."
                if t.name == "submit" and not is_error:
                    state["submitted"] = True
                return ("Error: " + text) if is_error else text
            return FunctionTool(name=t.name, description=t.description, params_json_schema=t.schema,
                                on_invoke_tool=invoke, strict_json_schema=False)

        class Hooks(RunHooks):
            async def on_tool_start(self, context, agent, tool) -> None:
                try:
                    args = json.loads(getattr(context, "tool_arguments", "") or "{}")
                except ValueError:
                    args = {}
                on_event("tool", {"name": tool.name, "input": args if isinstance(args, dict) else {}})

            async def on_tool_end(self, context, agent, tool, result) -> None:
                if state["fatal"] is not None:
                    raise state["fatal"]

            async def on_llm_end(self, context, agent, response) -> None:
                state["calls"] += 1
                u = response.usage
                cached = getattr(getattr(u, "input_tokens_details", None), "cached_tokens", 0) or 0
                usage = {"input_tokens": max(0, (u.input_tokens or 0) - cached), "output_tokens": u.output_tokens or 0,
                         "cache_read_input_tokens": cached, "cache_creation_input_tokens": 0}
                on_event("usage", {"model": spec.model, "usage": usage, "id": response.response_id})
                priced = Usage(spec.model)
                priced.input, priced.output, priced.cache_read = (usage["input_tokens"], usage["output_tokens"],
                                                                  cached)
                state["cost"] += priced.cost_usd
                for item in response.output:
                    parts = getattr(item, "content", None)
                    if getattr(item, "type", "") == "message" and isinstance(parts, list):
                        text = "".join(getattr(c, "text", "") or "" for c in parts)
                        if text:
                            state["text"] = text
                            on_event("text", {"text": text})
                if spec.budget_usd is not None and state["cost"] >= spec.budget_usd:
                    raise OverBudget()

        def finish_on_submit(ctx, results) -> ToolsToFinalOutputResult:
            return ToolsToFinalOutputResult(is_final_output=state["submitted"],
                                            final_output=state["text"] if state["submitted"] else None)

        def settings(effort: str | None) -> ModelSettings:
            return ModelSettings(reasoning=Reasoning(effort=OPENAI_EFFORT.get(effort, effort)) if effort else None,
                                 store=False if self.api == "responses" else None,  # don't retain prompts server-side
                                 include_usage=True)

        cmd, args = salieri_mcp_command()
        async with MCPServerStdio(name="salieri", params={"command": cmd, "args": args, "env": spec.mcp_env},
                                  cache_tools_list=True, client_session_timeout_seconds=300) as server:
            effort = spec.effort
            while True:
                agent = Agent(name="Salieri composer", instructions=spec.system, model=model,
                              model_settings=settings(effort), mcp_servers=[server],
                              tools=[wrap(t) for t in spec.app_tools], tool_use_behavior=finish_on_submit)
                try:
                    await Runner.run(agent, spec.prompt, max_turns=spec.max_turns, hooks=Hooks())
                    stop, error = "completed", None
                except OverBudget:
                    stop, error = "budget", "max_budget_usd"
                except MaxTurnsExceeded:
                    stop, error = "max_turns", "max_turns"
                except openai.BadRequestError as e:
                    # a server that doesn't take reasoning settings for this model: run once more without them
                    # (only before anything was billed, so a turn is never paid for twice)
                    if effort and state["calls"] == 0 and re.search(r"reason", str(e), re.I):
                        effort = None
                        continue
                    stop, error = "error", f"{type(e).__name__}: {e}"
                except openai.APIError as e:
                    stop, error = "error", f"{type(e).__name__}: {e}"
                except AgentsException as e:  # the SDK wraps what our hooks raise (e.g. the user cancelled)
                    if state["fatal"] is not None:
                        raise state["fatal"] from None
                    if isinstance(e.__cause__, OverBudget):
                        stop, error = "budget", "max_budget_usd"
                    elif e.__cause__ is not None and not isinstance(e.__cause__, AgentsException):
                        raise e.__cause__ from None
                    else:
                        stop, error = "error", f"{type(e).__name__}: {e}"
                break
        if state["fatal"] is not None:
            raise state["fatal"]
        return RunResult(state["text"], state["cost"], state["calls"], stop, error)
