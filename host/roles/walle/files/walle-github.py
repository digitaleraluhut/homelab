#!/usr/bin/env python3
"""GitHub proxy for WALL-E (host role walle): WALL-E acts on GitHub without ever seeing a token.

The service holds the key of the GitHub App digitaleraluhut-walle (systemd credential), mints
short-lived installation tokens limited to the configured repositories and permissions, and
forwards only what WALL-E's stage allows (owner, 2026-12-31):

- reads: GET on the configured repositories' API, and git fetch;
- git push only to branches walle/*; no other ref is created, moved or deleted;
- pull requests from walle/* branches; issues; comments on issues and pull requests; pull request
  reviews only as COMMENT (an approval would count for the repositories' review rulesets); title
  and body of its own issues and pull requests;
- auto-merge (squash) for its own walle/* pull requests in the configured repositories, through
  POST /walle/automerge; never a merge itself.

Everything else is refused. Like walle-kube-bridge it listens on 127.0.0.1 and serves only the
connections owned by the allowed users (/proc/net/tcp).

Paths: /api/<GitHub REST path>, /git/<owner>/<repo>.git/<git smart HTTP path>, /walle/automerge.
Configuration (environment): WALLE_GITHUB_PORT, WALLE_GITHUB_USERS, WALLE_GITHUB_ORG,
WALLE_GITHUB_REPOS, WALLE_GITHUB_AUTOMERGE_REPOS, WALLE_GITHUB_BOT_LOGIN, WALLE_GITHUB_KEY (PEM file),
WALLE_GITHUB_APP_ENV (APP_ID=, INSTALLATION_ID=).
"""
import base64
import calendar
import http.server
import json
import os
import pwd
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

API = os.environ.get("WALLE_GITHUB_API", "https://api.github.com")
WEB = os.environ.get("WALLE_GITHUB_WEB", "https://github.com")
BRANCH_PREFIX = "walle/"
# The App's permissions (owner, 2026-12-31); asking for one the installation lacks fails the
# whole token request (422).
PERMISSIONS = {
    "contents": "write",
    "pull_requests": "write",
    "issues": "write",
    "checks": "read",
    "actions": "read",
}
HOP_BY_HOP = {"connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade",
              "proxy-authorization", "proxy-authenticate", "host", "content-length", "authorization"}


def peer_uid(peer_port: int, local_port: int, proc_net_tcp: str) -> int | None:
    """uid owning the loopback socket peer_port -> local_port, from /proc/net/tcp text."""
    for line in proc_net_tcp.splitlines()[1:]:
        f = line.split()
        if len(f) < 8:
            continue
        local, remote = f[1].split(":"), f[2].split(":")
        if int(local[1], 16) == peer_port and int(remote[1], 16) == local_port:
            return int(f[7])
    return None


class Refused(Exception):
    """A request outside WALL-E's rights; the message goes back to WALL-E."""


# --- policy (pure functions, unit-tested) -------------------------------------------------

def check_api(method: str, path: str, body: bytes, org: str, repos: set[str]) -> str | None:
    """Raise Refused unless WALL-E may send this REST request. path starts with /.

    Returns the API path of the item WALL-E must itself have opened, when that still has to be
    checked (PATCH of an issue or pull request), else None.
    """
    path = path.split("?", 1)[0]
    if method == "GET":
        if re.fullmatch(r"/search/(issues|code|commits)", path):
            return None
        m = re.fullmatch(r"/repos/([^/]+)/([^/]+)(/.*)?", path)
        if m and m.group(1) == org and m.group(2) in repos:
            return None
        raise Refused(f"GET {path}: only the repositories {sorted(repos)} of {org}")
    m = re.fullmatch(r"/repos/([^/]+)/([^/]+)(/.*)", path)
    if not m or m.group(1) != org or m.group(2) not in repos:
        raise Refused(f"{method} {path}: only the repositories {sorted(repos)} of {org}")
    rest = m.group(3)
    data = _json(body)
    if method == "POST" and rest == "/pulls":
        head = str(data.get("head", "")).split(":")[-1]
        if not head.startswith(BRANCH_PREFIX):
            raise Refused(f"pull requests only from branches {BRANCH_PREFIX}*, not {head!r}")
        return None
    if method == "POST" and re.fullmatch(r"/issues|/issues/\d+/comments|/pulls/\d+/comments", rest):
        return None
    if method == "POST" and re.fullmatch(r"/pulls/\d+/reviews", rest):
        if data.get("event") != "COMMENT":
            raise Refused("reviews only with event COMMENT (no approvals, no change requests)")
        return None
    if method == "PATCH" and re.fullmatch(r"/pulls/\d+|/issues/\d+", rest):
        extra = set(data) - {"title", "body"}
        if extra:
            raise Refused(f"PATCH may change only title and body, not {sorted(extra)}")
        return path
    raise Refused(f"{method} {path}: not allowed")


def _json(body: bytes) -> dict:
    if not body:
        return {}
    try:
        data = json.loads(body)
    except ValueError as e:
        raise Refused(f"request body is not JSON: {e}") from None
    if not isinstance(data, dict):
        raise Refused("request body must be a JSON object")
    return data


def pushed_refs(body: bytes) -> list[str]:
    """Ref names a git-receive-pack request updates (pkt-lines before the first flush)."""
    refs, i = [], 0
    while i + 4 <= len(body):
        try:
            size = int(body[i:i + 4], 16)
        except ValueError:
            raise Refused("malformed receive-pack request") from None
        if size == 0:
            return refs
        if size < 4:
            raise Refused("malformed receive-pack request")
        line = body[i + 4:i + size].split(b"\0", 1)[0].strip()
        parts = line.split(b" ")
        if len(parts) != 3:
            raise Refused("malformed receive-pack command")
        refs.append(parts[2].decode())
        i += size
    raise Refused("receive-pack request without a flush packet")


def check_git(method: str, path: str, query: str, body: bytes, org: str, repos: set[str]) -> None:
    m = re.fullmatch(r"/([^/]+)/([^/]+?)(?:\.git)?/(info/refs|git-upload-pack|git-receive-pack)", path)
    if not m or m.group(1) != org or m.group(2) not in repos:
        raise Refused(f"git {path}: only the repositories {sorted(repos)} of {org}")
    if m.group(3) == "git-receive-pack":
        for ref in pushed_refs(body):
            if not ref.startswith(f"refs/heads/{BRANCH_PREFIX}"):
                raise Refused(f"push only to branches {BRANCH_PREFIX}*, not {ref}")


# --- tokens --------------------------------------------------------------------------------

def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class Tokens:
    def __init__(self, app_env: str, key: str, repos: list[str]):
        self.app_env, self.key, self.repos = app_env, key, repos
        self.lock, self.token, self.expires = threading.Lock(), None, 0.0

    def get(self) -> str:
        with self.lock:
            if not self.token or self.expires - time.time() < 600:
                self.token, self.expires = self._mint()
            return self.token

    def _mint(self):
        env = {}
        with open(self.app_env) as f:
            for line in f:
                if "=" in line and not line.lstrip().startswith("#"):
                    k, v = line.strip().split("=", 1)
                    env[k.strip()] = v.strip()
        now = int(time.time())
        header = b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
        payload = b64url(json.dumps({"iat": now - 60, "exp": now + 540, "iss": env["APP_ID"]}).encode())
        signed = f"{header}.{payload}".encode()
        sig = subprocess.run(["openssl", "dgst", "-sha256", "-sign", self.key],
                             input=signed, capture_output=True, check=True).stdout
        req = urllib.request.Request(
            f"{API}/app/installations/{env['INSTALLATION_ID']}/access_tokens",
            data=json.dumps({"repositories": self.repos, "permissions": PERMISSIONS}).encode(),
            method="POST",
            headers={"Accept": "application/vnd.github+json", "User-Agent": "walle-github",
                     "Authorization": f"Bearer {header}.{payload}.{b64url(sig)}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.load(r)
        except urllib.error.HTTPError as e:
            print(f"token request refused: HTTP {e.code} {e.read()[:300].decode(errors='replace')}", flush=True)
            raise
        expires = calendar.timegm(time.strptime(data["expires_at"], "%Y-%m-%dT%H:%M:%SZ"))
        print("token minted", flush=True)
        return data["token"], expires


# --- HTTP ----------------------------------------------------------------------------------

class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "walle-github"

    def log_message(self, fmt, *args):
        pass

    def _body(self) -> bytes:
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            out = bytearray()
            while True:
                size = int(self.rfile.readline().split(b";")[0].strip(), 16)
                if size == 0:
                    while self.rfile.readline() not in (b"\r\n", b"\n", b""):
                        pass
                    return bytes(out)
                out += self.rfile.read(size)
                self.rfile.readline()
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def _reply(self, status: int, text: str):
        data = (text + "\n").encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _allowed_peer(self) -> bool:
        try:
            with open("/proc/net/tcp") as f:
                uid = peer_uid(self.client_address[1], self.server.server_address[1], f.read())
        except OSError:
            uid = None
        if uid not in self.server.uids:
            print(f"REFUSED connection from uid {uid}", flush=True)
            return False
        return True

    def _handle(self):
        if not self._allowed_peer():
            self.close_connection = True
            return
        body = self._body()
        url = urllib.parse.urlsplit(self.path)
        s = self.server
        try:
            if url.path.startswith("/api/"):
                rest = url.path[len("/api"):] + (f"?{url.query}" if url.query else "")
                own = check_api(self.command, rest, body, s.org, s.repos)
                if own and self._github("GET", own)["user"]["login"] != s.bot_login:
                    raise Refused(f"PATCH only on issues and pull requests opened by {s.bot_login}")
                target = f"{API}{rest}"
                auth = f"token {s.tokens.get()}"
            elif url.path.startswith("/git/"):
                check_git(self.command, url.path[len("/git"):], url.query, body, s.org, s.repos)
                target = f"{WEB}{url.path[len('/git'):]}" + (f"?{url.query}" if url.query else "")
                auth = "Basic " + base64.b64encode(f"x-access-token:{s.tokens.get()}".encode()).decode()
            elif url.path == "/walle/automerge" and self.command == "POST":
                self._reply(*self._automerge(_json(body)))
                return
            elif url.path == "/walle/automerge":
                raise Refused("/walle/automerge takes POST {repo, number}")
            else:
                raise Refused(f"{self.command} {url.path}: unknown path (use /api/, /git/, /walle/automerge)")
        except Refused as e:
            print(f"REFUSED {self.command} {url.path}: {e}", flush=True)
            self._reply(403, f"walle-github: {e}")
            return
        except (OSError, KeyError, ValueError, subprocess.CalledProcessError) as e:
            print(f"FAILED {self.command} {url.path}: {type(e).__name__}", flush=True)
            self._reply(502, f"walle-github: upstream or token error ({type(e).__name__})")
            return
        print(f"{self.command} {url.path}", flush=True)
        try:
            self._forward(target, body, auth)
        except OSError as e:
            print(f"FAILED {self.command} {url.path}: {type(e).__name__}", flush=True)
            self._reply(502, f"walle-github: upstream error ({type(e).__name__})")

    def _forward(self, target: str, body: bytes, auth: str):
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP_BY_HOP}
        headers["Authorization"] = auth
        headers.setdefault("User-Agent", "walle-github")
        req = urllib.request.Request(target, data=body if self.command != "GET" else None,
                                     method=self.command, headers=headers)
        try:
            resp = urllib.request.urlopen(req, timeout=300)
        except urllib.error.HTTPError as e:
            resp = e
        with resp:
            data = resp.read()
            self.send_response(resp.status)
            for k, v in resp.headers.items():
                if k.lower() not in HOP_BY_HOP:
                    self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    def _github(self, method: str, path: str, payload: dict | None = None) -> dict:
        req = urllib.request.Request(
            f"{API}{path}", method=method,
            data=json.dumps(payload).encode() if payload is not None else None,
            headers={"Authorization": f"token {self.server.tokens.get()}",
                     "Accept": "application/vnd.github+json", "User-Agent": "walle-github"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)

    def _automerge(self, data: dict):
        s = self.server
        repo, number = str(data.get("repo", "")), data.get("number")
        try:
            if repo not in s.automerge_repos or not isinstance(number, int):
                raise Refused(f"auto-merge only in {sorted(s.automerge_repos)}, with a PR number")
            pr = self._github("GET", f"/repos/{s.org}/{repo}/pulls/{number}")
            if not pr["head"]["ref"].startswith(BRANCH_PREFIX) or pr["head"]["repo"]["full_name"] != f"{s.org}/{repo}":
                raise Refused(f"auto-merge only for pull requests from {BRANCH_PREFIX}* in {s.org}/{repo}")
        except Refused as e:
            print(f"REFUSED automerge {repo}#{number}: {e}", flush=True)
            return 403, f"walle-github: {e}"
        query = ("mutation($id: ID!) { enablePullRequestAutoMerge(input: {pullRequestId: $id, "
                 "mergeMethod: SQUASH}) { pullRequest { number autoMergeRequest { enabledAt } } } }")
        result = self._github("POST", "/graphql", {"query": query, "variables": {"id": pr["node_id"]}})
        print(f"automerge {repo}#{number}: {'errors' if result.get('errors') else 'enabled'}", flush=True)
        return (502 if result.get("errors") else 200), json.dumps(result)

    do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = _handle


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _uid(name: str) -> int:
    return int(name) if name.isdigit() else pwd.getpwnam(name).pw_uid


def make_server(address, uids, org, repos, automerge_repos, tokens, bot_login) -> Server:
    server = Server(address, Handler)
    server.bot_login = bot_login
    server.uids, server.org, server.repos = set(uids), org, set(repos)
    server.automerge_repos, server.tokens = set(automerge_repos), tokens
    return server


def main() -> int:
    env = os.environ
    port = int(env.get("WALLE_GITHUB_PORT", "8898"))
    repos = env.get("WALLE_GITHUB_REPOS", "").split()
    tokens = Tokens(env["WALLE_GITHUB_APP_ENV"], env["WALLE_GITHUB_KEY"], repos)
    server = make_server(("127.0.0.1", port), {_uid(u) for u in env.get("WALLE_GITHUB_USERS", "walle").split()},
                         env.get("WALLE_GITHUB_ORG", "digitaleraluhut"), repos,
                         env.get("WALLE_GITHUB_AUTOMERGE_REPOS", "").split(), tokens,
                         env.get("WALLE_GITHUB_BOT_LOGIN", "digitaleraluhut-walle[bot]"))
    print(f"walle-github on 127.0.0.1:{port} for {sorted(server.uids)}, repos {repos}", flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
