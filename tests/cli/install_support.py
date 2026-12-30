import base64
import hashlib
import importlib.util
import io
import json
import os
import pty
import select
import shutil
import signal
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path
from render_prompt import CLOUD_FILES, ROOT
from tests.cli.snapshots import claim, reusable


def own_group_with_default_signals():
    os.setpgrp()
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    signal.signal(signal.SIGQUIT, signal.SIG_DFL)


BASE_PYTHON = os.path.realpath(getattr(sys, "_base_executable", None) or sys.executable)

LOCKED = r'''set -euo pipefail
. "$AGENT_MESH_ROOT/scripts/msg.sh"
. "$AGENT_MESH_ROOT/scripts/lock.sh"
mesh_lock_take python3 >/dev/null || exit 1
"$@"
'''


def run_locked(env, *command, root=ROOT, timeout=60):
    return subprocess.run(["/bin/bash", "-c", LOCKED, "locked", *map(str, command)],
                          env=dict(env, AGENT_MESH_ROOT=str(root)), capture_output=True, text=True, timeout=timeout)


def fake_python(path, target=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\nexec "{target or BASE_PYTHON}" "$@"\n')
    path.chmod(0o755)
    return path


RESHAPE_BOT_LINES = '''

_reshape = {spec!r}
_bot_lines_as_produced = bot_lines


def bot_lines(*args):
    for line in _bot_lines_as_produced(*args):
        w = line.split()
        how = _reshape.get(w[1], _reshape.get("*"))
        if how is None:
            yield line
            continue
        head, pairs = w[:2], [w[i:i + 2] for i in range(2, len(w), 2)]
        mode, _, arg = how.partition(" ")
        if mode == "reorder":
            pairs = pairs[::-1]
            pairs.insert(len(pairs) // 2, ["future", "value"])
            pairs.insert(1, ["*", "value"])
        elif mode == "drop":
            pairs = [p for p in pairs if p[0] != arg]
        elif mode == "repeat":
            pairs += [p for p in pairs if p[0] == arg]
        elif mode == "set":
            key, value = arg.split()
            pairs = [[k, value if k == key else v] for k, v in pairs]
        elif mode == "hide":
            continue
        tail = ["future"] if mode == "dangling" else []
        yield " ".join(head + [x for p in pairs for x in p] + tail)
'''


def reshape_bot_lines(repo, spec):
    """Rewrite the Bot lines that deploy_state.py status prints in a test checkout; spec maps a Bot name or "*" to
    reorder, dangling, hide, drop KEY, repeat KEY or set KEY VALUE."""
    path = Path(repo) / "scripts/deploy_state.py"
    text = path.read_text()
    marker = '\n\nif __name__ == "__main__":'
    assert text.count(marker) == 1
    start = text.find("\n\n_reshape = ")
    if start != -1:
        text = text[:start] + text[text.index(marker):]
    if spec:
        text = text.replace(marker, RESHAPE_BOT_LINES.format(spec=spec).rstrip("\n") + marker)
    path.write_text(text)


def rn_engine():
    spec = importlib.util.spec_from_file_location("rn_engine", ROOT / "box/rn-engine.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TtyFeeder:
    """Types the answers into a pty while the script runs and drains the echo, so a long input never blocks."""

    def __init__(self, master, data):
        self.master, self.data, self.done = master, data, threading.Event()
        os.set_blocking(master, False)
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        while not self.done.is_set():
            readable, writable, _ = select.select([self.master], [self.master] if self.data else [], [], 0.05)
            try:
                if readable:
                    os.read(self.master, 4096)
                if writable and self.data:
                    self.data = self.data[os.write(self.master, self.data[:256]):]
            except BlockingIOError:
                continue
            except OSError:
                return

    def stop(self):
        self.done.set()
        self.thread.join(timeout=5)


class InstallHarness:
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = claim(self)
        self.home = self.base / "custom homes" / "Alex's & Team"
        self.home.mkdir(parents=True)
        self.bin = self.base / "tools"
        self.bin.mkdir()
        for name in ("dirname", "sed", "head", "awk", "tar", "shasum", "openssl", "mkdir",
                     "chmod", "cp", "date", "grep", "cat", "install", "sleep", "tail", "wc", "mktemp", "rm", "mv",
                     "cmp", "ps", "gzip"):
            found = shutil.which(name)
            if found:
                (self.bin / name).symlink_to(found)
        (self.bin / "python3").symlink_to(sys.executable)
        real_ps = shutil.which("ps")
        if real_ps:
            self.tool("ps", 'if [ -n "$MOCK_PS" ] && [ "$*" = "-axo pid=,ppid=,command=" ]; then cat "$MOCK_PS"; exit 0; fi\n'
                      f'exec "{real_ps}" "$@"')
        self.env = {"PATH": str(self.bin), "HOME": str(self.home),
                    "MOCK_OS": "Darwin", "MOCK_ARCH": "arm64", "MOCK_VERSION": "0.12.17", "AGENT_MESH_REGISTER_WAIT": "2",
                    "CALL_LOG": str(self.base / "calls"),
                    "AGENT_MESH_PYTHON_CANDIDATES": BASE_PYTHON}
        self.tool("uname", 'if [ "$1" = -s ]; then echo "$MOCK_OS"; else echo "$MOCK_ARCH"; fi')
        self.tool("id", "echo 501")
        self.tool("launchctl", 'echo "launchctl $*" >> "$CALL_LOG"; exit 0')
        self.tool("plutil", "exit 0")
        self.tool("curl", 'echo "curl $*" >> "$CALL_LOG"; case "$*" in *https://aps1-1*|*.compute.reasonmachines.com/*) printf 200 ;; *) exit 73 ;; esac')
        self.git = self.base / "git"
        self.git.mkdir()
        (self.git / "release-commit").write_text("a" * 40 + "\n")
        self.env.update(GIT_STATE=str(self.git), RELEASE_ROOT=str(ROOT))
        self.env["RELEASE_GIT_STUB"] = str(self.tool("release-git", RELEASE_GIT))
        self.tool("git", RELEASE_GIT)

    def tool(self, name, body, path=None):
        path = path or self.bin / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_symlink() or path.exists():
            path.unlink()
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o755)
        return path

    def engine(self):
        path = self.home / ".local/bin/reason-network"
        self.who = self.base / "who"
        self.who.mkdir(exist_ok=True)
        (self.who / "all.json").write_text(json.dumps(EMPTY_DIRECTORY))
        (self.who / "bot.py").write_text(BOT)
        self.env["MOCK_WHO"] = str(self.who)
        self.tool("reason-network", '[ "$1" = --version ] || echo "rn $*" >> "$CALL_LOG"\n'
                                    '[ ! -e /dev/fd/9 ] || echo "rn $*" >> "$MOCK_WHO/fd9"\n'
                                    'case "$1" in --version) echo "reason-network $MOCK_VERSION" ;; '
                                    'invite) echo "For a cloud agent of yours send it: fake-invite" ;; '
                                    'who) [ ! -f "$MOCK_WHO/fail" ] || exit 1; '
                                    'if [ "$*" = "who --all --json" ]; then cat "$MOCK_WHO/all.json"; '
                                    'elif [ -f "$MOCK_WHO/text" ]; then cat "$MOCK_WHO/text"; fi ;; '
                                    'team) if [ "$2" = --json ]; then [ ! -f "$MOCK_WHO/team.json" ] || cat "$MOCK_WHO/team.json"; '
                                    'elif [ -f "$MOCK_WHO/team" ]; then cat "$MOCK_WHO/team"; fi ;; '
                                    'send) [ "$3" != - ] || exec python3 "$MOCK_WHO/bot.py" "$2" ;; '
                                    '*) exit 0 ;; esac', path)
        cfg = self.home / ".reason/network/config.toml"
        cfg.parent.mkdir(parents=True)
        cfg.write_text('auto_update = false\nlan = false\nperson = "demo"\n')
        return path

    def run_script(self, script="install.sh", *args, root=ROOT, timeout=60):
        return subprocess.run(["/bin/bash", str(root / script), *args], env=self.env,
                              input="", capture_output=True, text=True, timeout=timeout)

    def calls(self):
        path = self.base / "calls"
        return path.read_text() if path.exists() else ""

    def configured(self, relay=None):
        """An installed engine plus a configured relay: env with a webhook, and the current key."""
        self.engine()
        conf = self.home / ".config/agent-relay"
        conf.mkdir(parents=True)
        (conf / "env").write_text(f"RN_BIN={self.home}/.local/bin/reason-network\nPERSON=demo\n"
                                  "WEBHOOK_URL=https://example.invalid/hook\nWEBHOOK_KEY=0123456789\n"
                                  "OUTBOUND_KEY_FILE=~/.config/agent-relay/outbound.key\n")
        if relay:
            self.set_names(relay)
        key = conf / "outbound.key"
        key.write_text("a" * 64 + "\n")
        key.chmod(0o600)
        self.launchd()
        return key

    def launchd(self):
        """A launchctl that remembers whether the relay is loaded and which relay file each bootstrap started."""
        self.state = self.base / "launchd"
        self.state.mkdir(exist_ok=True)
        log = self.home / "Library/Logs/agent-relay.log"
        self.env["MOCK_LAUNCHD"] = str(self.state)
        (self.state / "register.py").write_text(REGISTER)
        self.tool("launchctl", f"""echo "launchctl $*" >> "$CALL_LOG"
S="$MOCK_LAUNCHD"
case "$1" in
  print)
    case "$2" in
      */com.local.agent-relay) [ -f "$S/loaded" ] || exit 113; [ ! -s "$S/loaded" ] || echo "	path = $(cat "$S/loaded")"; [ -f "$S/dead" ] || {{ echo "state = running"; [ -f "$S/nopid" ] || echo "	pid = $(cat "$S/pid")"; }} ;;
    esac ;;
  bootout) rm -f "$S/loaded" ;;
  bootstrap)
    rm -f "$S/dead"
    echo "$$" > "$S/pid"
    if [ -f "$S/fail-bootstrap" ]; then rm -f "$S/fail-bootstrap"; exit 5; fi
    if [ -f "$S/hang" ]; then rm -f "$S/hang"; : > "$S/hanging"; while [ ! -f "$S/go" ]; do /bin/sleep 0.1; done; fi
    printf '%s' "$3" > "$S/loaded"
    python3 -c 'import hashlib, plistlib, sys; p = plistlib.load(open(sys.argv[1], "rb"))["ProgramArguments"][1]; print(hashlib.sha256(open(p, "rb").read()).hexdigest())' "$3" >> "$S/started"
    if [ -f "$S/die" ]; then rm -f "$S/die"; : > "$S/dead"; fi
    if [ -f "$S/no-up" ]; then rm -f "$S/no-up"; else echo "agent-relay up" >> "{log}"; python3 "$S/register.py"; fi ;;
esac
exit 0""")
        self.tool("sleep", "exit 0")

    def multi_launchd(self):
        self.state = self.base / "launchd"
        self.state.mkdir(exist_ok=True)
        self.env["MOCK_LAUNCHD"] = str(self.state)
        (self.state / "launchctl.py").write_text(MULTI_LAUNCHCTL)
        self.tool("launchctl", 'exec python3 "$MOCK_LAUNCHD/launchctl.py" "$@"')
        self.tool("sleep", "exit 0")

    def multi_loaded(self):
        path = self.state / "loaded.json"
        return json.loads(path.read_text()) if path.exists() else {}

    def multi_started(self):
        path = self.state / "multi-started"
        return [line.split() for line in path.read_text().splitlines()] if path.exists() else []

    def webhook_stub(self, code=200):
        self.hooks = self.base / "hooks"
        self.hooks.mkdir(exist_ok=True)
        site = self.base / "site"
        site.mkdir(exist_ok=True)
        (site / "sitecustomize.py").write_text(WEBHOOK_STUB)
        (self.hooks / "code").write_text(str(code))
        self.env.update(PYTHONPATH=str(site), MOCK_WEBHOOK=str(self.hooks))

    def posts(self):
        path = self.hooks / "posts"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    @reusable
    def two_ready(self, first="alpha"):
        self.configured(first)
        self.multi_launchd()
        self.webhook_stub()
        repo = self.repo()
        result = self.run_script("install.sh", "--restart-relay", root=repo)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for field in ("cloud", "cloud_setup", "prompt", "cloud_engine"):
            self.mark(repo, field, "confirmed")
        data = self.record()
        data["cloud"]["release"] = "0.0.1"
        self.write_record(data)
        (self.who / "team.json").write_text(json.dumps({"team_id": TEAM_ID, "person": "demo", "machine": "mac"}))
        (self.base / "calls").unlink()
        return repo

    def cloud_listing(self, *names, machine="cloud", status="online"):
        sessions = [{"person": "demo", "machine": machine, "name": n, "status": status} for n in names]
        return dict(EMPTY_DIRECTORY, sessions=sessions)

    def registers_on_wake(self, name):
        (self.hooks / "then.json").write_text(json.dumps(self.cloud_listing(f"{name}-cloud", f"{name}-inbox")))

    def bot_confirms(self, name, team_hash=None, sender=None, lang="en"):
        team_hash = team_hash or hashlib.sha256(TEAM_ID.encode()).hexdigest()[:16]
        self.bot_replies(body=f"Done.\nagent-mesh-result request {{req}}\nagent-mesh-result lang {lang}\n"
                              f"agent-mesh-result stub 1\nagent-mesh-result add-bot {{req}} ok {name} {team_hash}\n",
                         sender=sender or f"demo/{name}")

    def run_staged(self, root, *args, steps=(), script="install.sh", timeout=60):
        master, slave = pty.openpty()
        try:
            proc = subprocess.Popen(["/bin/bash", str(root / script), *args], env=self.env, stdin=slave,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            out_fd, err_fd = proc.stdout.fileno(), proc.stderr.fileno()
            got = {out_fd: b"", err_fd: b""}
            open_fds, pending, deadline = set(got), list(steps), time.time() + timeout
            seen = 0
            while open_fds and time.time() < deadline:
                ready, _, _ = select.select(list(open_fds) + [master], [], [], 0.2)
                for fd in ready:
                    try:
                        chunk = os.read(fd, 4096)
                    except OSError:
                        chunk = b""
                    if fd == master:
                        continue
                    if not chunk:
                        open_fds.discard(fd)
                    got[fd] += chunk
                text = got[err_fd].decode(errors="replace")
                if pending and pending[0][0] in text[seen:]:
                    seen = text.index(pending[0][0], seen) + len(pending[0][0])
                    os.write(master, (pending.pop(0)[1] + "\n").encode())
            if open_fds:
                proc.kill()
            proc.wait(timeout=10)
            proc.stdout.close()
            proc.stderr.close()
            return subprocess.CompletedProcess(proc.args, proc.returncode, got[out_fd].decode(), got[err_fd].decode())
        finally:
            os.close(slave)
            os.close(master)

    def started(self):
        path = self.state / "started"
        return path.read_text().split() if path.exists() else []

    def loaded(self):
        return (self.state / "loaded").exists()

    def cloud_box(self):
        """A cloud directory with this checkout's rn-cloud-setup.sh, a fake download and a fake engine."""
        self.box = self.base / "workspace" / "box"
        self.box.mkdir(parents=True)
        shutil.copy(ROOT / "box/rn-engine.py", self.box / "rn-engine.py")
        self.mock = self.base / "mock"
        self.mock.mkdir()
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w:gz") as tar:
            item = tarfile.TarInfo("reason-network")
            item.mode, item.size = 0o755, len(CLOUD_ENGINE)
            tar.addfile(item, io.BytesIO(CLOUD_ENGINE.encode()))
        (self.mock / "e.tgz").write_bytes(archive.getvalue())
        setup = (ROOT / "box/rn-cloud-setup.sh").read_text()
        line = next(l for l in setup.splitlines() if "/x86_64-unknown-linux-musl) echo " in l)
        fake = hashlib.sha256(archive.getvalue()).hexdigest()
        (self.box / "rn-cloud-setup.sh").write_text(setup.replace(line, line.rsplit(" echo ", 1)[0] + f" echo {fake} ;;"))
        for name in ("cut", "gzip"):
            found = shutil.which(name)
            if found and not (self.bin / name).exists():
                (self.bin / name).symlink_to(found)
        self.tool("curl", 'echo "curl $*" >> "$CALL_LOG"; out=""; prev=""\n'
                          'for a in "$@"; do [ "$prev" != -o ] || out="$a"; prev="$a"; done\n'
                          'case "$*" in *.sha256*) echo "fakesum  e.tgz" > "$out" ;; *) cat "$MOCK_BOX/e.tgz" > "$out" ;; esac')
        self.tool("sha256sum", 'python3 -c "import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], \'rb\').read()).hexdigest() + \'  \' + sys.argv[1])" "$1"')
        real_sed, real_mv = shutil.which("sed"), shutil.which("mv")
        self.tool("sed", f'[ "$1" != -i ] || exit 0\nexec "{real_sed}" "$@"')
        self.tool("mv", f'eval "last=\\${{$#}}"\n'
                        f'if [ -f "$MOCK_BOX/fail-mv" ] && [ "$last" = "$RN_CLOUD_BASE/person" ]; then exit 1; fi\n'
                        f'exec "{real_mv}" "$@"')
        self.builds = self.mock / "builds.json"
        self.pin_builds({"0.12.17": CLOUD_ENGINE.encode()})
        self.env.update(MOCK_OS="Linux", MOCK_ARCH="x86_64", RN_CLOUD_BASE=str(self.box), MOCK_BOX=str(self.mock),
                        RN_PINNED_BUILDS_FILE=str(self.builds))

    def pin_builds(self, builds):
        target = rn_engine().linux_target()
        self.builds.write_text(json.dumps({v: {target: hashlib.sha256(data).hexdigest()} for v, data in builds.items()}))

    def cloud_state(self, team=None, rows=()):
        (self.box / "state").mkdir(exist_ok=True)
        db = sqlite3.connect(self.box / "state" / "network.db")
        db.executescript(SESSIONS)
        if team is not None:
            db.execute("INSERT OR REPLACE INTO kv VALUES ('team', ?)", (team,))
        for name, key in rows:
            db.execute("INSERT OR REPLACE INTO sessions VALUES (?, ?, 'cli', '/', NULL, NULL, NULL, 'pull', 1)",
                       (name, key))
        db.commit()
        db.close()

    def joined_before(self, team=None, me="demo  cloud"):
        self.cloud_state(json.dumps({"id": team or TEAM_ID, "name": "demo"}))
        (self.mock / "joined").write_text("")
        (self.mock / "team").write_text(f"team demo · relay: n0 public relays\n  demo  mac    direct 4ms\n"
                                        f"  {me}  this machine\n")

    def setup(self, *args):
        return subprocess.run(["/bin/bash", str(self.box / "rn-cloud-setup.sh"), *args], env=self.env, input="",
                              capture_output=True, text=True, timeout=30)

    def names_files(self):
        return {f.name: f.read_text() for f in self.box.iterdir()
                if f.is_file() and f.name not in ("rn-cloud-setup.sh", "rn-engine.py")}

    def dsh_installed(self):
        self.engine()
        app = self.home / "Applications/DeepSeek Harness.app/Contents/MacOS/DeepSeek Harness"
        self.tool("app", "echo 'ℹ pass 7'", app)
        patch = self.home / ".dsh/cordis.patch.yml"
        patch.parent.mkdir(parents=True)
        own = "# === reason-network MCP BEGIN ===\nold\n# === reason-network MCP END ===\n"
        patch.write_text("- before: 1\n" + own + "- after: 2\n")
        result = self.run_script("dsh/mac-install.sh", "demo")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        plugin = self.home / ".dsh/plugins/reason-network-bridge.mjs"
        self.assertTrue(plugin.is_file())
        patch.write_text(patch.read_text() + "- added later: 3\n")
        return patch, own, plugin

    def relay_files(self):
        return (self.home / ".local/lib/agent-mesh/agent_relay.py",
                self.home / "Library/LaunchAgents/com.local.agent-relay.plist")

    def assert_stall_limit(self):
        downloads = [l for l in self.calls().splitlines() if l.startswith("curl ") and ".tar.gz" in l]
        self.assertTrue(downloads)
        for line in downloads:
            self.assertIn("--connect-timeout 20 --speed-limit 1024 --speed-time 60 ", line)
            self.assertNotIn("--max-time", line)

    def record(self):
        path = self.home / ".local/lib/agent-mesh/deployed.json"
        return json.loads(path.read_text()) if path.exists() else None

    def write_record(self, data):
        path = self.home / ".local/lib/agent-mesh/deployed.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))

    def mark(self, repo, field, state, lang="en"):
        subprocess.run([sys.executable, str(repo / "scripts/deploy_state.py"), "mark", field, state, "--lang", lang],
                       env=self.env, check=True)

    def repo(self):
        repo = self.base / "repo"
        shutil.copytree(ROOT, repo, ignore=shutil.ignore_patterns("__pycache__", ".git"))
        (repo / "check.sh").write_text("#!/bin/bash\necho 'RESULT ok'\n")
        (self.git / "head").write_text("a" * 40 + "\n")
        (self.git / "upstream").write_text("a" * 40 + "\n")
        self.env.update(GIT_STATE=str(self.git), RELEASE_ROOT=str(repo), PYTHONDONTWRITEBYTECODE="1")
        self.tool("git", GIT_STUB)
        return repo

    @reusable
    def installed(self, record=True, relay=None):
        self.configured(relay)
        repo = self.repo()
        result = self.run_script("install.sh", "--restart-relay", root=repo)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        if record:
            for field in ("cloud", "cloud_setup", "prompt", "cloud_engine"):
                self.mark(repo, field, "confirmed")
        else:
            self.forget_python()
        (self.base / "calls").unlink()
        return repo

    def forget_python(self):
        path = self.home / ".local/lib/agent-mesh/deployed.json"
        data = self.record() or {}
        data.pop("relay_python", None)
        if set(data) <= {"schema"}:
            path.unlink(missing_ok=True)
        else:
            self.write_record(data)

    def as_v090(self, python):
        relay, plist = self.relay_files()
        subprocess.run([sys.executable, str(ROOT / "scripts/write_launch_agent.py"), str(relay), str(plist),
                        "--python", str(python)], env=self.env, check=True)
        self.forget_python()
        return plist.read_bytes()

    def call_lines(self):
        return self.calls().splitlines()

    def service_changes(self):
        return [line for line in self.call_lines() if line.startswith(("launchctl bootout", "launchctl bootstrap"))]

    def run_tty(self, root, *args, answers=(), script="update.sh"):
        master, slave = pty.openpty()
        feeder = TtyFeeder(master, "".join(answer + "\n" for answer in answers).encode() + b"\x04")
        try:
            return subprocess.run(["/bin/bash", str(root / script), *args], env=self.env, stdin=slave,
                                  capture_output=True, text=True, timeout=60)
        finally:
            feeder.stop()
            os.close(slave)
            os.close(master)

    def run_tty_until(self, root, *args, answers=(), wait_for="", sig=signal.SIGTERM):
        master, slave = pty.openpty()
        feeder = TtyFeeder(master, "".join(answer + "\n" for answer in answers).encode())
        try:
            proc = subprocess.Popen(["/bin/bash", str(root / "update.sh"), *args], env=self.env, stdin=slave,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    preexec_fn=own_group_with_default_signals)
            seen, deadline = b"", time.time() + 90
            while wait_for.encode() not in seen and time.time() < deadline:
                ready, _, _ = select.select([proc.stderr], [], [], 0.5)
                if ready:
                    seen += os.read(proc.stderr.fileno(), 4096)
            if wait_for.encode() not in seen:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.communicate(timeout=30)
                self.fail(f"update.sh never printed {wait_for!r}; stderr so far:\n{seen.decode()}")
            time.sleep(1)
            os.killpg(proc.pid, sig)
            out, err = proc.communicate(timeout=60)
            return proc.returncode, out.decode(), (seen + err).decode()
        finally:
            feeder.stop()
            os.close(slave)
            os.close(master)

    def sha(self, path):
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()

    def release_tag(self, repo):
        return "v" + (repo / "VERSION").read_text().strip()

    def cloud_reply(self, repo, commit="a" * 40, fetch_sum=None, engine=True, tag=None):
        lines = ["Done. Output:", "```", "origin: https://github.com/example/agent-mesh.git"]
        if engine:
            build = next(iter(rn_engine().PINNED_BUILDS["0.12.17"].values()))
            lines += ["engine: reason-network 0.12.17 running (daemon pid 4321, started 2026-11-12T08:00:00Z, "
                      "binary replaced 2026-11-12T07:59:58Z)",
                      f"engine: pinned build {build} at box/bin/engine/reason-network", "engine: launcher ok"]
        r = "agent-mesh-result"
        lines.append(f"{r} commit {commit}")
        for name in CLOUD_FILES:
            digest = fetch_sum if fetch_sum and name == "box/rn-fetch.py" else self.sha(repo / name)
            lines.append(f"{r} sum {digest}  {name}")
        lines += [f"{r} DONE {tag or self.release_tag(repo)}", "```"]
        return lines + ["."]

    def cloud_reply_check(self, repo, text, *extra):
        return subprocess.run([sys.executable, str(repo / "scripts/deploy_state.py"), "cloud-reply",
                               "--commit", "a" * 40, "--tag", self.release_tag(repo), *extra], input=text,
                              env=self.env, capture_output=True, text=True)

    def paused_after_cloud(self):
        repo = self.installed(record=False)
        result = self.run_tty(repo, "--no-pull", "--manual", answers=["y", "y", *self.cloud_reply(repo), "n"])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("The routine is still paused: resume it in Grok Bot", result.stdout)
        self.assertTrue(self.loaded())
        data = self.record()
        self.assertEqual((data["txn"]["stage"], data["cloud"]["state"]), ("cloud_done", "confirmed"))
        self.assertEqual(data["cloud_engine"]["state"], "confirmed")
        (self.base / "calls").unlink()
        return repo

    def cloud_changed(self, repo, name="box/rn-cloud.sh"):
        with open(repo / name, "a") as stream:
            stream.write("\n")

    def good_reply(self, repo, **kwargs):
        return "\n".join(["agent-mesh-result request {req}"] + self.cloud_reply(repo, **kwargs)[:-1]) + "\n"

    def bot_replies(self, repo=None, body=None, **conf):
        conf["body"] = body if body is not None else self.good_reply(repo)
        (self.who / "bot.json").write_text(json.dumps(conf))

    def bot_silent(self):
        (self.who / "bot.json").unlink(missing_ok=True)

    def sent(self):
        path = self.who / "sent"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def put_reply(self, req, body, sender="demo/bot"):
        db = sqlite3.connect(self.home / ".reason/network/network.db")
        db.execute(BOT_TABLE)
        db.execute("INSERT INTO messages VALUES (?, ?, 'demo/terminal', ?, ?, 0)",
                   (os.urandom(8).hex(), sender, body.replace("{req}", req), int(time.time() * 1000)))
        db.commit()
        db.close()

    def digest(self, repo, field):
        return subprocess.run([sys.executable, str(repo / "scripts/deploy_state.py"), "digest", field],
                              env=self.env, capture_output=True, text=True, check=True).stdout.strip()

    def first_update_pending(self, repo, lang="en"):
        import messages
        self.mark(repo, "prompt", "confirmed", lang)
        data = self.record()
        del data["cloud"]["release"]
        self.write_record(data)
        self.cloud_changed(repo)
        self.env["AGENT_MESH_REPLY_WAIT"] = "5"
        result = self.run_script("update.sh", "--no-pull", "--yes", root=repo, timeout=60)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(messages.t("update.sent", "demo/bot", lang=lang), result.stdout)
        wait = messages.t("update.n_seconds", 5, lang=lang)
        self.assertIn(messages.t("update.timeout", wait, lang=lang), result.stdout)
        [message] = self.sent()
        self.assertRegex(message["body"], rf"\Aagent-mesh update v\S+ {'a' * 40} [0-9a-f]{{16}}\nlang={lang}\Z")
        return self.record()["request"]["req"]

    def env_file(self):
        return self.home / ".config/agent-relay/env"

    def set_names(self, relay, extra=""):
        env = self.env_file()
        keep = [line for line in env.read_text().splitlines()
                if not line.startswith(("LISTEN_NAME=", "CLOUD_NAME=", "INBOX_NAME="))]
        names = [f"LISTEN_NAME={relay}", f"CLOUD_NAME={relay}-cloud", f"INBOX_NAME={relay}-inbox"]
        env.write_text("\n".join(keep + names) + "\n" + extra)

    def fresh(self):
        self.engine()
        self.launchd()
        self.env["AGENT_MESH_REGISTER_WAIT"] = "2"
        real_sed = shutil.which("sed")
        if subprocess.run([real_sed, "--version"], capture_output=True).returncode == 0:
            self.tool("sed", f'if [ "$1" = -i ] && [ "$2" = "" ]; then shift 2; exec "{real_sed}" -i "$@"; fi\n'
                             f'exec "{real_sed}" "$@"')

    def sessions(self, rows):
        path = self.home / ".reason/network/network.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path)
        db.executescript(SESSIONS)
        for name, key, last_seen in rows:
            db.execute("INSERT OR REPLACE INTO sessions VALUES (?, ?, 'cli', '/', NULL, NULL, NULL, 'pull', ?)",
                       (name, key, last_seen))
        db.commit()
        db.close()
        return path

    def webhook(self, root=ROOT):
        master, slave = pty.openpty()
        try:
            proc = subprocess.Popen(["/bin/bash", str(root / "install.sh"), "--webhook"], env=self.env, stdin=slave,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            os.write(master, b"https://example.invalid/hook\n")
            out_fd, err_fd = proc.stdout.fileno(), proc.stderr.fileno()
            got = {out_fd: b"", err_fd: b""}
            open_fds, sent, deadline = set(got), False, time.time() + 60
            while open_fds and time.time() < deadline:
                ready, _, _ = select.select(list(open_fds) + [master], [], [], 0.2)
                for fd in ready:
                    try:
                        chunk = os.read(fd, 4096)
                    except OSError:
                        chunk = b""
                    if fd == master:
                        continue
                    if not chunk:
                        open_fds.discard(fd)
                    got[fd] += chunk
                if not sent and b"(not echoed): " in got[err_fd]:
                    os.write(master, b"0123456789\n\x04")
                    sent = True
            proc.wait(timeout=10)
            proc.stdout.close()
            proc.stderr.close()
            return subprocess.CompletedProcess(proc.args, proc.returncode, got[out_fd].decode(), got[err_fd].decode())
        finally:
            os.close(slave)
            os.close(master)

    def rn_calls(self):
        return [line for line in self.call_lines() if line.startswith("rn ")]

    def state_cmd(self, *args, root=ROOT):
        return subprocess.run([sys.executable, str(root / "scripts/deploy_state.py"), *args], env=self.env,
                              capture_output=True, text=True)

    def locked_state(self, *args, root=ROOT):
        return run_locked(self.env, "python3", root / "scripts/deploy_state.py", *args, root=root)

    def relay_python(self, root=ROOT):
        out = self.state_cmd("relay-python", root=root).stdout
        return dict(line.split(" ", 1) for line in out.splitlines() if not line.startswith("note "))

    def plist_python(self):
        import plistlib
        return plistlib.loads(self.relay_files()[1].read_bytes())["ProgramArguments"][0]

    def fake_daemon(self):
        home = self.home / ".reason/network"
        home.mkdir(parents=True, exist_ok=True)
        code = ("import fcntl, os, sys, time\n"
                "f = open(sys.argv[1], 'a+')\n"
                "fcntl.flock(f, fcntl.LOCK_EX)\n"
                "f.truncate(0); f.write(str(os.getpid())); f.flush()\n"
                "print('locked', flush=True)\n"
                "time.sleep(300)\n")
        proc = subprocess.Popen([sys.executable, "-c", code, str(home / "daemon.lock")], stdout=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (proc.kill(), proc.wait(), proc.stdout.close()))
        self.assertEqual(proc.stdout.readline().strip(), "locked")
        return proc

    def write_marker(self, name, pid=None, **extra):
        marker = self.home / "Library/Application Support/agent-relay/registered"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps({"name": name, "pid": pid or os.getpid(), "at": int(time.time()), **extra}))
        return marker


TEAM_ID = "5f0c2a9be14d4c7aa3d1e2f30415a6b7"
OTHER_TEAM_ID = "0123456789abcdef0123456789abcdef"


def invite(team=TEAM_ID, cut=None):
    data = bytes.fromhex(team) + bytes(range(16)) + bytes([4]) + b"demo" + bytes([0, 0, 0]) + bytes(range(32))
    ticket = "tincan1" + base64.urlsafe_b64encode(data[:cut]).decode().rstrip("=")
    return f"join my Reason Network team as demo: https://reason.network/join/#{ticket}"


CLOUD_ENGINE = """#!/bin/sh
[ "$1" != --version ] || { echo "reason-network ${MOCK_CLOUD_VERSION:-0.12.17}"; exit 0; }
echo "rn $*" >> "$CALL_LOG"
case "$1" in
  join) if [ -f "$MOCK_BOX/joined" ]; then echo "Error: already in team 'demo' (with demo/mac); leave it first"; exit 1; fi
        : > "$MOCK_BOX/joined"; echo "joined team demo as demo/cloud" ;;
  team) [ ! -f "$MOCK_BOX/team" ] || cat "$MOCK_BOX/team" ;;
  doctor) echo "peers: 1 connected" ;;
esac
exit 0
"""


EMPTY_DIRECTORY = {"team": "demo", "person": "demo", "machine": "mac", "machines": [], "sessions": []}

BOT_TABLE = ("CREATE TABLE IF NOT EXISTS messages (id TEXT PRIMARY KEY, sender TEXT, recipient TEXT, body TEXT, "
             "sent_at INTEGER, held INTEGER)")

BOT = r'''import json, os, re, sqlite3, sys, time
from pathlib import Path
who = Path(os.environ["MOCK_WHO"])
if (who / "send-fail").exists():
    sys.exit(1)
body = sys.stdin.read()
with open(who / "sent", "a") as stream:
    stream.write(json.dumps({"to": sys.argv[1], "body": body}) + "\n")
conf_path = who / "bot.json"
conf = json.loads(conf_path.read_text()) if conf_path.exists() else {}
stub = re.fullmatch(r"agent-mesh stub ([0-9a-f]{16})\nlang=(\S+)", body)
if not (stub or conf):
    sys.exit(0)
db = sqlite3.connect(Path(os.environ["HOME"]) / ".reason/network/network.db")
db.execute(TABLE)
if stub:
    mode = conf.get("stub") or ((who / "stub").read_text().strip() if (who / "stub").exists() else "ok")
    if mode == "silent":
        sys.exit(0)
    req, lang = stub.groups()
    text = (f"agent-mesh-result request {req}\nagent-mesh-result lang {lang}\n"
            + ("agent-mesh-result stub 1\n" if mode == "ok" else "") + "agent-mesh-result DONE stub\n")
    if "stub_body" in conf:
        text = conf["stub_body"].replace("{req}", req).replace("{lang}", lang)
    db.execute("INSERT INTO messages VALUES (?, ?, 'demo/terminal', ?, ?, 0)",
               (os.urandom(8).hex(), sys.argv[1], text, int(time.time() * 1000)))
    db.commit()
    sys.exit(0)
found = re.search(r"^agent-mesh update \S+ \S+ ([0-9a-f]{16})$|REQ=([0-9a-f]{16})$|^agent-mesh add-bot \S+ ([0-9a-f]{16})$"
                  r"|^agent-mesh rename \S+ \S+ \S+ ([0-9a-f]{16})$|^agent-mesh history \S+ accept \S+ ([0-9a-f]{16})$",
                  body, re.M)
req = conf.get("req") or next(g for g in found.groups() if g)
claim = re.search(r"^agent-mesh history \S+ accept (\S+) ", body, re.M)
text = conf["body"].replace("{req}", req).replace("{claim}", claim.group(1) if claim else "")
db.execute("INSERT INTO messages VALUES (?, ?, 'demo/terminal', ?, ?, ?)",
           (os.urandom(8).hex(), conf.get("sender", "demo/bot").replace("{to}", sys.argv[1]), text,
            int(time.time() * 1000) - conf.get("ago_ms", 0), conf.get("held", 0)))
db.commit()
'''.replace("TABLE", repr(BOT_TABLE))

SESSIONS = """CREATE TABLE IF NOT EXISTS sessions (name TEXT PRIMARY KEY, key TEXT NOT NULL, agent TEXT NOT NULL,
cwd TEXT NOT NULL, repo TEXT, branch TEXT, doing TEXT, tier TEXT NOT NULL, last_seen INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);"""

REGISTER = f'''import json, os, re, sqlite3, subprocess, sys, time
from pathlib import Path
home = Path(os.environ["HOME"])
name = os.environ.get("MOCK_REGISTER", "")
if name == "-":
    sys.exit(0)
skip = Path(os.environ["MOCK_LAUNCHD"]) / "noreg-when"
if skip.exists():
    out = subprocess.run([str(home / ".local/bin/reason-network"), "--version"], capture_output=True, text=True).stdout
    if skip.read_text().strip() in out.split():
        sys.exit(0)
listen = "bot"
env = home / ".config/agent-relay/env"
if env.exists():
    for line in env.read_text().splitlines():
        if line.startswith("LISTEN_NAME="):
            listen = line.split("=", 1)[1]
db = home / ".reason/network/network.db"
db.parent.mkdir(parents=True, exist_ok=True)
if not os.environ.get("MOCK_NO_DB"):
    con = sqlite3.connect(db)
    con.executescript("""{SESSIONS}""")
    con.execute("INSERT OR IGNORE INTO sessions VALUES (?, ?, 'cli', '/', NULL, NULL, NULL, 'pull', ?)",
                (name or listen, "cli:" + listen, int(time.time() * 1000)))
    con.commit()
if os.environ.get("MOCK_NO_MARKER"):
    sys.exit(0)
person = re.search(r'^person = "(.*)"', (home / ".reason/network/config.toml").read_text(), re.M).group(1)
marker = home / "Library/Application Support/agent-relay/registered"
marker.parent.mkdir(parents=True, exist_ok=True)
pid = int((Path(os.environ["MOCK_LAUNCHD"]) / "pid").read_text())
marker.write_text(json.dumps({{"name": f"{{person}}/{{name or listen}}", "pid": pid, "at": int(time.time())}}))
'''

RELEASE_GIT = r'''[ "$1" = -C ] && shift 2
S="$GIT_STATE"
case "$*" in
  "init -q --bare "*) [ $# = 4 ] ;;
  "fetch -q --depth 1 --no-tags "*) echo "git fetch $6 $7" >> "$CALL_LOG"
    [ ! -f "$S/release-fail" ] || { echo "fatal: couldn't find remote ref $7" >&2; exit 128; } ;;
  "rev-parse --verify -q refs/tags/"*) cat "$S/release-commit" ;;
  "cat-file blob "*) f="${3#*:}"; if [ -f "$S/release/$f" ]; then cat "$S/release/$f"; else cat "$RELEASE_ROOT/$f"; fi ;;
  *) echo "unexpected git call $*" >> "$CALL_LOG"; exit 99 ;;
esac'''

GIT_STUB = r'''[ "$1" = -C ] && shift 2
echo "git $*" >> "$CALL_LOG"
S="$GIT_STATE"
case "$*" in
  "rev-parse --is-inside-work-tree") echo true ;;
  "rev-parse --abbrev-ref @{u}") echo origin/main ;;
  "rev-parse @{u}") cat "$S/upstream" ;;
  "rev-parse HEAD") cat "$S/head" ;;
  "rev-parse --short HEAD") head -c 7 "$S/head"; echo ;;
  "status --porcelain --untracked-files=no") [ ! -f "$S/dirty" ] || cat "$S/dirty" ;;
  "status --porcelain -- box") [ ! -f "$S/boxdirty" ] || cat "$S/boxdirty" ;;
  "fetch --quiet --tags") [ ! -f "$S/fetch-fail" ] || exit 1 ;;
  "tag --merged @{u} -l v*") [ ! -f "$S/tags" ] || awk '{ print $1 }' "$S/tags" ;;
  "rev-list -n 1 refs/tags/"*) awk -v t="${4#refs/tags/}" '$1 == t { print $2; f = 1 } END { exit !f }' "$S/tags" ;;
  "merge-base --is-ancestor "*) a="$3"; b="$4"; h="$(cat "$S/head")"
    [ "$a" != HEAD ] || a="$h"; [ "$b" != HEAD ] || b="$h"; [ "$a" != "$b" ] || exit 0
    [ -f "$S/history" ] || exit 1
    i="$(awk -v x="$a" '$0 == x { print NR; exit }' "$S/history")"; j="$(awk -v x="$b" '$0 == x { print NR; exit }' "$S/history")"
    [ -n "$i" ] && [ -n "$j" ] && [ "$i" -le "$j" ] ;;
  "merge --ff-only -q "*) [ ! -f "$S/merge-fail" ] || exit 1; [ ! -f "$S/pull.sh" ] || /bin/sh "$S/pull.sh"
    echo "$4" > "$S/head" ;;
  "init -q --bare "*|"fetch -q --depth 1 --no-tags "*|"rev-parse --verify -q refs/tags/"*|"cat-file blob "*)
    exec /bin/sh "$RELEASE_GIT_STUB" "$@" ;;
  *) echo "unexpected git $*" >> "$CALL_LOG"; exit 99 ;;
esac'''


MULTI_LAUNCHCTL = r'''import hashlib, json, os, plistlib, re, sqlite3, sys, time
from pathlib import Path
S = Path(os.environ["MOCK_LAUNCHD"])
home = Path(os.environ["HOME"])
with open(os.environ["CALL_LOG"], "a") as stream:
    stream.write("launchctl " + " ".join(sys.argv[1:]) + "\n")
book = S / "loaded.json"
state = json.loads(book.read_text()) if book.exists() else {}


def once(name, label):
    flag = S / f"{name}.{label}"
    if flag.exists():
        flag.unlink()
        return True
    return False


cmd = sys.argv[1]
if cmd == "print":
    if sys.argv[2].count("/") == 1:
        sys.exit(0)
    item = state.get(sys.argv[2].rsplit("/", 1)[1])
    if item is None:
        sys.exit(113)
    if item.get("path"):
        print(f"\tpath = {item['path']}")
    if not item.get("dead"):
        print("\tstate = running")
        print(f"\tpid = {item['pid']}")
    sys.exit(0)
if cmd == "bootout":
    if once("stuck", sys.argv[2].rsplit("/", 1)[1]):
        sys.exit(0)
    state.pop(sys.argv[2].rsplit("/", 1)[1], None)
    book.write_text(json.dumps(state))
    sys.exit(0)
if cmd != "bootstrap":
    sys.exit(0)
plist = plistlib.loads(Path(sys.argv[3]).read_bytes())
label, variables = plist["Label"], plist["EnvironmentVariables"]
if once("fail-bootstrap", label):
    sys.exit(5)
counter = S / "pid-counter"
pid = int(counter.read_text()) + 1 if counter.exists() else 40000
counter.write_text(str(pid))
code = Path(plist["ProgramArguments"][1]).read_bytes()
with open(S / "multi-started", "a") as stream:
    stream.write(f"{label} {hashlib.sha256(code).hexdigest()}\n")
state[label] = {"pid": pid, "dead": once("die", label), "path": sys.argv[3]}
book.write_text(json.dumps(state))
if once("no-up", label):
    sys.exit(0)
env = Path(variables.get("AGENT_RELAY_ENV", home / ".config/agent-relay/env"))
state_dir = Path(variables.get("AGENT_RELAY_STATE", home / "Library/Application Support/agent-relay"))
log = Path(variables.get("AGENT_RELAY_LOG", home / "Library/Logs/agent-relay.log"))
log.parent.mkdir(parents=True, exist_ok=True)
with open(log, "a") as stream:
    stream.write("agent-relay up\n")
listen = "bot"
for line in env.read_text().splitlines():
    if line.startswith("LISTEN_NAME="):
        listen = line.split("=", 1)[1]
if once("noreg", label):
    sys.exit(0)
db = home / ".reason/network/network.db"
db.parent.mkdir(parents=True, exist_ok=True)
con = sqlite3.connect(db)
con.executescript("""SESSIONS""")
con.execute("INSERT OR IGNORE INTO sessions VALUES (?, ?, 'cli', '/', NULL, NULL, NULL, 'pull', ?)",
            (listen, "cli:" + listen, int(time.time() * 1000)))
con.commit()
person = re.search(r'^person = "(.*)"', (home / ".reason/network/config.toml").read_text(), re.M).group(1)
state_dir.mkdir(parents=True, exist_ok=True)
(state_dir / "registered").write_text(json.dumps({"name": f"{person}/{listen}", "pid": pid, "at": int(time.time())}))
'''.replace("SESSIONS", SESSIONS)

WEBHOOK_STUB = r'''import os
if os.environ.get("MOCK_PY_FAIL"):
    import sys
    _words = os.environ["MOCK_PY_FAIL"].split()
    if sys.argv and os.path.basename(sys.argv[0]) == _words[0] and all(w in sys.argv[1:] for w in _words[1:]):
        os._exit(1)
if os.environ.get("MOCK_WEBHOOK"):
    import io, json, shutil, urllib.error, urllib.request
    from pathlib import Path

    class _Response(io.BytesIO):
        def __init__(self, status):
            super().__init__(b"")
            self.status = status

    def _open(self, request, data=None, timeout=None):
        hooks = Path(os.environ["MOCK_WEBHOOK"])
        record = {"url": request.full_url, "headers": dict(request.header_items()),
                  "body": json.loads(request.data.decode())}
        with open(hooks / "posts", "a") as stream:
            stream.write(json.dumps(record) + "\n")
        then = hooks / "then.json"
        if then.exists():
            shutil.copy(then, Path(os.environ["MOCK_WHO"]) / "all.json")
        code = int((hooks / "code").read_text())
        if not 200 <= code < 300:
            raise urllib.error.HTTPError(request.full_url, code, "refused", {}, io.BytesIO(b""))
        return _Response(code)

    urllib.request.OpenerDirector.open = _open
'''
