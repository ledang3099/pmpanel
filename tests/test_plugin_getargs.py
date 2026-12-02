import ast
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


def load_funcs(plugin, names):
    '''只取插件 index.py 中的指定函数(不导入整个模块, 避免依赖面板环境)'''
    src = (ROOT / 'plugins' / plugin / 'index.py').read_text(encoding='utf-8')
    tree = ast.parse(src)
    ns = {'sys': sys, 're': re}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in names:
            exec(compile(ast.Module(body=[node], type_ignores=[]), plugin, 'exec'), ns)
    return ns


def plugins_with_single_arg_bug():
    '''仍然只按第一个冒号拆分单个 JSON 参数的插件(会漏掉第一个之后的字段)'''
    bad = []
    for f in sorted((ROOT / 'plugins').glob('*/index.py')):
        s = f.read_text(encoding='utf-8')
        m = re.search(r"def getArgs\(\):\n(.*?)\n(?=\S)", s, re.S)
        if not m:
            continue
        single = re.search(r"if args_len == 1:\n(.*?)elif", m.group(1), re.S)
        if single and "split(',')" not in single.group(1) and "split(':', 1)" in single.group(1):
            bad.append(f.parent.name)
    return bad


class PluginGetArgsTests(unittest.TestCase):
    def test_no_plugin_drops_fields(self):
        self.assertEqual(plugins_with_single_arg_bug(), [])

    def test_multi_field_json_argument(self):
        for plugin, offset in (('gitea', 2), ('gogs', 2), ('docker', 2), ('op_waf', 2), ('rapira', 3)):
            get_args = load_funcs(plugin, {'getArgs'})['getArgs']
            saved = sys.argv
            try:
                sys.argv = ['x'] * offset + ['{page:2,page_size:5,search:a,b}']
                self.assertEqual(get_args(), {'page': '2', 'page_size': '5', 'search': 'a,b'}, plugin)
                sys.argv = ['x'] * offset + ['{name:x,command:echo', 'a:b}']
                self.assertEqual(get_args(), {'name': 'x', 'command': 'echo a:b'}, plugin)
                sys.argv = ['x'] * offset + ['page:1', 'page_size:10']
                self.assertEqual(get_args(), {'page': '1', 'page_size': '10'}, plugin)
                sys.argv = ['x'] * offset + ['{}']
                self.assertEqual(get_args(), {}, plugin)
            finally:
                sys.argv = saved

    def test_gitea_paging_and_user_name(self):
        for plugin in ('gitea', 'gogs'):
            ns = load_funcs(plugin, {'pageArgs', 'validUserName'})
            self.assertEqual(ns['pageArgs']({'page': '3', 'page_size': '10'}), (3, 10))
            self.assertEqual(ns['pageArgs']({'page': '0', 'page_size': '999'}), (1, 100))
            self.assertEqual(ns['pageArgs']({'page': 'x'}, 5), (1, 5))
            self.assertTrue(ns['validUserName']('dev-team.1'))
            self.assertFalse(ns['validUserName']('../root'))
            self.assertFalse(ns['validUserName']('a/b'))


if __name__ == '__main__':
    unittest.main()
