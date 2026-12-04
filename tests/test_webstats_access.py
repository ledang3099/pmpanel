from datetime import datetime
import gzip
import importlib.util
from pathlib import Path
import tempfile
import unittest


spec = importlib.util.spec_from_file_location(
    "access_analytics", Path(__file__).resolve().parents[1] / "plugins/webstats/access_analytics.py"
)
analytics = importlib.util.module_from_spec(spec)
spec.loader.exec_module(analytics)


class AccessAnalyticsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.runtime = self.root / "state"
        self.site = "example.test"
        self.log = self.root / (self.site + ".log")
        self.today = datetime.now().astimezone().strftime("%d/%b/%Y:%H:%M:%S %z")

    def line(self, path, ua="Browser", ip="192.0.2.9", status=200, size=128):
        return f'{ip} - - [{self.today}] "GET {path} HTTP/1.1" {status} {size} "-" "{ua}" "1.2.3.4" "0.123"\n'

    def call(self, action="overview", **args):
        return analytics.run_action(self.runtime, self.root, [self.site], {"site": self.site, **args}, action)

    def test_measures_and_filters(self):
        self.log.write_text(
            self.line("/app?secret=value") + self.line("/bundle.js") +
            self.line("/crawler", ua="Googlebot") + self.line("/oops", ua="Other", status=503) + "invalid\n"
        )
        report = self.call()
        self.assertEqual(report["invalid"], 1)
        total = report["total"]
        self.assertEqual((total["requests"], total["ips"], total["uv"], total["pv"], total["bytes"], total["bots"]),
                         (4, 1, 2, 1, 512, 1))
        self.assertEqual(total["http5xx"], 1)
        rows = self.call("logs", status="5xx", slow="100")["rows"]
        self.assertEqual(rows[0]["path"], "/oops")
        self.assertEqual(rows[0]["ip"], "192.0.2.9")
        self.assertEqual(self.call("logs", keyword="/app")["rows"][0]["path"], "/app")

    def test_first_import_then_rename_gzip_and_resume_after_partial_line(self):
        original = self.line("/original")
        partial = self.line("/partial")
        self.log.write_text(original + partial[:50])
        self.assertEqual(self.call()["total"]["requests"], 1)
        with self.log.open("a") as file:
            file.write(partial[50:])
        renamed = self.log.with_name(self.log.name + ".1")
        self.log.rename(renamed)
        self.log.write_text(self.line("/new"))
        self.assertEqual(self.call()["total"]["requests"], 3)
        with gzip.open(str(renamed) + ".gz", "wt") as file:
            file.write(original + partial)
        renamed.unlink()
        self.assertEqual(self.call()["total"]["requests"], 3)

    def test_copytruncate_does_not_resurrect_deleted_ranges(self):
        raw = self.line("/original")
        self.log.write_text(raw)
        self.assertEqual(self.call()["total"]["requests"], 1)
        self.log.with_name(self.log.name + ".1").write_text(raw)
        self.log.write_text(self.line("/after-truncate"))
        self.assertEqual(self.call()["total"]["requests"], 2)
        today = datetime.now().date().isoformat()
        result = self.call("delete", start=today, end=today, confirm=self.site)
        self.assertEqual(result["deleted"], 2)
        with self.log.open("a") as file:
            file.write(self.line("/late"))
        self.assertEqual(self.call()["total"]["requests"], 0)

    def test_clear_and_symlink_rejection(self):
        self.log.write_text(self.line("/sample"))
        analytics.clear_raw(self.log)
        self.assertEqual(self.log.stat().st_size, 0)
        link = self.root / "link.log"
        link.symlink_to(self.log)
        with self.assertRaises(OSError):
            analytics.clear_raw(link)
