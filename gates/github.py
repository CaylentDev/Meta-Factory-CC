"""The few GitHub REST calls the factory makes, and pushing with a short-lived token."""
import json
import os
import urllib.error
import urllib.request
from base64 import b64encode

from gates.gitio import git
from gates.paths import ROOT

IDENTITIES = json.loads((ROOT / "policy/data/identities.json").read_text())


class ApiError(RuntimeError):
    def __init__(self, status: int, message: str):
        self.status = status
        super().__init__(f"GitHub answered {status}: {message[:300]}")


class Api:
    def __init__(self, token: str, repository: str | None = None, url: str | None = None):
        self.token = token
        self.repository = repository or os.environ["GITHUB_REPOSITORY"]
        self.url = url or os.environ.get("GITHUB_API_URL", "https://api.github.com")

    def call(self, method: str, path: str, body: dict | None = None):
        """``path`` is relative to the repository, or absolute if it starts with a slash."""
        full = path if path.startswith("/") else f"/repos/{self.repository}/{path}"
        request = urllib.request.Request(f"{self.url}{full}", method=method, data=json.dumps(body).encode() if body is not None else None, headers={
            "authorization": f"Bearer {self.token}", "accept": "application/vnd.github+json", "x-github-api-version": "2022-11-28", "user-agent": "factory",
            **({"content-type": "application/json"} if body is not None else {})})
        try:
            with urllib.request.urlopen(request, timeout=60) as answer:
                return json.loads(answer.read() or b"null")
        except urllib.error.HTTPError as exc:
            raise ApiError(exc.code, exc.read().decode(errors="replace")) from None

    def pages(self, path: str) -> list:
        """Every item of a list, however many pages it takes."""
        out, page = [], 1
        while True:
            found = self.call("GET", f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}")
            out += found
            if len(found) < 100:
                return out
            page += 1

    def push(self, repo, sha: str, branch: str):
        """Push one commit to a branch. Never forced. The token goes in the environment, not in a command line."""
        server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
        basic = b64encode(f"x-access-token:{self.token}".encode()).decode()
        git(repo, "push", "--quiet", f"{server}/{self.repository}.git", f"{sha}:refs/heads/{branch}",
            env={"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"http.{server}/.extraheader", "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}"})


def author(app: str) -> tuple[str, str]:
    """(name, email) for an App's commits. GitHub credits a commit by its email, and only this form names the App's own account."""
    who = IDENTITIES["apps"][app]
    return f"factory-{app}[bot]", f"{who['user_id']}+{who['slug']}[bot]@users.noreply.github.com"


def bot(app: str) -> str:
    return IDENTITIES["apps"][app]["slug"] + "[bot]"
