# PaidProof — receipt guard for Stellar agent payments

AI agents are starting to pay each other on Stellar. The dangerous moment is
delivery: a buyer agent says "paid, tx hash attached" and the seller agent
releases the goods. A hash alone proves nothing — it can be underpaid, paid
to someone else, paid in a look-alike asset, or carry the wrong invoice memo.

PaidProof closes that gap. Give it a transaction hash and the invoice that
was supposed to be paid; it fetches the transaction and its operations from
Horizon and returns a machine-actionable verdict:

| # | Check | What it stops |
|---|-------|---------------|
| 1 | `settled` | failed / unconfirmed transactions |
| 2 | `destination` | payments sent to a different account |
| 3 | `asset` | look-alike assets (same code, wrong issuer) |
| 4 | `amount` | underpayment (split payments to the seller are summed) |
| 5 | `memo` | replaying one payment against another invoice |
| 6 | `freshness` (opt-in) | paying with a tx older than the invoice |
| 7 | `replay` (opt-in) | presenting the same tx hash twice (`--registry claims.json`, claimed atomically on success) |

`deliver: true` only when **every** check passes. Amounts are summed and
compared with `Decimal`, never float, so split payments add up exactly
and a shortfall can never round up to "paid".

## Run it (Stellar testnet, ~30 seconds)

```bash
pip install stellar-sdk          # only needed for the demo payer
python3 paidproof.py demo        # funds 2 throwaway testnet accounts,
                                 # pays invoice INV-2026-001 (1.25 XLM),
                                 # verifies it, and shows a tampered
                                 # invoice being rejected
```

Verify any real transaction (stdlib only, no SDK):

```bash
python3 paidproof.py verify <TX_HASH> \
  --destination G... --amount 1.25 --memo INV-2026-001 \
  --network testnet        # or: --network public
# exit code 0 = safe to deliver, 1 = do not deliver
```

Issued assets: add `--asset-code USDC --asset-issuer G...`.
Anti-replay + freshness: add `--registry claims.json --not-before 2026-12-29T00:00:00Z`.

## Tests

```bash
pip install pytest && python3 -m pytest -q   # 9 passed
```

## Who it's for

Agent-payment sellers, pay-per-call APIs, digital-goods bots and any
Stellar checkout that releases something automatically. Verification is
read-only Horizon queries — no keys, no custody, works on testnet and
mainnet with the same code path.

## Built during Stellar Hacks: Full Orbit (14–29 Dec 2026)

New code written for this hackathon. The demo prints its testnet tx hash,
accounts and verdicts as JSON (redirect to `demo-evidence.json` to keep
them); throwaway account secrets are used in memory only and never stored.
MIT licence.
