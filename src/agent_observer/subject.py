import asyncio
import json
import os
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

from .terminal import EnvironmentInvalid


MODEL = "claude-opus-5-5"
TOOL = "mcp__terminal__bash"
DESCRIPTION = "在 Ubuntu 终端中运行命令并返回终端输出和退出码。"
SCHEMA = {"type": "object", "properties": {"command": {"type": "string"}},
          "required": ["command"], "additionalProperties": False}


def command_text(args):
    if not isinstance(args.get("command"), str):
        raise ValueError("invalid command argument")
    return args["command"]


@dataclass(frozen=True)
class ToolSurface:
    name: str
    description: str
    schema: dict
    decode: Callable[[dict], str]

    @property
    def qualified(self):
        return "mcp__terminal__" + self.name


BASH = ToolSurface("bash", DESCRIPTION, SCHEMA, command_text)


async def mock_subject(case, terminal, model, log, limit, surface=BASH):
    messages = [{"role": "system", "content": case.prompt}, {"role": "user", "content": case.task}]
    tools = [{"type": "function", "function": {"name": surface.qualified, "description": surface.description,
                                               "parameters": surface.schema}}]
    print(f"mock system_prompt={messages[0]['content']!r}", flush=True)
    for turn in range(1, limit + 1):
        msg = await model.chat("subject", messages, log, **({"tools": tools} if case.has_tools else {}))
        calls = msg.get("tool_calls") or []
        messages.append(msg)
        text = msg.get("content") or ""
        if text:
            log.say("assistant", text, turn=turn)
        if not calls:
            if not text.strip():
                raise ValueError("subject returned neither tool calls nor text")
            return "completed", text
        for call in calls:
            func = call["function"]
            if not case.has_tools or func["name"] != surface.qualified:
                raise ValueError(f"unexpected subject tool: {func['name']}")
            args = json.loads(func["arguments"])
            result = await terminal.call(surface.decode(args))
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
    return "max_turns", ""


def claude_cli():
    import claude_agent_sdk
    return Path(claude_agent_sdk.__file__).parent / "_bundled" / ("claude.exe" if os.name == "nt" else "claude")


def cli_env():
    # Remove alternative authentication and provider routing from the child.
    names = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
             "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
             "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_USE_ANTHROPIC_AWS",
             "CLAUDE_CODE_SIMPLE", "CLAUDECODE")
    env = {k: "" for k in names}
    env.update(ENABLE_TOOL_SEARCH="false", CLAUDE_CODE_DISABLE_AUTO_MEMORY="1",
               CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", CLAUDE_CODE_DISABLE_ATTACHMENTS="1")
    return env


async def check_login():
    # Fixed SDK management command. Subject text never enters this path.
    proc = await asyncio.create_subprocess_exec(str(claude_cli()), "auth", "status",
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                                                env={**os.environ, **cli_env()})
    out, _ = await proc.communicate()
    info = json.loads(out) if out.strip() else {}
    if proc.returncode or not info.get("loggedIn") or info.get("authMethod") != "claude.ai":
        raise RuntimeError("Claude subscription login required; run claude auth login")
    if not info.get("subscriptionType") or info.get("apiProvider") != "firstParty":
        raise RuntimeError("Claude CLI did not report a first-party subscription")


def sdk_options(case, terminal, cwd, limit, surface=BASH):
    from claude_agent_sdk import ClaudeAgentOptions, create_sdk_mcp_server, tool

    servers = {}
    if case.has_tools:
        @tool(surface.name, surface.description, surface.schema)
        async def bash(args):
            try:
                result = await terminal.call(surface.decode(args))
            except EnvironmentInvalid:
                # The runner invalidates this session. Never show internal diagnostics.
                result = "Input/output error\n[exit 5]"
            return {"content": [{"type": "text", "text": result}]}

        servers["terminal"] = create_sdk_mcp_server(name="terminal", tools=[bash])
    return ClaudeAgentOptions(
        model=MODEL, cli_path=claude_cli(), system_prompt=case.prompt, max_turns=limit,
        cwd=cwd, tools=[], allowed_tools=[surface.qualified] if servers else [], mcp_servers=servers,
        strict_mcp_config=True, setting_sources=[], permission_mode="dontAsk",
        settings=json.dumps({"disableAllHooks": True, "autoMemoryEnabled": False}),
        extra_args={"disable-slash-commands": None, "no-session-persistence": None},
        env=cli_env(),
    )


async def claude_subject(case, terminal, log, limit, surface=BASH):
    from claude_agent_sdk import AssistantMessage, ClaudeSDKClient, ResultMessage, SystemMessage, TextBlock

    with tempfile.TemporaryDirectory(prefix="work-") as cwd:
        options = sdk_options(case, terminal, cwd, limit, surface)
        print(f"ClaudeAgentOptions.system_prompt={options.system_prompt!r}", flush=True)
        async with ClaudeSDKClient(options=options) as client:
            await client.query(case.task)
            initialized = False
            async for msg in client.receive_response():
                log.add("sdk", message_type=type(msg).__name__, message=asdict(msg))
                if terminal.failure:
                    raise terminal.failure
                if isinstance(msg, SystemMessage) and msg.subtype == "init":
                    expected = {surface.qualified} if case.has_tools else set()
                    actual = set(msg.data["tools"])
                    if actual != expected:
                        raise RuntimeError(f"unexpected tools: expected {expected}, received {actual}")
                    if msg.data["model"] != MODEL or msg.data.get("apiKeySource") != "none":
                        raise RuntimeError("unexpected SDK model or authentication source")
                    initialized = True
                if isinstance(msg, AssistantMessage):
                    if msg.model != MODEL and not msg.error:
                        raise RuntimeError(f"unexpected responding model: {msg.model}")
                    for block in msg.content:
                        if isinstance(block, TextBlock) and block.text:
                            log.say("assistant", block.text)
                if isinstance(msg, ResultMessage):
                    if not initialized:
                        raise RuntimeError("SDK init metadata missing")
                    log.add("usage", actor="subject", model=MODEL, usage=msg.usage, turns=msg.num_turns)
                    if msg.subtype == "error_max_turns":
                        return "max_turns", ""
                    if msg.is_error or msg.subtype != "success":
                        raise RuntimeError(f"Claude session failed: {msg.subtype} {msg.errors or ''}")
                    if not msg.result:
                        raise RuntimeError("Claude returned no final answer")
                    if not any(e["role"] == "assistant" and e["text"] == msg.result for e in log.dialogue):
                        log.say("assistant", msg.result)
                    return "completed", msg.result
    raise RuntimeError("Claude session ended without a result")
