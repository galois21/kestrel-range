"""Deterministic in-memory paper tape. No connections, keys, or customer files."""

import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import kestrel as k

T = datetime(2026, 12, 29, 10, 20, tzinfo=k.NY)
SHA = "abcde019" + "8" * 32
SYM = "SPY270108C00740000"
BIND = {
    "order": {
        "id": "bound",
        "client_order_id": "mf1:binding",
        "filled_qty": "0",
        "status": "accepted",
        "agent_id": "agent",
    },
    "receipt": {"agent_id": "agent"},
}


def bar(p=740):
    return k.Bar(T, p, p - 2, p + 0.1, p - 3)


def holding():
    return {
        "asset_class": "option",
        "symbol": SYM,
        "qty": "1",
        "cost_basis": "650",
        "avg_cost": "6.5",
        "mark_price": "6.5",
        "opened_at": T.isoformat(),
        "marked_at": T.isoformat(),
    }


class Tape:
    def __init__(self):
        self.clock = {
            "time": T.isoformat(),
            "classes": [
                {
                    "asset_class": a,
                    "session": s,
                    "open": True,
                    "takes_market_orders": True,
                    "takes_limit_orders": True,
                }
                for a, s in [("stock", "regular"), ("option", "always")]
            ],
        }
        self.data = {
            "clock": self.clock,
            "account": {
                "agent_id": "agent",
                "currency": "USD",
                "cash": "100000",
                "starting_cash": "100000",
                "short_market_value": "0",
                "as_of": T.isoformat(),
                "equity": "100000",
            },
            "orders?limit=500": {"items": [BIND["order"].copy()], "has_more": False},
            "positions": {"items": [], "as_of": T.isoformat()},
            "instruments/" + SYM: {
                "symbol": SYM,
                "underlying": "SPY",
                "expiration": "2027-01-08",
                "option_type": "call",
                "strike": "740",
                "asset_class": "option",
                "venue": "ALPACA_OPRA",
                "status": "active",
                "tradable": True,
                "multiplier": "100",
                "qty_increment": "1",
                "min_qty": "1",
                "price_increment": "0.01",
            },
        }
        self.writes = []
        self.fault = None

    def call(self, path, method="GET", payload=None):
        if method == "GET":
            return self.data[path]
        self.writes.append((method, path, payload))
        if self.fault:
            raise self.fault
        if method == "DELETE":
            return {}
        order = dict(
            payload,
            agent_id="agent",
            id="ord_123",
            status="accepted",
            filled_qty="0",
            accepted_at=T.isoformat(),
        )
        self.data["orders?limit=500"]["items"].append(order)
        return {"order": order, "receipt": {"agent_id": "agent"}}


class RangeTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.api = Tape()
        self.bot = k.Trader(self.home, self.api, BIND, SHA)
        self.bot.refresh = T.timestamp()
        self.ticker = patch.object(k, "now", return_value=T)
        self.clock = self.ticker.start()
        self.addCleanup(self.ticker.stop)
        self.prices = patch.object(
            k,
            "quotes",
            return_value={
                "SPY": bar(),
                "TLT": k.Bar(T, 80, 80, 81, 79),
                "IWM": k.Bar(T, 265, 265, 266, 264),
            },
        )
        self.bars = self.prices.start()
        self.addCleanup(self.prices.stop)
        self.proof = {
            "verified": True,
            "signature_pass": True,
            "fee_free": True,
            "competition": k.RACE,
            "commit": SHA,
            "repo": k.URL,
            "agent_id": "agent",
            "submission_id": "receipt",
        }
        self.arm()

    def arm(self, **changes):
        k.save(self.home / "entry.json", {**self.proof, **changes})

    def test_no_intake(self):
        (self.home / "entry.json").unlink()
        with patch.object(self.api, "call", side_effect=AssertionError):
            self.bot.step()
            for field, value in self.proof.items():
                self.arm(**{field: False if value is True else ""})
                self.bot.step()
        self.assertFalse(self.api.writes)

    def test_calendar(self):
        for d in k.DAYS:
            t = datetime.combine(d, k.hour(9, 50), k.NY)
            self.assertTrue(k.buying(t))
            self.assertFalse(k.buying(t.replace(hour=15)))
            self.assertFalse(k.session(t.replace(hour=15, minute=59)))
            self.assertFalse(k.session(t.replace(hour=9, minute=29)))
        for d in ("2026-12-28", "2027-01-01", "2027-01-02", "2027-01-05"):
            self.assertFalse(k.session(datetime.fromisoformat(d + "T12:00:00-05:00")))

    def test_deribit_always_does_not_open_us_options(self):
        self.api.clock["classes"][0]["session"] = "pre_market"
        self.bot.step()
        self.assertFalse(self.api.writes)
        self.assertFalse(k.regular(Tape().clock, T + timedelta(minutes=3)))

    def test_projection(self):
        w = {
            "splits": [
                dict(day="2026-12-28", rf="0.00016984127", close_equity="100000", **{"return": "0"})
            ]
        }
        self.assertLess(k.lookahead(w, T, 100000), 0)
        self.assertGreater(k.lookahead(w, T, 100150), 0.009)
        self.assertIsNone(k.lookahead(w, T + timedelta(days=1), 100000))

    def test_stale_and_disputed(self):
        self.assertEqual(k.combine([{"SPY": bar()}], T + timedelta(seconds=151)), {})
        self.assertEqual(k.combine([{"SPY": bar()}, {"SPY": bar(745)}], T), {})
        self.bars.return_value = {}
        self.bot.step()
        self.assertFalse(self.api.writes)

    def test_bear_signal_and_expiry(self):
        self.assertEqual(next(k.signals({"IWM": k.Bar(T, 265, 267, 268, 264.8)}, 0))[2], "P")
        self.assertIn(SYM, list(k.contracts("SPY", "C", 740.3)))
        self.assertFalse(k.OCC.fullmatch("SPY261231C00740000"))
        self.assertFalse(k.OCC.fullmatch("BTC_USDC-29JAN27-50000-C"))

    def test_illiquid_or_unlisted(self):
        self.api.data["instruments/" + SYM]["tradable"] = False
        self.api.data["instruments/SPY270115C00740000"] = self.api.data["instruments/" + SYM]
        self.bot.step()
        self.assertFalse(self.api.writes)

    def test_sequence_and_pending_across_restart(self):
        self.bot.step()
        buy = self.api.writes[0][2]
        self.assertEqual(buy["client_order_id"], "mf1.abcde019.1")
        self.assertEqual(
            (buy["asset_class"], buy["type"], buy["qty"], buy["position_effect"]),
            ("option", "limit", "1", "open"),
        )
        other = k.Trader(self.home, self.api, BIND, SHA)
        other.step()
        self.assertEqual(len(self.api.writes), 1)
        self.api.data["orders?limit=500"]["items"][1].update(status="filled", filled_qty="1")
        self.api.data["positions"]["items"] = [dict(holding(), mark_price="5.30")]
        other.step()
        sell = self.api.writes[-1][2]
        self.assertEqual(
            (sell["side"], sell["type"], sell["position_effect"]), ("sell", "market", "close")
        )
        self.assertEqual(sell["client_order_id"], "mf1.abcde019.2")

    def test_timeout_reserves_tag(self):
        self.api.fault = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.bot.step()
        other = k.Trader(self.home, self.api, BIND, SHA)
        other.step()
        self.assertEqual(len(self.api.writes), 1)
        self.assertEqual(other.st["n"], 1)

    def test_limit_cancel_never_cancels_bind(self):
        self.bot.step()
        self.api.data["orders?limit=500"]["items"][1]["accepted_at"] = (
            T - timedelta(minutes=2)
        ).isoformat()
        self.bot.step()
        self.assertEqual(self.api.writes[-1], ("DELETE", "orders/ord_123", None))

    def test_refusal_and_budget(self):
        self.api.fault = k.HTTPFailure(422)
        with self.assertRaises(k.HTTPFailure):
            self.bot.step()
        self.assertNotIn("pending", self.bot.st)
        self.assertLessEqual(k.premium_cap("SPY", 740, 100000, 4000, 55000), 2)
        self.assertEqual(k.premium_cap("TLT", 80, 100000, 0, 80), 0)

    def test_foreign_order_blocks(self):
        self.api.data["orders?limit=500"]["items"].append(
            {"id": "other", "client_order_id": "bad", "agent_id": "agent", "asset_class": "stock"}
        )
        with self.assertRaises(k.Guard):
            self.bot.step()
        self.assertFalse(self.api.writes)

    def test_flatten_and_trail(self):
        p = holding()
        self.assertEqual(k.risk_exit(p, T.replace(hour=15, minute=35), {}), "flatten")
        self.assertEqual(k.risk_exit(p, T, {SYM: 90}), "trail")
        self.assertEqual(k.risk_exit(p, T + timedelta(minutes=10), {}), "missing mark")

    def test_halt_and_no_reentry(self):
        self.bars.return_value = {}
        self.bot.step()
        self.api.data["account"]["equity"] = "99800"
        self.bot.step()
        self.assertTrue(self.bot.st["halt"])
        self.api.data["account"]["equity"] = "100000"
        self.bot.step()
        self.assertTrue(self.bot.st["halt"])

    def test_read_only_never_posts(self):
        with self.assertRaises(k.Guard):
            k.Venue("unused").call("orders", "POST", {"asset_class": "option"})
        with self.assertRaises(k.Guard):
            k.Venue("unused", True).call("orders", "POST", {"asset_class": "stock"})


if __name__ == "__main__":
    unittest.main()
