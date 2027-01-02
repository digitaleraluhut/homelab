"""Unit tests of walle-github. Run: python3 host/roles/walle/files/test_walle_github.py"""

import http.server
import importlib.util
import json
import os
import pathlib
import threading
import unittest
import urllib.error
import urllib.request

spec = importlib.util.spec_from_file_location("wg", pathlib.Path(__file__).with_name("walle-github.py"))
wg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wg)

ORG, REPOS = "digitaleraluhut", {"homelab", "homelab-apps"}
ZERO, SHA = "0" * 40, "a" * 40


def pkt(text: bytes) -> bytes:
    return b"%04x" % (len(text) + 4) + text


def receive_pack(*refs: str) -> bytes:
    lines = [pkt(f"{ZERO} {SHA} {refs[0]}".encode() + b"\0report-status side-band-64k\n")]
    lines += [pkt(f"{ZERO} {SHA} {r}\n".encode()) for r in refs[1:]]
    return b"".join(lines) + b"0000PACK...binary..."


def api(method, path, body=None):
    return wg.check_api(method, path, json.dumps(body).encode() if body is not None else b"", ORG, REPOS)


class Api(unittest.TestCase):
    def test_reads_of_the_configured_repositories(self):
        self.assertIsNone(api("GET", "/repos/digitaleraluhut/homelab/pulls?state=open"))
        self.assertIsNone(api("GET", "/repos/digitaleraluhut/homelab-apps/actions/runs/1/logs"))
        self.assertIsNone(api("GET", "/search/issues?q=repo:digitaleraluhut/homelab"))
        for path in ["/repos/digitaleraluhut/walle-secret", "/repos/other/homelab", "/user", "/orgs/digitaleraluhut"]:
            with self.assertRaises(wg.Refused):
                api("GET", path)

    def test_pull_requests_only_from_walle_branches(self):
        self.assertIsNone(api("POST", "/repos/digitaleraluhut/homelab/pulls", {"head": "walle/x", "base": "main"}))
        self.assertIsNone(api("POST", "/repos/digitaleraluhut/homelab/pulls", {"head": "digitaleraluhut:walle/x"}))
        for head in ["main", "feat/x", "xwalle/x", ""]:
            with self.assertRaises(wg.Refused):
                api("POST", "/repos/digitaleraluhut/homelab/pulls", {"head": head})

    def test_comments_issues_and_comment_reviews(self):
        self.assertIsNone(api("POST", "/repos/digitaleraluhut/homelab/issues", {"title": "t"}))
        self.assertIsNone(api("POST", "/repos/digitaleraluhut/homelab/issues/5/comments", {"body": "b"}))
        self.assertIsNone(api("POST", "/repos/digitaleraluhut/homelab/pulls/5/comments", {"body": "b"}))
        self.assertIsNone(api("POST", "/repos/digitaleraluhut/homelab/pulls/5/reviews", {"event": "COMMENT", "body": "b"}))

    def test_no_approval_no_change_request_no_pending_review(self):
        for event in ["APPROVE", "REQUEST_CHANGES", None]:
            with self.assertRaises(wg.Refused):
                api("POST", "/repos/digitaleraluhut/homelab/pulls/5/reviews", {"event": event} if event else {})

    def test_never_merges_or_changes_settings(self):
        refused = [
            ("PUT", "/repos/digitaleraluhut/homelab/pulls/5/merge", {}),
            ("POST", "/repos/digitaleraluhut/homelab/merges", {"base": "main", "head": "walle/x"}),
            ("PATCH", "/repos/digitaleraluhut/homelab", {"default_branch": "walle/x"}),
            ("DELETE", "/repos/digitaleraluhut/homelab/git/refs/heads/main", None),
            ("POST", "/repos/digitaleraluhut/homelab/git/refs", {"ref": "refs/heads/main"}),
            ("PUT", "/repos/digitaleraluhut/homelab/contents/README.md", {"content": ""}),
            ("POST", "/repos/digitaleraluhut/homelab/actions/workflows/x/dispatches", {}),
            ("POST", "/graphql", {"query": "mutation"}),
        ]
        for method, path, body in refused:
            with self.subTest(method=method, path=path), self.assertRaises(wg.Refused):
                api(method, path, body)

    def test_patch_only_title_and_body_of_own_items(self):
        self.assertEqual(api("PATCH", "/repos/digitaleraluhut/homelab/pulls/5", {"title": "t", "body": "b"}),
                         "/repos/digitaleraluhut/homelab/pulls/5")
        for body in [{"state": "closed"}, {"base": "release"}, {"labels": ["x"]}]:
            with self.assertRaises(wg.Refused):
                api("PATCH", "/repos/digitaleraluhut/homelab/issues/5", body)


class Tokens(unittest.TestCase):
    def test_asks_only_for_the_apps_permissions(self):
        # App digitaleraluhut-walle (GET /apps/digitaleraluhut-walle, 2027-01-02): actions read,
        # checks read, contents write, issues write, metadata read, pull_requests write.
        self.assertEqual(wg.PERMISSIONS, {"contents": "write", "pull_requests": "write", "issues": "write",
                                          "checks": "read", "actions": "read"})


class Git(unittest.TestCase):
    def check(self, path, body=b""):
        wg.check_git("POST", path, "", body, ORG, REPOS)

    def test_fetch_of_the_configured_repositories(self):
        wg.check_git("GET", "/digitaleraluhut/homelab.git/info/refs", "service=git-upload-pack", b"", ORG, REPOS)
        self.check("/digitaleraluhut/homelab-apps.git/git-upload-pack", b"0032want ...")
        with self.assertRaises(wg.Refused):
            self.check("/digitaleraluhut/private.git/git-upload-pack")

    def test_reads_the_refs_a_push_updates(self):
        self.assertEqual(wg.pushed_refs(receive_pack("refs/heads/walle/a", "refs/heads/walle/b")),
                         ["refs/heads/walle/a", "refs/heads/walle/b"])

    def test_push_only_to_walle_branches(self):
        self.check("/digitaleraluhut/homelab.git/git-receive-pack", receive_pack("refs/heads/walle/x"))
        for refs in [("refs/heads/main",), ("refs/heads/walle/x", "refs/heads/main"),
                     ("refs/tags/v1",), ("refs/heads/walle",), ("refs/heads/xwalle/x",)]:
            with self.subTest(refs=refs), self.assertRaises(wg.Refused):
                self.check("/digitaleraluhut/homelab.git/git-receive-pack", receive_pack(*refs))

    def test_malformed_push_is_refused(self):
        for body in [b"", b"zzzz", pkt(b"onlyone\n") + b"0000", pkt(f"{ZERO} {SHA} refs/heads/walle/x".encode())]:
            with self.subTest(body=body), self.assertRaises(wg.Refused):
                self.check("/digitaleraluhut/homelab.git/git-receive-pack", body)


class FakeTokens:
    def get(self):
        return "ghs_fake"


class EndToEnd(unittest.TestCase):
    """The proxy against a fake GitHub on this machine; the test's own uid is the allowed user."""

    def setUp(self):
        seen = self.seen = []

        class Fake(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _any(self):
                n = int(self.headers.get("Content-Length") or 0)
                seen.append((self.command, self.path, self.headers.get("Authorization"), self.rfile.read(n)))
                if self.path == "/repos/digitaleraluhut/homelab-apps/pulls/7":
                    data = json.dumps({"node_id": "PR_7", "user": {"login": "someone"},
                                       "head": {"ref": "walle/x", "repo": {"full_name": "digitaleraluhut/homelab-apps"}}}).encode()
                elif self.path == "/graphql":
                    data = b'{"data": {"enablePullRequestAutoMerge": {}}}'
                else:
                    data = b'{"ok": true}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PATCH = _any

        self.fake = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=self.fake.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{self.fake.server_address[1]}"
        self.saved = wg.API, wg.WEB
        wg.API = wg.WEB = base
        self.proxy = wg.make_server(("127.0.0.1", 0), {os.getuid()}, ORG, REPOS, {"homelab-apps"},
                                    FakeTokens(), "digitaleraluhut-walle[bot]")
        threading.Thread(target=self.proxy.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.proxy.server_address[1]}"

    def tearDown(self):
        self.proxy.shutdown()
        self.fake.shutdown()
        wg.API, wg.WEB = self.saved

    def call(self, method, path, body=None, raw=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.url + path, data=data, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_forwards_an_allowed_request_with_the_token(self):
        status, _ = self.call("GET", "/api/repos/digitaleraluhut/homelab/pulls")
        self.assertEqual(status, 200)
        self.assertEqual(self.seen[-1][:3], ("GET", "/repos/digitaleraluhut/homelab/pulls", "token ghs_fake"))

    def test_refuses_without_contacting_github(self):
        status, text = self.call("PUT", "/api/repos/digitaleraluhut/homelab/pulls/5/merge", {})
        self.assertEqual(status, 403)
        self.assertIn(b"not allowed", text)
        self.assertEqual(self.seen, [])

    def test_git_push_gets_basic_auth_and_only_walle_branches(self):
        status, _ = self.call("POST", "/git/digitaleraluhut/homelab.git/git-receive-pack",
                              raw=receive_pack("refs/heads/walle/x"))
        self.assertEqual(status, 200)
        self.assertTrue(self.seen[-1][2].startswith("Basic "))
        status, _ = self.call("POST", "/git/digitaleraluhut/homelab.git/git-receive-pack",
                              raw=receive_pack("refs/heads/main"))
        self.assertEqual(status, 403)

    def test_patch_of_someone_elses_pull_request_is_refused(self):
        status, text = self.call("PATCH", "/api/repos/digitaleraluhut/homelab-apps/pulls/7", {"title": "x"})
        self.assertEqual(status, 403)
        self.assertIn(b"opened by", text)

    def test_automerge_for_its_own_branch_only_in_the_allowed_repository(self):
        status, _ = self.call("POST", "/walle/automerge", {"repo": "homelab-apps", "number": 7})
        self.assertEqual(status, 200)
        self.assertEqual(self.seen[-1][1], "/graphql")
        self.assertIn(b"mergeMethod: SQUASH", self.seen[-1][3])
        status, _ = self.call("POST", "/walle/automerge", {"repo": "homelab", "number": 7})
        self.assertEqual(status, 403)


if __name__ == "__main__":
    unittest.main()
