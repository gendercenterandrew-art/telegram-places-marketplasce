"""Setup wizard + Crypto Pay guard: digital is Stars-only, always."""
import hashlib
import hmac
import tempfile
import unittest
from pathlib import Path

from app.db import Database
from app.payments import (CryptoPayProvider, PaymentProviderDisabled,
                          PaymentRequest, provider_for)
from app.seed import seed
from app.setup_wizard import run_wizard, save_choice, sells_physical


class SetupWizardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "test.db"))
        seed(self.db)

    def tearDown(self):
        self.db.conn.close()
        self.tmp.cleanup()

    def test_wizard_no_means_digital_only(self):
        answers = iter(["нет", "UA,AT,SK,DE"])
        result = run_wizard(self.db, input_fn=lambda _q: next(answers),
                            print_fn=lambda *_a: None)
        self.assertFalse(result)
        self.assertFalse(sells_physical(self.db))
        self.assertEqual(self.db.get_setting("setup_goods_done"), "1")
        self.assertEqual(self.db.get_setting("main_country_codes"),
                         "UA,AT,SK,DE")

    def test_wizard_yes_enables_physical(self):
        answers = iter(["да", ""])
        result = run_wizard(self.db, input_fn=lambda _q: next(answers),
                            print_fn=lambda *_a: None)
        self.assertTrue(result)
        self.assertTrue(sells_physical(self.db))
        self.assertEqual(self.db.get_setting("main_country_codes"), "ALL")


class CryptoGuardTest(unittest.TestCase):
    def test_digital_never_crypto(self):
        request = PaymentRequest(amount="10", currency="USD",
                                 description="card", payload="x",
                                 digital=True, asset="BTC")
        with self.assertRaises(PaymentProviderDisabled):
            provider_for(request, name="crypto_pay", crypto_token="tok",
                         sells_physical=True)
        provider = CryptoPayProvider("tok", transport=lambda m, p: {"ok": True})
        with self.assertRaises(PaymentProviderDisabled):
            provider.create_invoice(request)

    def test_physical_requires_wizard_and_token(self):
        request = PaymentRequest(amount="10", currency="USD",
                                 description="printed guide", payload="x",
                                 digital=False, asset="BTC")
        with self.assertRaises(PaymentProviderDisabled):
            provider_for(request, name="crypto_pay", crypto_token="tok",
                         sells_physical=False)
        with self.assertRaises(PaymentProviderDisabled):
            provider_for(request, name="crypto_pay", crypto_token="",
                         sells_physical=True)

    def test_physical_invoice_and_status_via_fake_transport(self):
        calls = []

        def transport(method, params):
            calls.append((method, params))
            if method == "createInvoice":
                return {"ok": True, "result": {
                    "invoice_id": 42, "status": "active",
                    "bot_invoice_url": "https://t.me/CryptoBot?start=IV42"}}
            return {"ok": True, "result": {"items": [
                {"invoice_id": 42, "status": "paid"}]}}

        provider = provider_for(
            PaymentRequest(amount="10", currency="USD",
                           description="tour", payload="order:1",
                           digital=False, asset="BTC"),
            name="crypto_pay", crypto_token="tok", sells_physical=True,
            transport=transport)
        invoice = provider.create_invoice(PaymentRequest(
            amount="10", currency="USD", description="tour",
            payload="order:1", digital=False, asset="BTC"))
        self.assertEqual(invoice["invoice_id"], 42)
        self.assertEqual(calls[0][1]["accepted_assets"], "BTC")
        self.assertEqual(calls[0][1]["currency_type"], "fiat")
        self.assertEqual(provider.get_invoice(42)["status"], "paid")

    def test_webhook_signature(self):
        provider = CryptoPayProvider("secret-token")
        body = b'{"update_type":"invoice_paid"}'
        key = hashlib.sha256(b"secret-token").digest()
        signature = hmac.new(key, body, hashlib.sha256).hexdigest()
        self.assertTrue(provider.verify_webhook(body, signature))
        self.assertFalse(provider.verify_webhook(body, "0" * 64))


if __name__ == "__main__":
    unittest.main()
