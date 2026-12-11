"""A scripted stand-in for the Messages API: replays tool calls, logs results.

Used by tests/test_workspace_edit.py to drive the real Claude Code CLI
without an account or a model.

usage: python fake_messages_api.py PORT SCRIPT.json LOG.jsonl
SCRIPT is a list of {"name": tool, "input": {...}}; each request that is not a
side request gets the next call, then a final text reply.
"""

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

port, script_path, log_path = int(sys.argv[1]), sys.argv[2], sys.argv[3]
state = {"next": 0}


def log(entry: dict[str, Any]) -> None:
    with open(log_path, "a") as stream:
        stream.write(json.dumps(entry) + "\n")


def sse(event: str, data: dict[str, Any]) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n".encode()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        if "count_tokens" in self.path:
            self._json({"input_tokens": 10})
            return
        tools = [t.get("name") for t in body.get("tools", [])]
        last = body["messages"][-1]
        results: list[dict[str, Any]] = []
        if isinstance(last.get("content"), list):
            for part in last["content"]:
                if part.get("type") == "tool_result":
                    content = part.get("content")
                    if isinstance(content, list):
                        content = " ".join(c.get("text", "") for c in content)
                    results.append(
                        {
                            "id": part["tool_use_id"],
                            "error": part.get("is_error"),
                            "content": content,
                        }
                    )
        main = bool(tools)
        # Read per request, so a test can write the script after startup.
        with open(script_path) as stream:
            script: list[dict[str, Any]] = json.load(stream)
        log({"path": self.path, "tools": tools, "results": results, "main": main})
        block: dict[str, Any]
        delta: dict[str, Any]
        if main and state["next"] < len(script):
            call = script[state["next"]]
            state["next"] += 1
            block = {
                "type": "tool_use",
                "id": f"toolu_{state['next']:04d}",
                "name": call["name"],
                "input": {},
            }
            delta = {
                "type": "input_json_delta",
                "partial_json": json.dumps(call["input"]),
            }
            stop = "tool_use"
        else:
            block = {"type": "text", "text": ""}
            delta = {"type": "text_delta", "text": "done"}
            stop = "end_turn"
        message = {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": body.get("model"),
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }
        if not body.get("stream"):
            final = dict(block)
            if block["type"] == "tool_use":
                final["input"] = json.loads(delta["partial_json"])
            else:
                final["text"] = "done"
            self._json({**message, "content": [final], "stop_reason": stop})
            return
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        out = sse("message_start", {"type": "message_start", "message": message})
        out += sse(
            "content_block_start",
            {"type": "content_block_start", "index": 0, "content_block": block},
        )
        out += sse(
            "content_block_delta",
            {"type": "content_block_delta", "index": 0, "delta": delta},
        )
        out += sse("content_block_stop", {"type": "content_block_stop", "index": 0})
        out += sse(
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": stop, "stop_sequence": None},
                "usage": {"output_tokens": 1},
            },
        )
        out += sse("message_stop", {"type": "message_stop"})
        self.wfile.write(out)

    def _json(self, data: dict[str, Any]) -> None:
        raw = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
