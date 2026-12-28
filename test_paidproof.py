import sys, pathlib
_here=pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(_here))
sys.path.insert(0, str(_here.parent))
from paidproof import Invoice, verify

TX = {"hash": "abc", "successful": True, "ledger": 123,
      "created_at": "2026-12-26T00:00:00Z", "fee_charged": "100",
      "memo": "INV-1"}
OPS = [{"type": "payment", "to": "GSELLER", "amount": "1.2500000",
        "asset_type": "native"}]
INV = Invoice(destination="GSELLER", amount="1.25", memo="INV-1")

def test_correct_invoice_delivers():
    assert verify(TX, OPS, INV).deliver is True

def test_underpayment_blocked():
    inv = Invoice(destination="GSELLER", amount="2", memo="INV-1")
    v = verify(TX, OPS, inv)
    assert v.deliver is False
    assert [c for c in v.checks if c.name == "amount"][0].passed is False

def test_wrong_destination_blocked():
    inv = Invoice(destination="GOTHER", amount="1.25", memo="INV-1")
    assert verify(TX, OPS, inv).deliver is False

def test_wrong_memo_blocked():
    inv = Invoice(destination="GSELLER", amount="1.25", memo="INV-2")
    assert verify(TX, OPS, inv).deliver is False

def test_failed_tx_blocked():
    assert verify({**TX, "successful": False}, OPS, INV).deliver is False

def test_issued_asset_must_match_issuer():
    ops = [{"type": "payment", "to": "GSELLER", "amount": "5",
            "asset_type": "credit_alphanum4", "asset_code": "USDC",
            "asset_issuer": "GISSUER"}]
    ok = Invoice("GSELLER", "5", "USDC", "GISSUER", "INV-1")
    bad = Invoice("GSELLER", "5", "USDC", "GFAKE", "INV-1")
    assert verify(TX, ops, ok).deliver is True
    assert verify(TX, ops, bad).deliver is False

def test_split_payments_sum_exactly_decimal():
    # 0.1 + 0.2 in float is 0.30000000000000004; a float guard could
    # also round a real shortfall up. Decimal must sum exactly.
    ops = [{"type": "payment", "to": "GSELLER", "amount": "0.1000000",
            "asset_type": "native"},
           {"type": "payment", "to": "GSELLER", "amount": "0.2000000",
            "asset_type": "native"}]
    inv = Invoice(destination="GSELLER", amount="0.3", memo="INV-1")
    assert verify(TX, ops, inv).deliver is True
    short = Invoice(destination="GSELLER", amount="0.3000001", memo="INV-1")
    assert verify(TX, ops, short).deliver is False

def test_stale_tx_before_invoice_blocked():
    inv = Invoice(destination="GSELLER", amount="1.25", memo="INV-1",
                  not_before="2026-12-27T00:00:00Z")
    v = verify(TX, OPS, inv)
    assert v.deliver is False
    assert [c for c in v.checks if c.name == "freshness"][0].passed is False

def test_replay_registry_blocks_second_claim(tmp_path=None):
    import tempfile, pathlib
    from paidproof import ReplayRegistry
    with tempfile.TemporaryDirectory() as d:
        reg = ReplayRegistry(str(pathlib.Path(d) / "claims.json"))
        assert reg.check("abc").passed is True
        reg.claim("abc", "INV-1")
        again = ReplayRegistry(str(pathlib.Path(d) / "claims.json"))
        assert again.check("abc").passed is False
        try:
            again.claim("abc", "INV-1")
            raise AssertionError("second claim must raise")
        except ValueError:
            pass
