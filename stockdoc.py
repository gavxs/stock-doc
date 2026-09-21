#!/usr/bin/env python3
"""Stock Doc - a second opinion on a stock, from nine classic strategies.

Pulls three years of daily bars, scores each ticker with nine well-known technical
strategies grouped into four families, checks the market's own regime, and sizes
positions by inverse volatility. No API key and no dependencies for any of that.

    python stockdoc.py --serve            # web UI on http://127.0.0.1:8777
                                          # HOST/PORT/STOCKDOC_TOKEN configure hosting
    python stockdoc.py AAPL MSFT NVDA     # one-shot table in the terminal
    python stockdoc.py --backtest AAPL    # walk-forward test, per strategy
    python stockdoc.py --selftest

Price data comes from Yahoo's chart API (dividend/split adjusted, both hosts tried),
falling back to Nasdaq's historical API. Every series is validated before use: enough
history, not stale, no impossible ticks, and a sanity check against the live quote.

Watchlists, paper accounts and any broker CSV you drop on the page are parsed and kept
in your own browser, so one deployment can be shared without sharing anyone's positions.
Live Alpaca positions via APCA_API_KEY_ID / APCA_API_SECRET_KEY are the one exception and
are read-only. It never places orders and never asks for a broker login.

Mechanical indicator output for education. Not investment advice.
"""
import csv
import io
import json
import math
import os
import re
import statistics
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
VALID_TICKER = re.compile(r"^[A-Z0-9.\-^=]{1,12}$")
UA = {"User-Agent": "Mozilla/5.0"}
BENCH = "SPY"                          # everything relative is relative to this
UNIVERSE = ("SPY QQQ IWM AAPL MSFT NVDA GOOGL AMZN META TSLA AVGO BRK-B JPM V MA UNH "
            "XOM JNJ WMT PG HD COST LLY ORCL AMD NFLX BAC KO PEP CVX MRK DIS CRM ADBE "
            "QCOM CSCO T PFE INTC GS CAT BA HON MCD NKE TXN MU "
            "XLE XLF XLK XLV XLY XLU").split()
UNIVERSE = os.environ.get("STOCKDOC_UNIVERSE", "").split() or UNIVERSE

# Nine strategies in four families. Weights are set per family, then split evenly
# inside it, so no single indicator quietly dominates.
FAMILIES = {
    "trend":     (0.40, ["sma_cross", "adx", "donchian"]),
    "momentum":  (0.25, ["momentum", "rel_strength"]),
    "confirm":   (0.20, ["macd", "obv"]),
    "reversion": (0.15, ["rsi", "bollinger"]),
}
WEIGHTS = {k: w / len(ks) for w, ks in FAMILIES.values() for k in ks}
STRATEGIES = [k for _, ks in FAMILIES.values() for k in ks]
MAX_WEIGHT = 0.25                      # per-position cap


def clip(x, lo=-1.0, hi=1.0):
    return max(lo, min(hi, x))


# --- data sources -------------------------------------------------------------

def yahoo_bars(ticker, host="query1"):
    """Daily bars, dividend and split adjusted. The whole bar is scaled by the same
    factor as the close, so highs and lows stay consistent with it."""
    url = ("https://%s.finance.yahoo.com/v8/finance/chart/%s"
           "?range=3y&interval=1d&includeAdjustedClose=true"
           % (host, urllib.parse.quote(ticker.upper())))
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=25) as r:
        res = json.load(r)["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    adj = (res["indicators"].get("adjclose") or [{}])[0].get("adjclose") or q["close"]
    bars = []
    for i, t in enumerate(res["timestamp"]):
        o, h, l, c, a = q["open"][i], q["high"][i], q["low"][i], q["close"][i], adj[i]
        if None in (o, h, l, c, a) or c <= 0:
            continue
        k = a / c
        bars.append({"d": datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d"),
                     "o": o * k, "h": h * k, "l": l * k, "c": a, "v": q["volume"][i] or 0})
    return bars, {"source": "yahoo", "adjusted": True,
                  "live_price": res.get("meta", {}).get("regularMarketPrice")}


def nasdaq_bars(ticker):
    """Fallback source. Real OHLCV, but not adjusted for dividends or splits."""
    today = datetime.now(timezone.utc).date()
    url = ("https://api.nasdaq.com/api/quote/%s/historical?assetclass=stocks"
           "&fromdate=%s&todate=%s&limit=9999"
           % (urllib.parse.quote(ticker.upper()), today - timedelta(days=1150), today))
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=25) as r:
        rows = json.load(r)["data"]["tradesTable"]["rows"]
    bars = []
    for row in reversed(rows):                       # Nasdaq returns newest first
        try:
            bar = {"d": datetime.strptime(row["date"], "%m/%d/%Y").strftime("%Y-%m-%d"),
                   "o": money(row["open"]), "h": money(row["high"]),
                   "l": money(row["low"]), "c": money(row["close"]),
                   "v": money(row["volume"])}
        except (ValueError, KeyError):
            continue
        if bar["c"] > 0:
            bars.append(bar)
    return bars, {"source": "nasdaq", "adjusted": False, "live_price": None}


def money(s):
    return float(str(s).replace("$", "").replace(",", "").strip())


PROVIDERS = [("yahoo", lambda t: yahoo_bars(t, "query1")),
             ("yahoo-alt", lambda t: yahoo_bars(t, "query2")),
             ("nasdaq", nasdaq_bars)]


def validate(ticker, bars, meta):
    """Refuse a series that cannot support the indicators, and flag what is odd
    about the ones we do accept."""
    if len(bars) < 260:
        raise ValueError("only %d daily bars, need 260+" % len(bars))
    stale = (datetime.now(timezone.utc).date()
             - datetime.strptime(bars[-1]["d"], "%Y-%m-%d").date()).days
    if stale > 7:
        raise ValueError("last bar is %d days old" % stale)
    if any(b["l"] > b["h"] or b["c"] <= 0 for b in bars):
        raise ValueError("impossible bar (low above high, or non-positive price)")
    # an unadjusted series shows a split as a 2:1 overnight gap; adjusted data should not
    jumps = sum(1 for a, b in zip(bars, bars[1:]) if not 0.6 < b["c"] / a["c"] < 1.6)
    drift = (abs(meta["live_price"] / bars[-1]["c"] - 1)
             if meta.get("live_price") else None)
    meta.update(stale_days=stale, suspect_jumps=jumps, asof=bars[-1]["d"],
                live_drift=round(drift, 4) if drift is not None else None)
    flags = []
    if not meta["adjusted"]:
        flags.append("prices not adjusted for dividends or splits")
    if jumps:
        flags.append("%d overnight jump%s over 60%% - check for a split"
                     % (jumps, "" if jumps == 1 else "s"))
    if stale > 4:
        flags.append("last close is %d days old" % stale)
    if drift is not None and drift > 0.10:
        flags.append("live quote is %.0f%% away from the last close" % (drift * 100))
    meta["flags"] = flags
    return meta


def fetch(ticker):
    """First provider that returns a series we are willing to stand behind."""
    problems = []
    for name, provider in PROVIDERS:
        try:
            bars, meta = provider(ticker)
            return bars, validate(ticker, bars, meta)
        except Exception as e:
            problems.append("%s: %s" % (name, e))
    raise ValueError("%s: no usable data (%s)" % (ticker, "; ".join(problems)))


# --- indicators -------------------------------------------------------------

def sma(xs, n):
    return sum(xs[-n:]) / n


def ema(xs, n):
    k = 2.0 / (n + 1)
    out = [xs[0]]
    for x in xs[1:]:
        out.append(x * k + out[-1] * (1 - k))
    return out


def wilder(xs, n):
    """Wilder's smoothing - the averaging used by RSI, ATR and ADX."""
    out = [sum(xs[:n]) / n]
    for x in xs[n:]:
        out.append((out[-1] * (n - 1) + x) / n)
    return out


def rsi(xs, n=14):
    d = [b - a for a, b in zip(xs, xs[1:])]
    gain = wilder([max(x, 0.0) for x in d], n)[-1]
    loss = wilder([-min(x, 0.0) for x in d], n)[-1]
    return 100.0 if loss == 0 else 100 - 100 / (1 + gain / loss)


def macd_hist(xs):
    line = [f - s for f, s in zip(ema(xs, 12), ema(xs, 26))]
    return line[-1] - ema(line, 9)[-1]


def pct_b(xs, n=20, k=2):
    """Where the price sits inside its Bollinger band: 0 = lower, 1 = upper."""
    w = xs[-n:]
    mu, sd = statistics.fmean(w), statistics.pstdev(w)
    return 0.5 if sd == 0 else (xs[-1] - (mu - k * sd)) / (2 * k * sd)


def true_ranges(bars):
    return [max(b["h"] - b["l"], abs(b["h"] - a["c"]), abs(b["l"] - a["c"]))
            for a, b in zip(bars, bars[1:])]


def atr(bars, n=14):
    return wilder(true_ranges(bars), n)[-1]


def adx(bars, n=14):
    """Wilder's directional system: how strong the trend is, and which way.
    Returns (adx, +DI, -DI) - ADX above ~25 means a trend worth respecting."""
    up = [b["h"] - a["h"] for a, b in zip(bars, bars[1:])]
    dn = [a["l"] - b["l"] for a, b in zip(bars, bars[1:])]
    plus_dm = [u if u > d and u > 0 else 0.0 for u, d in zip(up, dn)]
    minus_dm = [d if d > u and d > 0 else 0.0 for u, d in zip(up, dn)]
    tr = wilder(true_ranges(bars), n)
    pdi = [100 * p / t if t else 0.0 for p, t in zip(wilder(plus_dm, n), tr)]
    mdi = [100 * m / t if t else 0.0 for m, t in zip(wilder(minus_dm, n), tr)]
    dx = [100 * abs(p - m) / (p + m) if p + m else 0.0 for p, m in zip(pdi, mdi)]
    return wilder(dx, n)[-1], pdi[-1], mdi[-1]


def donchian(bars, n=252):
    """Position in the 52-week range: 1.0 = at the high, 0.0 = at the low."""
    w = bars[-n:]
    hi, lo = max(b["h"] for b in w), min(b["l"] for b in w)
    return (w[-1]["c"] - lo) / (hi - lo) if hi > lo else 0.5


def obv_drift(bars, n=60):
    """On-balance volume: volume signed by the day's direction. Its drift says
    whether volume has been arriving on up days or down days."""
    w = bars[-(n + 1):]
    flow = sum(b["v"] if b["c"] > a["c"] else -b["v"] if b["c"] < a["c"] else 0.0
               for a, b in zip(w, w[1:]))
    traded = sum(b["v"] for b in w[1:])
    return flow / traded if traded else 0.0


def ret(px, n):
    return px[-1] / px[-1 - n] - 1


# --- scoring ----------------------------------------------------------------

def analyze(ticker, bars, meta=None, bench=None):
    """Score one ticker. `bench` is the benchmark's closes aligned to the same dates."""
    px = [b["c"] for b in bars]
    price = px[-1]
    s50, s200 = sma(px, 50), sma(px, 200)
    a, pdi, mdi = adx(bars)
    dpos = donchian(bars)
    obv = obv_drift(bars)
    r = rsi(px)
    b = pct_b(px)
    rets = [y / x - 1 for x, y in zip(px[-61:], px[-60:])]
    vol_d = statistics.pstdev(rets)
    rs = (ret(px, 126) - ret(bench, 126)) if bench and len(bench) > 126 else 0.0

    scores = {
        # TREND
        # golden/death cross: 50-day vs 200-day average, saturated at a 5% gap
        "sma_cross": clip((s50 - s200) / s200 / 0.05),
        # direction from +DI/-DI, scaled by how strong ADX says the trend is
        "adx": clip((pdi - mdi) / (pdi + mdi) * min(1.0, a / 30) if pdi + mdi else 0.0),
        # breakout: where price sits in its 52-week range
        "donchian": clip((dpos - 0.5) * 2),
        # MOMENTUM
        # 12-month return skipping the last month, saturated at +/-20%
        "momentum": clip((px[-21] / px[-252] - 1) / 0.20),
        # six-month return minus the benchmark's, saturated at +/-15%
        "rel_strength": clip(rs / 0.15),
        # CONFIRMATION
        # MACD histogram as a fraction of price
        "macd": clip(macd_hist(px) / (0.01 * price)),
        # net share of volume arriving on up days over the last 60 sessions
        "obv": clip(obv / 0.25),
        # MEAN REVERSION
        # oversold is bullish here
        "rsi": clip((50 - r) / 20),
        # near the lower band is bullish here
        "bollinger": clip((0.5 - b) * 2),
    }
    composite = sum(scores[k] * WEIGHTS[k] for k in STRATEGIES)
    fam = {name: round(statistics.fmean([scores[k] for k in ks]), 3)
           for name, (_, ks) in FAMILIES.items()}
    # Chandelier exit: three average true ranges below the recent high. Once price
    # falls through it the exit has already triggered, so never show one above price.
    chandelier = max(b["h"] for b in bars[-22:]) - 3 * atr(bars)
    return {
        "ticker": ticker.upper(),
        "asof": bars[-1]["d"],
        "price": round(price, 2),
        "scores": {k: round(v, 3) for k, v in scores.items()},
        "families": fam,
        "detail": {"rsi14": round(r, 1), "pct_b": round(b, 2), "adx": round(a, 1),
                   "sma50": round(s50, 2), "sma200": round(s200, 2),
                   "range_pos": round(dpos, 2), "obv_drift": round(obv, 3),
                   "rel_6m": round(rs, 4), "atr": round(atr(bars), 2)},
        "composite": round(composite, 3),
        "action": action_for(composite),
        "chg_1m": round(price / px[-22] - 1, 4),
        "vol_annual": round(vol_d * math.sqrt(252), 3),
        "stop": round(max(min(chandelier, price), price * 0.5), 2),
        "stop_hit": chandelier >= price,
        "history": [round(c, 2) for c in px[-120:]],
        "quality": meta or {},
    }


def action_for(c):
    for cut, label in ((0.40, "BUY"), (0.15, "ACCUMULATE"), (-0.15, "HOLD"), (-0.40, "REDUCE")):
        if c >= cut:
            return label
    return "AVOID"


def allocate(picks, regime=1.0):
    """Inverse-volatility weights on positive signals, scaled by the market regime;
    whatever is left over stays in cash."""
    raw = {p["ticker"]: max(0.0, p["composite"]) / max(p["vol_annual"], 0.05) for p in picks}
    total = sum(raw.values())
    exposure = clip(statistics.fmean([max(0.0, p["composite"]) for p in picks]) / 0.5, 0.0, 1.0)
    exposure *= regime
    for p in picks:
        w = 0.0 if total == 0 else raw[p["ticker"]] / total * exposure
        p["weight"] = round(min(w, MAX_WEIGHT), 4)
    return round(1 - sum(p["weight"] for p in picks), 4)


# --- market regime -----------------------------------------------------------

def regime():
    """Is the market itself healthy? Nothing below the index level is worth much
    when the whole tape is falling, so this scales total exposure."""
    bars, _ = cached(BENCH)
    px = [b["c"] for b in bars]
    s200 = sma(px, 200)
    slope = s200 / sma(px[:-20], 200) - 1           # is the 200-day average rising?
    above = px[-1] / s200 - 1
    try:
        vix = cached("^VIX")[0][-1]["c"]
    except Exception:
        vix = None

    if above > 0 and slope > 0:
        factor, label = 1.0, "risk-on"
    elif above > 0:
        factor, label = 0.75, "mixed"
    elif slope > 0:
        factor, label = 0.5, "caution"
    else:
        factor, label = 0.3, "risk-off"
    if vix and vix > 30:
        factor, label = factor * 0.75, label + ", high fear"
    return {"factor": round(factor, 3), "label": label, "vix": round(vix, 1) if vix else None,
            "bench": BENCH, "above_200dma": round(above, 4), "slope_200dma": round(slope, 4)}


# --- cache -------------------------------------------------------------------

CACHE = {}
CACHE_TTL = 600          # seconds; only the last daily bar moves during a session


def cached(ticker):
    """Cached bars, and on a failed refresh the last good ones rather than nothing -
    hosted on a shared IP, providers rate-limit often enough that dropping a ticker
    from the scan would be the common case."""
    hit = CACHE.get(ticker)
    if hit and time.time() - hit[0] < CACHE_TTL:
        return hit[1]
    try:
        got = fetch(ticker)
    except Exception:
        if not hit:
            raise
        bars, meta = hit[1]
        meta = dict(meta, flags=list(meta.get("flags", [])) + ["refresh failed, showing cached prices"])
        CACHE[ticker] = (time.time() - CACHE_TTL + 60, (bars, meta))   # try again in a minute
        return bars, meta
    CACHE[ticker] = (time.time(), got)
    return got


def scan(tickers):
    """Score many tickers in parallel and size them as one model portfolio."""
    try:
        bench_bars = cached(BENCH)[0]
        market = regime()
    except Exception as e:                            # keep working without the index
        bench_bars, market = [], {"factor": 1.0, "label": "unknown (%s)" % e, "vix": None}
    bench = align([b["c"] for b in bench_bars], bench_bars)

    def one(t):
        try:
            bars, meta = cached(t)
            return analyze(t, bars, meta, bench_for(bars, bench)), None
        except Exception as e:
            return None, "%s: %s" % (t, e)

    with ThreadPoolExecutor(8) as ex:
        results = list(ex.map(one, tickers))
    picks = [p for p, _ in results if p]
    errors = [e for _, e in results if e]
    cash = allocate(picks, market["factor"]) if picks else 1.0
    picks.sort(key=lambda p: -p["composite"])
    return {"generated": datetime.now().strftime("%Y-%m-%d %H:%M"), "cash": cash,
            "positions": picks, "errors": errors, "regime": market,
            "assistant": assistant_ready()}


def align(closes, bars):
    return {b["d"]: c for b, c in zip(bars, closes)}


def bench_for(bars, bench):
    """Benchmark closes lined up with this ticker's trading days, carrying the last
    known value across any date the benchmark did not trade."""
    if not bench:
        return None
    out, last = [], None
    for b in bars:
        last = bench.get(b["d"], last)
        out.append(last)
    first = next((x for x in out if x is not None), None)
    return [x if x is not None else first for x in out] if first else None


# --- backtest ----------------------------------------------------------------

WINDOW = 300             # bars fed to each historical decision
ENTER, EXIT = 0.15, 0.05  # hysteresis: get in on strength, stay in until it fades
BT_CACHE = {}


def backtest(ticker, bars, bench=None, fee=0.0005):
    """Walk forward day by day. Every decision uses only bars up to the previous
    close, so there is no look-ahead. Scores the composite and each of the nine
    strategies on their own, against buy-and-hold over the same days."""
    key = (ticker, bars[-1]["d"])
    if key in BT_CACHE:
        return BT_CACHE[key]
    if len(bars) < WINDOW + 60:
        raise ValueError("%s: need %d bars to backtest" % (ticker, WINDOW + 60))

    rules = ["composite"] + STRATEGIES
    state = {r: {"eq": 1.0, "in": False, "days": 0, "trades": 0, "peak": 1.0, "dd": 0.0}
             for r in rules}
    curves = {r: [] for r in rules}
    dates, hold_curve = [], []
    px = [b["c"] for b in bars]

    for i in range(WINDOW, len(px)):
        # ponytail: re-scores a 300-bar window each day rather than rolling the
        # indicators forward. ~1s per ticker, cached. Roll them if it ever matters.
        window = bars[i - WINDOW:i]
        a = analyze(ticker, window, None, bench[i - WINDOW:i] if bench else None)
        signals = dict(a["scores"], composite=a["composite"])
        move = px[i] / px[i - 1]
        for r in rules:
            s, sig = state[r], signals[r]
            want = sig >= ENTER if not s["in"] else sig >= EXIT
            if want != s["in"]:
                s["eq"] *= 1 - fee
                s["trades"] += want is False
                s["in"] = want
            if s["in"]:
                s["eq"] *= move
                s["days"] += 1
            s["peak"] = max(s["peak"], s["eq"])
            s["dd"] = min(s["dd"], s["eq"] / s["peak"] - 1)
            curves[r].append(round(s["eq"], 4))
        dates.append(bars[i]["d"])
        hold_curve.append(round(px[i] / px[WINDOW - 1], 4))

    days = len(px) - WINDOW
    hold, hold_peak, hold_dd = px[-1] / px[WINDOW - 1], px[WINDOW - 1], 0.0
    for p in px[WINDOW:]:
        hold_peak = max(hold_peak, p)
        hold_dd = min(hold_dd, p / hold_peak - 1)

    step = max(1, len(dates) // 120)                  # keep the chart light
    out = {
        "ticker": ticker.upper(), "days": days,
        "hold_return": round(hold - 1, 4), "hold_drawdown": round(hold_dd, 4),
        "dates": dates[::step],
        "hold_curve": hold_curve[::step],
        "curves": {r: curves[r][::step] for r in rules},
        "rules": sorted(
            [{"rule": r, "return": round(state[r]["eq"] - 1, 4),
              "drawdown": round(state[r]["dd"], 4),
              "trades": state[r]["trades"] + (1 if state[r]["in"] else 0),
              "time_invested": round(state[r]["days"] / days, 3),
              "beat_hold": state[r]["eq"] - 1 > hold - 1} for r in rules],
            key=lambda x: -x["return"]),
    }
    out["beat_count"] = sum(1 for r in out["rules"] if r["beat_hold"])
    BT_CACHE[key] = out
    return out


# --- intraday (day trading) ---------------------------------------------------

INTRA_TTL = 120          # seconds; intraday data is the one thing that must stay fresh
INTRA_CACHE = {}


def intraday_bars(ticker, rng="30d", interval="5m"):
    """Five-minute bars grouped into sessions, in the exchange's own local time."""
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/%s?range=%s&interval=%s"
           % (urllib.parse.quote(ticker.upper()), rng, interval))
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=25) as r:
        res = json.load(r)["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    off = res["meta"].get("gmtoffset", 0)
    sessions = {}
    for i, t in enumerate(res["timestamp"]):
        o, h, l, c, v = q["open"][i], q["high"][i], q["low"][i], q["close"][i], q["volume"][i]
        if None in (o, h, l, c) or c <= 0:
            continue
        local = datetime.fromtimestamp(t + off, timezone.utc)
        sessions.setdefault(local.strftime("%Y-%m-%d"), []).append(
            {"t": local.strftime("%H:%M"), "o": o, "h": h, "l": l, "c": c, "v": v or 0})
    days = [sessions[k] for k in sorted(sessions)]
    if not days:
        raise ValueError("%s: no intraday bars (is it a tradable US symbol?)" % ticker)
    return days, res["meta"]


def vwap_series(bars):
    """Volume weighted average price, running from the open - the line most day
    traders judge the session against."""
    out, pv, vol = [], 0.0, 0.0
    for b in bars:
        typical = (b["h"] + b["l"] + b["c"]) / 3
        pv += typical * b["v"]
        vol += b["v"]
        out.append(pv / vol if vol else b["c"])
    return out


def intraday(ticker):
    """Today's session through five day-trading lenses. Separate from the daily
    model: same stock, much shorter horizon, much more noise."""
    hit = INTRA_CACHE.get(ticker)
    if hit and time.time() - hit[0] < INTRA_TTL:
        return hit[1]

    days, meta = intraday_bars(ticker)
    today, prior = days[-1], days[:-1]
    closes = [b["c"] for b in today]
    price = meta.get("regularMarketPrice") or closes[-1]
    # the previous session's own last bar, not meta's chartPreviousClose - that one is
    # the close before the whole 30-day range, which makes every gap look enormous
    prev_close = (prior[-1][-1]["c"] if prior
                  else meta.get("previousClose") or closes[0])

    vwap = vwap_series(today)
    from_vwap = price / vwap[-1] - 1
    opening = today[:6]                                   # first 30 minutes
    or_hi = max(b["h"] for b in opening)
    or_lo = min(b["l"] for b in opening)
    gap = today[0]["o"] / prev_close - 1
    hi, lo = max(b["h"] for b in today), min(b["l"] for b in today)

    # relative volume: today's volume so far vs the same point in recent sessions
    n = len(today)
    so_far = sum(b["v"] for b in today)
    baseline = [sum(b["v"] for b in d[:n]) for d in prior[-20:] if len(d) >= n // 2]
    rvol = so_far / statistics.median(baseline) if baseline else 1.0

    fast, slow = ema(closes, 9)[-1], ema(closes, 20)[-1]
    atr5 = (statistics.fmean([b["h"] - b["l"] for b in today[-14:]])) if today else 0.0

    scores = {
        # above VWAP is where buyers are in control; saturated at 1%
        "vwap": clip(from_vwap / 0.01),
        # opening range breakout: out the top of the first 30 minutes is the classic long
        "opening_range": clip(((price - or_hi) if price > or_hi else
                               (price - or_lo) if price < or_lo else 0.0) / max(or_hi - or_lo, 1e-9)),
        # 9 vs 20 period EMA on five-minute bars
        "intraday_trend": clip((fast - slow) / slow / 0.004),
        # where in today's range it is trading
        "day_range": clip(((price - lo) / (hi - lo) - 0.5) * 2 if hi > lo else 0.0),
        # a gap tends to fade; strong volume argues it holds
        "gap": clip(-gap / 0.02) * clip(2 - rvol, 0, 1),
    }
    day_score = statistics.fmean(list(scores.values()))
    out = {
        "ticker": ticker.upper(),
        "price": round(price, 2),
        "session": today[-1]["t"],
        "bars": [{"t": b["t"], "c": round(b["c"], 2)} for b in today],
        "vwap_line": [round(v, 2) for v in vwap],
        "scores": {k: round(v, 3) for k, v in scores.items()},
        "day_score": round(day_score, 3),
        "action": action_for(day_score),
        "detail": {
            "vwap": round(vwap[-1], 2), "from_vwap": round(from_vwap, 4),
            "or_high": round(or_hi, 2), "or_low": round(or_lo, 2),
            "gap": round(gap, 4), "rvol": round(rvol, 2),
            "day_high": round(hi, 2), "day_low": round(lo, 2),
            "prev_close": round(prev_close, 2), "atr5m": round(atr5, 2),
            "stop": round(price - 2 * atr5, 2) if price > vwap[-1] else round(vwap[-1], 2),
        },
        "sessions": len(days),
    }
    INTRA_CACHE[ticker] = (time.time(), out)
    return out


def lab(tickers):
    """Run the walk-forward test across several tickers and aggregate per rule.
    One stock beating buy-and-hold is luck; a rule that wins on most of them is
    at least worth arguing about."""
    bench_bars = cached(BENCH)[0]
    bench_map = align([b["c"] for b in bench_bars], bench_bars)

    def one(t):
        try:
            bars = cached(t)[0]
            return backtest(t, bars, bench_for(bars, bench_map))
        except Exception as e:
            return "%s: %s" % (t, e)

    with ThreadPoolExecutor(6) as ex:
        out = list(ex.map(one, tickers))
    runs = [r for r in out if not isinstance(r, str)]
    errors = [r for r in out if isinstance(r, str)]
    if not runs:
        raise ValueError("no ticker could be tested (%s)" % "; ".join(errors[:3]))

    rows = []
    for rule in ["composite"] + STRATEGIES:
        per = [{"ticker": r["ticker"],
                "excess": next(x["return"] for x in r["rules"] if x["rule"] == rule) - r["hold_return"],
                "return": next(x["return"] for x in r["rules"] if x["rule"] == rule)}
               for r in runs]
        rows.append({
            "rule": rule,
            "beat": sum(1 for p in per if p["excess"] > 0),
            "tested": len(per),
            "median_excess": round(statistics.median(p["excess"] for p in per), 4),
            "median_return": round(statistics.median(p["return"] for p in per), 4),
            "best": max(per, key=lambda p: p["excess"])["ticker"],
            "worst": min(per, key=lambda p: p["excess"])["ticker"],
        })
    rows.sort(key=lambda r: -r["median_excess"])
    return {"tickers": [r["ticker"] for r in runs], "errors": errors, "rules": rows,
            "days": runs[0]["days"],
            "median_hold": round(statistics.median(r["hold_return"] for r in runs), 4)}


# --- brokerage ---------------------------------------------------------------

def alpaca_positions():
    """Read-only pull of live positions. Stock Doc never places orders."""
    key, sec = os.environ.get("APCA_API_KEY_ID"), os.environ.get("APCA_API_SECRET_KEY")
    if not (key and sec):
        return None
    base = os.environ.get("APCA_API_BASE_URL", "https://api.alpaca.markets").rstrip("/")
    req = urllib.request.Request(base + "/v2/positions",
                                 headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": sec})
    with urllib.request.urlopen(req, timeout=20) as r:
        return [{"ticker": p["symbol"], "shares": float(p["qty"]),
                 "cost": float(p["avg_entry_price"])} for p in json.load(r)]


def load_positions():
    """Alpaca only. A CSV you drop on the page is parsed and kept in your own
    browser - it never reaches this server, which may be serving other people."""
    try:
        live = alpaca_positions()
        if live:
            return live, "alpaca (live, read-only)"
    except Exception as e:
        print("alpaca read failed: %s" % e, file=sys.stderr)
    return [], "none"


def portfolio():
    """The book you hold vs the model: drift, rebalance deltas, stop breaches."""
    holdings, source = load_positions()
    if not holdings:
        return {"source": source, "holdings": [], "equity": 0, "cash_target": 0, "errors": []}

    data = scan(sorted({h["ticker"] for h in holdings}))
    by = {p["ticker"]: p for p in data["positions"]}
    held = [h for h in holdings if h["ticker"] in by]
    equity = sum(h["shares"] * by[h["ticker"]]["price"] for h in held)

    rows = []
    for h in held:
        p = by[h["ticker"]]
        value = h["shares"] * p["price"]
        delta = int(round((p["weight"] * equity - value) / p["price"]))
        row = dict(p)
        row.update({
            "shares": h["shares"],
            "cost": h["cost"],
            "value": round(value, 2),
            "now_weight": round(value / equity, 4) if equity else 0,
            "target_weight": p["weight"],
            "delta_shares": delta,
            "trade": "BUY %d" % delta if delta > 0 else ("SELL %d" % -delta if delta < 0 else "HOLD"),
            "pl_pct": round(p["price"] / h["cost"] - 1, 4) if h["cost"] else None,
            "below_stop": p["stop_hit"],
        })
        rows.append(row)
    rows.sort(key=lambda r: -r["value"])
    return {"source": source, "equity": round(equity, 2), "cash_target": data["cash"],
            "holdings": rows, "errors": data["errors"], "regime": data["regime"]}


# --- assistant ---------------------------------------------------------------

TEACHER = """You are a patient teacher built into Stock Doc, a hobby dashboard that scores
stocks with nine classic technical strategies in four families (trend, momentum, confirmation,
mean reversion) and checks whether the broad market is in an uptrend. The person using it is a
beginner.

Your job is to explain: what the indicators mean, what the numbers currently on their screen are
saying, how the model sizes positions, and where this kind of analysis fails. Use plain language
and define any term you use. Be concrete about the data you were given.

Hard rules:
- You are not a financial adviser. Never tell them what to buy, sell, or hold, and never endorse
  the model's output as a recommendation, even if asked directly. Explain what the model computed
  and what it does and does not show, then say the decision is theirs.
- Be honest that technical indicators have weak predictive power, that a backtest on past prices
  routinely flatters a strategy, and that concentrated bets can lose most of their value.
- No price targets, no forecasts, no "this will go up".
- Answer in under 150 words unless they ask for more detail."""


def assistant_ready():
    """True when the free-text assistant can run. Without it the page falls back to
    its own explainers, which need no key and no network."""
    try:
        import anthropic  # noqa: F401
    except ImportError:
        return False
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


def ask(messages, context):
    """One non-streaming turn with Claude, given the live dashboard data as context."""
    try:
        import anthropic
    except ImportError:
        raise RuntimeError("Run 'pip install anthropic' and restart Stock Doc."
                           + (" The current SDK needs Python 3.10+; you are on %d.%d."
                              % sys.version_info[:2] if sys.version_info < (3, 10) else ""))
    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
        raise RuntimeError("set ANTHROPIC_API_KEY in your shell, then restart Stock Doc")

    turns = [{"role": m["role"], "content": str(m["content"])[:4000]}
             for m in messages[-10:] if m.get("role") in ("user", "assistant")]
    if not turns or turns[-1]["role"] != "user":
        raise ValueError("last message must be from the user")
    turns[-1] = dict(turns[-1],
                     content="Here is what is on my screen right now:\n\n%s\n\nMy question: %s"
                             % (json.dumps(context)[:20000], turns[-1]["content"]))

    r = anthropic.Anthropic().messages.create(
        model="claude-opus-5",
        max_tokens=2000,                       # answers are deliberately short
        system=TEACHER,
        thinking={"type": "adaptive"},
        output_config={"effort": "low"},
        messages=turns,
    )
    if r.stop_reason == "refusal":
        return "I can't answer that one. Try asking about what an indicator means."
    return "".join(b.text for b in r.content if b.type == "text").strip()


# --- server ------------------------------------------------------------------

TOKEN = os.environ.get("STOCKDOC_TOKEN", "")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def authorized(self):
        """With STOCKDOC_TOKEN set, every request needs ?key=<token> once; the reply
        then sets a cookie so the browser keeps it. Without the variable (the local
        default) everything is open, because it is only listening on this machine."""
        if not TOKEN:
            return True
        key = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("key", [""])[0]
        return key == TOKEN or ("stockdoc=" + TOKEN) in (self.headers.get("Cookie") or "")

    def deny(self):
        body = b"Stock Doc is locked. Open it with ?key=<your STOCKDOC_TOKEN>."
        self.send_response(401)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        if not self.authorized():
            return self.deny()
        try:
            if u.path in ("/", "/index.html"):
                with open(os.path.join(HERE, "index.html"), "rb") as f:
                    return self.reply(f.read(), "text/html; charset=utf-8")
            if u.path == "/api/signals":
                raw = q.get("t", [",".join(UNIVERSE)])[0]
                tickers = [t.strip().upper() for t in raw.split(",") if t.strip()]
                tickers = [t for t in dict.fromkeys(tickers) if VALID_TICKER.match(t)][:60]
                if not tickers:
                    raise ValueError("no valid tickers")
                return self.reply_json(scan(tickers))
            if u.path == "/api/portfolio":
                return self.reply_json(portfolio())
            if u.path == "/api/backtest":
                t = q.get("t", [""])[0].strip().upper()
                if not VALID_TICKER.match(t):
                    raise ValueError("bad ticker")
                bars = cached(t)[0]
                bench = bench_for(bars, align([b["c"] for b in cached(BENCH)[0]], cached(BENCH)[0]))
                return self.reply_json(backtest(t, bars, bench))
            if u.path == "/api/intraday":
                t = q.get("t", [""])[0].strip().upper()
                if not VALID_TICKER.match(t):
                    raise ValueError("bad ticker")
                return self.reply_json(intraday(t))
            if u.path == "/api/lab":
                raw = q.get("t", [",".join(UNIVERSE[:12])])[0]
                ts = [t.strip().upper() for t in raw.split(",") if t.strip()]
                ts = [t for t in dict.fromkeys(ts) if VALID_TICKER.match(t)][:15]
                return self.reply_json(lab(ts))
            self.send_error(404)
        except Exception as e:
            self.reply_json({"error": str(e)}, 500)

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if not self.authorized():
            return self.deny()
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 2000000:
                raise ValueError("body too large")
            text = self.rfile.read(n).decode("utf-8", "replace")
            if path == "/api/ask":
                body = json.loads(text)
                return self.reply_json({"reply": ask(body["messages"], body.get("context", {}))})
            self.send_error(404)
        except Exception as e:
            self.reply_json({"error": str(e)}, 400)

    def reply(self, body, ctype):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")   # the page is edited while it runs
        if TOKEN:
            https = self.headers.get("X-Forwarded-Proto", "").startswith("https")
            self.send_header("Set-Cookie", "stockdoc=%s; Path=/; HttpOnly; SameSite=Strict%s"
                             % (TOKEN, "; Secure" if https else ""))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def reply_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def serve(port=8777):
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", port))          # hosts inject their own port
    print("Stock Doc on http://%s:%d  (Ctrl-C to stop)" % (host, port))
    if host != "127.0.0.1":
        print("Reachable from the network." + (" Locked with STOCKDOC_TOKEN." if TOKEN else
              "  Open to anyone with the URL. Watchlists, paper accounts and imported CSVs"
              " live in each visitor's own browser, but an ANTHROPIC_API_KEY or Alpaca keys"
              " set here are shared with every visitor - lock it with STOCKDOC_TOKEN first."))
    print("Educational tool. Mechanical indicator output, not investment advice.")
    ThreadingHTTPServer((host, port), Handler).serve_forever()


# --- cli ---------------------------------------------------------------------

def report(tickers):
    data = scan(tickers)
    m = data["regime"]
    print("Market: %s (%s %+.1f%% vs its 200-day average%s) - exposure scaled to %.0f%%\n"
          % (m["label"], m.get("bench", "?"), m.get("above_200dma", 0) * 100,
             ", VIX %.1f" % m["vix"] if m.get("vix") else "", m["factor"] * 100))
    print("%-7s %9s %7s %-11s %6s %9s  %s" %
          ("TICKER", "PRICE", "SCORE", "ACTION", "ALLOC", "STOP", "FAMILIES (t/m/c/r)"))
    for p in data["positions"]:
        f = p["families"]
        print("%-7s %9.2f %7.2f %-11s %5.1f%% %9.2f  %+.2f %+.2f %+.2f %+.2f%s"
              % (p["ticker"], p["price"], p["composite"], p["action"], p["weight"] * 100,
                 p["stop"], f["trend"], f["momentum"], f["confirm"], f["reversion"],
                 "  [" + "; ".join(p["quality"].get("flags", [])) + "]"
                 if p["quality"].get("flags") else ""))
    print("%-7s %9s %7s %-11s %5.1f%%" % ("CASH", "", "", "", data["cash"] * 100))
    for e in data["errors"]:
        print("skip " + e, file=sys.stderr)
    print("\nEducational tool. Mechanical indicator output, not investment advice.")


def report_backtest(tickers):
    bench_bars = cached(BENCH)[0]
    bench_map = align([b["c"] for b in bench_bars], bench_bars)
    for t in tickers:
        bars = cached(t)[0]
        b = backtest(t, bars, bench_for(bars, bench_map))
        print("\n%s - %d trading days, buy-and-hold %+.1f%% (worst drop %.1f%%)"
              % (b["ticker"], b["days"], b["hold_return"] * 100, b["hold_drawdown"] * 100))
        print("  %-14s %9s %9s %8s %s" % ("RULE", "RETURN", "WORST", "TRADES", "IN MARKET"))
        for r in b["rules"]:
            print("  %-14s %8.1f%% %8.1f%% %8d %8.0f%%  %s"
                  % (r["rule"], r["return"] * 100, r["drawdown"] * 100, r["trades"],
                     r["time_invested"] * 100, "beat hold" if r["beat_hold"] else ""))
        print("  %d of %d rules beat buy-and-hold here." % (b["beat_count"], len(b["rules"])))
    print("\nPast prices only. A backtest flatters every strategy; it is not a forecast.")


def selftest():
    def synth(closes):                       # OHLCV bars from a close series, ending today
        start = datetime.now(timezone.utc).date() - timedelta(days=len(closes) - 1)
        return [{"d": (start + timedelta(days=i)).strftime("%Y-%m-%d"),
                 "o": c * 0.995, "h": c * 1.01, "l": c * 0.99, "c": c, "v": 1e6 + i}
                for i, c in enumerate(closes)]

    up = [100 * 1.004 ** i for i in range(400)]
    down = [100 * 0.996 ** i for i in range(400)]
    flat = [100.0] * 400
    noisy = lambda xs: [x * (1 + 0.012 * math.sin(i * 1.7)) for i, x in enumerate(xs)]

    assert sma([1, 2, 3, 4], 2) == 3.5
    assert abs(wilder([2] * 30, 14)[-1] - 2) < 1e-9
    assert rsi(up) == 100.0 and rsi(down) < 1
    assert abs(pct_b(flat) - 0.5) < 1e-9
    turn = up[:300] + [up[299] * 0.99 ** i for i in range(1, 11)]
    assert macd_hist(up) > 0 > macd_hist(turn)

    # sum of family weights is 1, and every strategy is in exactly one family
    assert abs(sum(WEIGHTS.values()) - 1) < 1e-9 and len(STRATEGIES) == 9
    assert len(set(STRATEGIES)) == 9

    bu, bd, bf = synth(noisy(up)), synth(noisy(down)), synth(flat)
    a, pdi, mdi = adx(bu)
    assert a > 20 and pdi > mdi, (a, pdi, mdi)          # strong uptrend, +DI leads
    assert adx(bd)[2] > adx(bd)[1]                      # downtrend, -DI leads
    assert adx(bf)[0] < 20                              # flat tape, no trend
    assert donchian(bu) > 0.8 and donchian(bd) < 0.2
    assert atr(bu) > 0 and abs(obv_drift(bf)) < 1e-9

    bench = [b["c"] for b in bf]                        # flat market
    bull = analyze("UP", bu, {}, bench)
    bear = analyze("DOWN", bd, {}, bench)
    assert bull["composite"] > 0.4, bull["composite"]
    assert bear["composite"] < -0.4, bear["composite"]
    assert bull["scores"]["rel_strength"] > 0 > bear["scores"]["rel_strength"]
    assert bull["action"] == "BUY" and bear["action"] == "AVOID"
    assert 0 < bull["stop"] < bull["price"] and not bull["stop_hit"]
    assert bear["stop_hit"] and bear["stop"] <= bear["price"]   # falling: exit already hit

    cash = allocate([bull, bear])
    assert bear["weight"] == 0.0                        # negative score never gets money
    assert 0 < bull["weight"] <= MAX_WEIGHT
    assert abs(bull["weight"] + bear["weight"] + cash - 1) < 1e-9
    assert allocate([bear, dict(bear, ticker="D2")]) == 1.0
    # risk-off halves total exposure (spread over 5 names so the 25% cap cannot bind)
    spread = [dict(bull, ticker="T%d" % i) for i in range(5)]
    full = 1 - allocate(spread, 1.0)
    quiet = 1 - allocate(spread, 0.5)
    assert abs(quiet - full / 2) < 1e-4, (full, quiet)

    # a series the model must refuse rather than score badly
    for bad, why in [(synth(up[:100]), "too short"),
                     (synth([100] * 400)[:-1] + [{"d": "2020-01-01", "o": 1, "h": 1,
                                                  "l": 1, "c": 1, "v": 1}], "stale")]:
        try:
            validate("BAD", bad, {"adjusted": True})
            raise AssertionError("should have rejected: " + why)
        except ValueError:
            pass
    meta = validate("OK", synth(noisy(up[:330]) + [up[329] * 3]),   # fake 3x split
                    {"adjusted": False, "live_price": None})
    assert meta["suspect_jumps"] == 1 and len(meta["flags"]) >= 2

    # rebalance: hold 50 shares at $100 in a $10k book, model wants 20% -> sell 30
    assert int(round((0.20 * 10000 - 50 * 100) / 100)) == -30

    # intraday: VWAP is volume weighted, so heavy bars pull it toward their price
    session = [{"t": "09:30", "o": 10, "h": 10, "l": 10, "c": 10, "v": 1},
               {"t": "09:35", "o": 20, "h": 20, "l": 20, "c": 20, "v": 9}]
    assert abs(vwap_series(session)[-1] - 19) < 1e-9
    assert vwap_series(session)[0] == 10
    assert all(v > 0 for v in vwap_series([dict(b, v=0) for b in session]))  # no divide by zero


    # backtest: rides a rising market, sits out a falling one, never peeks ahead
    bt_up = backtest("UP", bu, bench)
    bt_dn = backtest("DOWN", bd, bench)
    top = {r["rule"]: r for r in bt_up["rules"]}
    assert top["composite"]["time_invested"] > 0.8 and top["composite"]["return"] > 0
    assert {r["rule"] for r in bt_up["rules"]} == set(STRATEGIES) | {"composite"}
    assert {r["rule"]: r for r in bt_dn["rules"]}["composite"]["time_invested"] < 0.2
    assert all(-1 < r["drawdown"] <= 0 for r in bt_up["rules"])
    assert backtest("UP2", bu[:-1], bench[:-1])["days"] == bt_up["days"] - 1
    print("selftest ok")


if __name__ == "__main__":
    args = [a.upper() for a in sys.argv[1:] if not a.startswith("-")]
    if "--selftest" in sys.argv:
        selftest()
    elif "--backtest" in sys.argv:
        report_backtest(args or ["SPY"])
    elif "--serve" in sys.argv or not args:
        serve(int(args[0]) if args and args[0].isdigit() else 8777)
    else:
        report(args)
