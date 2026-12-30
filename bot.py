"""Live crypto trading bot for predicted-crypto-week-02 (Python 3.13, stdlib only).

Strategy (backtested on 120 days of 6h bars, Binance US klines):
  Long/short trend with continuous sizing, per coin (BTC/ETH/SOL):
    gap = (SMA30 - SMA60) / SMA60 on 6h closes
    target = 0.15 * clip(gap / 0.025, -1, +1)   (0 inside a 0.2% deadband)
  Longs are spot (BTC-USD, ...), shorts are perps (<BASE>-PERP.HYPERLIQUID) at
  1x effective size (no leverage, no liquidation risk). Rebalanced when a new
  6h bar closes; weight changes below 0.25% of equity are skipped.
  Backtest (120d, 6h bars, 0.1% cost/trade): mean 7-day MPPM(gamma=10) +0.25,
  median +0.12, MPPM>0 in 58% of 7-day windows, median 33 fills/week
  (gate: window_fills >= 10).

Runs on your own infrastructure against https://api.predicted.gg, tagging every
order mf1.<commit8>.<n>. Prices come from Kraken's public API (no key);
predicted.gg itself sends no market prices.

Required environment variables (never commit keys):
  CT_API_KEY     API key for your bound predicted.gg agent
  RACE_COMMIT8   First 8 hex chars of your submitted git commit SHA
Optional:
  PREDICTED_API_URL / CT_API_URL   (default "https://api.predicted.gg")
  TRADE_SYMBOLS                    (default "BTC-USD,ETH-USD,SOL-USD")
  POLL_INTERVAL_SEC                (default "900": checks every 15 min)
  STATE_FILE                       (default "bot-state.json" next to this file)
  ONCE                             Set to "1" to run one cycle and exit
"""

from __future__ import annotations

import http.client
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$", re.IGNORECASE)
ASSET_CLASS = "crypto"
TIME_IN_FORCE = "gtc"
USER_AGENT = "zynth-crypto-momentum-week-02"
FAST, SLOW = 30, 60          # SMA lengths on 6h bars (7.5d / 15d lookback)
SCALE, DEAD = 0.025, 0.002   # full size at |gap| >= 2.5%; flat inside 0.2%
MAX_PER = 0.15               # max equity fraction per coin
DUST = 0.0025                # skip weight changes below 0.25% of equity
KRAKEN_PAIR = {"BTC-USD": "XBTUSD", "ETH-USD": "ETHUSD", "SOL-USD": "SOLUSD"}


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).isoformat()
    print(f"[{ts}] {msg}", flush=True)


def required_env(*names: str) -> str:
    for name in names:
        val = os.environ.get(name, "").strip()
        if val:
            return val
    raise RuntimeError(f"Missing required environment variable: {' or '.join(names)}")


def api_json(base_url: str, api_key: str, path: str, payload: dict | None = None) -> dict:
    """predicted.gg API call with retries (same pattern as fetch_json).

    The VM egress proxy intermittently truncates stdlib urllib reads
    (IncompleteRead / RemoteDisconnected), so a single attempt is not
    enough: retry up to 3 times with 1s then 2s backoff on truncated
    reads, 5xx responses and connection errors. 4xx errors are not
    retried (they will fail the same way every time). Retried POSTs
    reuse the same client_order_id, so a re-sent order is a duplicate
    of the same order, not a new one."""
    url = f"{base_url.rstrip('/')}{path}"
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = Request(url, data=data, method="GET" if payload is None else "POST",
                  headers={"Accept": "application/json", "User-Agent": USER_AGENT,
                           "Content-Type": "application/json",
                           "Authorization": f"Bearer {api_key}"})
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            with urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            # NOTE: HTTPError subclasses URLError, so it must be caught
            # first; 4xx is not retried, 5xx is.
            if exc.code < 500:
                body = exc.read().decode("utf-8", errors="replace")
                raise RuntimeError(f"HTTP {exc.code} {path}: {body[:300]}") from exc
            last_exc = exc
        except (http.client.IncompleteRead, http.client.RemoteDisconnected,
                URLError) as exc:
            last_exc = exc
        if attempt < 2:
            time.sleep(1.0 if attempt == 0 else 2.0)
    assert last_exc is not None
    if isinstance(last_exc, HTTPError):
        try:
            body = last_exc.read().decode("utf-8", errors="replace")
        except Exception:
            body = ""
        raise RuntimeError(f"HTTP {last_exc.code} {path}: {body[:300]}") from last_exc
    raise last_exc


def fetch_json(url: str) -> dict:
    """Kraken public GET with retries.

    The VM egress proxy intermittently truncates stdlib urllib reads
    (IncompleteRead / RemoteDisconnected), so a single attempt is not
    enough: retry up to 3 times with 1s then 2s backoff on truncated
    reads, 5xx responses and connection errors. 4xx errors are not
    retried (they will fail the same way every time)."""
    req = Request(url, headers={"Accept": "application/json", "User-Agent": USER_AGENT})
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            with urlopen(req, timeout=15) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            # NOTE: HTTPError subclasses URLError, so it must be caught
            # first; 4xx is not retried, 5xx is.
            if exc.code < 500:
                raise
            last_exc = exc
        except (http.client.IncompleteRead, http.client.RemoteDisconnected,
                URLError) as exc:
            last_exc = exc
        if attempt < 2:
            time.sleep(1.0 if attempt == 0 else 2.0)
    assert last_exc is not None
    raise last_exc


def kraken_closes(symbol: str, n: int = 80) -> list[float]:
    """Last n completed 6h closes from Kraken public OHLC (no key).
    Kraken has no 6h OHLC interval (valid: 1,5,15,30,60,240,1440,...), so 1h
    bars are aggregated into 6h bars (720 1h bars = 120 6h bars, 30 days)."""
    pair = KRAKEN_PAIR[symbol]
    doc = fetch_json(f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval=60")
    if doc.get("error"):
        raise RuntimeError(f"Kraken OHLC {symbol}: {doc['error']}")
    key = [k for k in doc["result"] if k != "last"][0]
    rows = doc["result"][key]
    # (timestamp, close); drop the incomplete current-hour bar
    hourly = [(int(r[0]), float(r[4])) for r in rows[:-1]]
    bars: dict[int, float] = {}
    for ts, close in hourly:
        bars[ts // 21600] = close  # last 1h close in each 6h block
    closes = [bars[k] for k in sorted(bars)]
    if len(closes) < SLOW + 2:
        raise RuntimeError(f"Kraken OHLC {symbol}: only {len(closes)} 6h bars")
    return closes[-n:]


def kraken_price(symbol: str) -> float:
    pair = KRAKEN_PAIR[symbol]
    doc = fetch_json(f"https://api.kraken.com/0/public/Ticker?pair={pair}")
    if doc.get("error"):
        raise RuntimeError(f"Kraken Ticker {symbol}: {doc['error']}")
    key = [k for k in doc["result"] if k != "last"][0]
    t = doc["result"][key]
    ask, bid = float(t["a"][0]), float(t["b"][0])
    if ask <= 0 or bid <= 0:
        raise RuntimeError(f"Kraken Ticker {symbol}: bad quote")
    return (ask + bid) / 2.0


def sma(vals: list[float], n: int) -> float:
    return sum(vals[-n:]) / n


def compute_target(closes: list[float]) -> float:
    """Target equity fraction for one coin: +long / -short / 0 flat."""
    fast = sma(closes, FAST)
    slow = sma(closes, SLOW)
    if slow <= 0:
        return 0.0
    gap = (fast - slow) / slow
    if abs(gap) < DEAD:
        return 0.0
    return MAX_PER * max(-1.0, min(1.0, gap / SCALE))


def floor_qty(qty: float) -> str:
    scale = 10 ** 6
    return f"{math.floor(qty * scale + 1e-9) / scale:.6f}"


class Bot:
    def __init__(self, base_url: str, api_key: str, commit8: str,
                 symbols: list[str], state_file: Path):
        self.base_url = base_url
        self.api_key = api_key
        self.commit8 = commit8
        self.symbols = symbols
        self.state_file = state_file
        self.seq = int(time.time())
        if state_file.exists():
            try:
                saved = json.loads(state_file.read_text())
                self.seq = max(self.seq, int(saved.get("seq", 0)))
            except Exception:
                pass

    def save_state(self) -> None:
        self.state_file.write_text(json.dumps({"seq": self.seq}) + "\n")

    def place(self, order: dict) -> None:
        self.seq += 1
        order["client_order_id"] = f"mf1.{self.commit8}.{self.seq}"
        accepted = api_json(self.base_url, self.api_key, "/v1/orders", payload=order)
        o = accepted.get("order") if isinstance(accepted.get("order"), dict) else {}
        r = accepted.get("receipt") if isinstance(accepted.get("receipt"), dict) else {}
        log(f"order {order['side']} {order.get('notional') or order.get('qty')} "
            f"{order['symbol']} id={order['client_order_id']} "
            f"order={r.get('order_id') or o.get('id') or ''} status={o.get('status', 'accepted')}")
        self.save_state()

    def run_cycle(self) -> None:
        account = api_json(self.base_url, self.api_key, "/v1/account")
        equity = float(account.get("equity") or 0.0)
        if not math.isfinite(equity) or equity <= 0:
            raise RuntimeError("Account equity unavailable or non-positive")
        pos_list = api_json(self.base_url, self.api_key, "/v1/positions")
        positions: dict[str, float] = {}
        for item in pos_list.get("items", []):
            positions[str(item["symbol"])] = float(item.get("qty") or 0.0)

        for symbol in self.symbols:
            base = symbol.split("-")[0]
            perp = f"{base}-PERP.HYPERLIQUID"
            try:
                closes = kraken_closes(symbol)
                price = kraken_price(symbol)
            except Exception as exc:
                log(f"{symbol} price source failed, skipped: {exc}")
                continue
            target_frac = compute_target(closes)
            target_notional = target_frac * equity
            spot_qty = positions.get(symbol, 0.0)
            perp_qty = positions.get(perp, 0.0)
            current_notional = (spot_qty + perp_qty) * price
            delta = target_notional - current_notional
            log(f"{symbol} price={price:.2f} target={target_frac:+.3f} "
                f"spot={spot_qty} perp={perp_qty} delta=${delta:,.0f}")
            if abs(delta) < equity * DUST:
                continue
            try:
                if target_notional > 0:
                    # want long: cover any perp short first, then buy spot
                    if perp_qty < 0:
                        self.place({"symbol": perp, "asset_class": ASSET_CLASS,
                                    "side": "buy", "type": "market",
                                    "qty": floor_qty(abs(perp_qty)),
                                    "time_in_force": TIME_IN_FORCE})
                        perp_qty = 0.0
                    need = target_notional - (spot_qty + perp_qty) * price
                    if need > equity * DUST:
                        self.place({"symbol": symbol, "asset_class": ASSET_CLASS,
                                    "side": "buy", "type": "market",
                                    "notional": f"{need:.2f}",
                                    "time_in_force": TIME_IN_FORCE})
                elif target_notional < 0:
                    # want short: sell any spot first, then sell perp
                    if spot_qty > 0:
                        self.place({"symbol": symbol, "asset_class": ASSET_CLASS,
                                    "side": "sell", "type": "market",
                                    "qty": floor_qty(spot_qty),
                                    "time_in_force": TIME_IN_FORCE})
                        spot_qty = 0.0
                    need = abs(target_notional) - abs(perp_qty) * price
                    if need > equity * DUST:
                        self.place({"symbol": perp, "asset_class": ASSET_CLASS,
                                    "side": "sell", "type": "market",
                                    "qty": floor_qty(need / price),
                                    "time_in_force": TIME_IN_FORCE})
                else:
                    # flat: close both legs
                    if perp_qty < 0:
                        self.place({"symbol": perp, "asset_class": ASSET_CLASS,
                                    "side": "buy", "type": "market",
                                    "qty": floor_qty(abs(perp_qty)),
                                    "time_in_force": TIME_IN_FORCE})
                    elif perp_qty > 0:
                        self.place({"symbol": perp, "asset_class": ASSET_CLASS,
                                    "side": "sell", "type": "market",
                                    "qty": floor_qty(perp_qty),
                                    "time_in_force": TIME_IN_FORCE})
                    if spot_qty > 0:
                        self.place({"symbol": symbol, "asset_class": ASSET_CLASS,
                                    "side": "sell", "type": "market",
                                    "qty": floor_qty(spot_qty),
                                    "time_in_force": TIME_IN_FORCE})
            except (RuntimeError, OSError) as exc:
                log(f"{symbol} order failed: {exc}")


def main() -> int:
    base_url = (os.environ.get("PREDICTED_API_URL", "").strip()
                or os.environ.get("CT_API_URL", "").strip()
                or "https://api.predicted.gg")
    api_key = required_env("CT_API_KEY")
    commit8 = required_env("RACE_COMMIT8").lower()
    if not COMMIT8_RE.match(commit8):
        raise RuntimeError("RACE_COMMIT8 must be exactly 8 hex characters from your submitted commit SHA")
    symbols = [s.strip() for s in os.environ.get("TRADE_SYMBOLS", "BTC-USD,ETH-USD,SOL-USD").split(",") if s.strip()]
    poll_sec = max(60, int(os.environ.get("POLL_INTERVAL_SEC", "900")))
    state_file = Path(os.environ.get("STATE_FILE", str(Path(__file__).resolve().parent / "bot-state.json")))
    run_once = os.environ.get("ONCE", "") == "1"
    bot = Bot(base_url, api_key, commit8, symbols, state_file)
    log(f"starting zynth-crypto-momentum bot (symbols={','.join(symbols)}, commit8={commit8}, poll={poll_sec}s)")
    while True:
        try:
            bot.run_cycle()
        except Exception as exc:
            log(f"cycle error: {exc}")
        if run_once:
            break
        time.sleep(poll_sec)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
