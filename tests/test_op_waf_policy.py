import importlib.util
from pathlib import Path
import unittest


path = Path(__file__).resolve().parents[1] / 'plugins/op_waf/v1/policy.py'
spec = importlib.util.spec_from_file_location('op_waf_policy', path)
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)


class OpWafPolicyTests(unittest.TestCase):
    def test_default_is_observation_and_optional_limits_are_disabled(self):
        default = policy.normalize({})
        self.assertEqual(default['mode'], 'observe')
        self.assertTrue(default['sqli'] and default['xss'])
        self.assertFalse(default['inspect_body'])
        self.assertFalse(default['content_block'])
        self.assertEqual((default['rate'], default['body_limit'], default['methods']), (0, 0, []))

    def test_cidr_compiles_to_network_address_and_prefix(self):
        compiled = policy.compile_policy({'allow': ['192.0.2.3/25', '192.0.2.8/25', '2001:db8::1/65']})
        self.assertEqual(compiled['allow'], [
            {'family': 4, 'address': 'c0000200', 'prefix': 25},
            {'family': 6, 'address': '20010db8000000000000000000000000', 'prefix': 65},
        ])

    def test_rejects_ambiguous_or_out_of_bounds_settings(self):
        for invalid in ({'mode': 'deny'}, {'rate': True}, {'rate': 10001}, {'burst': -1},
                        {'inspect_body': 1}, {'deny': ['invalid']}, {'allow': ['fe80::1%eth0']},
                        {'methods': ['post']}, {'exceptions': [{'path': '/a?b', 'rule': 'sqli', 'field': ''}]},
                        {'exceptions': [{'path': '/health', 'rule': 'method', 'field': 'q'}]},
                        {'exceptions': [{'path': '/health', 'rule': 'unknown', 'field': ''}]}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                policy.normalize(invalid)

    def test_preserves_exact_path_and_field(self):
        exception = {'path': '/search', 'rule': 'sqli', 'field': 'query'}
        self.assertEqual(policy.compile_policy({'exceptions': [exception]})['exceptions'], [exception])
