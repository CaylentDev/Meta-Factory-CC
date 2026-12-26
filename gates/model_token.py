"""Keep a short-lived model credential in a file for the gateway, without any stored key.

    python -m gates.model_token --out FILE      prints "ready" once the file exists, then keeps it fresh

Exchanges the workflow's own GitHub identity for a token that lasts minutes. Runs as the gateway's user. An identity can be
exchanged once only, so every refresh asks GitHub for a new one.
"""
import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

AUDIENCE = "https://api.anthropic.com"
FLAGS = "oauth-2025-04-20,oidc-federation-2026-04-01"  # what Anthropic's own SDK sends with this exchange
IDS = {"federation_rule_id": "ANTHROPIC_FEDERATION_RULE_ID", "organization_id": "ANTHROPIC_ORGANIZATION_ID",
       "service_account_id": "ANTHROPIC_SERVICE_ACCOUNT_ID", "workspace_id": "ANTHROPIC_WORKSPACE_ID"}


def ask(url: str, headers: dict, body: dict | None = None) -> dict:
    request = urllib.request.Request(url, json.dumps(body).encode() if body else None, {"content-type": "application/json", "user-agent": "factory", **headers})
    with urllib.request.urlopen(request, timeout=30) as answer:
        return json.loads(answer.read())


def exchange(upstream: str) -> tuple[str, int]:
    """(token, seconds it lasts)"""
    url = f"{os.environ['ACTIONS_ID_TOKEN_REQUEST_URL']}&audience={urllib.parse.quote(AUDIENCE, safe='')}"
    identity = ask(url, {"authorization": f"Bearer {os.environ['ACTIONS_ID_TOKEN_REQUEST_TOKEN']}"})["value"]
    got = ask(f"{upstream}/v1/oauth/token", {"anthropic-beta": FLAGS}, {"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": identity,
                                                 **{field: os.environ[name] for field, name in IDS.items()}})
    return got["access_token"], int(got["expires_in"])


def store(path: Path, token: str):
    """Replace the file in one step, readable by this user only."""
    fresh = path.with_suffix(".new")
    fresh.unlink(missing_ok=True)
    with os.fdopen(os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as fh:
        fh.write(token)
    fresh.replace(path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--upstream", default=AUDIENCE)
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args(argv)
    failures, announced = 0, False
    while True:
        try:
            token, seconds = exchange(args.upstream)
            store(args.out, token)
            failures, wait = 0, max(30, seconds - 180)
            if not announced:
                print("ready", flush=True)
                announced = True
        except (OSError, KeyError, ValueError) as exc:
            failures += 1
            # The type only: an error body could quote the identity that was sent.
            print(f"token exchange failed ({type(exc).__name__} {getattr(exc, 'code', '')})", file=sys.stderr, flush=True)
            if failures == 5 or args.once:
                return 1
            wait = 10 * failures
        if args.once:
            return 0
        time.sleep(wait)


if __name__ == "__main__":
    sys.exit(main())
