import unittest

from waf_helper import WafTestCase, build_mmdb

from utils.waf import geo as G
from utils.waf import policy as P
from utils.waf import rules as R
from utils.waf import store


class WafPolicyTests(WafTestCase):
    def test_settings_validation(self):
        cfg = P.load_config()
        self.assertFalse(cfg['on'])
        cfg = P.update_config(cfg, {'mode': 'strict', 'block_status': '444', 'cc': {'limit': '50'},
                                    'cc_exempt': '^/api/ping$\n', 'rate': {'on': '1', 'rate': 5}})
        self.assertEqual((cfg['mode'], cfg['block_status'], cfg['cc']['limit'], cfg['cc']['window']),
                         ('strict', 444, 50, 60))
        self.assertEqual(cfg['cc_exempt'], ['^/api/ping$'])
        self.assertTrue(cfg['rate']['on'])
        for bad in ({'mode': 'off'}, {'block_status': 302}, {'cc': {'limit': 1}}, {'cc': {'window': 'x'}},
                    {'cc_exempt': ['.*']}, {'log_keep_days': 0}):
            with self.assertRaises(P.PolicyError, msg=bad):
                P.update_config(cfg, bad)

    def test_sites_must_exist_and_modes_compile(self):
        cfg = P.update_config(P.load_config(), {'on': True, 'mode': 'standard', 'rate': {'on': 1}})
        known = {'a.test': '/www/a', 'b.test': '/www/b', 'c.test': '/www/c', 'd.test': '/www/d'}
        sites = P.set_sites({}, ['a.test'], {'on': True}, known)
        sites = P.set_sites(sites, ['b.test'], {'on': True, 'mode': 'loose'}, known)
        sites = P.set_sites(sites, ['c.test'], {'on': True, 'mode': 'strict', 'cc': {'limit': 30, 'ban': 0},
                                                'exempt': ['^/hook$']}, known)
        sites = P.set_sites(sites, ['d.test'], {'on': False}, known)
        with self.assertRaises(P.PolicyError):
            P.set_sites(sites, ['evil.test'], {'on': True}, known)
        with self.assertRaises(P.PolicyError):
            P.set_sites(sites, ['a.test'], {'mode': 'off'}, known)
        data = R.load()
        R.add(data, 'ip_black', {'pattern': '198.51.100.0/24'})
        R.add(data, 'ip_black', {'pattern': '203.0.113.1', 'ttl_hours': 1}, now=100)
        R.add(data, 'ip_white', {'pattern': '2001:db8::/32', 'mode': 'allow'})
        R.add(data, 'region', {'pattern': 'ZZ'})
        out = P.compile_policy(cfg, sites, data, geo_ready=False, now=10 ** 9)
        self.assertEqual(set(out['sites']), {'a.test', 'b.test', 'c.test'})
        a, b, c = out['sites']['a.test'], out['sites']['b.test'], out['sites']['c.test']
        self.assertEqual(a['cc']['limit'], 120)
        self.assertTrue(a['rate'] and a['freq'] and not a['empty_ua'])
        self.assertFalse(b['cc'] or b['rate'] or b['freq'])
        self.assertTrue(c['empty_ua'] and c['methods'])
        self.assertEqual((c['cc']['limit'], c['cc']['ban']), (30, 0))
        self.assertEqual(c['exempt'], ['^/hook$'])
        self.assertIn('c6336400', out['black']['4']['24'])
        self.assertNotIn('32', out['black']['4'])  # expired temporary ban is not compiled
        self.assertIn('20010db8' + '0' * 24, out['white']['6']['32'])
        self.assertEqual(out['region'], {})
        self.assertIn('ZZ', P.compile_policy(cfg, sites, data, geo_ready=True)['region'])
        self.assertIn('sqli', out['rules'])
        self.assertTrue(all(f['rate'] > 0 for f in out['freq']))
        self.assertIn('严格', P.preview(cfg, sites, data, 'c.test'))


class WafGeoTests(WafTestCase):
    def _db(self):
        return build_mmdb([
            ('192.0.2.0/24', {'country': {'iso_code': 'ZZ'}}),
            ('198.51.100.0/25', {'country': {'iso_code': 'ZZ'}}),
            ('198.51.100.128/25', {'country': {'iso_code': 'ZZ'}}),
            ('203.0.113.0/24', {'registered_country': {'iso_code': 'yy'}}),
            ('8.8.8.0/24', {'country': {'iso_code': 'US'}}),
            ('2001:db8::/32', {'country': {'iso_code': 'ZZ'}}),
        ])

    def test_reader_lookup_and_ranges(self):
        reader = G.Reader(self._db())
        self.assertEqual(G.country_of(reader.lookup('192.0.2.77')), 'ZZ')
        self.assertEqual(G.country_of(reader.lookup('::ffff:192.0.2.1')), 'ZZ')
        self.assertEqual(G.country_of(reader.lookup('203.0.113.5')), 'YY')
        self.assertIsNone(reader.lookup('10.0.0.1'))
        self.assertEqual(G.country_of(reader.lookup('2001:db8::1')), 'ZZ')
        ranges = G.compile_ranges(reader, ['ZZ'])
        self.assertEqual(ranges['4'], [['c0000200', 'c00002ff', 'ZZ'], ['c6336400', 'c63364ff', 'ZZ']])
        self.assertEqual(ranges['6'], [['20010db8' + '0' * 24, '20010db8' + 'f' * 24, 'ZZ']])

    def test_install_and_build(self):
        with self.assertRaises(G.GeoError):
            G.install(b'not a database')
        info = G.install(self._db())
        self.assertTrue(info['ready'])
        self.assertEqual(info['type'], 'Test-Country')
        self.assertEqual(G.build(['ZZ']), 3)
        self.assertEqual(store.read_json('geo.json')['4'][0][2], 'ZZ')
        self.assertEqual(G.build([]), 0)

    def test_rejects_truncated_database(self):
        db = self._db()
        with self.assertRaises(G.GeoError):
            G.Reader(db[:40] + db[-200:])


class WafAliasTests(WafTestCase):
    def test_bound_domains_follow_parent_site(self):
        cfg = P.load_config()
        sites = {'a.test': {'on': True, 'mode': 'inherit'}, 'b.test': {'on': False}}
        aliases = {'sub.a.test': 'a.test', 'sub.b.test': 'b.test', 'a.test': 'b.test', 'x.test': 'gone.test'}
        out = P.compile_policy(cfg, sites, R.load(), aliases=aliases)
        self.assertEqual(out['alias'], {'sub.a.test': 'a.test'})
        self.assertEqual(P.compile_policy(cfg, sites, R.load())['alias'], {})

if __name__ == '__main__':
    unittest.main()
