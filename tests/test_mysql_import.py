"""MySQL import/backup helper: nothing is silently skipped or truncated."""
import gzip
import importlib.util
import io
import os
from pathlib import Path
import stat
import tarfile
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("mysql_import", ROOT / "web/utils/mysql_import.py")
mi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mi)

# 假的 mysql 客户端: 把收到的 SQL 写到 $FAKE_OUT, 参数写到 $FAKE_OUT.args, 密码写到 $FAKE_OUT.pwd;
# 遇到 "BOOM" 时像真 mysql 一样报错退出
FAKE_MYSQL = """#!/bin/sh
# 导入后的 ANALYZE 等 -e 查询不记录
for a in "$@"; do [ "$a" = "-e" ] && { echo "$@" >> "$FAKE_OUT.queries"; exit 0; }; done
printf '%s\\n' "$@" > "$FAKE_OUT.args"
printf '%s' "$MYSQL_PWD" > "$FAKE_OUT.pwd"
cat > "$FAKE_OUT"
if grep -q BOOM "$FAKE_OUT"; then echo "ERROR 1064 (42000) at line 3: syntax error near BOOM" >&2; exit 1; fi
exit 0
"""

# 假的 mysqldump: 输出一段 SQL; FAKE_DUMP_FAIL=1 时输出一半后像 5.7 那样报 Error 2020 退出
FAKE_DUMP = """#!/bin/sh
printf '%s\\n' "$@" > "$FAKE_OUT.args"
echo "CREATE TABLE t (id INT);"
echo "INSERT INTO t VALUES (1);"
if [ "$FAKE_DUMP_FAIL" = 1 ]; then
  echo "mysqldump: Error 2020: Got packet bigger than 'max_allowed_packet' bytes when dumping table t at row: 4" >&2
  exit 3
fi
echo "-- Dump completed"
"""

SQL = b"CREATE TABLE t (id INT, s VARCHAR(20));\n" + b"".join(
    b"INSERT INTO t VALUES (%d, '\xe7\x94\xa8\xe6\x88\xb7\xf0\x9f\x98\x80');\n" % i for i in range(20000))


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.files = self.dir / "files"
        self.files.mkdir()
        self.out = self.dir / "received.sql"
        self.mysql = self.script("mysql", FAKE_MYSQL)
        self.dump = self.script("mysqldump", FAKE_DUMP)
        os.environ["FAKE_OUT"] = str(self.out)
        self.addCleanup(os.environ.pop, "FAKE_OUT", None)

    def script(self, name, body):
        p = self.dir / name
        p.write_text(body)
        p.chmod(p.stat().st_mode | stat.S_IXUSR)
        return str(p)

    def received(self):
        return self.out.read_bytes()


class ImportTests(Base):
    def test_plain_gz_zip_tar_are_streamed_completely(self):
        (self.files / "a.sql").write_bytes(SQL)
        with gzip.open(self.files / "a.sql.gz", "wb") as f:
            f.write(SQL)
        half = len(SQL) // 2
        with zipfile.ZipFile(self.files / "a.zip", "w") as z:
            z.writestr("2_rest.sql", SQL[half:])
            z.writestr("1_head.sql", SQL[:half])
            z.writestr("readme.txt", "ignored")
        with tarfile.open(self.files / "a.tar.gz", "w:gz") as t:
            info = tarfile.TarInfo("dump.sql")
            info.size = len(SQL)
            t.addfile(info, io.BytesIO(SQL))
        for name in ("a.sql", "a.sql.gz", "a.zip", "a.tar.gz"):
            ok, msg = mi.run_import(str(self.files), name, "shop", self.mysql, password="p@ss word")
            self.assertTrue(ok, (name, msg))
            got = self.received().replace(b"\n", b"")
            self.assertEqual(got, SQL.replace(b"\n", b""), name)

    def test_password_via_env_and_no_force(self):
        (self.files / "a.sql").write_bytes(SQL)
        mi.run_import(str(self.files), "a.sql", "shop", self.mysql, password="s3cret!", defaults_file="/etc/my.cnf")
        args = Path(str(self.out) + ".args").read_text().splitlines()
        self.assertEqual(args[0], "--defaults-file=/etc/my.cnf")
        self.assertIn("--max-allowed-packet=1073741824", args)
        self.assertNotIn("-f", args)
        self.assertNotIn("--force", args)
        self.assertFalse(any("s3cret" in a for a in args))
        self.assertEqual(Path(str(self.out) + ".pwd").read_text(), "s3cret!")
        self.assertEqual(args[-2:], ["--", "shop"])
        # 导入成功后刷新统计信息
        self.assertIn("information_schema.tables", Path(str(self.out) + ".queries").read_text())

    def test_sql_error_is_reported(self):
        (self.files / "bad.sql").write_bytes(b"CREATE TABLE a (id INT);\nINSERT INTO a VALUES (1);\nBOOM;\n")
        ok, msg = mi.run_import(str(self.files), "bad.sql", "shop", self.mysql)
        self.assertFalse(ok)
        self.assertIn("ERROR 1064", msg)

    def test_truncated_gzip_is_reported(self):
        buf = io.BytesIO()
        with gzip.GzipFile(fileobj=buf, mode="wb") as f:
            f.write(SQL)
        data = buf.getvalue()
        (self.files / "half.sql.gz").write_bytes(data[:len(data) // 2])
        ok, msg = mi.run_import(str(self.files), "half.sql.gz", "shop", self.mysql)
        self.assertFalse(ok)
        self.assertIn("不完整", msg)

    def test_zip_without_sql(self):
        with zipfile.ZipFile(self.files / "x.zip", "w") as z:
            z.writestr("notes.txt", "x")
        ok, msg = mi.run_import(str(self.files), "x.zip", "shop", self.mysql)
        self.assertFalse(ok)

    def test_rejects_bad_names_symlinks_and_traversal(self):
        (self.dir / "outside.sql").write_bytes(b"SELECT 1;")
        os.symlink(self.dir / "outside.sql", self.files / "link.sql")
        for name, db in (("link.sql", "shop"), ("../outside.sql", "shop"), ("a.sql", "x`y"),
                         ("a b.sql", "shop"), ("a.txt", "shop"), ("missing.sql", "shop")):
            ok, _ = mi.run_import(str(self.files), name, db, self.mysql)
            self.assertFalse(ok, (name, db))
        self.assertFalse(self.out.exists())

    def test_progress_reaches_total(self):
        with gzip.open(self.files / "a.sql.gz", "wb") as f:
            f.write(SQL)
        seen = []
        path = str(self.files / "a.sql.gz")
        ok, _ = mi.import_sql_file(path, "shop", self.mysql, progress=lambda d, t: seen.append((d, t)))
        self.assertTrue(ok)
        self.assertEqual(seen[-1], (os.path.getsize(path), os.path.getsize(path)))


class DumpTests(Base):
    def test_success_writes_complete_gzip(self):
        target = self.files / "db_shop_20260101_000000.sql.gz"
        ok, msg = mi.dump_database(self.dump, "shop", str(target), password="pw", defaults_file="/etc/my.cnf",
                                   extra=["--set-gtid-purged=OFF"])
        self.assertTrue(ok, msg)
        with gzip.open(target) as f:
            self.assertIn(b"-- Dump completed", f.read())
        args = Path(str(self.out) + ".args").read_text().splitlines()
        self.assertEqual(args[0], "--defaults-file=/etc/my.cnf")
        for flag in ("--max-allowed-packet=1073741824", "--default-character-set=utf8mb4", "--routines",
                     "--events", "--triggers", "--single-transaction", "--set-gtid-purged=OFF"):
            self.assertIn(flag, args)
        self.assertFalse(any("pw" == a for a in args))

    def test_failure_leaves_no_file(self):
        os.environ["FAKE_DUMP_FAIL"] = "1"
        self.addCleanup(os.environ.pop, "FAKE_DUMP_FAIL", None)
        target = self.files / "db_shop.sql.gz"
        ok, msg = mi.dump_database(self.dump, "shop", str(target))
        self.assertFalse(ok)
        self.assertIn("Error 2020", msg)
        self.assertEqual(list(self.files.iterdir()), [])

    def test_table_backup_skips_routines(self):
        target = self.files / "db_shop@t.sql.gz"
        ok, _ = mi.dump_database(self.dump, "shop", str(target), table="orders")
        self.assertTrue(ok)
        args = Path(str(self.out) + ".args").read_text().splitlines()
        self.assertEqual(args[-2:], ["shop", "orders"])
        self.assertNotIn("--routines", args)
        ok, _ = mi.dump_database(self.dump, "shop", str(target), table="a;b")
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
