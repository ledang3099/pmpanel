from contextlib import nullcontext
import importlib.util
from pathlib import Path
import tempfile
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location(
    "mailserver_plugin", Path(__file__).resolve().parents[1] / "plugins/mailserver/index.py"
)
mail = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mail)


class MailServerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        patcher = patch.object(mail, "ROOT", root)
        patcher.start()
        self.addCleanup(patcher.stop)
        (root / "config").mkdir()
        (root / "version.pl").touch()
        self.call("domain_add", domain="example.test")

    def call(self, action, **args):
        return mail.dispatch({"action": action, "args": args})

    def create_accounts(self):
        with patch.object(mail, "run", return_value=SimpleNamespace(stdout="$6$fixture")) as openssl:
            for local in ("sender", "recipient"):
                self.call("account", operation="add", address=f"{local}@example.test", password="fixture-passphrase")
            self.assertEqual(openssl.call_args.kwargs["stdin"], "fixture-passphrase\n")
            self.assertNotIn("fixture-passphrase", openssl.call_args.args)

    def test_mailbox_and_alias_lifecycle(self):
        self.create_accounts()
        self.call("account", operation="disable", address="sender@example.test")
        self.assertTrue(mail.list_accounts()[1]["disabled"])
        self.call("alias", source="@example.test", target="recipient@example.test")
        with self.assertRaises(ValueError):
            self.call("account", operation="delete", address="recipient@example.test")
        self.call("alias", operation="delete", source="@example.test")
        self.call("account", operation="delete", address="recipient@example.test")
        with self.assertRaises(ValueError):
            self.call("domain_delete", domain="example.test")
        with self.assertRaises(ValueError):
            self.call("account", operation="delete", address="sender@example.test")

    def test_local_docker_publish_and_public_tls_requirement(self):
        self.create_accounts()
        with patch.object(mail, "container", return_value=None):
            with self.assertRaises(ValueError):
                self.call("configure", host="mail.example.test", local="0")
            self.call("configure", host="mail.example.test", local="1")
            with patch.object(mail, "docker") as docker, patch.object(mail, "run"):
                self.call("start")
                args = docker.call_args.args
                self.assertIn("127.0.0.1:2525:25", args)
                self.assertIn("127.0.0.1:1993:993", args)
                self.assertIn("PERMIT_DOCKER=none", args)
                self.assertIn(mail.IMAGE, args)

    def test_mail_list_and_plain_text_detail(self):
        self.create_accounts()
        inbox = mail.ROOT / "mail/example.test/recipient/new"
        inbox.mkdir(parents=True)
        (inbox / "opaque-id").write_bytes(
            b"From: sender@example.test\nTo: recipient@example.test\n"
            b"Subject: Delivery\nContent-Type: text/plain; charset=utf-8\n\nhello\n"
        )
        result = self.call("messages", address="recipient@example.test")
        self.assertEqual(result["total"], 1)
        detail = self.call("messages", address="recipient@example.test", id=result["rows"][0]["id"])
        self.assertEqual(detail["body"], "hello\n")

    def test_mail_acme_issue_and_skip_renewal(self):
        host = "mail.example.test"
        home = mail.ROOT / "client"
        home.mkdir()
        (home / "acme.sh").touch()
        source = mail.ROOT / "acme" / (host + "_ecc")
        source.mkdir(parents=True)
        (source / "fullchain.cer").write_text("fixture certificate")
        (source / (host + ".key")).write_text("fixture key")
        (source / (host + ".conf")).touch()
        fake_db = SimpleNamespace(where=lambda *_: fake_db, field=lambda *_: fake_db, select=lambda: [])
        client = SimpleNamespace(request_lock=lambda _: nullcontext(), run_acme=lambda *_: 0)
        modules = {"core": SimpleNamespace(mw=SimpleNamespace(getAcmeDir=lambda: str(home), M=lambda _: fake_db)),
                   "utils": SimpleNamespace(site_acme=client), "thisdb": SimpleNamespace()}
        with patch.dict(sys.modules, modules), patch.object(sys, "path", list(sys.path)), \
                patch.object(mail.shutil, "which", return_value="/usr/bin/socat"), \
                patch.object(mail, "install_certificate") as install, \
                patch.object(client, "run_acme", return_value=0) as execute:
            result = self.call("tls_issue", host=host)
            self.assertFalse(result["skipped"])
            command = execute.call_args.args[2]
            self.assertIn("--standalone", command)
            self.assertIn("--config-home", command)
            install.assert_called_once_with("fixture certificate", "fixture key", host)
            destination = mail.ROOT / "config" / "pmpanel-tls"
            destination.mkdir()
            (destination / "certificate.pem").write_text("fixture certificate\n")
            execute.return_value = 2
            with patch.object(mail, "certificate_info", return_value="expiry"):
                self.assertEqual(self.call("tls_renew", host=host), {"skipped": True, "certificate": "expiry"})
            self.assertIn("--renew", execute.call_args.args[2])
            install.assert_called_once()
            execute.return_value = 1
            with self.assertRaisesRegex(ValueError, "ACME 验证失败"):
                self.call("tls_renew", host=host)
            self.assertEqual((destination / "certificate.pem").read_text(), "fixture certificate\n")

    def test_ip_reputation_uses_host_egress_or_public_override(self):
        with patch.object(mail, "run", return_value=SimpleNamespace(stdout="1.1.1.1\n")) as fetch:
            self.assertEqual(self.call("ip_reputation"), {"ip": "1.1.1.1"})
            self.assertEqual(fetch.call_args.args[-1], "https://ifconfig.me/ip")
            self.assertEqual(self.call("ip_reputation", ip="2606:4700:4700::1111"),
                             {"ip": "2606:4700:4700::1111"})
            for invalid in ("192.168.1.1", "127.0.0.1", "224.0.0.1", "not-an-ip"):
                with self.assertRaises(ValueError):
                    self.call("ip_reputation", ip=invalid)
            self.assertEqual(fetch.call_count, 1)

    def test_delivery_outcomes(self):
        log = (
            "2026-12-01T01:00:00Z postfix/lmtp[10]: status=sent (saved)\n"
            "2026-12-01T02:00:00Z postfix/smtp[11]: status=sent (accepted)\n"
            "2026-12-01T03:00:00Z postfix/smtp[11]: status=deferred (try later)\n"
            "2026-12-02T02:00:00Z postfix/smtp[12]: status=bounced (unknown user)\n"
        )
        with patch.object(mail, "docker", return_value=SimpleNamespace(stdout=log, stderr="")):
            result = self.call("logs", days=7, query="accepted")
        self.assertEqual(result["counts"], {"local": 1, "remote": 1, "deferred": 1, "bounced": 1})
        self.assertEqual(result["daily"]["2026-12-01"]["local"], 1)
        self.assertEqual(len(result["events"]), 1)


if __name__ == "__main__":
    unittest.main()
