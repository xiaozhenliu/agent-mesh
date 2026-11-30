import http.client, http.server, json, os, subprocess, sys, tempfile, threading, time, unittest
from unittest import mock
from pathlib import Path

from tests.helpers.paths import ROOT
from tests.relay.support import rr, CFG, FakeResp, RunOK, RunOut, Crash, DoorbellFixture, REAL_WEBHOOK_OPEN


SECRET_URL = "https://hooks.example.test/v1/routine/secret-path-123"
SECRET_KEY = "test-webhook-key-456"


def scratch(case):
    d = tempfile.TemporaryDirectory()
    case.addCleanup(d.cleanup)
    return Path(d.name)


class LocalFailures(DoorbellFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.r.c.update(WEBHOOK_URL=SECRET_URL, WEBHOOK_KEY=SECRET_KEY)
        self.r.s.spool = [self.m("pending")]
        self.mark = scratch(self) / "os.py"
        self.mark.write_text("")
        patcher = mock.patch.object(rr, "STDLIB_MARK", str(self.mark))
        patcher.start()
        self.addCleanup(patcher.stop)

    def fail_with(self, error):
        def post(req, timeout=None):
            self.posts.append(req.data.decode())
            raise error
        rr.webhook_open = post

    def answer(self, status):
        def post(req, timeout=None):
            self.posts.append(req.data.decode())
            response = FakeResp()
            response.status = status
            return response
        rr.webhook_open = post

    def test_no_http_response_does_not_use_up_the_hourly_wakes(self):
        for error in (LookupError("unknown encoding: idna"), rr.urllib.error.URLError(OSError(61, "refused")),
                      ImportError("No module named 'encodings.idna'")):
            with self.subTest(error=type(error).__name__):
                self.setUp()
                self.fail_with(error)
                with self.assertLogs("agent-relay", "INFO") as lg:
                    self.r.flush()
                self.assertEqual(self.r.s.wakes, [])
                self.assertEqual(rr.State().wakes, [])
                self.assertEqual([m["id"] for m in self.r.s.spool], ["m1"])
                self.assertTrue(any(f"code=error {type(error).__name__} " in l for l in lg.output))
                self.assertTrue(any("got no HTTP response" in l and "not counted" in l for l in lg.output))

    def test_reason_names_only_the_error_kind(self):
        proxy = "http:/proxy-user:proxy-pass-321@proxy.example.test:8080"
        cases = [(ValueError(f"proxy URL with no authority: {proxy} {SECRET_URL} {SECRET_KEY}"), "(ValueError)"),
                 (rr.urllib.error.URLError(f"unknown url type: {SECRET_URL}"), "(URLError)"),
                 (rr.urllib.error.URLError(ConnectionRefusedError(61, f"refused {SECRET_URL}")),
                  "(ConnectionRefusedError errno 61)"),
                 (LookupError("unknown encoding: idna"), "(LookupError unknown encoding idna)"),
                 (LookupError(f"unknown encoding: {SECRET_KEY}/x"), "(LookupError)"),
                 (ImportError(f"No module named x at {SECRET_URL}", name="encodings.idna"),
                  "(ImportError encodings.idna)")]
        for error, shown in cases:
            with self.subTest(shown):
                self.setUp()
                self.fail_with(error)
                with self.assertLogs("agent-relay", "INFO") as lg:
                    self.r.flush()
                text = "\n".join(lg.output)
                self.assertIn(f"got no HTTP response {shown};", text)
                for secret in (SECRET_URL, "hooks.example.test", SECRET_KEY, "proxy-pass", "proxy.example.test"):
                    self.assertNotIn(secret, text)

    def test_local_failures_back_off_and_double(self):
        self.fail_with(LookupError("unknown encoding: idna"))
        now = [1_000_000.0]
        with mock.patch.object(rr.time, "time", lambda: now[0]), self.assertLogs("agent-relay", "INFO"):
            delays = []
            for _ in range(6):
                self.r.flush()
                delays.append(round(self.r.local_until - now[0]))
                self.assertFalse(self.r.can_wake()[0])
                self.assertGreaterEqual(self.r.flush(), delays[-1] - 1)
                now[0] = self.r.local_until
        self.assertEqual(delays, [20, 40, 80, 160, 300, 300])
        self.assertEqual(len(self.posts), 6)
        self.assertEqual(self.r.s.wakes, [])

    def test_an_http_answer_counts_and_ends_the_back_off(self):
        self.fail_with(LookupError("unknown encoding: idna"))
        with self.assertLogs("agent-relay", "INFO"):
            self.r.flush()
        self.r.local_until = 0.0
        self.answer(503)
        with self.assertLogs("agent-relay", "INFO"):
            self.r.flush()
        self.assertEqual(len(self.r.s.wakes), 1)
        self.assertEqual((self.r.local_fails, self.r.local_until), (0, 0.0))
        self.r.s.wakes = []
        self.answer(200)
        with self.assertLogs("agent-relay", "INFO"):
            self.assertEqual(self.r.flush(), 600)
        self.assertEqual(len(self.r.s.wakes), 1)

    def test_errors_after_the_request_went_out_still_count(self):
        for error in (TimeoutError("timed out"), http.client.RemoteDisconnected("closed"),
                      ConnectionResetError(54, "reset")):
            with self.subTest(error=type(error).__name__):
                self.setUp()
                self.fail_with(error)
                with self.assertLogs("agent-relay", "INFO") as lg:
                    self.r.flush()
                self.assertEqual(len(self.r.s.wakes), 1)
                self.assertEqual(self.r.local_until, 0.0)
                self.assertFalse(any("got no HTTP response" in l for l in lg.output))

    def test_twenty_local_failures_leave_the_next_doorbell_free_to_ring(self):
        self.fail_with(LookupError("unknown encoding: idna"))
        with self.assertLogs("agent-relay", "INFO"):
            for _ in range(20):
                self.r.local_until = 0.0
                self.r.flush()
        self.assertEqual(rr.State().wakes, [])
        restarted = rr.Relay(dict(self.r.c))
        self.assertEqual(restarted.can_wake(), (True, 0))

    def test_removed_python_exits_after_saving_state(self):
        self.fail_with(LookupError("unknown encoding: idna"))
        self.mark.unlink()
        with self.assertLogs("agent-relay", "INFO") as lg, self.assertRaises(SystemExit) as stop:
            self.r.flush()
        self.assertEqual(stop.exception.code, rr.EXIT_PYTHON_GONE)
        self.assertTrue(any("was removed" in l and str(self.mark) in l for l in lg.output))
        saved = rr.State()
        self.assertEqual([m["id"] for m in saved.spool], ["m1"])
        self.assertEqual(saved.wakes, [])

    def test_a_present_python_keeps_running_after_a_local_failure(self):
        self.fail_with(rr.urllib.error.URLError(OSError(8, "nodename nor servname provided")))
        with self.assertLogs("agent-relay", "INFO"):
            self.assertEqual(self.r.flush(), 5)

    def test_an_http_failure_does_not_look_for_the_python(self):
        self.mark.unlink()
        self.answer(500)
        with self.assertLogs("agent-relay", "INFO"):
            self.assertEqual(self.r.flush(), 5)

    def test_a_redirect_with_a_bad_location_still_counts_as_an_http_answer(self):
        for location in ("http://[::1", "ftp://elsewhere.example.test/x", ""):
            with self.subTest(location=location):
                self.setUp()
                class Hook(http.server.BaseHTTPRequestHandler):
                    def do_POST(self):
                        self.rfile.read(int(self.headers.get("Content-Length") or 0))
                        self.send_response(302)
                        if location:
                            self.send_header("Location", location)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                    def log_message(self, *a):
                        pass
                srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Hook)
                threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
                self.addCleanup(srv.server_close)
                self.addCleanup(srv.shutdown)
                self.r.c["WEBHOOK_URL"] = f"http://127.0.0.1:{srv.server_port}/hook"
                loopback = {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
                with mock.patch.dict(os.environ, loopback), mock.patch.object(rr, "webhook_open", REAL_WEBHOOK_OPEN), \
                        self.assertLogs("agent-relay", "INFO") as lg:
                    self.assertEqual(self.r.flush(), 5)
                self.assertTrue(any("code=302 " in l for l in lg.output), lg.output)
                self.assertEqual(len(self.r.s.wakes), 1)
                self.assertEqual(self.r.local_until, 0.0)

    def test_unknown_stdlib_never_counts_as_removed(self):
        with mock.patch.object(rr, "STDLIB_MARK", None):
            self.assertFalse(rr.python_gone())


class RunLoop(unittest.TestCase):
    def setUp(self):
        from tests.relay.support import clean_state
        clean_state()
        self.r = rr.Relay(dict(CFG))
        self.handled = []
        self.r.handle = self.handled.append
        self.r.reconcile = lambda: None
        self.r.check_pending = lambda: None
        self.r.flush = lambda: 600
        self.r.next_wait = lambda _: 300
        self.mark = scratch(self) / "os.py"
        self.mark.write_text("")
        patcher = mock.patch.object(rr, "STDLIB_MARK", str(self.mark))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_batch_listen_returned_after_the_python_was_removed_is_handled_before_exiting(self):
        mail = ('<reason-message id="m9" from="demo/alice" agent="claude-code">\nhello\n</reason-message>\n\n'
                "From alice's agent. Reply if useful: reason-network send demo/alice --from demo/bot \"<reply>\"\n")
        outs = [RunOut(0, "No messages. You are demo/bot.\n"), "remove", RunOut(0, mail)]
        def rn(*a, **k):
            if a[0] != "listen":
                return RunOK()
            out = outs.pop(0)
            if out == "remove":
                self.mark.unlink()
                out = outs.pop(0)
            return out
        self.r.rn = rn
        with self.assertLogs("agent-relay", "INFO") as lg, self.assertRaises(SystemExit) as stop:
            self.r.run()
        self.assertEqual(stop.exception.code, rr.EXIT_PYTHON_GONE)
        self.assertEqual([[m["id"] for m in batch] for batch in self.handled], [[], ["m9"]])
        self.assertEqual(outs, [])
        self.assertTrue(any("exiting so launchd starts the relay again" in l for l in lg.output))

    def test_marker_names_the_standard_library(self):
        outs = [RunOut(0, "No messages. You are demo/bot.\n")]
        def rn(*a, **k):
            if a[0] != "listen":
                return RunOK()
            if not outs:
                raise Crash()
            return outs.pop(0)
        self.r.rn = rn
        with self.assertRaises(Crash):
            self.r.run()
        self.assertEqual(json.loads(rr.REGISTERED.read_text())["stdlib"], str(self.mark))

    def test_the_real_mark_is_this_interpreters_os_module(self):
        code = "import os, agent_relay; print(agent_relay.STDLIB_MARK == os.path.realpath(os.__file__))"
        env = dict(os.environ, AGENT_RELAY_STATE=str(scratch(self)), PYTHONPATH=str(ROOT))
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30, env=env)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "True"), r.stderr)


class PythonGoneCommand(unittest.TestCase):
    def run_cmd(self, *args):
        return subprocess.run([sys.executable, str(ROOT / "scripts/relay_names.py"), "python-gone", *args],
                              capture_output=True, text=True, timeout=30)

    def marker(self, **fields):
        path = scratch(self) / f"registered-{len(fields)}-{time.monotonic_ns()}"
        path.write_text(json.dumps({"name": "demo/bot", "pid": 4242, "at": int(time.time()), **fields}))
        return path

    def test_removed_stdlib_of_the_running_relay_is_reported(self):
        gone = str(scratch(self) / "lib/python3.14/os.py")
        r = self.run_cmd(str(self.marker(stdlib=gone)), "4242")
        self.assertEqual((r.returncode, r.stdout.strip()), (1, gone))

    def test_everything_else_is_not_reported(self):
        present = scratch(self) / "os.py"
        present.write_text("")
        gone = str(scratch(self) / "gone-os.py")
        cases = {"present": (self.marker(stdlib=str(present)), "4242"),
                 "other pid": (self.marker(stdlib=gone), "4243"),
                 "older relay": (self.marker(), "4242"),
                 "relative": (self.marker(stdlib="lib/os.py"), "4242"),
                 "no marker": (scratch(self) / "registered", "4242")}
        damaged = scratch(self) / "registered"
        damaged.write_text("{not json")
        cases["damaged"] = (damaged, "4242")
        for name, (path, pid) in cases.items():
            with self.subTest(name):
                r = self.run_cmd(str(path), pid)
                self.assertEqual((r.returncode, r.stdout), (0, ""))
