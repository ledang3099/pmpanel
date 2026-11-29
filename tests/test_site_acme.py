import importlib.util
from pathlib import Path
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('site_acme', ROOT / 'web/utils/site_acme.py')
acme = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(acme)


class AcmeSiteTests(unittest.TestCase):
    def test_challenge_is_inserted_before_redirects_and_is_idempotent(self):
        original = 'server {\n    return 301 https://example.net$request_uri;\n}'
        configured = acme.challenge_config(original, '/srv/acme/site')
        self.assertLess(configured.index('break;'), configured.index('return 301'))
        self.assertIn('location ^~ /.well-known/acme-challenge/', configured)
        self.assertEqual(configured, acme.challenge_config(configured, '/srv/acme/site'))

    def test_manual_dns_uses_each_challenge_name(self):
        log = """Domain: '_acme-challenge.example.test'
TXT value: 'first'
Domain: '_acme-challenge.dev.example.test'
TXT value: 'second'"""
        records = acme.manual_dns_records(log)
        self.assertEqual([(r['domain'], r['val']) for r in records],
                         [('_acme-challenge.example.test', 'first'),
                          ('_acme-challenge.dev.example.test', 'second')])

    def test_renewal_state_only_changes_for_acme_certificate_contents(self):
        with tempfile.TemporaryDirectory() as temp:
            server = Path(temp)
            home = server / 'acme'
            source = home / 'primary.example.test_ecc' / 'fullchain.cer'
            source.parent.mkdir(parents=True)
            source.write_text('first certificate')
            deployed = server / 'web_conf/ssl/a.example.test/fullchain.pem'
            deployed.parent.mkdir(parents=True)
            deployed.symlink_to(source)
            unmanaged = deployed.parent.parent / 'b.example.test/fullchain.pem'
            unmanaged.parent.mkdir()
            unmanaged.write_text('manual certificate')
            initial = acme.certificate_state(server, home)
            self.assertEqual(set(initial), {deployed})
            self.assertEqual(acme.managed_sources(home, deployed), ('primary.example.test', True))
            source.write_text('renewed certificate')
            self.assertNotEqual(initial, acme.certificate_state(server, home))


if __name__ == '__main__':
    unittest.main()
