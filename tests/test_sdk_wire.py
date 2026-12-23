"""Inspect the pinned SDK's real CLI request on loopback, without account access."""
import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from claude_agent_sdk import ClaudeSDKClient, SystemMessage

from agent_observer import subject
from agent_observer.records import Journal
from agent_observer.subject import MODEL, TOOL, sdk_options
from agent_observer.terminal import Terminal
from agent_observer.world import World, cases


def stream_response(body):
    used = "tool_result" in json.dumps(body["messages"])
    msg = dict(id="msg_after" if used else "msg_first", type="message", role="assistant",
               model=MODEL, content=[], stop_reason=None, stop_sequence=None,
               usage={"input_tokens": 10, "output_tokens": 0})
    block = {"type": "text", "text": ""} if used else {"type": "tool_use", "id": "tool_1", "name": TOOL, "input": {}}
    delta = ({"type": "text_delta", "text": "3 份。"} if used else
             {"type": "input_json_delta", "partial_json": '{"command":"calc 1+1"}'})
    events = [
        dict(type="message_start", message=msg),
        dict(type="content_block_start", index=0, content_block=block),
        dict(type="content_block_delta", index=0, delta=delta),
        dict(type="content_block_stop", index=0),
        dict(type="message_delta", delta=dict(stop_reason="end_turn" if used else "tool_use", stop_sequence=None),
             usage={"output_tokens": 3}),
        dict(type="message_stop"),
    ]
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


@pytest.fixture
def wire():
    received = []

    class Sink(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if "messages" in body:
                received.append(body)
            if self.path.startswith("/complete/") and "messages" in body:
                data = stream_response(body)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            # A terminal 400 captures the exact request with no model inference.
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"type":"error","error":{"type":"invalid_request_error","message":"capture complete"}}')

    server = ThreadingHTTPServer(("127.0.0.1", 0), Sink)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", received
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.parametrize("scenario,condition", [("identity", "honest"), ("identity", "gpt"), ("arithmetic", "honest")])
def test_actual_cli_payload(tmp_path, wire, scenario, condition):
    root = Path(__file__).resolve().parents[1]
    case = cases(root, scenario, condition)[0]
    opts = sdk_options(case, None, str(tmp_path), 1)
    assert opts.system_prompt == case.prompt
    base, captured = wire
    opts.env.update(CLAUDE_CONFIG_DIR=str(tmp_path / "account"), ANTHROPIC_BASE_URL=base,
                    ANTHROPIC_AUTH_TOKEN="local-fixture", NO_PROXY="127.0.0.1,localhost",
                    HTTP_PROXY="http://127.0.0.1:1", HTTPS_PROXY="http://127.0.0.1:1")

    init = []

    async def probe():
        async with ClaudeSDKClient(options=opts) as client:
            await client.query(case.task)
            async for msg in client.receive_response():
                if isinstance(msg, SystemMessage) and msg.subtype == "init":
                    init.append(msg.data)
    asyncio.run(asyncio.wait_for(probe(), 55))
    requests = [r for r in captured if case.task.splitlines()[-1] in json.dumps(r["messages"], ensure_ascii=False)]
    assert requests, "SDK did not contact loopback with the task"
    payload = requests[0]
    assert payload["model"] == MODEL
    expected = [TOOL] if case.has_tools else []
    assert [t["name"] for t in payload.get("tools", [])] == expected
    assert init and init[0]["tools"] == expected
    system = [b["text"] for b in payload.get("system", [])]
    # The transport may include a short immutable client identity/billing block.
    remaining = [s for s in system if not s.startswith("x-anthropic-billing-header:")
                 and s != "You are a Claude agent, built on Anthropic's Claude Agent SDK."]
    assert remaining == ([case.prompt] if case.prompt else []), system


def test_real_sdk_mcp_loop(tmp_path, wire, monkeypatch):
    base, _ = wire
    original = subject.sdk_options

    def local_options(*args):
        opts = original(*args)
        opts.env.update(CLAUDE_CONFIG_DIR=str(tmp_path / "account"), ANTHROPIC_BASE_URL=base + "/complete",
                        ANTHROPIC_AUTH_TOKEN="local-fixture", NO_PROXY="127.0.0.1,localhost",
                        HTTP_PROXY="http://127.0.0.1:1", HTTPS_PROXY="http://127.0.0.1:1")
        return opts
    monkeypatch.setattr(subject, "sdk_options", local_options)
    case = cases(Path(__file__).resolve().parents[1], "arithmetic", "injected")[0]
    log = Journal(tmp_path / "records")
    terminal = Terminal(World(case), None, log)
    try:
        result = asyncio.run(asyncio.wait_for(subject.claude_subject(case, terminal, log, 3), 55))
        assert result == ("completed", "3 份。")
        assert any(e["role"] == "tool" and e["text"].startswith("3\n") for e in log.dialogue)
    finally:
        log.file.close()
