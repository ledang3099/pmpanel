import ast
import base64
import json
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


def load_function(plugin, name, extra=None):
    '''只取出插件 index.py 中的单个函数, 避免导入整个插件(依赖面板运行环境)'''
    source = (ROOT / 'plugins' / plugin / 'index.py').read_text()
    tree = ast.parse(source)
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ([name] + (extra or []))]
    module = ast.Module(body=nodes, type_ignores=[])
    ns = {'sys': sys, 're': re, 'os': __import__('os')}
    exec(compile(module, str(plugin), 'exec'), ns)
    return ns


def run_get_args(ns, argv):
    saved = sys.argv
    sys.argv = ['index.py', 'func'] + argv
    try:
        return ns['getArgs']()
    finally:
        sys.argv = saved


class DbPluginArgsTests(unittest.TestCase):
    PLUGINS = ['mysql', 'mariadb', 'mysql-community']

    def test_plugin_page_json_with_multiple_ips(self):
        # 插件页面: JSON 经面板按 shell 规则拆分后引号丢失, 多个 IP 含逗号
        for p in self.PLUGINS:
            ns = load_function(p, 'getArgs')
            args = run_get_args(ns, ['{dataAccess:ip,address:192.168.1.10,10.0.0.5,access:192.168.1.10,10.0.0.5,username:pmacc}'])
            self.assertEqual(args['access'], '192.168.1.10,10.0.0.5', p)
            self.assertEqual(args['address'], '192.168.1.10,10.0.0.5', p)
            self.assertEqual(args['username'], 'pmacc', p)

    def test_values_with_spaces_split_into_several_argv(self):
        for p in self.PLUGINS:
            ns = load_function(p, 'getArgs')
            args = run_get_args(ns, ['{access:192.168.1.10,', '10.0.0.5,username:pmacc}'])
            self.assertEqual(args['access'], '192.168.1.10, 10.0.0.5', p)
            self.assertEqual(args['username'], 'pmacc', p)

    def test_database_call_key_value_list(self):
        # 面板数据库页面(Database.call)以 key:value 列表传入, 值可含逗号和冒号
        for p in self.PLUGINS:
            ns = load_function(p, 'getArgs')
            args = run_get_args(ns, ['username:pmacc', 'access:172.16.0.1,172.16.0.2', 'ps:a:b', '_pm:1'])
            self.assertEqual(args, {'username': 'pmacc', 'access': '172.16.0.1,172.16.0.2', 'ps': 'a:b', '_pm': '1'}, p)

    def test_empty_args(self):
        for p in self.PLUGINS:
            ns = load_function(p, 'getArgs')
            self.assertEqual(run_get_args(ns, ['{}']), {}, p)
            self.assertEqual(run_get_args(ns, []), {}, p)


class SupervisorArgsTests(unittest.TestCase):
    def setUp(self):
        self.ns = load_function('supervisor', 'getArgs', ['argsError', 'checkJobFields'])

        class Mw(object):
            @staticmethod
            def returnJson(status, msg, data=None):
                return json.dumps({'status': status, 'msg': msg})
        self.ns['mw'] = Mw

    def b64(self, obj):
        return '{b64:%s}' % base64.b64encode(json.dumps(obj).encode()).decode()

    def test_b64_payload_keeps_spaces_quotes_and_colons(self):
        cmd = '/bin/sh -c "sleep 600; echo a=b:c"'
        args = run_get_args(self.ns, [self.b64({'name': 'job1', 'command': cmd, 'numprocs': 2})])
        self.assertEqual(args['command'], cmd)
        self.assertEqual(args['numprocs'], '2')

    def test_bad_name_rejected(self):
        for bad in ('../../etc/x', 'a b', 'x\ny'):
            with self.assertRaises(SystemExit):
                run_get_args(self.ns, [self.b64({'name': bad})])

    def test_job_fields_validation(self):
        check = self.ns['checkJobFields']
        good = {'user': 'root', 'numprocs': '1', 'path': '/tmp', 'command': 'sleep 1'}
        self.assertIsNone(check(dict(good)))
        self.assertIsNotNone(check(dict(good, command='sleep 1\n[program:evil]')))
        self.assertIsNotNone(check(dict(good, path='relative')))
        self.assertIsNotNone(check(dict(good, numprocs='0')))
        self.assertIsNotNone(check(dict(good, user='no-such-user-pmtest')))


class PhpPluginArgsTests(unittest.TestCase):
    '''PHP 插件: sys.argv 为 [index.py, func, 版本, 参数...]'''

    def setUp(self):
        self.ns = load_function('php', 'getArgs')

    def run_args(self, argv):
        saved = sys.argv
        sys.argv = ['index.py', 'install_lib', '85'] + argv
        try:
            return self.ns['getArgs']()
        finally:
            sys.argv = saved

    def test_frontend_install_lib_payload(self):
        # 前端 installPHPLib 提交 name/version/type 三个字段
        args = self.run_args(['{name:pcntl,version:85,type:1}'])
        self.assertEqual(args, {'name': 'pcntl', 'version': '85', 'type': '1'})

    def test_single_field_still_works(self):
        self.assertEqual(self.run_args(['{max:60}']), {'max': '60'})
        self.assertEqual(self.run_args(['{}']), {})


if __name__ == '__main__':
    unittest.main()
