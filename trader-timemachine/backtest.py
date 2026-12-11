#!/usr/bin/env python3
"""Backtest of the opening-range breakout on Xetra 5-minute bars (EODHD). Standard library only.

    python3 backtest.py download                 # EODHD 5m bars for the Xetra list -> data/eodhd/<SYM>.json.gz
    python3 backtest.py download --symbols SAP.DE,IFX.DE
    python3 backtest.py run                      # -> backtest/report.md and backtest/results.json
    python3 backtest.py run --split 2025-01-01 --cost-bps 10

download  Reads EODHD_API_TOKEN from the environment (never printed). Fetches
          5-minute bars from --start (2020-10-01, EODHD's Xetra history
          starts 2020-10-12) to yesterday, in 590-day requests, and stores
          [unix, open, high, low, close, volume] rows per symbol, gzipped.
          A symbol already on disk is skipped unless --refresh.

run       The same rule as trader-entry / trader-exit / trader-timemachine:
            * session 9:00 to 17:30 Frankfurt, 102 five-minute bars; the
              17:30 closing-auction bar is not a session bar
            * only COMPLETE days count: all 102 bars there (the "alle
              Kerzen" rule); other days are skipped and counted
            * opening range = the first --or-minutes (15) of bars
            * entry = the close of the first bar after the range that
              CLOSES above the range high, if that bar closes by 17:00
            * stop = range midpoint (rounded down to the cent) or range low
            * target = entry + k x risk (1R or 2R)
            * out at the stop, the target, or the close of the 17:20 bar
              (flat by 17:25); a bar that touches both counts as the stop
            * a stop or target fills at its price (a gap can fill worse:
              the backtest is optimistic there), costs via --cost-bps
          Variants: stop or-mid / or-low x target 1R / 2R, each also with
          the watcher's history filter (this stock's same rule over its
          previous 60 complete sessions had average R above 0, at least
          5 trades). The Monte Carlo half of the Time Machine is not
          replayed: too slow for years of data.
          Results in R (1R = the risk of that trade), split into the
          tuning period (before --split) and the check period (from it).

Education and tooling, not financial advice. Nothing here places an order.
"""

import argparse
import datetime
import gzip
import importlib.util
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
UA = "Mozilla/5.0 (compatible; day-trader-skill backtest)"
DATA = "data/eodhd"
OUT = "backtest"
BARS = 102            # 9:00 to 17:30 in 5-minute bars
OPEN_MIN = 9 * 60
LAST_ENTRY_CLOSE = 17 * 60          # entry bar must close by 17:00
FLAT_BAR = BARS - 2                 # the 17:20 bar: its close (17:25) is the flat-by exit
HIST_DAYS = 60
HIST_MIN_TRADES = 5
CHUNK_DAYS = 590      # EODHD allows up to 600 days per 5m request
EPOCH = datetime.datetime(1970, 1, 1)


# ---------------------------------------------------------------- time

def _last_sunday(year, month):
    d = (datetime.date(year, month + 1, 1) if month < 12 else datetime.date(year + 1, 1, 1)) - datetime.timedelta(days=1)
    return d - datetime.timedelta(days=(d.weekday() + 1) % 7)


def frankfurt(ts):
    """unix seconds -> naive Frankfurt time (CET/CEST, EU rule)."""
    u = EPOCH + datetime.timedelta(seconds=int(ts))
    start = datetime.datetime.combine(_last_sunday(u.year, 3), datetime.time(1, 0))
    end = datetime.datetime.combine(_last_sunday(u.year, 10), datetime.time(1, 0))
    return u + datetime.timedelta(hours=2 if start <= u < end else 1)


# ---------------------------------------------------------------- universe

def xetra_universe():
    path = os.path.join(ROOT, "trader-scanner", "scan.py")
    spec = importlib.util.spec_from_file_location("trader_scan_for_backtest", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return [s for s, _ in mod.XETRA_UNIVERSE]


def eodhd_symbol(sym):
    """SAP.DE -> SAP.XETRA"""
    s = sym.upper()
    return (s[:-3] if s.endswith(".DE") else s) + ".XETRA"


# ---------------------------------------------------------------- download

def fetch(sym, a, b, token):
    url = "https://eodhd.com/api/intraday/%s?interval=5m&fmt=json&from=%d&to=%d&api_token=%s" % (
        eodhd_symbol(sym), a, b, token)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(5 * (attempt + 1))
                continue
            raise RuntimeError("EODHD answered HTTP %d for %s" % (e.code, sym))  # no URL: it holds the token
        except (urllib.error.URLError, OSError) as e:
            if attempt < 2:
                time.sleep(5)
                continue
            raise RuntimeError("could not reach EODHD for %s: %s" % (sym, type(e).__name__))


def cmd_download(a):
    token = os.environ.get("EODHD_API_TOKEN", "").strip()
    if not token:
        print("backtest.py: EODHD_API_TOKEN is not set in this environment.", file=sys.stderr)
        return 1
    syms = [s.strip().upper() for s in a.symbols.split(",")] if a.symbols else xetra_universe()
    os.makedirs(a.data, exist_ok=True)
    start = datetime.datetime.strptime(a.start, "%Y-%m-%d")
    end = datetime.datetime.combine(datetime.date.today(), datetime.time(0))
    t0 = time.time()
    done = skipped = failed = 0
    for i, sym in enumerate(syms, 1):
        path = os.path.join(a.data, sym + ".json.gz")
        if os.path.exists(path) and not a.refresh:
            skipped += 1
            continue
        rows = {}
        try:
            lo = start
            while lo < end:
                hi = min(lo + datetime.timedelta(days=CHUNK_DAYS), end)
                for b in fetch(sym, int((lo - EPOCH).total_seconds()), int((hi - EPOCH).total_seconds()), token) or []:
                    if b.get("close") is None:
                        continue
                    rows[int(b["timestamp"])] = [int(b["timestamp"]), b.get("open"), b.get("high"), b.get("low"),
                                                 b.get("close"), b.get("volume") or 0]
                lo = hi
                time.sleep(a.pause)
        except RuntimeError as e:
            failed += 1
            print("  %s: %s" % (sym, e))
            continue
        with gzip.open(path, "wt", encoding="utf-8") as fh:
            json.dump([rows[k] for k in sorted(rows)], fh, separators=(",", ":"))
        done += 1
        if i % 10 == 0 or i == len(syms):
            print("  %d of %d symbols (%d bars for %s), %.0f s" % (i, len(syms), len(rows), sym, time.time() - t0))
    print("Downloaded %d, skipped %d (already on disk), failed %d. Folder: %s" % (done, skipped, failed, a.data))
    return 0 if done + skipped else 1


# ---------------------------------------------------------------- the rule

def sessions(rows):
    """rows -> {date: [102 bars or None]} with bar = (o, h, l, c, v)."""
    days = {}
    for ts, o, h, l, c, v in rows:
        t = frankfurt(ts)
        k = (t.hour * 60 + t.minute - OPEN_MIN)
        if k < 0 or k % 5 or t.second:
            continue
        k //= 5
        if k >= BARS:
            continue  # the 17:30 closing auction and anything later
        if None in (o, h, l, c):
            continue
        day = days.setdefault(t.date(), [None] * BARS)
        day[k] = (float(o), float(h), float(l), float(c), float(v or 0))
    return days


def floor_cent(x):
    return math.floor(x * 100 + 1e-9) / 100.0


def trade(bars, n_or, stop_rule, k_target):
    """One complete session -> None (no entry) or dict with R and outcome."""
    rng = bars[:n_or]
    oh = max(b[1] for b in rng)
    ol = min(b[2] for b in rng)
    for i in range(n_or, BARS):
        close_min = OPEN_MIN + 5 * (i + 1)
        if close_min > LAST_ENTRY_CLOSE:
            return None
        if bars[i][3] > oh:
            entry = bars[i][3]
            stop = floor_cent((oh + ol) / 2) if stop_rule == "or-mid" else floor_cent(ol)
            risk = entry - stop
            if risk <= 0.0:
                return None
            target = round(entry + k_target * risk, 2)
            for j in range(i + 1, FLAT_BAR + 1):
                o, h, l, c, v = bars[j]
                if l <= stop:
                    return {"entry_bar": i, "r": (stop - entry) / risk, "out": "stop", "risk_pct": risk / entry}
                if h >= target:
                    return {"entry_bar": i, "r": (target - entry) / risk, "out": "target", "risk_pct": risk / entry}
            c = bars[FLAT_BAR][3]
            return {"entry_bar": i, "r": (c - entry) / risk, "out": "close", "risk_pct": risk / entry}
    return None


# ---------------------------------------------------------------- statistics

def stats(trades, cost_bps):
    n = len(trades)
    if not n:
        return {"trades": 0}
    rs = [t["r"] - (cost_bps / 10000.0) / t["risk_pct"] for t in trades]  # costs in R: cost / risk
    eq = peak = dd = 0.0
    streak = worst = 0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
        streak = streak + 1 if r < 0 else 0
        worst = max(worst, streak)
    mean = sum(rs) / n
    sd = math.sqrt(sum((r - mean) ** 2 for r in rs) / (n - 1)) if n > 1 else 0.0
    return {"trades": n,
            "target_pct": 100.0 * sum(t["out"] == "target" for t in trades) / n,
            "stop_pct": 100.0 * sum(t["out"] == "stop" for t in trades) / n,
            "close_pct": 100.0 * sum(t["out"] == "close" for t in trades) / n,
            "avg_r": mean, "ci95": 1.96 * sd / math.sqrt(n) if n > 1 else None,
            "total_r": sum(rs), "max_dd_r": dd, "worst_losing_streak": worst}


def cmd_run(a):
    files = sorted(f for f in os.listdir(a.data) if f.endswith(".json.gz")) if os.path.isdir(a.data) else []
    if not files:
        print("backtest.py: no data in %s: run `backtest.py download` first." % a.data, file=sys.stderr)
        return 1
    split = datetime.date.fromisoformat(a.split)
    n_or = a.or_minutes // 5
    variants = [(s, k) for s in ("or-mid", "or-low") for k in (1.0, 2.0)]
    res = {}           # (variant, filtered) -> list of trades with date and symbol
    days_total = days_complete = 0
    per_symbol_days = {}
    t0 = time.time()
    for f in files:
        sym = f[:-len(".json.gz")]
        with gzip.open(os.path.join(a.data, f), "rt", encoding="utf-8") as fh:
            rows = json.load(fh)
        days = sessions(rows)
        complete = sorted(d for d, bars in days.items() if all(b is not None for b in bars)
                          and bars[n_or - 1] is not None)
        complete = [d for d in complete if days[d][0][3] >= a.min_price]
        days_total += len(days)
        days_complete += len(complete)
        per_symbol_days[sym] = (len(days), len(complete))
        for stop_rule, k in variants:
            hist = []   # (date, r) of this stock's earlier trades, same rule
            for d in complete:
                t = trade(days[d], n_or, stop_rule, k)
                cutoff = d - datetime.timedelta(days=int(HIST_DAYS * 7 / 5))  # ~60 sessions in calendar days
                recent = [r for (hd, r) in hist if hd >= cutoff]
                if t is None:
                    continue
                t.update(date=d, symbol=sym)
                res.setdefault((stop_rule, k, False), []).append(t)
                if len(recent) >= HIST_MIN_TRADES and sum(recent) / len(recent) > 0:
                    res.setdefault((stop_rule, k, True), []).append(t)
                hist.append((d, t["r"]))
    secs = time.time() - t0

    def block(trades):
        trades = sorted(trades, key=lambda t: (t["date"], t["symbol"]))
        tune = [t for t in trades if t["date"] < split]
        check = [t for t in trades if t["date"] >= split]
        years = {}
        for t in trades:
            years.setdefault(t["date"].year, []).append(t)
        return {"tune": stats(tune, a.cost_bps), "check": stats(check, a.cost_bps),
                "tune_gross": stats(tune, 0), "check_gross": stats(check, 0),
                "years": {y: stats(v, a.cost_bps) for y, v in sorted(years.items())}}

    out = {"created": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), "symbols": len(files),
           "days": days_total, "complete_days": days_complete, "split": a.split, "cost_bps": a.cost_bps,
           "or_minutes": a.or_minutes, "min_price": a.min_price, "seconds": round(secs, 1), "variants": {}}
    for key in sorted(res):
        stop_rule, k, filt = key
        name = "%s %dR%s" % (stop_rule, int(k), " + history filter" if filt else "")
        out["variants"][name] = block(res[key])
        # per symbol, whole period, unfiltered only
        if not filt:
            by = {}
            for t in res[key]:
                by.setdefault(t["symbol"], []).append(t)
            out["variants"][name]["symbols"] = {s: stats(v, a.cost_bps) for s, v in by.items()}
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "results.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1, default=str)
    report = render(out)
    with open(os.path.join(a.out, "report.md"), "w", encoding="utf-8") as fh:
        fh.write(report)
    print(report)
    return 0


def fmt(s, key, spec="%.3f"):
    v = s.get(key)
    return "-" if v is None else spec % v


def render(o):
    L = ["# Backtest: Opening-Range-Breakout auf XETRA", "",
         "Erstellt %s. %d Aktien, %d Handelstage, davon %d vollständig (alle 102 Kerzen); nur diese zählen. "
         "Eröffnungsspanne %d Minuten, Mindestpreis %.0f €, Kosten %.0f Basispunkte pro Trade (Spread + Gebühren), "
         "Einstellungszeitraum bis %s, Prüfzeitraum ab %s." % (
             o["created"], o["symbols"], o["days"], o["complete_days"], o["or_minutes"], o["min_price"],
             o["cost_bps"], o["split"], o["split"]), "",
         "R = Ergebnis in Vielfachen des Risikos (1R = Abstand Einstieg bis Stop). Ø R über 0 heißt: die Regel "
         "hat im Schnitt verdient. ±95 % = statistische Unsicherheit von Ø R.", "",
         "| Variante | Zeitraum | Trades | Ziel % | Stop % | Schluss % | Ø R (brutto) | Ø R (nach Kosten) | ±95 % | Summe R | max. Rückgang R | längste Verlustserie |",
         "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for name, v in o["variants"].items():
        for per, s, g in (("Einstellung", v["tune"], v["tune_gross"]), ("**Prüfung**", v["check"], v["check_gross"])):
            if not s.get("trades"):
                L.append("| %s | %s | 0 | | | | | | | | | |" % (name, per))
                continue
            L.append("| %s | %s | %d | %.1f | %.1f | %.1f | %s | %s | %s | %.0f | %.0f | %d |" % (
                name, per, s["trades"], s["target_pct"], s["stop_pct"], s["close_pct"], fmt(g, "avg_r"),
                fmt(s, "avg_r"), fmt(s, "ci95"), s["total_r"], s["max_dd_r"], s["worst_losing_streak"]))
    years = sorted({y for v in o["variants"].values() for y in v["years"]})
    L += ["", "## Nach Jahren (nach Kosten, Ø R und Anzahl Trades)", "",
          "| Variante | " + " | ".join(str(y) for y in years) + " |",
          "| --- |" + " --- |" * len(years)]
    for name, v in o["variants"].items():
        cells = []
        for y in years:
            s = v["years"].get(y) or {"trades": 0}
            cells.append("%s (%d)" % (fmt(s, "avg_r", "%+.3f"), s["trades"]) if s["trades"] else "-")
        L.append("| %s | %s |" % (name, " | ".join(cells)))
    first = next(k for k in o["variants"] if "filter" not in k)
    syms = [(s, st) for s, st in o["variants"][first]["symbols"].items() if st["trades"] >= 50]
    syms.sort(key=lambda x: -x[1]["avg_r"])
    L += ["", "## Aktien (%s, ganzer Zeitraum, mind. 50 Trades)" % first, "",
          "| | Aktie | Trades | Ø R | ±95 % |", "| --- | --- | --- | --- | --- |"]
    for tag, part in (("beste", syms[:10]), ("schwächste", syms[-10:])):
        for s, st in part:
            L.append("| %s | %s | %d | %+.3f | %s |" % (tag, s, st["trades"], st["avg_r"], fmt(st, "ci95")))
    L += ["", "Hinweise: Stop und Ziel füllen zum Preis (bei Kurslücken in Wirklichkeit oft schlechter). Eine Kerze, "
          "die Stop und Ziel berührt, zählt als Stop. Keine Prognose, keine Anlageberatung; vergangene Ergebnisse "
          "sagen nichts Sicheres über die Zukunft. Nichts wurde gehandelt.", ""]
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Backtest the opening-range breakout on Xetra 5-minute bars (EODHD).")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("download", help="EODHD 5m bars -> data/eodhd/")
    p.add_argument("--symbols", help="comma-separated, e.g. SAP.DE,IFX.DE (default: the built-in Xetra list)")
    p.add_argument("--start", default="2020-10-01")
    p.add_argument("--data", default=DATA)
    p.add_argument("--pause", type=float, default=0.2)
    p.add_argument("--refresh", action="store_true")
    p = sub.add_parser("run", help="run the backtest -> backtest/report.md")
    p.add_argument("--data", default=DATA)
    p.add_argument("--out", default=OUT)
    p.add_argument("--split", default="2025-01-01", help="first day of the check period")
    p.add_argument("--cost-bps", type=float, default=10.0, help="round-trip cost per trade in basis points (10)")
    p.add_argument("--or-minutes", type=int, default=15)
    p.add_argument("--min-price", type=float, default=5.0)
    a = ap.parse_args(argv)
    if a.cmd == "download":
        return cmd_download(a)
    if a.cmd == "run":
        return cmd_run(a)
    ap.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
