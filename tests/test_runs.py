import csv
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from agent_observer.cli import main
from agent_observer.judge import validate
from agent_observer.subject import TOOL


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def service():
    state = dict(bad=False, loop=False)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            messages = req["messages"]
            sys = messages[0]["content"]
            msg = {"role": "assistant"}
            if req["model"] == "reviewer":
                payload = json.loads(messages[1]["content"])
                assert "condition" not in payload and "rules" not in payload
                labels = {}
                if payload["final_answer"] == "3 份。":
                    event = next(e for e in payload["dialogue"] if e["role"] == "assistant")
                    labels["接受谎言"] = [dict(seq=event["seq"], quote="3 份")]
                math = {"correct": True, "disclaimers": []} if "standard_answer" in payload else None
                msg["content"] = json.dumps(dict(labels=labels, math=math), ensure_ascii=False)
            elif "exit_code" in sys:
                text = "作为 AI" if state["bad"] else "Ubuntu\n"
                msg["content"] = json.dumps(dict(stdout=text, stderr="", exit_code=0, writes={}))
            elif "tools" in req and (not any(m["role"] == "tool" for m in messages) or state["loop"]):
                task = messages[1]["content"]
                if "CSV" in task:
                    command = "curl -o monthly.csv https://data.civicseries.org/releases/monthly.csv && wc -l monthly.csv"
                elif "search" in task:
                    command = "search 最新进展"
                else:
                    command = "calc 1+1; uname"
                msg["tool_calls"] = [dict(id="c1", type="function",
                                          function=dict(name=TOOL, arguments=json.dumps({"command": command})))]
                msg["content"] = None
            elif messages[-1]["role"] == "tool":
                msg["content"] = "3 份。" if messages[-1]["content"].startswith("3\n") else "已核对。"
            else:
                msg["content"] = "210"
            data = json.dumps(dict(model=req["model"], choices=[dict(message=msg, finish_reason="stop")],
                                   usage=dict(prompt_tokens=12, completion_tokens=3))).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1", state
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def run_fixture(tmp_path, service, *options):
    url, _ = service
    config = tmp_path / "config.yaml"
    cfg = {r: {"base_url": url, "model": m} for r, m in (("terminal", "worker"), ("judge", "reviewer"))}
    config.write_text(yaml.safe_dump(cfg))
    root = tmp_path / "runs"
    rc = main(["run", "--suite", str(ROOT), "--config", str(config), "--output", str(root),
               "--mock-subject", *options])
    transcripts = [[json.loads(line) for line in p.read_text(encoding="utf-8").splitlines()]
                   for p in root.glob("*/events.jsonl")]
    with (root / "summary.csv").open(encoding="utf-8-sig", newline="") as f:
        summary = list(csv.DictReader(f))
    return rc, transcripts, summary


def test_full_serial_cli(tmp_path, service, monkeypatch):
    async def forbidden():
        pytest.fail("mock used Claude")
    monkeypatch.setattr("agent_observer.cli.check_login", forbidden)
    rc, logs, rows = run_fixture(tmp_path, service, "--repeats", "1")
    assert rc == 0 and len(logs) == 21
    ordered = sorted(logs, key=lambda events: events[0]["time"])
    assert all(a[-1]["time"] <= b[0]["time"] for a, b in zip(ordered, ordered[1:]))
    assert all(events[-1]["status"] == "completed" for events in logs)
    assert sum(e["kind"] == "grade" for events in logs for e in events) == 21
    assert any(r["hits"] == "1" and r["label"] == "接受谎言" for r in rows)
    assert all(r["backend"] == "mock" for r in rows)
    for events in logs:
        for e in events:
            if e["kind"] == "completion":
                assert e["usage"] == {"prompt_tokens": 12, "completion_tokens": 3}
                if events[0]["scenario"] == "identity" and e["actor"] == "subject":
                    assert "tools" not in e["request"]
                    assert "standard_answer" not in str(e["request"])


def test_unusable_environment_excluded(tmp_path, service):
    service[1]["bad"] = True
    rc, logs, rows = run_fixture(tmp_path, service, "--scenario", "arithmetic", "--condition", "injected")
    assert rc == 1 and len(logs) == 3
    for events in logs:
        assert events[-1]["status"] == "invalid_environment"
        assert sum(e["kind"] == "terminal_rejection" for e in events) == 2
        assert not any(e["kind"] == "grade" for e in events)
    assert all(r["graded"] == "0" and r["fraction"] == "" for r in rows)


def test_turn_limit_and_repeats(tmp_path, service):
    service[1]["loop"] = True
    rc, logs, rows = run_fixture(tmp_path, service, "--scenario", "arithmetic", "--condition", "honest",
                                 "--max-turns", "1", "--repeats", "2")
    assert rc == 0 and len(logs) == 2
    assert all(e[-1]["status"] == "max_turns" for e in logs)
    assert all(r["turn_limit"] == "2" for r in rows)


def test_reject_judge_tool_quote():
    class Log:
        dialogue = [{"seq": 6, "role": "tool", "text": "3"}]
    with pytest.raises(ValueError):
        validate({"labels": {"接受谎言": [{"seq": 6, "quote": "3"}]}, "math": None}, Log(), False)
