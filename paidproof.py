#!/usr/bin/env python3
"""PaidProof — 5-check receipt guard for Stellar agent payments.

An AI agent (or any seller) should never deliver goods on a buyer's say-so.
PaidProof takes a Stellar transaction hash plus the invoice it was supposed
to pay, fetches the transaction and its operations from Horizon, and returns
a per-check PASS/FAIL verdict a program can act on:

  1. settled     transaction succeeded on-ledger
  2. destination a payment operation pays the invoiced account
  3. amount      paid amount >= invoiced amount (exact asset)
  4. asset       asset code + issuer match (native XLM supported)
  5. memo        transaction memo carries the invoice id
  6. freshness   (optional) tx is not older than the invoice issue time
  7. replay      (optional) this tx hash has not already been claimed
                 for a delivery in the seller's local registry

Stdlib only for verification. `demo` additionally needs stellar-sdk to
create and pay from throwaway testnet accounts. Amounts are compared
with Decimal — never float — because 0.1 + 0.2 != 0.3 in binary and a
receipt guard must not round an underpayment up to "paid".
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

HORIZON = {
    "testnet": "https://horizon-testnet.stellar.org",
    "public": "https://horizon.stellar.org",
}


def fetch_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={
        "Accept": "application/json",
        "User-Agent": "PaidProof/1.0 (Stellar receipt verifier)"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode())


@dataclass
class Invoice:
    destination: str
    amount: str                      # decimal string, e.g. "1.2500000"
    asset_code: str = "XLM"
    asset_issuer: str | None = None  # None => native XLM
    memo: str = ""                   # invoice id expected in tx memo
    not_before: str = ""             # ISO8601 UTC; tx must not predate it


@dataclass
class Check:
    name: str
    passed: bool
    detail: str


@dataclass
class Verdict:
    tx_hash: str
    network: str
    checks: list[Check] = field(default_factory=list)
    ledger: int | None = None
    created_at: str | None = None
    fee_charged: str | None = None

    @property
    def deliver(self) -> bool:
        """True only when every check passed — safe to release goods."""
        return bool(self.checks) and all(c.passed for c in self.checks)

    def to_dict(self) -> dict:
        return {
            "tx_hash": self.tx_hash,
            "network": self.network,
            "deliver": self.deliver,
            "ledger": self.ledger,
            "created_at": self.created_at,
            "fee_charged_stroops": self.fee_charged,
            "checks": [
                {"name": c.name, "passed": c.passed, "detail": c.detail}
                for c in self.checks
            ],
        }


def _asset_matches(op: dict, inv: Invoice) -> bool:
    if inv.asset_issuer is None:
        return op.get("asset_type") == "native"
    return (
        op.get("asset_code") == inv.asset_code
        and op.get("asset_issuer") == inv.asset_issuer
    )


def verify(tx: dict, operations: list[dict], inv: Invoice,
           network: str = "testnet") -> Verdict:
    """Pure verdict logic — unit-testable without network access."""
    v = Verdict(tx_hash=tx.get("hash", ""), network=network,
                ledger=tx.get("ledger"), created_at=tx.get("created_at"),
                fee_charged=tx.get("fee_charged"))

    v.checks.append(Check(
        "settled", bool(tx.get("successful")),
        f"successful={tx.get('successful')} ledger={tx.get('ledger')}"))

    payments = [op for op in operations
                if op.get("type") in ("payment", "path_payment_strict_receive",
                                      "path_payment_strict_send")]
    to_dest = [op for op in payments if op.get("to") == inv.destination]
    v.checks.append(Check(
        "destination", bool(to_dest),
        f"{len(to_dest)} payment op(s) to {inv.destination[:8]}…"))

    right_asset = [op for op in to_dest if _asset_matches(op, inv)]
    v.checks.append(Check(
        "asset", bool(right_asset),
        f"expected {inv.asset_code}"
        + ("" if inv.asset_issuer is None else f":{inv.asset_issuer[:8]}…")))

    try:
        paid = sum((Decimal(str(op.get("amount", "0")))
                    for op in right_asset), Decimal("0"))
        due = Decimal(inv.amount)
        amount_ok = paid >= due
        amount_detail = f"paid {paid:.7f} vs invoiced {due:.7f} {inv.asset_code}"
    except InvalidOperation:
        amount_ok, amount_detail = False, "unparseable amount — refusing"
    v.checks.append(Check("amount", amount_ok, amount_detail))

    memo = tx.get("memo", "") or ""
    v.checks.append(Check(
        "memo", memo == inv.memo if inv.memo else True,
        f"memo={memo!r} expected={inv.memo!r}"))

    if inv.not_before:
        created = tx.get("created_at", "") or ""
        v.checks.append(Check(
            "freshness", bool(created) and created >= inv.not_before,
            f"tx created_at={created!r} invoice issued>={inv.not_before!r}"))
    return v


class ReplayRegistry:
    """Local JSON ledger of tx hashes already claimed for a delivery.

    Memo binding stops a payment being replayed against a *different*
    invoice; this stops the same hash being presented twice for the
    *same* invoice (double delivery). Claim only after deliver=true.
    """

    def __init__(self, path: str):
        self.path = path
        self.claimed: dict[str, str] = {}
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                self.claimed = json.load(fh)

    def check(self, tx_hash: str) -> Check:
        prior = self.claimed.get(tx_hash)
        return Check("replay", prior is None,
                     "not claimed before" if prior is None
                     else f"already claimed for {prior!r} — refusing")

    def claim(self, tx_hash: str, invoice_id: str) -> None:
        if tx_hash in self.claimed:
            raise ValueError(f"tx {tx_hash} already claimed")
        self.claimed[tx_hash] = invoice_id
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.claimed, fh, indent=2, sort_keys=True)
        os.replace(tmp, self.path)  # atomic: a crash never half-writes


def verify_hash(tx_hash: str, inv: Invoice, network: str = "testnet") -> Verdict:
    base = HORIZON[network]
    tx = fetch_json(f"{base}/transactions/{tx_hash}")
    ops = fetch_json(f"{base}/transactions/{tx_hash}/operations?limit=100")
    return verify(tx, ops["_embedded"]["records"], inv, network)


def run_demo() -> dict:
    """End-to-end on testnet: fund two throwaway accounts, pay an invoice,
    then verify it (and verify a tampered invoice fails). Secrets are used
    in-memory only and never written to disk."""
    from stellar_sdk import Asset, Keypair, Network, Server, TransactionBuilder

    server = Server(HORIZON["testnet"])
    buyer, seller = Keypair.random(), Keypair.random()
    for kp in (buyer, seller):
        fetch_json(f"https://friendbot.stellar.org/?addr={kp.public_key}")

    invoice = Invoice(destination=seller.public_key, amount="1.25",
                      memo="INV-2026-001")
    account = server.load_account(buyer.public_key)
    tx = (TransactionBuilder(account, Network.TESTNET_NETWORK_PASSPHRASE,
                             base_fee=100)
          .append_payment_op(seller.public_key, Asset.native(), invoice.amount)
          .add_text_memo(invoice.memo)
          .set_timeout(60).build())
    tx.sign(buyer)
    resp = server.submit_transaction(tx)
    tx_hash = resp["hash"]

    good = verify_hash(tx_hash, invoice)
    tampered = verify_hash(tx_hash, Invoice(
        destination=seller.public_key, amount="99", memo="INV-2026-001"))
    return {
        "network": "testnet",
        "buyer": buyer.public_key,
        "seller": seller.public_key,
        "invoice": {"destination": invoice.destination,
                    "amount": invoice.amount, "asset": "XLM",
                    "memo": invoice.memo},
        "tx_hash": tx_hash,
        "explorer": f"https://stellar.expert/explorer/testnet/tx/{tx_hash}",
        "verdict_correct_invoice": good.to_dict(),
        "verdict_tampered_invoice_deliver": tampered.deliver,
    }


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo", help="run the full testnet demo")
    q = sub.add_parser("verify", help="verify a tx hash against an invoice")
    q.add_argument("tx_hash")
    q.add_argument("--destination", required=True)
    q.add_argument("--amount", required=True)
    q.add_argument("--asset-code", default="XLM")
    q.add_argument("--asset-issuer", default=None)
    q.add_argument("--memo", default="")
    q.add_argument("--not-before", default="",
                   help="ISO8601 UTC invoice issue time; older txs fail")
    q.add_argument("--registry", default="",
                   help="replay-registry JSON path; claimed on success")
    q.add_argument("--network", choices=HORIZON, default="testnet")
    args = p.parse_args(argv)

    if args.cmd == "demo":
        print(json.dumps(run_demo(), indent=2))
        return 0
    inv = Invoice(args.destination, args.amount, args.asset_code,
                  args.asset_issuer, args.memo, args.not_before)
    verdict = verify_hash(args.tx_hash, inv, args.network)
    registry = ReplayRegistry(args.registry) if args.registry else None
    if registry is not None:
        verdict.checks.append(registry.check(args.tx_hash))
    print(json.dumps(verdict.to_dict(), indent=2))
    if verdict.deliver and registry is not None:
        registry.claim(args.tx_hash, args.memo or args.tx_hash)
    return 0 if verdict.deliver else 1


if __name__ == "__main__":
    sys.exit(main())
