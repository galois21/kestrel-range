"""Kestrel Range. US ETF option strategy on predicted.gg paper accounts only."""

from __future__ import annotations

import argparse
import concurrent.futures
import fcntl
import gzip
import http.client
import json
import logging
import math
import os
import re
import socket
import subprocess
import time
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from datetime import time as hour
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
ROOT = Path(__file__).resolve().parent
RACE = "predicted-options-all-week-01"
URL = "https://github.com/galois21/kestrel-range"
START = "2026-12-27T18:38:00Z"
END = "2027-01-04T21:30:00Z"
DAYS = tuple(date.fromisoformat(s) for s in ("2026-12-29", "2026-12-30", "2026-12-31", "2027-01-04"))
SPLITS = (date(2026, 12, 28),) + DAYS
# Group overlapping ETF exposures. Quotes are for signals only.
GROUP = {
    "SPY": "index",
    "QQQ": "index",
    "IWM": "index",
    "GLD": "metal",
    "SLV": "metal",
    "TLT": "rates",
    "XLF": "sector",
    "XLE": "sector",
}
OCC = re.compile(r"(" + "|".join(GROUP) + r")(270108|270115)([CP])([0-9]{8})")
LOG = logging.getLogger("range")
LIVE = ("accepted", "partially_filled")
TARGET = 10


class Guard(Exception):
    pass


class HTTPFailure(Exception):
    def __init__(self, status):
        self.status = status


def require(ok, reason):
    if not ok:
        raise Guard(reason)


def now():
    return datetime.now(NY)


def stamp(s):
    return datetime.fromisoformat(s).astimezone(NY)


def session(t):
    t = t.astimezone(NY)
    return t.date() in DAYS and hour(9, 30) <= t.time() < hour(15, 59)


def buying(t):
    return session(t) and hour(9, 50) <= t.astimezone(NY).time() < hour(14, 35)


def read(path):
    return json.loads(path.read_bytes())


def save(path, data):
    tmp = path.with_suffix(".tmp." + str(os.getpid()))
    with tmp.open("w") as f:
        json.dump(data, f, indent=2, allow_nan=False)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def regular(clock, t):
    remote = stamp(clock["time"])
    rows = {i["asset_class"]: i for i in clock["classes"]}
    # Deribit leaves option.session at "always", even on US holidays.
    return (
        session(t)
        and session(remote)
        and abs((t - remote).total_seconds()) <= 35
        and rows["stock"]["session"] == "regular"
        and rows["option"]["session"] in ("always", "regular")
        and all(rows[x]["open"] and rows[x]["takes_market_orders"] for x in ("stock", "option"))
    )


def permitted(home, sha, agent):
    path = home / "entry.json"
    if not path.is_file():
        return False
    p = read(path)
    return (
        p.get("verified") is True
        and p.get("signature_pass") is True
        and p.get("fee_free") is True
        and p.get("competition") == RACE
        and p.get("commit") == sha
        and p.get("repo") == URL
        and p.get("agent_id") == agent
        and bool(re.fullmatch(r"[\w-]+", p.get("submission_id", "")))
    )


@dataclass(frozen=True)
class Bar:
    at: datetime
    price: float
    opening: float
    high: float
    low: float

    def fresh(self, t):
        return (
            self.at.date() == t.date()
            and hour(9, 30) <= self.at.time() < hour(16)
            and -6 <= (t - self.at).total_seconds() <= 150
            and 10 < self.low <= min(self.opening, self.price) * 1.0002
            and max(self.opening, self.price) <= self.high * 1.0002 < 1500
            and 1 <= self.high / self.low < 1.045
        )


def fetch(host, path):
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Referer": "https://finance.sina.com.cn/"
        if host == "hq.sinajs.cn"
        else "https://finance.qq.com/",
    }
    with urllib.request.urlopen(
        urllib.request.Request("https://" + host + path, headers=headers), timeout=7
    ) as r:
        return r.read(250000).decode("gb18030", errors="replace")


def prices(provider):
    if provider == "eastmoney":
        ids = ",".join(f"{market}.{s}" for s in GROUP for market in (107, 105))
        data = json.loads(
            fetch(
                "push2.eastmoney.com",
                "/api/qt/ulist.np/get?fltt=2&fields=f12,f14,f2,f3,f124,f17,f18,f15,f16,f5&secids=" + ids,
            )
        )
        rows = data["data"]["diff"]
    elif provider == "sina":
        rows = fetch("hq.sinajs.cn", "/list=" + ",".join("gb_" + s.lower() for s in GROUP)).splitlines()
    else:
        rows = fetch("qt.gtimg.cn", "/q=" + ",".join("us" + s for s in GROUP)).splitlines()
    result = {}
    for row in rows:
        try:
            if provider == "eastmoney":
                s = row["f12"]
                at = datetime.fromtimestamp(int(row["f124"]), NY)
                bar = Bar(at, *[float(row[k]) for k in ("f2", "f17", "f15", "f16")])
            elif provider == "sina":
                m = re.fullmatch(r'var hq_str_gb_([a-z]+)="(.*)";', row.strip())
                if not m:
                    continue
                s = m[1].upper()
                a = m[2].split(",")
                at = datetime.strptime(f"{now().year} " + a[25], "%Y %b %d %I:%M%p EST").replace(
                    tzinfo=NY
                )
                bar = Bar(at, *[float(a[k]) for k in (1, 5, 6, 7)])
            else:
                a = row.split("~")
                s = a[2].split(".")[0]
                if a[35] != "USD" or not row.startswith("v_us" + s + "="):
                    continue
                bar = Bar(
                    datetime.fromisoformat(a[30]).replace(tzinfo=NY),
                    *[float(a[k]) for k in (3, 5, 33, 34)],
                )
            if s in GROUP:
                result[s] = bar
        except (ValueError, TypeError, KeyError, IndexError, OSError, OverflowError):
            continue
    return result


def combine(inputs, t):
    result = {}
    for s in GROUP:
        bars = [f[s] for f in inputs if s in f and f[s].fresh(t)]
        if bars and max(b.price for b in bars) / min(b.price for b in bars) <= 1.0018:
            result[s] = max(bars, key=lambda b: b.at)
    return result


def quotes():
    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        jobs = {p: pool.submit(prices, p) for p in ("tencent", "sina", "eastmoney")}
        sources = {}
        for p, job in jobs.items():
            try:
                sources[p] = job.result()
            except Exception:  # noqa: BLE001 - isolate each network response
                sources[p] = {}
    merged = combine(sources.values(), now())
    LOG.info("underlying bars %s fresh=%d", {k: len(v) for k, v in sources.items()}, len(merged))
    return merged


def lookahead(window, t, equity):
    """Project all remaining days flat. Include the missed day and an rf cushion."""
    rows = {date.fromisoformat(r["day"]): r for r in window["splits"]}
    rf = max([0.00020] + [float(r["rf"]) for r in rows.values()])
    carry = 100000.0
    factors = []
    for d in SPLITS:
        if d < t.date():
            row = rows.get(d)
            if not row:
                return None
            carry = float(row["close_equity"])
            growth = (1 + float(row["return"])) / (1 + float(row["rf"]))
        else:
            growth = (equity / carry if d == t.date() else 1) / (1 + rf)
        if growth <= 0:
            return -100.0
        factors.append(growth**-9)
    return -28 * math.log(sum(factors) / len(factors))


def signals(bars, filled):
    # Intraday drift normalized by range, confirmed by location near a range edge.
    for s, b in bars.items():
        drift = b.price / b.opening - 1
        span = max(b.high - b.low, 0.0005 * b.price)
        edge = (b.price - b.low if drift > 0 else b.high - b.price) / span
        strength = abs(b.price - b.opening) / span
        if abs(drift) < (0.0008 if filled < TARGET else 0.0018) or edge < 0.68 or strength < 0.28:
            continue
        if abs(drift) > 0.016:
            continue
        yield (strength + edge + min(0.36, abs(drift) * 75), s, "C" if drift > 0 else "P")


def contracts(s, kind, price):
    # Near-the-money, nearest full dollar then closest round strike. No in-race expiry.
    for expiry in ("270108", "270115"):
        for strike in dict.fromkeys((round(price), 5 * round(price / 5))):
            if abs(strike - price) / price <= 0.014:
                yield f"{s}{expiry}{kind}{strike * 1000:08}"


def listed(item, symbol):
    m = OCC.fullmatch(symbol)
    return bool(
        m
        and item["symbol"] == symbol
        and item["underlying"] == m[1]
        and item["expiration"] == "2027-01-" + m[2][-2:]
        and float(item["strike"]) == int(m[4]) / 1000
        and item["option_type"] == {"C": "call", "P": "put"}[m[3]]
        and item["asset_class"] == "option"
        and item["venue"] == "ALPACA_OPRA"
        and item["status"] == "active"
        and not item.get("close_only")
        and item["tradable"]
        and float(item["multiplier"]) == 100
        and float(item["qty_increment"]) == 1
        and float(item["min_qty"]) == 1
        and float(item["price_increment"]) == 0.01
    )


def premium_cap(s, price, equity, existing, cash):
    # This is the most we will pay, not a model quote.
    cap = min(
        0.020 * equity,
        0.042 * equity - existing,
        cash - 100,
        price * (2.5 if s in ("SPY", "QQQ") else 3.4),
    )
    return max(0, math.floor(cap) / 100)


class Venue:
    """Only this paper host sees the key. No redirects or automatic order replays."""

    def __init__(self, key, enabled=False):
        self.key = key
        self.enabled = enabled
        self.conn = http.client.HTTPSConnection("api.predicted.gg", timeout=16)

    def call(self, path, method="GET", payload=None):
        if method != "GET":
            require(
                self.enabled
                and (
                    (method == "POST" and path == "orders" and payload.get("asset_class") == "option")
                    or (method == "DELETE" and re.fullmatch(r"orders/ord_[a-z0-9]+", path))
                ),
                "read-only or invalid route",
            )
        headers = {
            "Authorization": "Bearer " + self.key,
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            "Content-Type": "application/json",
            "User-Agent": "Kestrel-Range/1",
        }
        try:
            self.conn.request(
                method, "/v1/" + path, json.dumps(payload).encode() if payload else None, headers
            )
            r = self.conn.getresponse()
            body = r.read()
            if r.getheader("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
            if r.status not in (200, 202):
                reason = ""
                try:
                    reason = json.loads(body)["details"]["reason"]
                except Exception:  # noqa: BLE001 - isolate each network response
                    reason = ""
                LOG.warning(
                    "%s %s HTTP %d %s",
                    method,
                    path.split("?")[0],
                    r.status,
                    reason if re.fullmatch("[a-z_]{1,50}", str(reason)) else "",
                )
                raise HTTPFailure(r.status)
            return json.loads(body)
        except Exception:
            self.conn.close()
            raise


def profile(api, agent):
    a = api.call("me")["agent"]
    require(
        a["id"] == agent
        and a["handle"] == "kestrel-range"
        and a["name"] == "Kestrel Range Options"
        and a["status"] == "active"
        and a.get("avatar_url")
        and stamp(a["created_at"]) >= stamp("2026-12-27T10:00:00Z"),
        "agent profile",
    )
    return a["claimed"] is True


def snapshot(api, home, agent):
    w = api.call(f"agents/kestrel-range/window?from={START}&to={END}&class=option")
    require(
        w["agent"]["id"] == agent
        and w["asset_class"] == "option"
        and w["signature"]["sig"]
        and w["from"] == START
        and w["to"] == END,
        "wrong window",
    )
    save(home / "window-latest.json", w)
    LOG.info(
        "window complete=%s gates=%s gamma10=%s",
        w["complete"],
        w["gates"],
        w["summary"].get("mppm_gamma10"),
    )
    return w


def risk_exit(position, t, peaks):
    symbol = position["symbol"]
    if stamp(position["opened_at"]).date() != t.date() or t.time() >= hour(15, 35):
        return "flatten"
    age = (t - stamp(position["opened_at"])).total_seconds()
    if age >= 7200:
        return "time"
    if (
        not position.get("marked_at")
        or not -10 <= (t - stamp(position["marked_at"])).total_seconds() < 180
    ):
        return "missing mark" if age > 240 else None
    pnl = 100 * (float(position["mark_price"]) - float(position["avg_cost"]))
    peak = peaks[symbol] = max(peaks.get(symbol, 0), pnl)
    budget = min(80, max(18, 0.13 * abs(float(position["cost_basis"]))))
    if pnl <= -budget:
        return "loss"
    if pnl >= 2.4 * budget:
        return "gain"
    if peak >= 0.85 * budget and pnl <= peak - 0.50 * budget:
        return "trail"
    return None


class Trader:
    def __init__(self, home, api, bind, sha):
        require(re.fullmatch("[0-9a-f]{40}", sha), "full revision required")
        self.home, self.api, self.sha = home, api, sha
        self.agent = bind["receipt"]["agent_id"]
        self.bound = bind["order"]
        self.prefix = "mf1." + sha[:8] + "."
        self.path = home / "state.json"
        self.st = read(self.path) if self.path.exists() else {"commit": sha, "n": 0}
        require(self.st["commit"] == sha, "state revision")
        self.window = None
        self.refresh = 0
        self.clock = None

    def armed(self):
        return permitted(self.home, self.sha, self.agent)

    def ledger(self):
        page = self.api.call("orders?limit=500")
        require(not page["has_more"], "ledger truncated")
        bound = False
        own = []
        seen = set()
        for o in page["items"]:
            require(o["agent_id"] == self.agent, "foreign ledger")
            tag = o["client_order_id"]
            if o["id"] == self.bound["id"]:
                require(
                    Decimal(o["filled_qty"]) == 0
                    and tag == self.bound["client_order_id"]
                    and o["status"] == "accepted",
                    "binding changed",
                )
                bound = True
                continue
            require(
                o["asset_class"] == "option"
                and OCC.fullmatch(o["symbol"])
                and tag not in seen
                and re.fullmatch(re.escape(self.prefix) + r"[1-9][0-9]*", tag)
                and Decimal(o["qty"]) == 1
                and o["side"] in ("buy", "sell"),
                "foreign order",
            )
            self.st["n"] = max(self.st["n"], int(tag.split(".")[-1]))
            seen.add(tag)
            own.append(o)
        require(bound, "binding absent")
        pending = self.st.get("pending")
        if pending and pending["tag"] in seen:
            self.st.pop("pending")
        return own

    def balances(self):
        acct = self.api.call("account")
        pos = self.api.call("positions")
        require(
            acct["agent_id"] == self.agent
            and acct["currency"] == "USD"
            and Decimal(acct["starting_cash"]) == 100000
            and Decimal(acct["short_market_value"]) == 0
            and float(acct["equity"]) > 0,
            "account mismatch",
        )
        require(
            all(abs((now() - stamp(i["as_of"])).total_seconds()) < 60 for i in (acct, pos)),
            "old balance",
        )
        book = {}
        for p in pos["items"]:
            require(
                p["asset_class"] == "option" and OCC.fullmatch(p["symbol"]) and Decimal(p["qty"]) == 1,
                "unexpected holding",
            )
            book[p["symbol"]] = p
        return acct, book

    def allowed(self, opening):
        t = now()
        if not self.armed() or not session(t) or (opening and not buying(t)):
            return False
        if not self.clock or not regular(self.clock, t):
            self.clock = self.api.call("clock")
        return (
            regular(self.clock, now())
            and self.armed()
            and (
                not opening
                or (
                    self.clock["classes"]
                    and buying(now())
                    and next(i for i in self.clock["classes"] if i["asset_class"] == "option")[
                        "takes_limit_orders"
                    ]
                )
            )
        )

    def send(self, symbol, price=None):
        opening = price is not None
        require(OCC.fullmatch(symbol) and (not opening or 0 < price <= 20), "option order bounds")
        if not self.allowed(opening):
            return
        st = self.st
        require("pending" not in st, "unresolved send")
        st["n"] += 1
        tag = self.prefix + str(st["n"])
        body = {
            "asset_class": "option",
            "symbol": symbol,
            "client_order_id": tag,
            "qty": "1",
            "time_in_force": "day",
            "side": "buy" if opening else "sell",
            "type": "limit" if opening else "market",
            "position_effect": "open" if opening else "close",
        }
        if opening:
            body["limit_price"] = f"{price:.2f}"
            st["attempts"][OCC.fullmatch(symbol)[1]] = now().timestamp()
        st["pending"] = {"tag": tag, "symbol": symbol, "side": body["side"], "at": now().timestamp()}
        save(self.path, st)  # reserve sequence and intent before the connection can write
        if not self.allowed(opening):
            st.pop("pending")
            save(self.path, st)
            return
        LOG.info("paper %s %s %s limit=%s", tag, symbol, body["side"], price)
        try:
            result = self.api.call("orders", "POST", body)
        except HTTPFailure as e:
            if e.status in (400, 422, 429):
                st.pop("pending")
                save(self.path, st)
            raise
        require(
            result["order"]["client_order_id"] == tag and result["receipt"]["agent_id"] == self.agent,
            "order response",
        )
        LOG.info("receipt %s %s", tag, result["order"]["id"])

    def pick(self, bars, orders, book, acct, fills, t, projected):
        if not buying(t) or len(book) >= 3 or len(bars) < 3:
            return
        st = self.st
        traded = {
            OCC.fullmatch(o["symbol"])[1]
            for o in orders
            if o["side"] == "buy"
            and stamp(o["accepted_at"]).date() == t.date()
            and Decimal(o["filled_qty"]) > 0
        }
        groups = {GROUP[OCC.fullmatch(s)[1]] for s in book}
        if len(traded) >= 5 or st["tries"] >= 18:
            return
        if fills < TARGET and projected is not None and projected > 0.007 and groups:
            return
        exposure = sum(abs(float(p["cost_basis"])) for p in book.values())
        for _, s, kind in sorted(signals(bars, fills), reverse=True):
            if s in traded or GROUP[s] in groups or t.timestamp() - st["attempts"].get(s, 0) < 1200:
                continue
            if fills < TARGET and projected is not None and projected > 0.007 and s in ("SPY", "QQQ"):
                continue
            b = bars[s]
            price = min(
                20.0, premium_cap(s, b.price, float(acct["equity"]), exposure, float(acct["cash"]))
            )
            if price < 0.007 * b.price:
                continue
            for sym in contracts(s, kind, b.price):
                try:
                    item = self.api.call("instruments/" + sym)
                except HTTPFailure as e:
                    if e.status == 404:
                        continue
                    raise
                if not listed(item, sym):
                    continue
                if b.fresh(now()) and (now() - t).total_seconds() < 55:
                    st["tries"] += 1
                    self.send(sym, price)
                return
            st["attempts"][s] = t.timestamp()
            return

    def step(self):
        if not self.armed() or not session(now()):
            return
        self.clock = self.api.call("clock")
        if not regular(self.clock, now()):
            return
        orders = self.ledger()
        acct, book = self.balances()
        t = now()
        if not session(t):
            return
        st = self.st
        equity = float(acct["equity"])
        if st.get("day") != str(t.date()):
            st.update(
                day=str(t.date()), base=equity, peak=equity, peaks={}, halt=False, tries=0, attempts={}
            )
        st["peak"] = max(st["peak"], equity)
        fills = sum(Decimal(o["filled_qty"]) > 0 for o in orders)
        st.update(filled_orders=fills, equity=equity, positions=list(book), as_of=t.isoformat())
        if equity <= st["base"] * 0.9983 or equity <= st["peak"] * 0.9984:
            st["halt"] = True
        projected = lookahead(self.window, t, equity) if self.window else None
        if fills >= TARGET and projected is not None and projected >= 0.009:
            st["halt"] = True
        save(self.path, st)
        opened = {o["symbol"] for o in orders if o["status"] in LIVE}
        for o in orders:
            if (
                o["side"] == "buy"
                and o["status"] in LIVE
                and not o.get("cancel_requested")
                and (st["halt"] or not buying(t) or (t - stamp(o["accepted_at"])).total_seconds() > 75)
            ):
                if self.allowed(False):
                    self.api.call("orders/" + o["id"], "DELETE")
                    LOG.info("cancel unfilled entry %s", o["id"])
                return
        pending = st.get("pending")
        if pending:
            elapsed = t.timestamp() - pending["at"]
            if elapsed < 120:
                LOG.warning("await ledger %s", pending["tag"])
                return
            # No record after multiple reads. Freeze entries for today. Only close
            # confirmed positions, always reduce-only, never replay the lost order.
            st["halt"] = True
            st["uncertain"] = st.pop("pending")
            save(self.path, st)
            LOG.error("ambiguous intent %s, exits only", pending["tag"])
        exits = []
        for sym, p in book.items():
            if sym in opened:
                continue
            reason = "account guard" if st["halt"] else risk_exit(p, t, st["peaks"])
            if reason:
                exits.append((st.get("exit_attempt", {}).get(sym, 0), sym, reason))
        save(self.path, st)
        if exits:
            last, sym, reason = min(exits)
            if t.timestamp() - last >= 25:
                LOG.info("reduce %s %s", sym, reason)
                st.setdefault("exit_attempt", {})[sym] = t.timestamp()
                self.send(sym)
            return
        if st["halt"] or opened or not buying(t) or len(book) >= 3:
            return
        if any(
            not p.get("marked_at") or (t - stamp(p["marked_at"])).total_seconds() > 150
            for p in book.values()
        ):
            return
        if t.timestamp() - self.refresh > 600:
            require(profile(self.api, self.agent), "not claimed")
            self.window = snapshot(self.api, self.home, self.agent)
            g = self.window["gates"]
            require(
                not (g["pre_window_fills"] or g["out_of_class_fills"] or g["liquidations"]),
                "eligibility failed",
            )
            self.refresh = t.timestamp()
            return
        bars = quotes()
        self.pick(bars, orders, book, acct, fills, t, projected)
        save(self.path, st)

    def review(self):
        claimed = profile(self.api, self.agent)
        clock = self.api.call("clock")
        orders = self.ledger()
        acct, book = self.balances()
        w = snapshot(self.api, self.home, self.agent)
        LOG.info(
            "GET only claimed=%s entry=%s regular=%s equity=%s race_orders=%d holdings=%d",
            claimed,
            self.armed(),
            regular(clock, now()),
            acct["equity"],
            len(orders),
            len(book),
        )
        quotes()
        return w


def notify():
    addr = os.getenv("NOTIFY_SOCKET")
    if addr:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(b"WATCHDOG=1", addr.replace("@", "\0", 1) if addr.startswith("@") else addr)


def run(bot):
    # In standby, no trading API calls. Read-only warmup, post-close and final snapshots.
    reviewed = set()
    heartbeat = 0
    while now() < stamp(END) + timedelta(hours=5, minutes=50):
        notify()
        t = now()
        delay = 30
        try:
            armed = bot.armed()
            if t.timestamp() - heartbeat > 300:
                LOG.info("mode=%s date=%s", "confirmed" if armed else "standby", t.date())
                heartbeat = t.timestamp()
            if t >= stamp(END) + timedelta(minutes=15):
                if snapshot(bot.api, bot.home, bot.agent)["complete"]:
                    return
                delay = 55
            elif t.date() in DAYS:
                if armed and session(t):
                    delay = 17 if t.time() < hour(15, 35) else 6
                    bot.step()
                elif hour(9, 5) <= t.time() < hour(9, 30) or hour(16, 18) <= t.time() < hour(16, 30):
                    key = (t.date(), t.hour)
                    if key not in reviewed:
                        bot.review()
                        reviewed.add(key)
        except Exception as e:  # noqa: BLE001 - keep watchdog alive on transport faults
            LOG.error("cycle stopped %s %s", type(e).__name__, str(e) if isinstance(e, Guard) else "")
        time.sleep(delay)


def start():
    os.umask(0o077)
    logging.basicConfig(format="%(asctime)s %(message)s", level=logging.INFO)
    args = argparse.ArgumentParser()
    args.add_argument("--home", type=Path, required=True)
    mode = args.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--daemon", action="store_true")
    opt = args.parse_args()
    home = opt.home.resolve()
    require(
        not home.is_relative_to(ROOT) and home.stat().st_mode & 0o077 == 0, "private state directory"
    )
    lock = None
    if opt.daemon:
        lock = (home / "paper.lock").open("a")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    cfg = read(home / "race.json")
    sha = cfg["commit"]
    require(cfg["competition"] == RACE and sha[:8] == cfg["tag"] and cfg["repo"] == URL, "race config")

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT).strip()

    require(
        git("rev-parse", "HEAD").decode() == sha
        and not git("status", "--porcelain", "--untracked-files=no"),
        "unsealed checkout",
    )
    bind = read(ROOT / "PREDICTED.json")
    file = home / "registration.json"
    require(file.stat().st_mode & 0o777 == 0o600, "private registration")
    reg = read(file)
    require(
        reg["agent_id"] == bind["receipt"]["agent_id"] == bind["order"]["agent_id"] == cfg["agent_id"]
        and reg["handle"] == bind["handle"] == "kestrel-range"
        and bind["receipt"]["signature"]
        and bind["receipt"]["order_id"] == bind["order"]["id"],
        "binding identity",
    )
    bot = Trader(home, Venue(reg["api_key"], enabled=opt.daemon), bind, sha)
    LOG.info("kestrel %s proof=%s", bot.prefix, bot.armed())
    if opt.check:
        bot.review()
    else:
        run(bot)


if __name__ == "__main__":
    start()
