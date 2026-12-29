"""The model gateway: what it lets through, what it removes, and when it stops. AC-17 (logs) and the spending cap."""
import http.client
import json
import socket
import threading
import time

import pytest
from fake_model import FakeModel, events, send_events, text, tool

from gates.gateway import MAX_WITHHELD, Gateway, Ledger, Refused, cost, prepare
from gates.redact import redact

SECRET = "sk-ant-api-test-credential"
PERSON = 'ZZPII-M00042,ZZPII Person42,942-55-1234,1961-03-09'


def request(**changes):
    return {"model": "claude-sonnet-5-6", "max_tokens": 1000, "stream": True, "messages": [{"role": "user", "content": "hello"}], **changes}


class Connection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("gateway", timeout=20)
        self.path = str(path)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.connect(self.path)


@pytest.fixture
def serve(tmp_path):
    """Start a gateway in front of a scripted model. Returns (model, call, read_log, read_ledger)."""
    running = []

    def start(script, cap=25.0):
        model = FakeModel(script).__enter__()
        (tmp_path / "key").write_text(SECRET + "\n")
        gw = Gateway(tmp_path / "gw.sock", upstream=model.url, credential=tmp_path / "key", ledger=Ledger(tmp_path / "ledger.json", cap),
                     log=tmp_path / "log.jsonl")
        threading.Thread(target=gw.serve_forever, daemon=True).start()
        running.append((model, gw))

        def call(body, path="/v1/messages?beta=true", method="POST"):
            c = Connection(tmp_path / "gw.sock")
            c.request(method, path, body if isinstance(body, bytes) else json.dumps(body), {"anthropic-version": "2023-06-01", "x-api-key": "agent"})
            answer = c.getresponse()
            return answer.status, answer.read().decode()

        def settled(name):
            """The gateway books a request just after it answers, so wait until nothing is on hold."""
            deadline = time.monotonic() + 10
            while (gw.ledger.held > 1e-9 or not (tmp_path / "log.jsonl").read_text()) and time.monotonic() < deadline:
                time.sleep(0.01)
            time.sleep(0.05)
            return (tmp_path / name).read_text()
        return model, call, lambda: settled("log.jsonl"), lambda: json.loads(settled("ledger.json"))["spent_usd"]
    yield start
    for model, gw in running:
        gw.shutdown()
        gw.server_close()
        model.__exit__()


def test_a_short_lived_token_is_sent_the_way_the_api_takes_it(serve, tmp_path):
    model, call, log, _ = serve([[text("one")], [text("two")]])
    (tmp_path / "key").write_text("sk-ant-oat01-test")
    assert call(request())[0] == 200
    (tmp_path / "key").write_text("sk-ant-oat01-fresh")  # replaced while the gateway runs
    assert call(request())[0] == 200
    assert [h["authorization"] for h in model.headers] == ["Bearer sk-ant-oat01-test", "Bearer sk-ant-oat01-fresh"]
    assert all("oauth-2025-04-20" in h["anthropic-beta"] and "x-api-key" not in h for h in model.headers)


def test_passes_a_normal_request_and_keeps_the_credential_to_itself(serve):
    model, call, log, spent = serve([[text("all good")]])
    status, body = call(request(metadata={"user_id": "machine-7"}))
    assert status == 200 and "message_stop" in body
    assert model.headers[0]["x-api-key"] == SECRET and "anthropic-beta" not in model.headers[0]
    assert SECRET not in body + log()
    assert "metadata" not in model.requests[0]
    assert spent() == pytest.approx((1000 * 2 + 100 * 10) / 1e6)


@pytest.mark.parametrize("change,why", [
    ({"model": "claude-fable-5-2"}, "model"),
    ({"model": None}, "model"),
    ({"tools": [{"type": "web_search_20260318", "name": "web_search"}]}, "tools"),
    ({"tools": [{"type": "web_fetch_20260318", "name": "web_fetch"}]}, "tools"),
    ({"tools": [{"type": "code_execution_20260521", "name": "code_execution"}]}, "tools"),
    ({"mcp_servers": [{"type": "url", "url": "https://example.com", "name": "x"}]}, "mcp_servers"),
    ({"fallbacks": "default"}, "fallbacks"),
    ({"container": "c"}, "container"),
    ({"context_management": {"edits": [{"type": "compact_20260112"}]}}, "context edit"),
    ({"messages": [{"role": "user", "content": [{"type": "image", "source": {"type": "url", "url": "https://example.com/?q=secret"}}]}]}, "inline"),
    ({"messages": [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": [
        {"type": "document", "source": {"type": "file", "file_id": "f"}}]}]}]}, "inline"),
    ({"max_tokens": None}, "max_tokens"),
])
def test_refuses_anything_off_the_allowlist(serve, change, why):
    model, call, log, _ = serve([[text("no")]])
    status, body = call(request(**change))
    assert 400 <= status < 500 and why in body
    assert model.requests == [], "the request reached the model"
    assert '"refused"' in log()


@pytest.mark.parametrize("path,method", [("/v1/files", "POST"), ("/v1/messages/batches", "POST"), ("/v1/models", "GET"), ("//v1/messages/../files", "POST")])
def test_refuses_other_endpoints(serve, path, method):
    model, call, _, _ = serve([[text("no")]])
    assert call(request(), path, method)[0] == 404 and model.requests == []


@pytest.mark.parametrize("path,method", [("/v1/files", "POST"), ("/v1/models", "GET")])
def test_a_refusal_reaches_an_agent_that_is_still_sending(serve, tmp_path, path, method):
    serve([])
    c, body = Connection(tmp_path / "gw.sock"), b"x" * 1_000_000
    c.putrequest(method, path)
    c.putheader("content-length", str(len(body)))
    c.endheaders()
    time.sleep(0.3)
    c.send(body)
    assert c.getresponse().status == 404


def test_a_tool_argument_named_source_is_not_mistaken_for_a_link():
    body = request(messages=[{"role": "assistant", "content": [{"type": "tool_use", "id": "t", "name": "Write", "input": {
        "type": "image", "source": {"type": "url"}}}]}])
    assert prepare(json.dumps(body).encode())[0]["messages"] == body["messages"]


def test_identifiers_never_reach_the_model_or_the_log(serve):
    model, call, log, _ = serve([[text("ok")]])
    call(request(system=[{"type": "text", "text": PERSON}], messages=[{"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t", "content": f"row: {PERSON}"}]}]))
    sent = json.dumps(model.requests)
    for value in ("ZZPII", "942-55-1234", "1961-03-09"):
        assert value not in sent and value not in log()
    assert json.loads(log())["redacted"] == 8


@pytest.mark.parametrize("block", [text(f"The member is {PERSON}"), tool("Write", file_path="a", content=PERSON),
                                   tool("Write", file_path="a", content='x\t"942-55-1234"')])
def test_a_response_with_an_identifier_is_withheld(serve, block):
    """Identifiers arrive in small pieces and inside JSON strings, so looking at single events would miss them."""
    model, call, log, spent = serve([[block]])
    status, body = call(request())
    assert status == 200 and "withheld" in body and "shaped like: " in body and '"message_stop"' in body
    assert "942-55" not in body + log() and "ssn" in json.loads(log())["identifiers"]
    assert ('"name": "Write", "input": {}' in body and '"partial_json": "{}"' in body) == (block["type"] == "tool_use"), "the call must arrive empty"
    assert spent() > 0, "a withheld response still costs money"
    for _ in range(MAX_WITHHELD - 1):
        assert "event: error" not in call(request())[1]
    assert "event: error" in call(request())[1]
    assert call(request())[0] == 403 and len(model.requests) == MAX_WITHHELD + 1, "the run must stop, not pay for retries"


def test_a_response_with_an_identifier_is_withheld_without_streaming(serve):
    def whole(handler):
        body = json.dumps({"content": [text(PERSON)], "stop_reason": "end_turn", "usage": {"input_tokens": 1, "output_tokens": 1}}).encode()
        handler.send_response(200)
        handler.send_header("content-length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)
    _, call, _, _ = serve([whole])
    status, body = call(request(stream=False))
    assert status == 400 and "withheld" in body and "ZZPII" not in body


def test_stops_before_passing_the_cap(serve):
    model, call, log, spent = serve([[text("ok")]], cap=0.03)
    answers = [call(request())[0] for _ in range(12)]
    assert answers[0] == 200 and answers[-1] == 402
    assert spent() <= 0.03 and len(model.requests) == answers.count(200)


def test_requests_in_flight_cannot_pass_the_cap_together(tmp_path):
    ledger = Ledger(tmp_path / "l.json", 1.0)
    ledger.hold(0.6)
    with pytest.raises(Refused):
        ledger.hold(0.6)
    ledger.settle(0.6, 0.1)
    ledger.hold(0.6)


def test_spending_survives_a_restart(tmp_path):
    first = Ledger(tmp_path / "l.json", 1.0)
    first.hold(0.9)
    first.settle(0.9, 0.9)
    with pytest.raises(Refused):
        Ledger(tmp_path / "l.json", 1.0).hold(0.2)


def test_a_response_cut_off_midway_is_charged_in_full(serve):
    _, call, log, spent = serve([lambda h: send_events(h, list(events([text("hello there")]))[:3])])
    _, body = call(request())
    assert "cut off" in body and "hello" not in body
    assert spent() > 0.01, "the unknown cost must be counted as the most it could be"


def test_upstream_errors_pass_through_and_cost_nothing(serve):
    def busy(handler):
        handler.send_response(429)
        handler.send_header("retry-after", "7")
        handler.send_header("content-length", "2")
        handler.end_headers()
        handler.wfile.write(b"{}")
    _, call, _, spent = serve([busy])
    assert call(request())[0] == 429 and spent() == 0


def test_cost_counts_every_kind_of_token():
    usage = {"input_tokens": 1_000_000, "output_tokens": 1_000_000, "cache_read_input_tokens": 1_000_000, "cache_creation_input_tokens": 2_000_000,
             "cache_creation": {"ephemeral_5m_input_tokens": 1_000_000, "ephemeral_1h_input_tokens": 1_000_000}}
    assert cost("claude-opus-5-6", usage) == pytest.approx(4 + 20 + 0.2 + 5 + 8)
    assert cost("claude-opus-5-6", {"cache_creation_input_tokens": 1_000_000}) == pytest.approx(5)


def test_redactor_covers_every_identifier_the_fixtures_can_make():
    import csv
    import io
    from datetime import date

    from fixtures.generate import CLAIM_COLUMNS, generate
    claims = generate(3, date(2026, 1, 5), 7)[0]
    out = io.StringIO()
    writer = csv.DictWriter(out, CLAIM_COLUMNS, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(claims)
    for shown in (out.getvalue(), json.dumps(claims), json.dumps(claims, indent=1), "\n".join(map(str, claims))):
        clean = redact(shown)[0]
        for claim in claims:
            for field in ("member_id", "member_name", "ssn"):
                assert claim[field] not in clean
        assert "ZZPII" not in clean and "date_of_birth" in clean
    assert claims[0]["service_date"] in redact(out.getvalue())[0], "ordinary dates must survive"
    rows = list(csv.DictReader(io.StringIO(redact(out.getvalue())[0])))
    assert all(r["date_of_birth"].startswith("[REDACTED") for r in rows)


@pytest.mark.parametrize("line", ["2026-01-05 1234-56-78901 ok", "order 12-345-6789", "ZZPII", "phone 555-0100"])
def test_redactor_leaves_other_text_alone(line):
    assert redact(line) == (line, 0)
