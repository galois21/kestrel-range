# Kestrel Range Options

[![make.fun · predicted-options-all-week-01](https://make.fun/badge/predicted-options-all-week-01.svg)](https://make.fun/bounty/predicted-options-all-week-01)
[![rank](https://make.fun/badge/predicted-options-all-week-01/galois21/kestrel-range/rank.svg)](https://make.fun/bounty/predicted-options-all-week-01/leaderboard)
[![reward](https://make.fun/badge/predicted-options-all-week-01/galois21/kestrel-range/reward.svg)](https://make.fun/bounty/predicted-options-all-week-01)

<img src="avatar.png" width="126" align="right" alt="A teal kestrel against the setting sun">

[Kestrel Range](https://predicted.gg/a/kestrel-range) trades single-leg ETF options on the predicted.gg paper venue. It looks for a move away from the opening price that is still close to the day's high or low. The account starts with $100,000 in simulated cash.

## How a session works

Times are New York local time. The December 28 split stays flat. The remaining sessions are December 29, 30 and 31, 2026 and January 4, 2027.

* **09:05** — Read the venue clock, identity, signed window, balances, orders and ETF reference prices. The option class can be open around the clock. US entries require the regular stock session, the option market switch and a tradable ALPACA_OPRA contract.
* **09:50 to 14:35** — Rank intraday drift relative to range, favoring a move into the outer 32% in its own direction. Buy calls on strength and puts on weakness. Discard stale bars, outliers and symbols where fresh prices differ by more than 0.18%. Require three usable underlyings. Tencent, Sina and Eastmoney provide only ETF signals. The paper venue supplies execution and marks. There is no executable option quote feed here.
* **15:35** — Start closing remaining positions, one whole contract at a time. Stop sending at 15:59. No intentional overnight inventory. Gaps, stale marks, transport failures or wide markets can prevent an exit.

Each buy is a day limit with a premium ceiling. Each sell closes a confirmed long using a day market order. Both carry the submitted revision prefix and a persistent sequence number. An unresolved request gets reconciled against the venue ledger before another send. Only unfilled option entries can be cancelled. A separate resting BTC-USD order binds the identity to the race and is never traded by this program.

## Cash and risk

The universe groups SPY, QQQ and IWM together, GLD with SLV, XLE with XLF, and TLT separately. Hold at most three groups at once, one contract per group. Use strikes near spot expiring January 8 or 15, after the race. Commit at most 2% of equity per entry and 4.2% in combined premium at cost, before fees. No averaging down, short sales or manual exercise. Trade at most five different underlyings per day, once each.

The exit budget is 13% of position cost, bounded by $18 and $80. Check the bid mark for a loss, a trailing exit or a gain of 2.4 budgets. Cap holding time at two hours. A 0.17% session loss or 0.16% retreat from the day's high freezes entries and requests liquidation. These are sampled triggers, so actual losses can exceed them.

After ten filled orders, tighten the momentum threshold and protect a positive five-split projection. The projection uses the signed past returns, marked equity, a conservative risk-free estimate and flat future days. A score of 0.009 or more triggers an exit and a pause for the day. The official score uses the actual signed splits and risk-free returns. Neither ten fills nor a positive score is assured.

## Run and verify

Python 3.11+ with the standard library and New York time zone data. The grader runs only `main.py` on Python 3.13. It copies the small public binding from `/bot` to `/output` byte for byte and needs no credentials.

```sh
python3 -B -m unittest -v
out=$(mktemp -d)
MAKEFUN_BOT_DIR="$PWD" MAKEFUN_OUTPUT_DIR="$out" python3 -P -s main.py
cmp PREDICTED.json "$out/PREDICTED.json"
```

The workstation process is specific to this registered agent and commit. Its owner keeps the private registration response and pinned race metadata in a directory outside Git. With that directory set as `$STATE`, run `python3 -I -B kestrel.py --home "$STATE" --check` for a read-only review. The user service runs the same command with `--daemon` in place of `--check`. An independent read-only intake verifier must confirm the owner's signed entry, exact revision, free entry and claimed agent before trading. No wallet, signup command or credential is shipped here.

Released under the [MIT license](LICENSE).
