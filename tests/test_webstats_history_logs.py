"""Access log pages must survive history_logs.db files written by older WebStats releases."""
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/webstats"

spec = importlib.util.spec_from_file_location("webstats_report_history", PLUGIN / "report.py")
report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report)

OLD_SCHEMA = ("CREATE TABLE web_logs(time INTEGER, ip TEXT, domain TEXT, method TEXT, status_code INTEGER,"
              " uri TEXT, body_length INTEGER, referer TEXT, user_agent TEXT, is_spider INTEGER,"
              " protocol TEXT, request_time INTEGER)")


def execute_on(db):
    """The panel's originExecute(): a cursor, or an "error: ..." string."""
    def execute(sql, params=()):
        try:
            return db.execute(sql, params)
        except Exception as ex:
            return "error: " + str(ex)
    return execute


class LogSourceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.db = sqlite3.connect(self.path / "logs.db")
        self.addCleanup(self.db.close)
        self.db.executescript((PLUGIN / "conf/init.sql").read_text())
        self.now = int(time.time())
        self.db.execute("INSERT INTO web_logs(time,ip,method,status_code,uri) VALUES(?,?,?,?,?)",
                        (self.now, "192.0.2.1", "GET", 200, "/new"))
        self.db.commit()

    def history(self, schema, rows=()):
        with sqlite3.connect(self.path / "history_logs.db") as db:
            if schema:
                db.execute(schema)
                if rows:
                    db.executemany("INSERT INTO web_logs(time,ip,method,status_code,uri) VALUES(?,?,?,?,?)", rows)

    def query(self, source):
        sql = "SELECT " + ",".join(report.LOG_COLUMNS) + " FROM " + (source or "web_logs") + " ORDER BY time"
        return [dict(zip(report.LOG_COLUMNS, row)) for row in self.db.execute(sql)]

    def test_plain_table_without_history(self):
        self.assertIsNone(report.log_source(execute_on(self.db), self.path))

    def test_old_history_schema_is_merged_by_column_name(self):
        self.history(OLD_SCHEMA, [(self.now - 86400, "192.0.2.2", "POST", 404, "/old")])
        # The pre-fix query: what the page ran before, and why it crashed.
        self.db.execute("ATTACH DATABASE ? AS probe", (str(self.path / "history_logs.db"),))
        with self.assertRaises(sqlite3.OperationalError):
            self.db.execute("SELECT * FROM web_logs UNION ALL SELECT * FROM probe.web_logs").fetchall()
        self.db.execute("DETACH DATABASE probe")

        rows = self.query(report.log_source(execute_on(self.db), self.path))
        self.assertEqual([r["uri"] for r in rows], ["/old", "/new"])
        self.assertEqual((rows[0]["client_port"], rows[0]["ip_list"], rows[0]["scheme"]), (-1, "", None))

    def test_unusable_history_is_skipped(self):
        for schema in (None, "CREATE TABLE web_logs(ip TEXT)"):
            with self.subTest(schema=schema):
                os.remove(self.path / "history_logs.db") if (self.path / "history_logs.db").exists() else None
                db = sqlite3.connect(self.path / "logs.db")
                self.addCleanup(db.close)
                self.history(schema)
                source = report.log_source(execute_on(db), self.path)
                self.assertIsNone(source)

    def test_history_can_be_left_out(self):
        self.history(OLD_SCHEMA, [(1, "192.0.2.2", "GET", 200, "/old")])
        self.assertIsNone(report.log_source(execute_on(self.db), self.path, history=False))

    def test_symlinked_history_is_ignored(self):
        other = self.path / "elsewhere.db"
        with sqlite3.connect(other) as db:
            db.execute(OLD_SCHEMA)
        (self.path / "history_logs.db").symlink_to(other)
        self.assertIsNone(report.log_source(execute_on(self.db), self.path))

    def test_overview_details_accept_old_history(self):
        self.history(OLD_SCHEMA, [(self.now - 10, "192.0.2.2", "GET", 500, "/old")])
        self.db.close()
        result = report.details(self.path, self.now - 100, self.now + 1)
        self.assertEqual((result["logged"], result["http5xx"]), (2, 1))


class GetLogsListTests(unittest.TestCase):
    """End to end through the module the panel's log page calls."""

    @classmethod
    def setUpClass(cls):
        cwd = os.getcwd()
        os.chdir(ROOT)
        try:
            sys.path.insert(0, str(PLUGIN))
            spec = importlib.util.spec_from_file_location("webstats_index_history", PLUGIN / "webstats_index.py")
            cls.module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(cls.module)
        except Exception as ex:  # core.mw needs the panel's runtime dependencies
            raise unittest.SkipTest("webstats_index unavailable: %s" % ex)
        finally:
            os.chdir(cwd)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        runtime = temp.name
        os.makedirs(runtime + "/lua")
        Path(runtime + "/lua/default.json").write_text("{}")
        for name, value in (("getServerDir", runtime), ("getPluginDir", str(PLUGIN))):
            self.addCleanup(setattr, self.module, name, getattr(self.module, name))
            setattr(self.module, name, lambda value=value: value)
        self.site = Path(runtime) / "logs/example.test"
        self.module.pSqliteDb("web_logs", "example.test")
        now = int(time.time())
        with sqlite3.connect(self.site / "logs.db") as db:
            db.execute("INSERT INTO web_logs(time,ip,method,status_code,uri) VALUES(?,?,?,?,?)",
                       (now, "192.0.2.1", "GET", 200, "/new"))
        with sqlite3.connect(self.site / "history_logs.db") as db:
            db.execute(OLD_SCHEMA)
            db.execute("INSERT INTO web_logs(time,ip,method,status_code,uri) VALUES(?,?,?,?,?)",
                       (now - 86400, "192.0.2.2", "GET", 200, "/old"))

    def call(self, **changes):
        args = dict(page="1", page_size="10", site="example.test", tojs="t", method="all", status_code="all",
                    spider_type="normal", request_time="all", request_size="all", query_date="l7",
                    search_uri="", referer="all", referer_url="", ip="")
        args.update(changes)
        return json.loads(self.module.get_logs_list(args))

    def test_history_rows_are_listed(self):
        result = self.call()
        self.assertTrue(result["status"], result)
        self.assertEqual([r["uri"] for r in result["data"]["data"]], ["/new", "/old"])

    def test_bad_arguments_return_errors(self):
        for key, value in (("query_date", "x-y"), ("request_size", "1k"), ("spider_type", "1 or 1"),
                           ("page", "a"), ("site", "a;touch x"), ("site", "../x")):
            with self.subTest(key=key, value=value):
                self.assertFalse(self.call(**{key: value})["status"])

    def test_site_name_never_reaches_a_shell(self):
        with self.assertRaises(ValueError):
            self.module.pSqliteDb("web_logs", "x$(touch pwned)")


if __name__ == "__main__":
    unittest.main()
