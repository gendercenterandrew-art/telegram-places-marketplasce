"""Payment providers with a hard Telegram-rules guard.

Digital goods/services sold inside a Telegram bot MUST be paid in
Telegram Stars — card/crypto/manual payment for digital place cards can
get the bot blocked. Crypto (CryptoBot Crypto Pay: BTC/USDT/TON) is
therefore only ever enabled for listings explicitly marked as physical
goods or real-world services, and only when the owner answered "yes" to
selling physical goods/real services in the setup wizard and configured
CRYPTO_PAY_TOKEN in .env. The product type decides the payment method;
a mixed catalog can never route a digital listing to crypto.

Crypto Pay API (https://help.cr.bot/en/articles/10279948-crypto-pay-api):
POST https://pay.crypt.bot/api/createInvoice, GET .../getInvoices,
header Crypto-Pay-API-Token. Implemented per documentation; NOT tested
live (no owner token available during development).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import urllib.request
from dataclasses import dataclass

SUPPORTED_ASSETS = ("BTC", "USDT", "TON")
SUPPORTED_FIAT = ("USD", "EUR", "UAH", "RUB", "GBP", "PLN", "KZT", "TRY")


class PaymentProviderDisabled(RuntimeError):
    pass


@dataclass
class PaymentRequest:
    amount: str
    currency: str
    description: str
    payload: str
    digital: bool = True
    asset: str = "USDT"


class PaymentProvider:
    name = "base"
    enabled = False
    supports_digital = False

    def create_invoice(self, request: PaymentRequest):
        raise PaymentProviderDisabled(f"provider {self.name} is disabled")


class TelegramStarsProvider(PaymentProvider):
    """The only provider for digital goods; bot sends XTR invoices."""
    name = "telegram_stars"
    enabled = True
    supports_digital = True


class CardProvider(PaymentProvider):
    """Placeholder for physical goods only. Never for digital cards."""
    name = "card"
    enabled = False
    supports_digital = False


class CryptoPayProvider(PaymentProvider):
    """CryptoBot Crypto Pay for PHYSICAL goods / real services only."""
    name = "crypto_pay"
    supports_digital = False

    def __init__(self, token: str = "", testnet: bool = False,
                 transport=None):
        self.token = (token or "").strip()
        self.enabled = bool(self.token)
        self.base_url = ("https://testnet-pay.crypt.bot/api" if testnet
                         else "https://pay.crypt.bot/api")
        self._transport = transport or self._http_transport

    def _http_transport(self, method: str, params: dict) -> dict:
        request = urllib.request.Request(
            f"{self.base_url}/{method}",
            data=json.dumps(params).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "Crypto-Pay-API-Token": self.token},
            method="POST")
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))

    def _call(self, method: str, params: dict) -> dict:
        if not self.enabled:
            raise PaymentProviderDisabled(
                "Crypto Pay is not configured (CRYPTO_PAY_TOKEN in .env)")
        result = self._transport(method, params)
        if not result.get("ok"):
            raise PaymentProviderDisabled(
                f"Crypto Pay {method} failed: {result.get('error')}")
        return result.get("result") or {}

    def create_invoice(self, request: PaymentRequest) -> dict:
        if request.digital:
            raise PaymentProviderDisabled(
                "digital goods in Telegram bots must be paid in Stars")
        asset = (request.asset or "USDT").upper()
        if asset not in SUPPORTED_ASSETS:
            raise PaymentProviderDisabled(f"unsupported asset {asset}")
        fiat = (request.currency or "USD").upper()
        if fiat not in SUPPORTED_FIAT:
            raise PaymentProviderDisabled(f"unsupported fiat {fiat}")
        return self._call("createInvoice", {
            "currency_type": "fiat",
            "fiat": fiat,
            "amount": str(request.amount),
            "accepted_assets": asset,
            "description": request.description[:1024],
            "payload": request.payload[:4096],
            "expires_in": 3600,
        })

    def get_invoice(self, invoice_id: int) -> dict | None:
        result = self._call("getInvoices",
                            {"invoice_ids": str(int(invoice_id))})
        items = result.get("items") if isinstance(result, dict) else result
        return items[0] if items else None

    def verify_webhook(self, body: bytes, signature: str) -> bool:
        """crypto-pay-api-signature = HMAC-SHA256(body, key=SHA256(token))."""
        if not self.token or not signature:
            return False
        key = hashlib.sha256(self.token.encode("utf-8")).digest()
        expected = hmac.new(key, body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature.strip())


def provider_for(request: PaymentRequest, name: str = "telegram_stars",
                 crypto_token: str = "", crypto_testnet: bool = False,
                 sells_physical: bool = False, transport=None):
    """Resolve a provider, enforcing: digital -> Stars only, always."""
    if request.digital and name != "telegram_stars":
        raise PaymentProviderDisabled(
            "digital goods in Telegram bots must be paid in Stars")
    if name == "telegram_stars":
        return TelegramStarsProvider()
    if name == "crypto_pay":
        if not sells_physical:
            raise PaymentProviderDisabled(
                "owner did not enable physical goods/real services "
                "in the setup wizard")
        provider = CryptoPayProvider(crypto_token, crypto_testnet, transport)
        if not provider.enabled:
            raise PaymentProviderDisabled(
                "Crypto Pay is not configured (CRYPTO_PAY_TOKEN in .env)")
        return provider
    raise PaymentProviderDisabled(f"provider {name} is disabled")


def is_digital_listing(listing: dict) -> bool:
    return (listing.get("product_type") or "digital") == "digital"
