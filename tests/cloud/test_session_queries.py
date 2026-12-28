import os, shutil, sqlite3, subprocess, sys, tempfile, unittest
from pathlib import Path

from tests.cloud.support import HERE, SCHEMA
from tests.cloud.bot_support import SESSIONS

LONG = "a" * 40


class SessionQueries(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.d, True)
        self.box = self.d / "box"
        (self.box / "state").mkdir(parents=True)
        (self.box / "relay").write_text("alpha\n")
        (self.box / "bots").mkdir()
        (self.box / "bots" / "name").write_text("alpha\n")
        (self.box / "state" / "app.json").write_text("{}\n")
        self.db_path = self.box / "state" / "network.db"
        db = sqlite3.connect(self.db_path)
        db.executescript(SCHEMA + SESSIONS)
        db.close()
        self.env = dict(os.environ, RN_CLOUD_BASE=str(self.box))

    def add(self, name, key=None, last_seen=1):
        db = sqlite3.connect(self.db_path)
        db.execute("INSERT INTO sessions (name, key, last_seen) VALUES (?, ?, ?)", (name, key, last_seen))
        db.commit()
        db.close()

    def run_names(self, *args):
        return subprocess.run([sys.executable, "-I", str(HERE / "rn-names.py"), *args], env=self.env,
                              capture_output=True, text=True, timeout=60)

    def fixtures(self):
        db = sqlite3.connect(self.db_path)
        db.execute("DROP TABLE sessions")
        db.execute("CREATE TABLE sessions (name TEXT, key TEXT NOT NULL, last_seen INTEGER NOT NULL)")
        db.executemany("INSERT INTO sessions VALUES (?, ?, ?)", [
            ("n", "cli:n", 1), ("beta-inbox-2", "cli:beta-inbox", 1), (LONG, f"cli:{LONG}", 1),
            ("", "cli:empty", 1), (None, "cli:nul", 1), ("held", "cli:other", 1),
            ("old", "cli:dup", 1), ("new", "cli:dup", 2)])
        db.commit()
        db.close()

    def test_registered_prints_the_registered_name_or_nothing(self):
        self.fixtures()
        for name, want in (("n", "=n\n"), ("missing", ""), ("beta-inbox", "=beta-inbox-2\n"), (LONG, f"={LONG}\n"),
                           ("empty", "=\n"), ("held", ""), ("nul", "=None\n"), ("dup", "=new\n")):
            with self.subTest(name=name):
                p = self.run_names("registered", name)
                self.assertEqual((p.returncode, p.stdout, p.stderr), (0, want, ""))

    def test_registered_does_not_run_the_taken_query(self):
        self.fixtures()
        driver = ("import importlib.util, sqlite3, sys\n"
                  "spec = importlib.util.spec_from_file_location('m', sys.argv[1]); m = importlib.util.module_from_spec(spec)\n"
                  "spec.loader.exec_module(m)\n"
                  "seen = []\n"
                  "orig = sqlite3.connect\n"
                  "def connect(*a, **k):\n    c = orig(*a, **k)\n    c.set_trace_callback(seen.append)\n    return c\n"
                  "sqlite3.connect = connect\n"
                  "rc = m.main(['registered', 'held'])\n"
                  "print(rc, [q for q in seen if 'FROM sessions' in q])\n")
        p = subprocess.run([sys.executable, "-I", "-c", driver, str(HERE / "rn-names.py")], env=self.env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.count("FROM sessions"), 1, p.stdout)
        self.assertNotIn("key !=", p.stdout)
        self.assertTrue(p.stdout.startswith("0 "), p.stdout)

    def test_sessions_prints_one_line_per_name_in_order(self):
        self.fixtures()
        p = self.run_names("sessions", "n", "missing", "held", "beta-inbox", "dup")
        self.assertEqual((p.returncode, p.stderr), (0, ""))
        self.assertEqual(p.stdout.splitlines(), ["n n free", "missing - free", "held - taken", "beta-inbox beta-inbox-2 free",
                                                 "dup new free"])
        p = self.run_names("sessions", "n", "missing", "n")
        self.assertEqual(p.stdout.splitlines(), ["n n free", "missing - free", "n n free"])
        p = self.run_names("sessions", "other")
        self.assertEqual(p.stdout, "other held free\n")
        self.add("taken-name", "cli:another")
        p = self.run_names("sessions", "taken-name")
        self.assertEqual(p.stdout, "taken-name - taken\n")

    def test_bad_calls_stop_with_exit_one_and_change_nothing(self):
        self.fixtures()
        before = self.snapshot()
        usage = "usage: rn-names.py"
        for args in (("registered",), ("registered", "a", "b"), ("sessions",), ("registered", "Beta"),
                     ("sessions", "ok", "Beta"), ("registered", "a" * 41), ("sessions", "a" * 41), ("registered", "-a")):
            with self.subTest(args=args):
                p = self.run_names(*args)
                self.assertEqual(p.returncode, 1)
                self.assertTrue(p.stdout.startswith("STOP: " + usage), p.stdout)
                self.assertEqual(self.snapshot(), before)

    def test_an_unreadable_session_table_stops_with_the_reason(self):
        for how in ("no db", "no table"):
            with self.subTest(how=how):
                if how == "no db":
                    self.db_path.unlink()
                else:
                    self.db_path.write_bytes(b"")
                    db = sqlite3.connect(self.db_path)
                    db.execute("CREATE TABLE other (x)")
                    db.commit()
                    db.close()
                before = self.snapshot()
                for args in (("registered", "n"), ("sessions", "n")):
                    p = self.run_names(*args)
                    self.assertEqual(p.returncode, 1)
                    self.assertRegex(p.stdout, r"^STOP: the session table of this cloud cannot be read \(.+\)\n$")
                    self.assertNotIn("nothing was changed", p.stdout)
                    self.assertEqual(self.snapshot(), before)
                self.assertEqual(self.db_path.exists(), how == "no table")

    def snapshot(self):
        files = {str(p.relative_to(self.d)): (p.read_bytes() if p.is_file() else None) for p in self.d.rglob("*")}
        return files, self.db_path.exists()


if __name__ == "__main__":
    unittest.main()
