#!/usr/bin/env python3
"""
Registratore dati Hyperliquid per BTC ed ETH (perpetual).

Ogni esecuzione (ogni ~15 minuti via GitHub Actions) salva:
  - candele 1m degli ultimi 6h      -> data/candles_1m/<COIN>/<YYYY-MM-DD>.csv   (deduplicate)
  - snapshot di mercato              -> data/ctx/<COIN>/<YYYY-MM-DD>.csv
       (mark, oracle, mid, funding, open interest, premium, volume 24h, impact prices)
  - snapshot order book (20 livelli) -> data/book/<COIN>/<YYYY-MM-DD>.csv      (riassunto profondità)
                                        data/book_raw/<COIN>/<YYYY-MM-DD>.jsonl (livelli completi)
  - storico funding orario           -> data/funding/<COIN>.csv               (deduplicato)

Solo libreria standard: nessuna dipendenza da installare.
Uso:  python scripts/recorder.py            (esecuzione normale)
      python scripts/recorder.py --backfill (una volta: storico 1h/15m e funding più lungo possibile)
"""
import csv
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone

API = "https://api.hyperliquid.xyz/info"
COINS = ["BTC", "ETH"]
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data")
HOUR_MS = 3_600_000

CANDLE_FIELDS = ["t", "T", "o", "h", "l", "c", "v", "n"]
CTX_FIELDS = ["ts", "markPx", "oraclePx", "midPx", "funding", "openInterest",
              "premium", "dayNtlVlm", "dayBaseVlm", "prevDayPx", "impactBid", "impactAsk"]
BOOK_FIELDS = ["ts", "book_time", "best_bid", "best_ask", "spread", "spread_bps",
               "bid_depth_10bp", "ask_depth_10bp", "bid_depth_50bp", "ask_depth_50bp",
               "bid_depth_all", "ask_depth_all", "imbalance_10bp", "imbalance_all",
               "bid_levels", "ask_levels"]
FUNDING_FIELDS = ["time", "fundingRate", "premium"]


# ---------------------------------------------------------------- utilità
def post(payload, retries=4):
    data = json.dumps(payload).encode()
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(API, data=data,
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read())
        except Exception as e:  # rete instabile o rate limit: riprova con attesa crescente
            last = e
            time.sleep(2 ** i)
    raise RuntimeError(f"API fallita dopo {retries} tentativi: {payload.get('type')}: {last}")


def now_ms():
    return int(time.time() * 1000)


def day_of(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def upsert_csv(path, fields, rows, key):
    """Unisce righe nuove a un CSV esistente, deduplicando sulla colonna `key`.
    Una riga nuova sostituisce quella vecchia con la stessa chiave (es. candela ancora aperta)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    existing = {}
    if os.path.exists(path):
        with open(path, newline="") as f:
            for r in csv.DictReader(f):
                existing[r[key]] = r
    for r in rows:
        existing[str(r[key])] = {k: r.get(k, "") for k in fields}
    ordered = sorted(existing.values(), key=lambda r: int(float(r[key])))
    tmp = path + ".tmp"
    with open(tmp, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(ordered)
    os.replace(tmp, path)
    return len(ordered)


def append_csv(path, fields, row):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    new = not os.path.exists(path)
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in fields})


# ---------------------------------------------------------------- raccolta
def fetch_candles(coin, interval, start, end):
    out = post({"type": "candleSnapshot",
                "req": {"coin": coin, "interval": interval, "startTime": start, "endTime": end}})
    # solo candele già chiuse: i file contengono dati definitivi
    return [{k: c[k] for k in CANDLE_FIELDS} for c in out if int(c["T"]) < end]


def save_candles(coin, candles, folder="candles_1m", by_day=True):
    if not candles:
        return
    if by_day:
        groups = {}
        for c in candles:
            groups.setdefault(day_of(c["t"]), []).append(c)
        for d, rows in groups.items():
            upsert_csv(os.path.join(ROOT, folder, coin, f"{d}.csv"), CANDLE_FIELDS, rows, "t")
    else:
        upsert_csv(os.path.join(ROOT, folder, f"{coin}.csv"), CANDLE_FIELDS, candles, "t")


def record_ctx(ts):
    meta, ctxs = post({"type": "metaAndAssetCtxs"})
    names = [u["name"] for u in meta["universe"]]
    for coin in COINS:
        c = ctxs[names.index(coin)]
        impact = c.get("impactPxs") or ["", ""]
        row = {"ts": iso(ts), "markPx": c.get("markPx"), "oraclePx": c.get("oraclePx"),
               "midPx": c.get("midPx"), "funding": c.get("funding"),
               "openInterest": c.get("openInterest"), "premium": c.get("premium"),
               "dayNtlVlm": c.get("dayNtlVlm"), "dayBaseVlm": c.get("dayBaseVlm"),
               "prevDayPx": c.get("prevDayPx"), "impactBid": impact[0], "impactAsk": impact[1]}
        append_csv(os.path.join(ROOT, "ctx", coin, f"{day_of(ts)}.csv"), CTX_FIELDS, row)


def summarize_book(book, ts):
    bids = [(float(l["px"]), float(l["sz"])) for l in book["levels"][0]]
    asks = [(float(l["px"]), float(l["sz"])) for l in book["levels"][1]]
    bb, ba = bids[0][0], asks[0][0]
    mid = (bb + ba) / 2

    def depth(levels, side, bps):  # valore in USD entro bps dal mid
        lim = mid * (1 - bps / 1e4) if side == "bid" else mid * (1 + bps / 1e4)
        return sum(p * s for p, s in levels if (p >= lim if side == "bid" else p <= lim))

    b10, a10 = depth(bids, "bid", 10), depth(asks, "ask", 10)
    b50, a50 = depth(bids, "bid", 50), depth(asks, "ask", 50)
    ball, aall = sum(p * s for p, s in bids), sum(p * s for p, s in asks)
    imb = lambda b, a: round((b - a) / (b + a), 4) if (b + a) else ""
    return {"ts": iso(ts), "book_time": book.get("time"), "best_bid": bb, "best_ask": ba,
            "spread": round(ba - bb, 6), "spread_bps": round((ba - bb) / mid * 1e4, 3),
            "bid_depth_10bp": round(b10), "ask_depth_10bp": round(a10),
            "bid_depth_50bp": round(b50), "ask_depth_50bp": round(a50),
            "bid_depth_all": round(ball), "ask_depth_all": round(aall),
            "imbalance_10bp": imb(b10, a10), "imbalance_all": imb(ball, aall),
            "bid_levels": len(bids), "ask_levels": len(asks)}


def record_book(coin, ts):
    book = post({"type": "l2Book", "coin": coin})
    append_csv(os.path.join(ROOT, "book", coin, f"{day_of(ts)}.csv"), BOOK_FIELDS,
               summarize_book(book, ts))
    raw = os.path.join(ROOT, "book_raw", coin, f"{day_of(ts)}.jsonl")
    os.makedirs(os.path.dirname(raw), exist_ok=True)
    with open(raw, "a") as f:
        f.write(json.dumps({"ts": iso(ts), "time": book.get("time"), "levels": book["levels"]},
                           separators=(",", ":")) + "\n")


def record_funding(coin, start, end):
    rows, cursor = [], start
    while cursor < end:  # l'API restituisce max ~500 righe per chiamata: pagina in avanti
        out = post({"type": "fundingHistory", "coin": coin, "startTime": cursor, "endTime": end})
        if not out:
            break
        rows += [{"time": r["time"], "fundingRate": r["fundingRate"], "premium": r["premium"]}
                 for r in out]
        nxt = max(r["time"] for r in out) + 1
        if nxt <= cursor or len(out) < 500:
            break
        cursor = nxt
        time.sleep(0.3)
    if rows:
        upsert_csv(os.path.join(ROOT, "funding", f"{coin}.csv"), FUNDING_FIELDS, rows, "time")
    return len(rows)


# ---------------------------------------------------------------- main
def run():
    ts = now_ms()
    errors = []
    steps = [("ctx", lambda: record_ctx(ts))]
    for coin in COINS:
        steps += [
            (f"candles {coin}", lambda c=coin: save_candles(c, fetch_candles(c, "1m", ts - 6 * HOUR_MS, ts))),
            (f"book {coin}", lambda c=coin: record_book(c, ts)),
            (f"funding {coin}", lambda c=coin: record_funding(c, ts - 48 * HOUR_MS, ts)),
        ]
    for name, fn in steps:  # un passo che fallisce non blocca gli altri
        try:
            fn()
        except Exception as e:
            errors.append(f"{name}: {e}")
            print("ERRORE", name, e, file=sys.stderr)
    status = {"last_run": iso(ts), "ok": not errors, "errors": errors}
    os.makedirs(ROOT, exist_ok=True)
    with open(os.path.join(ROOT, "status.json"), "w") as f:
        json.dump(status, f, indent=2)
    print(json.dumps(status))
    return 0 if len(errors) < len(steps) else 1


def backfill():
    """Storico più lungo che Hyperliquid concede: ~5000 candele per intervallo, funding da 2023."""
    ts = now_ms()
    for coin in COINS:
        for interval, span_h in [("1h", 5000), ("15m", 1250), ("1m", 84)]:
            folder = {"1h": "candles_1h", "15m": "candles_15m", "1m": "candles_1m"}[interval]
            c = fetch_candles(coin, interval, ts - span_h * HOUR_MS, ts)
            save_candles(coin, c, folder=folder, by_day=(interval == "1m"))
            print(coin, interval, len(c), "candele")
        n = record_funding(coin, int(datetime(2023, 5, 1, tzinfo=timezone.utc).timestamp() * 1000), ts)
        print(coin, "funding", n, "righe")
    return 0


if __name__ == "__main__":
    sys.exit(backfill() if "--backfill" in sys.argv else run())
