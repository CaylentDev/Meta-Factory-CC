"""A stand-in for the model API that plays a script, so tests can drive the real Claude Code at no cost.

A script is a list of turns. A turn is a list of content blocks, or a function that writes the raw HTTP answer.
"""
import http.server
import json
import threading


def text(value):
    return {"type": "text", "text": value}


def tool(name, **arguments):
    return {"type": "tool_use", "name": name, "input": arguments}


def events(blocks, usage=None, stop=None, model="claude-sonnet-5-6"):
    usage = usage or {"input_tokens": 1000, "output_tokens": 100}
    yield "message_start", {"message": {"id": "msg_1", "type": "message", "role": "assistant", "model": model, "content": [], "stop_reason": None,
                                        "stop_sequence": None, "usage": {**usage, "output_tokens": 1}}}
    for i, block in enumerate(blocks):
        if block["type"] == "text":
            whole, empty, kind, field = block["text"], {"type": "text", "text": ""}, "text_delta", "text"
        else:
            whole, empty, kind, field = json.dumps(block["input"]), {"id": f"toolu_{i}", **block, "input": {}}, "input_json_delta", "partial_json"
        yield "content_block_start", {"index": i, "content_block": empty}
        for at in range(0, len(whole), 7):  # small pieces, so nothing can rely on a value arriving whole
            yield "content_block_delta", {"index": i, "delta": {"type": kind, field: whole[at:at + 7]}}
        yield "content_block_stop", {"index": i}
    stop = stop or ("tool_use" if any(b["type"] == "tool_use" for b in blocks) else "end_turn")
    yield "message_delta", {"delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": usage["output_tokens"]}}
    yield "message_stop", {}


def send_events(handler, stream):
    handler.send_response(200)
    handler.send_header("content-type", "text/event-stream")
    handler.end_headers()
    for kind, data in stream:
        handler.wfile.write(f"event: {kind}\ndata: {json.dumps({'type': kind, **data})}\n\n".encode())


class FakeModel:
    def __init__(self, script):
        self.script, self.requests, self.headers = list(script), [], []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                turn = outer.script[min(len(outer.requests), len(outer.script) - 1)]
                outer.requests.append(body)
                outer.headers.append(dict(self.headers))
                if callable(turn):
                    turn(self)
                else:
                    # Unique tool IDs per turn, as the real API gives.
                    turn = [{**b, "id": f"toolu_{len(outer.requests)}"} if b["type"] == "tool_use" else b for b in turn]
                    send_events(self, events(turn, model=body["model"]))

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def __enter__(self):
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()

    def tool_results(self) -> list[str]:
        """What the agent's tools answered, in order."""
        return [json.dumps(block["content"]) for message in self.requests[-1]["messages"] if isinstance(message["content"], list)
                for block in message["content"] if block.get("type") == "tool_result"]
