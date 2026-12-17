"""Bars-replay/v1 strategy for the make.fun Solana hourly bars sprint.

Cash-default dip-buying sleeve, a small momentum sleeve, hard exits, drawdown
brakes and a trade-count urgency fallback.  Standard library only.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

BPS = 10_000
MAX_HISTORY = 200
COOLDOWN_BARS = 3
MIN_TRADES = 8

VOL_BPS = {
    "FARTCOIN": 109,
    "JITOSOL": 64,
    "POPCAT": 100,
    "RAY": 98,
    "SOL": 64,
    "WETH": 55,
    "WIF": 94,
}
DEFAULT_VOL_BPS = 85

DIP_TARGET_BPS = 2300
TREND_TARGET_BPS = 2000
URGENCY_TARGET_BPS = 1200
SYMBOL_WEIGHT_BPS = 2450
TOTAL_EXPOSURE_BPS = 9500
CASH_USE_BPS = 9800
MIN_BUY_QUOTE = 50

DIP_STOP_BPS = -550
DIP_TP_BPS = 350
DIP_MAX_HOLD = 24
TREND_TP_BPS = 700
TREND_MAX_HOLD = 60
TRAIL_ARM_BPS = 150
TRAIL_GIVE_BACK_BPS = 350

SELL_SLIPPAGE_BPS = 800
DIP_BUY_SLIPPAGE_BPS = 1000
TREND_BUY_SLIPPAGE_BPS = 300

DD_HALVE_BPS = 700
DD_BLOCK_BPS = 1100

DIP_STOP_VOL_MULT = 5
MAX_NEW_BUYS_PER_BAR = 4
HALVE_MAX_NEW_BUYS = 2
HALVE_CASH_USE_BPS = 8000


def _int(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _median(values):
    if not values:
        return None
    vals = sorted(values)
    n = len(vals)
    if n % 2:
        return vals[n // 2]
    return (vals[n // 2 - 1] + vals[n // 2]) // 2


class Strategy:
    def __init__(self, hello):
        hello = hello if isinstance(hello, dict) else {}
        self.hello = hello
        capital = hello.get("capital") if isinstance(hello.get("capital"), dict) else {}
        quote_scale = _int(capital.get("quote_scale"), 6)
        if quote_scale is None or quote_scale < 0:
            quote_scale = 6
        self.quote_scale = quote_scale
        caps = hello.get("caps") if isinstance(hello.get("caps"), dict) else {}
        max_orders = _int(caps.get("max_orders_per_bar"), 16)
        self.max_orders = max_orders if max_orders and max_orders > 0 else 16
        max_open = _int(caps.get("max_open_positions"), 10)
        self.max_open = max_open if max_open and max_open > 0 else 10
        self.symbols = sorted(
            {
                str(s.get("symbol"))
                for s in (hello.get("symbols") or [])
                if isinstance(s, dict) and s.get("symbol")
            }
        )
        self.min_buy = MIN_BUY_QUOTE * 10 ** quote_scale
        self.hist = {}
        self.meta = {}
        self.pending = {}
        self.cooldown = {}
        self.filled_buys = 0
        self.sells_issued = 0
        self.fills_total = 0
        self.peak_equity = None
        self.last_positions = set()

    def on_batch(self, state, batch):
        if not isinstance(batch, dict):
            return []
        trade_seq = state.seq - state.warmup_bars
        for bar in batch.get("bars") or []:
            if not isinstance(bar, dict):
                continue
            symbol = bar.get("symbol")
            close = _int(bar.get("c"))
            if isinstance(symbol, str) and symbol and close is not None and close > 0:
                series = self.hist.setdefault(symbol, [])
                series.append(close)
                if len(series) > MAX_HISTORY:
                    del series[: len(series) - MAX_HISTORY]
        self._reconcile(state, batch, trade_seq)
        if self.peak_equity is None or state.equity > self.peak_equity:
            self.peak_equity = state.equity
        for symbol in sorted(state.positions):
            holding = state.positions[symbol]
            if holding.qty <= 0:
                continue
            close = state.close(symbol)
            meta = self.meta.get(symbol)
            if meta is None:
                meta = {"kind": "dip", "entry_seq": trade_seq, "peak": 0}
                self.meta[symbol] = meta
            if close is not None and close > meta.get("peak", 0):
                meta["peak"] = close
        self.last_positions = set(state.positions)
        if state.warming_up:
            return []
        return self._decide(state, trade_seq)

    def _pending_sell(self, symbol):
        return any(it["side"] == "sell" and it["symbol"] == symbol for it in self.pending.values())

    def _pending_buy(self, symbol):
        return any(it["side"] == "buy" and it["symbol"] == symbol for it in self.pending.values())

    def _reconcile(self, state, batch, trade_seq):
        resolved_buys = set()
        resolved_sells = set()
        for fill in batch.get("fills") or []:
            if not isinstance(fill, dict):
                continue
            cid = fill.get("client_id")
            if cid is None:
                cid = fill.get("clientId")
            if cid is None:
                continue
            intent = self.pending.get(str(cid))
            if intent is None:
                continue
            symbol = intent["symbol"]
            status = fill.get("status")
            if status == "filled":
                self.fills_total += 1
                if intent["side"] == "buy":
                    self.filled_buys += 1
                    resolved_buys.add(symbol)
                    meta = self.meta.get(symbol)
                    if meta is None:
                        self.meta[symbol] = {"kind": intent["kind"], "entry_seq": intent["entry_seq"], "peak": 0}
                    else:
                        meta["kind"] = intent["kind"]
                        meta["entry_seq"] = intent["entry_seq"]
                        close = state.close(symbol)
                        meta["peak"] = close if close is not None else meta.get("peak", 0)
                else:
                    resolved_sells.add(symbol)
                    self.cooldown[symbol] = trade_seq
                    self.meta.pop(symbol, None)
            elif status == "rejected":
                if intent["side"] == "sell":
                    self.cooldown[symbol] = trade_seq
            self.pending.pop(str(cid), None)
        for symbol in sorted(set(state.positions) - self.last_positions):
            if symbol in resolved_buys:
                continue
            matches = sorted(
                (cid for cid, it in self.pending.items() if it["side"] == "buy" and it["symbol"] == symbol),
                key=lambda cid: (self.pending[cid]["created"], cid),
            )
            if matches:
                cid = matches[0]
                intent = self.pending.pop(cid)
                self.fills_total += 1
                self.filled_buys += 1
                self.meta[symbol] = {"kind": intent["kind"], "entry_seq": intent["entry_seq"], "peak": 0}
        for symbol in sorted(self.last_positions - set(state.positions)):
            if symbol in resolved_sells:
                continue
            matches = sorted(
                (cid for cid, it in self.pending.items() if it["side"] == "sell" and it["symbol"] == symbol),
                key=lambda cid: (self.pending[cid]["created"], cid),
            )
            if matches:
                self.pending.pop(matches[0])
                self.fills_total += 1
                self.cooldown[symbol] = trade_seq
                self.meta.pop(symbol, None)
        for cid in sorted(self.pending):
            if self.pending[cid]["created"] < trade_seq - 1:
                self.pending.pop(cid)
        for symbol in sorted(self.meta):
            if symbol in state.positions:
                continue
            if self._pending_buy(symbol) or self._pending_sell(symbol):
                continue
            self.meta.pop(symbol)

    def _drawdown(self, state):
        if not self.peak_equity or self.peak_equity <= 0:
            return None
        return (self.peak_equity - state.equity) * BPS // self.peak_equity

    def _mom24(self):
        momentum = {}
        for symbol in sorted(set(self.symbols) | set(self.hist)):
            closes = self.hist.get(symbol) or []
            if len(closes) >= 25 and closes[-25] > 0:
                momentum[symbol] = closes[-1] * BPS // closes[-25] - BPS
        return momentum

    def _in_cooldown(self, symbol, trade_seq):
        last = self.cooldown.get(symbol)
        return last is not None and trade_seq - last < COOLDOWN_BARS

    def _candidates(self, state, trade_seq):
        drawdown = self._drawdown(state)
        if drawdown is not None and drawdown > DD_BLOCK_BPS:
            return []
        scale = 5000 if (drawdown is not None and drawdown > DD_HALVE_BPS) else BPS
        found = {}
        for symbol in sorted(set(self.symbols) | set(self.hist)):
            closes = self.hist.get(symbol) or []
            if len(closes) < 9:
                continue
            if self._in_cooldown(symbol, trade_seq):
                continue
            if self._pending_buy(symbol):
                continue
            vol = VOL_BPS.get(symbol, DEFAULT_VOL_BPS)
            close = closes[-1]
            ret8 = close * BPS // closes[-9] - BPS
            if ret8 > -3 * vol:
                continue
            meta = self.meta.get(symbol)
            held = symbol in state.positions
            if held and (meta is None or meta.get("kind") != "trend"):
                continue
            score = 10 * BPS + (-ret8) * BPS // vol
            found[symbol] = {
                "symbol": symbol,
                "kind": "dip",
                "score": score,
                "target_bps": DIP_TARGET_BPS * scale // BPS,
                "slippage": DIP_BUY_SLIPPAGE_BPS,
            }
        momentum = self._mom24()
        if self._basket_trend_ok(momentum):
            for symbol in sorted(momentum):
                if symbol in state.positions or self._pending_buy(symbol):
                    continue
                if self._in_cooldown(symbol, trade_seq):
                    continue
                closes = self.hist.get(symbol) or []
                if len(closes) < 25:
                    continue
                vol = VOL_BPS.get(symbol, DEFAULT_VOL_BPS)
                mom = momentum[symbol]
                if mom < 3 * vol:
                    continue
                if closes[-1] * 24 <= sum(closes[-24:]):
                    continue
                score = 5 * BPS + mom * BPS // vol
                previous = found.get(symbol)
                if previous is None or score > previous["score"]:
                    found[symbol] = {
                        "symbol": symbol,
                        "kind": "trend",
                        "score": score,
                        "target_bps": TREND_TARGET_BPS * scale // BPS,
                        "slippage": TREND_BUY_SLIPPAGE_BPS,
                    }
        return sorted(found.values(), key=lambda cand: (-cand["score"], cand["symbol"]))

    def _basket_trend_ok(self, momentum):
        if len(momentum) < 5:
            return False
        median = _median(list(momentum.values()))
        breadth = sum(1 for value in momentum.values() if value > 0)
        return median is not None and median > 300 and breadth >= 5

    def _urgency(self, state, trade_seq):
        excluded = set(state.positions)
        excluded |= {it["symbol"] for it in self.pending.values()}
        excluded |= {sym for sym in self.cooldown if self._in_cooldown(sym, trade_seq)}
        ranked = []
        fallback = []
        for symbol in self.symbols:
            if symbol in excluded:
                continue
            closes = self.hist.get(symbol) or []
            if len(closes) >= 13 and closes[-13] > 0:
                ranked.append((closes[-1] * BPS // closes[-13] - BPS, symbol))
            elif trade_seq >= 58 and state.close(symbol) is not None:
                fallback.append(symbol)
        ranked.sort(key=lambda item: (-item[0], item[1]))
        picks = [symbol for _, symbol in ranked[:3]]
        if trade_seq >= 58:
            picks.extend(fallback[: 3 - len(picks)])
        return [
            {
                "symbol": symbol,
                "kind": "trend",
                "score": 0,
                "target_bps": URGENCY_TARGET_BPS,
                "slippage": TREND_BUY_SLIPPAGE_BPS,
            }
            for symbol in picks
        ]

    def _size(self, state, candidates, slots, trade_seq, drawdown=None):
        equity = state.equity
        cash_cap = CASH_USE_BPS
        buy_cap = MAX_NEW_BUYS_PER_BAR
        if drawdown is not None and drawdown > DD_HALVE_BPS:
            cash_cap = HALVE_CASH_USE_BPS
            buy_cap = HALVE_MAX_NEW_BUYS
        held_value = {}
        for symbol, holding in state.positions.items():
            held_value[symbol] = state.value(symbol, holding.qty) if holding.qty > 0 else 0
        exposure = sum(value for value in held_value.values() if value > 0)
        cash = state.cash
        reserved = sum(_int(it.get("notional"), 0) for it in self.pending.values() if it["side"] == "buy")
        open_count = sum(1 for value in held_value.values() if value > 0)
        pending_symbols = {it["symbol"] for it in self.pending.values() if it["side"] == "buy"}
        open_count += sum(1 for symbol in pending_symbols if symbol not in state.positions)
        orders = []
        for cand in candidates:
            if len(orders) >= slots:
                break
            if len(orders) >= buy_cap:
                break
            symbol = cand["symbol"]
            target = cand["target_bps"] * equity // BPS
            held = held_value.get(symbol, 0)
            desired = target - held
            if desired <= 0:
                continue
            room = SYMBOL_WEIGHT_BPS * equity // BPS - held
            if room <= 0:
                continue
            amount = desired if desired < room else room
            exposure_room = TOTAL_EXPOSURE_BPS * equity // BPS - exposure
            if exposure_room <= 0:
                continue
            amount = amount if amount < exposure_room else exposure_room
            cash_room = cash * cash_cap // BPS - reserved
            if cash_room <= 0:
                continue
            amount = amount if amount < cash_room else cash_room
            if amount < self.min_buy:
                continue
            if symbol not in state.positions and symbol not in pending_symbols:
                if open_count >= self.max_open:
                    continue
                open_count += 1
            cid = state.client_id()
            self.pending[cid] = {
                "side": "buy",
                "symbol": symbol,
                "kind": cand["kind"],
                "entry_seq": trade_seq,
                "created": trade_seq,
                "notional": amount,
                "max_slippage_bps": cand["slippage"],
            }
            reserved += amount
            exposure += amount
            pending_symbols.add(symbol)
            orders.append(
                {
                    "side": "buy",
                    "client_id": cid,
                    "symbol": symbol,
                    "notional_quote_units": int(amount),
                    "max_slippage_bps": int(cand["slippage"]),
                }
            )
        return orders

    def _decide(self, state, trade_seq):
        orders = []
        sells = []
        drawdown = self._drawdown(state)
        median24 = _median(list(self._mom24().values()))
        for symbol in sorted(state.positions):
            holding = state.positions[symbol]
            if holding.qty <= 0:
                continue
            close = state.close(symbol)
            value = state.value(symbol, holding.qty)
            if close is None or value <= 0:
                continue
            meta = self.meta.get(symbol)
            if meta is None:
                meta = {"kind": "dip", "entry_seq": trade_seq, "peak": close}
                self.meta[symbol] = meta
            kind = meta.get("kind", "dip")
            entry_seq = _int(meta.get("entry_seq"), trade_seq)
            peak = _int(meta.get("peak"), close) or close
            cost = holding.cost
            ret_bps = value * BPS // cost - BPS if cost > 0 else 0
            stop_bps = max(DIP_STOP_BPS, -DIP_STOP_VOL_MULT * VOL_BPS.get(symbol, DEFAULT_VOL_BPS))
            exit_now = False
            if cost > 0 and ret_bps <= stop_bps:
                exit_now = True
            elif kind == "dip" and ret_bps >= DIP_TP_BPS:
                exit_now = True
            elif kind == "trend" and ret_bps >= TREND_TP_BPS:
                exit_now = True
            elif kind == "dip" and trade_seq - entry_seq >= DIP_MAX_HOLD:
                exit_now = True
            elif kind == "trend" and trade_seq - entry_seq >= TREND_MAX_HOLD:
                exit_now = True
            elif kind == "trend" and median24 is not None and median24 < -200:
                exit_now = True
            elif ret_bps > TRAIL_ARM_BPS and close * BPS < peak * (BPS - TRAIL_GIVE_BACK_BPS):
                exit_now = True
            if exit_now and not self._pending_sell(symbol):
                sells.append(symbol)
        if len(sells) > self.max_orders:
            sells = sells[: self.max_orders]
        for symbol in sells:
            holding = state.positions[symbol]
            cid = state.client_id()
            self.pending[cid] = {
                "side": "sell",
                "symbol": symbol,
                "kind": "exit",
                "entry_seq": trade_seq,
                "created": trade_seq,
                "notional": 0,
            }
            self.cooldown[symbol] = trade_seq
            self.sells_issued += 1
            orders.append(
                {
                    "side": "sell",
                    "client_id": cid,
                    "symbol": symbol,
                    "qty": int(holding.qty),
                    "max_slippage_bps": SELL_SLIPPAGE_BPS,
                }
            )
        slots = self.max_orders - len(orders)
        if slots > 0:
            sold = set(sells)
            candidates = [cand for cand in self._candidates(state, trade_seq) if cand["symbol"] not in sold]
            if trade_seq >= 44 and self.filled_buys + self.sells_issued < MIN_TRADES:
                candidates = candidates + [
                    cand for cand in self._urgency(state, trade_seq) if cand["symbol"] not in sold
                ]
            orders.extend(self._size(state, candidates, slots, trade_seq, drawdown))
        return orders


STRATEGY = None


def on_hello(state):
    global STRATEGY
    STRATEGY = Strategy(getattr(state, "hello", None))


def on_batch(state, batch):
    global STRATEGY
    if STRATEGY is None:
        STRATEGY = Strategy(getattr(state, "hello", None))
    return STRATEGY.on_batch(state, batch)


def main():
    makefun_bars.run(on_batch, on_hello=on_hello)


if __name__ == "__main__":
    main()
