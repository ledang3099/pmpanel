import importlib.util
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("plugin_revision", ROOT / "web/utils/plugin_revision.py")
rev = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rev)

INFO = {"versions": ["1.0", "2.0"], "updates": ["1.0.3", "2.0.1"]}


class RevisionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.plugin = self.root / "plugins/demo"
        self.records = str(self.root / "data/plugin_revision")
        for rel, body in {"install.sh": "echo install", "versions/1.0/install.sh": "build 1.0",
                          "versions/2.0/install.sh": "build 2.0", "conf/demo.conf": "port=1",
                          "index.py": "live", "index.html": "<p>", "js/demo.js": "x", "ico.png": "png",
                          "info.json": "{}", "lua/demo.lua": "return 1"}.items():
            self.write(rel, body)

    def write(self, rel, body):
        path = self.plugin / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
        # A later write in the same clock tick must still look different to the cache.
        os.utime(path, ns=(time.time_ns(), time.time_ns() + hash(body) % 1000))

    def revision(self, info=INFO, version="1.0"):
        return rev.current(str(self.plugin), version, info)

    def test_release_lookup(self):
        self.assertEqual(rev.release(INFO, "2.0"), "2.0.1")
        self.assertEqual(rev.release({"release_versions": {"8.12": "8.12.0"}, **INFO}, "8.12"), "8.12.0")
        self.assertEqual(rev.release({"versions": "0.2"}, "0.2"), "")

    def test_deployed_files_change_the_revision(self):
        base = self.revision()
        for rel in ("install.sh", "versions/1.0/install.sh", "conf/demo.conf", "lua/demo.lua"):
            with self.subTest(rel=rel):
                self.write(rel, "changed " + rel)
                self.assertNotEqual(self.revision(), base)
                base = self.revision()

    def test_live_files_and_other_versions_do_not(self):
        base = self.revision()
        for rel in ("index.py", "index.html", "js/demo.js", "ico.png", "info.json", "versions/2.0/install.sh",
                    "__pycache__/index.cpython-313.pyc"):
            with self.subTest(rel=rel):
                self.write(rel, "changed " + rel)
                self.assertEqual(self.revision(), base)

    def test_new_upstream_release_changes_the_revision(self):
        newer = dict(INFO, updates=["1.0.4", "2.0.1"])
        self.assertNotEqual(self.revision(newer), self.revision())
        self.assertEqual(rev.current(str(self.plugin), "2.0", newer), rev.current(str(self.plugin), "2.0", INFO))

    def test_symlinks_are_not_followed(self):
        base = self.revision()
        (self.plugin / "conf/link.conf").symlink_to("/etc/hostname")
        (self.plugin / "linkdir").symlink_to(self.root)
        self.assertEqual(self.revision(), base)

    def test_state_baselines_then_reports_changes_until_updated(self):
        state = lambda idle=True, version="1.0", info=INFO: rev.state(
            self.records, str(self.plugin), "demo", version, False, info, idle)
        self.assertFalse(state(idle=False))
        self.assertIsNone(rev.recorded(self.records, "demo", "1.0", False))   # not while a task runs
        self.assertFalse(state())                                              # legacy install: baseline
        self.assertFalse(state())
        self.write("install.sh", "echo fixed installer")
        self.assertTrue(state())
        rev.write(self.records, "demo", "1.0", False, self.revision())         # successful update
        self.assertFalse(state())
        self.assertTrue(state(version="2.0"))                                  # single-version plugin bumped

    def test_coexisting_versions_are_recorded_separately(self):
        rev.write(self.records, "demo", "1.0", True, self.revision())
        self.assertIsNone(rev.recorded(self.records, "demo", "2.0", True))
        self.assertEqual(os.path.basename(rev.record_path(self.records, "demo", "1.0", True)), "demo-1.0")
        rev.forget(self.records, "demo", "1.0", True)
        self.assertIsNone(rev.recorded(self.records, "demo", "1.0", True))

    def test_invalid_input_is_rejected(self):
        for name, version in (("../x", "1.0"), ("a b", "1.0"), ("demo", "1;id"), ("demo", "..")):
            with self.subTest(name=name, version=version):
                with self.assertRaises(ValueError):
                    rev.record_path(self.records, name, version, True)
        with self.assertRaises(ValueError):
            rev.write(self.records, "demo", "1.0", False, "not-a-digest")

    def test_symlinked_record_is_ignored(self):
        os.makedirs(self.records)
        target = self.root / "other"
        target.write_text("1.0 " + "a" * 64)
        os.symlink(target, os.path.join(self.records, "demo"))
        self.assertIsNone(rev.recorded(self.records, "demo", "1.0", False))

    def test_record_runs_only_after_a_successful_task(self):
        value = self.revision()
        record = rev.record_command(sys.executable, str(ROOT / "web/utils/plugin_revision.py"),
                                    self.records, "demo", "1.0", False, value)
        tail = " && " + " ".join(shlex.quote(a) for a in record)
        subprocess.run(["bash", "-c", "false" + tail], check=False)
        self.assertIsNone(rev.recorded(self.records, "demo", "1.0", False))
        subprocess.run(["bash", "-c", "true" + tail], check=True)
        self.assertEqual(rev.recorded(self.records, "demo", "1.0", False), ("1.0", value))


if __name__ == "__main__":
    unittest.main()
