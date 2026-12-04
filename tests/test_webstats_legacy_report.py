from datetime import date, datetime
import importlib.util
from pathlib import Path
import sqlite3
import tempfile
import unittest


spec = importlib.util.spec_from_file_location(
    "webstats_report", Path(__file__).resolve().parents[1] / "plugins/webstats/report.py"
)
report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report)


class WebStatsReportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = report.directory(temp.name, "test.example")
        self.path.mkdir(parents=True)

    def write(self, database, rows):
        with sqlite3.connect(self.path / database) as db:
            db.execute("CREATE TABLE web_logs(time INTEGER,ip TEXT,user_agent TEXT,is_spider INTEGER,"
                       "status_code INTEGER,request_time INTEGER,uri TEXT,referer TEXT,body_length INTEGER)")
            db.executemany("INSERT INTO web_logs VALUES(?,?,?,?,?,?,?,?,?)", rows)

    def test_calendar_presets_and_exclusive_end(self):
        today = date(2026, 1, 7)
        for selection, first, last in (("today", 7, 8), ("yesterday", 6, 7), ("l7", 1, 8)):
            self.assertEqual(report.date_bounds(selection, today),
                             (int(datetime(2026, 1, first).timestamp()), int(datetime(2026, 1, last).timestamp())))
        self.assertEqual(report.date_bounds("1000-2000"), (1000, 2001))

    def test_summary_deduplicates_both_databases_and_purge_keeps_rollups(self):
        row = (100, '192.0.2.1', 'Client', 0, 404, 25, '/page', 'Search', 50)
        self.write("logs.db", [row, (200, '192.0.2.2', 'Robot', 1, 503, 200, '/page', '', 80)])
        self.write("history_logs.db", [row])
        with sqlite3.connect(self.path / "logs.db") as db:
            db.execute("CREATE TABLE request_stat(time INTEGER, req INTEGER)")
            db.execute("INSERT INTO request_stat VALUES(100,3)")
        result = report.details(self.path, 0, 300)
        self.assertEqual((result['logged'], result['unique_ip'], result['estimated_uv']), (3, 2, 1))
        self.assertEqual((result['http4xx'], result['http5xx']), (2, 1))
        self.assertEqual(result['top_paths'][0]['requests'], 3)
        self.assertEqual(report.purge(self.path, 0, 200), 2)
        self.assertEqual(report.details(self.path, 0, 300)['logged'], 1)
        with sqlite3.connect(self.path / "logs.db") as db:
            self.assertEqual(db.execute("SELECT req FROM request_stat").fetchone(), (3,))

    def test_retention_deletes_old_detail_in_both_stores(self):
        row = (100, '192.0.2.1', 'Client', 0, 200, 25, '/old', '', 50)
        self.write("logs.db", [row])
        self.write("history_logs.db", [row])
        with report.maintenance(self.path):
            report.retain(self.path, 101, 100)
            with self.assertRaises(BlockingIOError):
                report.purge(self.path, 0, 200)
        self.assertEqual(report.details(self.path, 0, 200)['logged'], 0)
