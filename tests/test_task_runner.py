"""Background task runner: the progress log gets the output of the whole command chain."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("task_runner", ROOT / "web/utils/task_runner.py")
tr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tr)


class RunLoggedTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.log = self.dir / "panel_exec.log"

    def test_output_of_every_command_in_chain_is_logged(self):
        # 插件安装任务的形态: cd 目录 && bash install.sh ... && 记录指纹
        code = tr.run_logged("cd %s && echo INSTALLER-OUTPUT && echo installer-error >&2 && echo record" % self.dir,
                             str(self.log))
        text = self.log.read_text()
        self.assertEqual(code, 0)
        self.assertIn("INSTALLER-OUTPUT", text)
        self.assertIn("installer-error", text)
        self.assertIn("record", text)
        self.assertNotIn(tr.FAIL_MARK, text)

    def test_failure_appends_exit_code(self):
        code = tr.run_logged("echo compiling && exit 3 && echo never", str(self.log))
        text = self.log.read_text()
        self.assertEqual(code, 3)
        self.assertIn("compiling", text)
        self.assertNotIn("never", text)
        self.assertIn(tr.FAIL_MARK, text)
        self.assertIn("3", text.split(tr.FAIL_MARK, 1)[1])

    def test_log_is_overwritten_and_stdin_is_closed(self):
        self.log.write_text("old task output\n")
        # read 等待输入时不能卡住
        code = tr.run_logged("read x; echo got:$x", str(self.log))
        self.assertEqual(code, 0)
        self.assertEqual(self.log.read_text(), "got:\n")

    def test_trailing_comment_does_not_swallow_redirect(self):
        code = tr.run_logged("echo visible # comment", str(self.log))
        self.assertEqual(code, 0)
        self.assertIn("visible", self.log.read_text())

    def test_timeout(self):
        code = tr.run_logged("sleep 5", str(self.log), timeout=0.5)
        self.assertEqual(code, 124)
        self.assertIn(tr.FAIL_MARK, self.log.read_text())


if __name__ == "__main__":
    unittest.main()
