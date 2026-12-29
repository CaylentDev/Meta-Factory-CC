"""The only way an agent reaches a model.

    python -m gates.gateway --socket /run/factory/gw.sock --credential FILE --ledger FILE --log FILE --cap-usd 25

It runs as a different user from the agent and holds the credential. For every request it checks an allowlist of models
and request fields, refuses anything that would make the model provider fetch from the network, removes identifiers,
and stops at the spending cap. The log holds sizes, costs and outcomes, never content.

A response that contains an identifier is withheld whole. Requests were already redacted, so the model made the value up,
as test data for example. The agent gets a note in its place that says why, with the same tools called without arguments:
those calls fail, nothing is written, and the model can do the step again without the value. After a few of these, every
later request is refused, so a run that keeps doing it stops instead of paying for more.
"""
import argparse
import http.client
import json
import os
import queue
import socketserver
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlsplit

from gates.paths import ROOT
from gates.redact import kinds, kinds_json, redact, redact_json

MODELS = json.loads((ROOT / "policy/data/models.json").read_text())["models"]
MAX_BODY = 30_000_000
PING_SECONDS = 10
MAX_WITHHELD = 5
FIELDS = {"model", "messages", "system", "tools", "tool_choice", "max_tokens", "stream", "metadata", "thinking", "output_config",
          "context_management", "stop_sequences", "cache_control"}
INLINE_SOURCES = {"base64", "text", "content"}
DELTAS = {"text_delta": "text", "input_json_delta": "partial_json", "thinking_delta": "thinking"}
TOKEN_FLAG = "oauth-2025-04-20"


class Refused(Exception):
    def __init__(self, status: int, reason: str):
        self.status, self.reason = status, reason
        super().__init__(reason)


def cost(model: str, usage: dict) -> float:
    price = MODELS[model]
    split = usage.get("cache_creation") or {}
    hour = split.get("ephemeral_1h_input_tokens") or 0
    written = max(usage.get("cache_creation_input_tokens") or 0, hour + (split.get("ephemeral_5m_input_tokens") or 0))
    return ((usage.get("input_tokens") or 0) * price["input"] + (usage.get("output_tokens") or 0) * price["output"]
            + (usage.get("cache_read_input_tokens") or 0) * price["cache_read"]
            + hour * price["cache_write_1h"] + (written - hour) * price["cache_write_5m"]) / 1e6


class Ledger:
    """Spending for one factory run, kept in a file so that it adds up across agents and restarts."""

    def __init__(self, path, cap: float):
        self.path, self.cap, self.held, self.lock = Path(path), cap, 0.0, threading.Lock()
        self.spent = float(json.loads(self.path.read_text())["spent_usd"]) if self.path.exists() else 0.0

    def hold(self, amount: float):
        """Set aside the most a request could cost, so that requests in flight cannot pass the cap together."""
        with self.lock:
            if self.spent + self.held + amount > self.cap:
                raise Refused(402, f"model budget: {self.spent:.2f} of {self.cap:.2f} USD spent, and this request could pass the cap")
            self.held += amount

    def settle(self, held: float, actual: float):
        with self.lock:
            self.held -= held
            self.spent += actual
            scratch = self.path.with_suffix(".tmp")
            scratch.write_text(json.dumps({"spent_usd": round(self.spent, 6), "cap_usd": self.cap}))
            os.replace(scratch, self.path)


def _check_content(value):
    """Refuse blocks that point at something the provider would have to fetch."""
    if isinstance(value, list):
        for item in value:
            _check_content(item)
    elif isinstance(value, dict):
        kind = value.get("type")
        if kind == "tool_use":
            return  # the model's own arguments, which nobody fetches
        if kind == "container_upload":
            raise Refused(403, "container uploads are not allowed")
        source = value.get("source")
        if kind in ("image", "document") and (not isinstance(source, dict) or source.get("type") not in INLINE_SOURCES):
            raise Refused(403, "only inline content is allowed")
        for item in value.values():
            _check_content(item)


def prepare(raw: bytes) -> tuple[dict, int]:
    """The request to send on, and how many identifiers were removed. Raises Refused."""
    try:
        body = json.loads(raw)
    except ValueError:
        raise Refused(400, "the request is not JSON") from None
    if not isinstance(body, dict):
        raise Refused(400, "the request is not a JSON object")
    if set(body) - FIELDS:
        raise Refused(403, "request field not allowed: " + ", ".join(sorted(k[:40] for k in set(body) - FIELDS)))
    if not isinstance(body.get("model"), str) or body["model"] not in MODELS:
        raise Refused(403, "model not allowed")
    tools = body.get("tools") or []
    if not isinstance(tools, list) or any(not isinstance(t, dict) or t.get("type", "custom") != "custom" for t in tools):
        raise Refused(403, "tools that run at the provider are not allowed")
    edits = (body.get("context_management") or {}).get("edits") or []
    if any(not str(e.get("type", "")).startswith("clear_") for e in edits):
        raise Refused(403, "context edit not allowed")
    _check_content(body.get("messages"))
    _check_content(body.get("system"))
    body.pop("metadata", None)  # identifies the machine and session, and the model does not need it
    return redact_json(body)


def ceiling(body: dict, size: int) -> float:
    """Roughly the most this request can cost: two bytes per input token, all of it written to the one-hour cache."""
    price, limit = MODELS[body["model"]], body.get("max_tokens")
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 0:
        raise Refused(400, "max_tokens is required")
    return (size / 2 * price["cache_write_1h"] + limit * price["output"]) / 1e6


def leaks(blocks: list[str]) -> list[str]:
    """The kinds of identifier in the model's output. Tool arguments are JSON, so look inside the decoded strings as well."""
    found = set()
    for text in blocks:
        found |= kinds(text)
        try:
            found |= kinds_json(json.loads(text))
        except ValueError:
            pass
    return sorted(found)


def stand_in(tools: list[dict], found: list[str], usage: dict, stop: str | None) -> bytes:
    """The events that replace a withheld response: a note, then each of its tool calls without arguments."""
    note = (f"[factory gateway] This answer was withheld and nothing in it was carried out, because it spelled out a value shaped like: {', '.join(found)}. "
            "Such values may not be written out, not even made-up ones. Do the step again without them: take the values from the fixtures while the code runs.")
    out = []
    for i, start in enumerate([{"type": "text", "text": ""}, *({"type": "tool_use", "id": t["id"], "name": t["name"], "input": {}} for t in tools)]):
        delta = {"type": "input_json_delta", "partial_json": "{}"} if i else {"type": "text_delta", "text": note}
        out += [{"type": "content_block_start", "index": i, "content_block": start}, {"type": "content_block_delta", "index": i, "delta": delta},
                {"type": "content_block_stop", "index": i}]
    out += [{"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": usage.get("output_tokens") or 0}},
            {"type": "message_stop"}]
    return "".join(f"event: {data['type']}\ndata: {json.dumps(data)}\n\n" for data in out).encode()


def read_events(stream, out: queue.Queue):
    """Put each server-sent event on the queue as (raw bytes, data), then None."""
    try:
        lines = []
        for line in stream:
            lines.append(line)
            if not line.strip():
                data = b"".join(l[5:].strip() for l in lines if l.startswith(b"data:"))
                out.put((b"".join(lines), json.loads(data) if data else {}))
                lines = []
    except (OSError, ValueError, http.client.HTTPException):
        pass
    out.put(None)


class Gateway(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, path, *, upstream: str, credential, ledger: Ledger, log):
        self.upstream, self.credential, self.ledger = urlsplit(upstream), Path(credential), ledger
        self.withheld, self.leaked = 0, False
        self.log_file, self.log_lock = open(log, "a", encoding="utf-8"), threading.Lock()
        super().__init__(str(path), Handler)
        os.chmod(path, 0o666)  # the agent's user connects; the credential stays on this side

    def log(self, **entry):
        with self.log_lock:
            self.log_file.write(json.dumps({"at": round(time.time(), 3), **entry}) + "\n")
            self.log_file.flush()

    def connect(self):
        kind = http.client.HTTPSConnection if self.upstream.scheme == "https" else http.client.HTTPConnection
        return kind(self.upstream.netloc, timeout=600)

    def auth(self) -> dict:
        """The file is read each time, so that a short-lived token can be replaced while we run."""
        secret = self.credential.read_text().strip()
        return {"x-api-key": secret} if secret.startswith("sk-ant-api") else {"authorization": f"Bearer {secret}"}


class Handler(BaseHTTPRequestHandler):
    server: Gateway
    body_read = False

    def log_message(self, *args):
        pass  # paths and peers are not worth logging, and content never is

    def address_string(self):
        return "agent"

    def reply(self, status: int, body: bytes, kind="application/json", extra=()):
        self.send_response(status)
        self.send_header("content-type", kind)
        self.send_header("content-length", str(len(body)))
        for name, value in extra:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def refuse(self, status: int, reason: str):
        # Closing while the agent is still sending would show it a broken connection, which it retries, instead of the refusal.
        size = self.headers.get("content-length", "")
        left = min(int(size), 2 * MAX_BODY) if size.isdigit() and not self.body_read else 0
        while left and (chunk := self.rfile.read(min(left, 65536))):
            left -= len(chunk)
        self.server.log(outcome="refused", status=status, reason=reason)
        self.reply(status, json.dumps({"type": "error", "error": {"type": "invalid_request_error", "message": f"factory gateway: {reason}"}}).encode(),
                   extra=[("x-should-retry", "false")])

    def do_GET(self):
        self.refuse(404, "path not allowed")

    def do_HEAD(self):  # Claude Code checks that the address answers
        self.send_response(200)
        self.end_headers()

    def do_POST(self):
        try:
            if urlsplit(self.path).path != "/v1/messages":
                raise Refused(404, "path not allowed")
            if self.server.leaked:
                raise Refused(403, "too many responses contained an identifier, so this run is over")
            size = self.headers.get("content-length", "")
            if not size.isdigit() or int(size) > MAX_BODY:
                raise Refused(413, "request size missing or too large")
            raw, self.body_read = self.rfile.read(int(size)), True
            body, removed = prepare(raw)
            payload = json.dumps(body, ensure_ascii=False).encode()
            held = ceiling(body, len(payload))
            self.server.ledger.hold(held)
        except Refused as no:
            return self.refuse(no.status, no.reason)
        # Until the real cost is known, assume the worst. A crash below must not make spending look smaller.
        entry = {"model": body["model"], "redacted": removed, "outcome": "upstream_error", "usd": held}
        started = time.monotonic()
        try:
            self.forward(body, payload, entry)
        except (OSError, http.client.HTTPException) as exc:
            entry["error"] = type(exc).__name__
        finally:
            self.server.ledger.settle(held, entry["usd"])
            self.server.log(**{**entry, "usd": round(entry["usd"], 6)}, seconds=round(time.monotonic() - started, 2))

    def forward(self, body, payload, entry):
        headers = {"content-type": "application/json", **self.server.auth()}
        for name in ("anthropic-version", "anthropic-beta"):
            if self.headers.get(name):
                headers[name] = self.headers[name]
        if "authorization" in headers:
            # The API takes a short-lived token only with this flag. The agent does not know which credential is used.
            flags = [f.strip() for f in headers.get("anthropic-beta", "").split(",") if f.strip()]
            headers["anthropic-beta"] = ",".join(dict.fromkeys([*flags, TOKEN_FLAG]))
        connection = self.server.connect()
        try:
            try:
                connection.request("POST", self.path, payload, headers)
                answer = connection.getresponse()
            except OSError:
                self.reply(502, b'{"type":"error","error":{"type":"api_error","message":"factory gateway: model unreachable"}}')
                raise
            entry["status"] = answer.status
            if answer.status != 200:
                entry["usd"] = 0.0
                text = redact(answer.read().decode("utf-8", errors="replace"))[0].encode()
                keep = [(n, answer.headers[n]) for n in ("retry-after", "x-should-retry") if answer.headers[n]]
                self.reply(answer.status, text, extra=keep)
            elif body.get("stream"):
                self.stream(answer, body["model"], entry)
            else:
                self.whole(answer, body["model"], entry)
        finally:
            connection.close()

    def whole(self, answer, model, entry):
        raw = answer.read()
        message = json.loads(raw)
        self.account(model, message.get("usage") or {}, entry)
        if redact_json(message.get("content"))[1]:
            entry["outcome"], self.server.leaked = "withheld", True
            return self.refuse(400, "the response contained an identifier and was withheld")
        entry["outcome"] = message.get("stop_reason") or "unknown"
        self.reply(200, raw)

    def account(self, model, usage, entry):
        entry["usd"] = cost(model, usage)
        entry["tokens"] = {k: usage.get(k) or 0 for k in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")}

    def stream(self, answer, model, entry):
        """Hold the response back until all of it has been checked. Pings keep the client waiting meanwhile."""
        events: queue.Queue = queue.Queue()
        threading.Thread(target=read_events, args=(answer, events), daemon=True).start()
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        waiting, blocks, tools, usage, finished, stop = [], {}, [], {}, False, None
        while True:
            try:
                item = events.get(timeout=PING_SECONDS)
            except queue.Empty:
                self.wfile.write(b'event: ping\ndata: {"type": "ping"}\n\n')
                continue
            if item is None:
                break
            raw, data = item
            kind = data.get("type")
            if kind == "message_start":
                usage.update(data["message"].get("usage") or {})
                self.wfile.write(raw)  # carries an ID and token counts, no content
                continue
            waiting.append(raw)
            if kind == "content_block_start":
                blocks[data["index"]] = [json.dumps(data.get("content_block"), ensure_ascii=False)]
                blocks[data["index"], "delta"] = []
                if (data.get("content_block") or {}).get("type") == "tool_use":
                    tools.append(data["content_block"])
            elif kind == "content_block_delta" and data["delta"].get("type") in DELTAS:
                blocks[data["index"], "delta"].append(data["delta"][DELTAS[data["delta"]["type"]]])
            elif kind == "message_delta":
                usage.update({k: v for k, v in (data.get("usage") or {}).items() if v is not None})
                stop = data["delta"].get("stop_reason")
            elif kind == "message_stop":
                finished = True
        if finished:
            self.account(model, usage, entry)
        found = leaks(["".join(parts) for parts in blocks.values()])
        if found:
            entry["outcome"], entry["identifiers"] = "withheld", found
            self.server.withheld += 1
            if finished and self.server.withheld <= MAX_WITHHELD:
                self.wfile.write(stand_in(tools, found, usage, stop))
                return
            self.server.leaked = True
            problem = "the response contained an identifier and was withheld"
        elif not finished:
            entry["outcome"] = "cut_off"
            problem = "the response was cut off"
        else:
            entry["outcome"] = stop or "unknown"
            self.wfile.write(b"".join(waiting))
            return
        error = {"type": "error", "error": {"type": "invalid_request_error", "message": f"factory gateway: {problem}"}}
        self.wfile.write(f"event: error\ndata: {json.dumps(error)}\n\n".encode())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--socket", required=True)
    ap.add_argument("--credential", required=True, help="file holding an API key or a short-lived token")
    ap.add_argument("--ledger", required=True)
    ap.add_argument("--log", required=True)
    ap.add_argument("--cap-usd", type=float, required=True)
    ap.add_argument("--upstream", default="https://api.anthropic.com")
    args = ap.parse_args(argv)
    with Gateway(args.socket, upstream=args.upstream, credential=args.credential, ledger=Ledger(args.ledger, args.cap_usd), log=args.log) as gw:
        print("ready", flush=True)
        gw.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
