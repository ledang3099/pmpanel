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


def json_to_argv():
    '''面板 web/utils/plugin.py 中把 JSON 对象转成 key:value 列表的函数'''
    import json
    src = (ROOT / 'web/utils/plugin.py').read_text(encoding='utf-8')
    ns = {'json': json, 're': re}
    for node in ast.parse(src).body:
        if isinstance(node, ast.FunctionDef) and node.name == 'jsonArgsToArgv':
            exec(compile(ast.Module(body=[node], type_ignores=[]), 'plugin', 'exec'), ns)
    return ns['jsonArgsToArgv']


class PanelArgvTests(unittest.TestCase):
    def test_json_object_keeps_value_boundaries(self):
        conv = json_to_argv()
        self.assertEqual(conv('{"search":"alpha,beta:gamma"}'), ['search:alpha,beta:gamma'])
        self.assertEqual(conv('{"a":"x y","page":2,"ok":true,"n":null}'), ['a:x y', 'page:2', 'ok:true', 'n:null'])
        self.assertEqual(conv('{}'), [])
        # 不确定的情况交还给原来的 shlex 拆分
        self.assertIsNone(conv('{"a":{"b":1}}'))
        self.assertIsNone(conv('{"bad key":"1"}'))
        self.assertIsNone(conv('not json'))
        self.assertIsNone(conv('["a"]'))


class PluginGetArgsTests(unittest.TestCase):
    def test_no_plugin_drops_fields(self):
        self.assertEqual(plugins_with_single_arg_bug(), [])

    def test_every_plugin_reads_panel_argv(self):
        import json
        conv = json_to_argv()
        cases = [{'search': 'alpha,beta:gamma'}, {'a': 'http://h:80/p', 'b': '2'}, {'a': 'x y', 'b': 'z'},
                 {'page': 1, 'ok': True}, {}]
        bad = []
        for f in sorted((ROOT / 'plugins').glob('*/index.py')):
            plugin = f.parent.name
            if plugin == 'supervisor':      # 前端整体 base64 传输, 另有测试
                continue
            src = f.read_text(encoding='utf-8')
            if 'def getArgs' not in src:
                continue
            get_args = load_funcs(plugin, {'getArgs'}).get('getArgs')
            if get_args is None:        # 只有类方法形式的 getArgs, 不走这套协议
                continue
            offset = 3 if 'sys.argv[3:]' in src.split('def getArgs', 1)[1][:200] else 2
            for c in cases:
                expect = {k: (v if isinstance(v, str) else json.dumps(v)) for k, v in c.items()}
                saved = sys.argv
                try:
                    sys.argv = ['x'] * offset + conv(json.dumps(c))
                    got = get_args()
                finally:
                    sys.argv = saved
                if got != expect:
                    bad.append((plugin, c, got))
        self.assertEqual(bad, [])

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
                sys.argv = ['x'] * offset + ['search:alpha,beta:gamma']
                self.assertEqual(get_args(), {'search': 'alpha,beta:gamma'}, plugin)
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


class GitProjectSearchTests(unittest.TestCase):
    def test_project_list_is_filtered_and_sorted(self):
        import os
        import tempfile
        for plugin in ('gitea', 'gogs'):
            with tempfile.TemporaryDirectory() as root:
                for name in ('pear.git', 'apple.git', 'banana.git'):
                    os.makedirs(os.path.join(root, 'dev', name))
                ns = load_funcs(plugin, {'getAllUserProject'})
                ns['os'] = os
                ns['getRootPath'] = lambda: root
                names = [x['name'] for x in ns['getAllUserProject']('dev', 'apple')]
                self.assertEqual(names, ['apple'], plugin)
                names = [x['name'] for x in ns['getAllUserProject']('dev', '')]
                self.assertEqual(names, ['apple', 'banana', 'pear'], plugin)


if __name__ == '__main__':
    unittest.main()
