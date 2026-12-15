"""MySQL plugin entry script: a leftover /www/server/mysql must not turn an install into a silent no-op."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def mysql_user_ok():
    # 脚本会在缺少 mysql 用户时 useradd; 只有非 root(会失败, 无副作用)或用户已存在时才运行
    if os.geteuid() != 0:
        return True
    return subprocess.run(["id", "mysql"], capture_output=True).returncode == 0


@unittest.skipUnless(shutil.which("bash") and mysql_user_ok(), "needs bash and no user creation side effects")
class MysqlInstallGuardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        server = Path(temp.name) / "server"
        plugin = server / "pmpanel/plugins/mysql"
        (plugin / "versions/5.7").mkdir(parents=True)
        # 桩 systemctl: 测试机上可能装着系统自带的 mysql.service(GitHub runner 就有), 不能让它影响测试
        stub = Path(temp.name) / "stub"
        stub.mkdir()
        (stub / "systemctl").write_text("#!/bin/sh\nexit 0\n")
        (stub / "systemctl").chmod(0o755)
        script = (ROOT / "plugins/mysql/install.sh").read_text()
        self.assertIn("PATH=/bin:", script)
        (plugin / "install.sh").write_text(script.replace("PATH=/bin:", "PATH=%s:/bin:" % stub, 1))
        # 版本脚本换成桩: 记录被调用并装出一个 mysql 目录
        (plugin / "versions/5.7/install.sh").write_text(
            "#!/bin/bash\n"
            "serverPath=$(dirname $(dirname $(dirname $(pwd))))\n"
            "echo \"$1\" >> \"$serverPath/version_script_called\"\n"
            "[ \"$1\" = install ] && mkdir -p $serverPath/mysql/bin && echo 5.7 > $serverPath/mysql/version.pl\n"
            "exit 0\n")
        self.server = server
        self.plugin = plugin
        self.mysql = server / "mysql"

    def run_install(self, action="install", version="5.7"):
        return subprocess.run(["bash", "install.sh", action, version], cwd=self.plugin,
                              capture_output=True, text=True, timeout=60)

    def called(self):
        f = self.server / "version_script_called"
        return f.read_text().split() if f.exists() else []

    def make_mysql(self, version, mysqld=True, data=True):
        (self.mysql / "bin").mkdir(parents=True)
        (self.mysql / "version.pl").write_text(version + "\n")
        if mysqld:
            exe = self.mysql / "bin/mysqld"
            exe.write_text("#!/bin/sh\n")
            exe.chmod(0o755)
        if data:
            (self.mysql / "data/shop").mkdir(parents=True)

    def test_other_version_left_behind_fails_loudly(self):
        self.make_mysql("8.0")
        r = self.run_install()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("已存在", r.stderr)
        self.assertEqual(self.called(), [])
        self.assertTrue((self.mysql / "data/shop").is_dir())  # 数据不动

    def test_broken_install_with_data_is_kept_and_reported(self):
        self.make_mysql("5.7", mysqld=False, data=True)
        r = self.run_install()
        self.assertEqual(r.returncode, 1)
        self.assertTrue((self.mysql / "data/shop").is_dir())

    def test_broken_install_is_never_deleted(self):
        # 没有 mysqld、默认 data 为空也不能删: 数据可能在 my.cnf 指定的其它目录
        self.make_mysql("5.7", mysqld=False, data=False)
        (self.mysql / "etc").mkdir()
        (self.mysql / "etc/my.cnf").write_text("[mysqld]\ndatadir = %s/dbfiles\n" % self.mysql)
        (self.mysql / "dbfiles/shop").mkdir(parents=True)
        (self.mysql / "dbfiles/shop/orders.ibd").write_text("rows")
        r = self.run_install()
        self.assertEqual(r.returncode, 1)
        self.assertIn("不会覆盖或删除", r.stderr)
        self.assertEqual((self.mysql / "dbfiles/shop/orders.ibd").read_text(), "rows")
        self.assertEqual(self.called(), [])

    def test_unreadable_leftover_is_kept(self):
        self.make_mysql("5.7", mysqld=False, data=False)
        (self.mysql / "data").mkdir()
        (self.mysql / "data").chmod(0)
        self.addCleanup((self.mysql / "data").chmod, 0o755)
        r = self.run_install()
        self.assertEqual(r.returncode, 1)
        self.assertTrue((self.mysql / "data").is_dir())

    def test_fresh_install_runs_version_script(self):
        r = self.run_install()
        self.assertEqual(self.called(), ["install"])

    def test_uninstall_keeps_data(self):
        self.make_mysql("5.7")
        r = self.run_install("uninstall")
        self.assertEqual(r.returncode, 0)
        self.assertTrue((self.mysql / "data/shop").is_dir())
        self.assertEqual(self.called(), [])


if __name__ == "__main__":
    unittest.main()
