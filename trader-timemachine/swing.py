#!/usr/bin/env python3
"""Multi-day (swing) backtest of the daily scanner setups on Xetra daily bars (EODHD).
Standard library only.

    python3 swing.py download                    # EODHD daily bars -> data/eodhd_daily/<SYM>.json.gz
    python3 swing.py run                         # -> backtest/swing_report.md and backtest/swing_results.json
    python3 swing.py run --position 500 --fee 1 --spread-bps 10 --split 2020-01-01

download  Reads EODHD_API_TOKEN from the environment (never printed). One request per
          symbol: daily open/high/low/close/adjusted_close/volume from --start.
          Prices are split- and dividend-adjusted with adjusted_close / close.

run       Signals = the daily scanner's own setups (trader-scanner/scan.py find_setups)
          on adjusted closes: breakout_20d, bull_flag, reclaim_ma20, oversold_bounce.
            * the signal is known after day t's close; entry = day t+1's OPEN
              (the 7:30 scan, then the open)
            * liquidity on day t: close >= --min-price, 20-day average turnover
              >= --min-turnover EUR
            * stop = entry - m x ATR(14 days, at day t); m = 1.5 / 2 / 3
            * exit = target k x R (2R / 3R) within --max-days, or time exit:
              the close of day 5 / day 10 after entry (no target, stop only)
            * a gap through the stop fills at that day's open (worse than -1R);
              a gap over the target fills at the open; a day touching both
              counts as the stop; still open after --max-days: out at that close
            * one trade per stock at a time
          Costs per trade: 2 x --fee EUR on a --position EUR position plus
          --spread-bps (round trip), turned into R as cost% / risk%.
          Results in R and in EUR per trade for that position, split into the
          tuning period (before --split) and the check period (from it). The
          variant picked per setup is the best one in the TUNING period; its
          check-period line is the honest one.
          Baseline "zufall": entries on every 10th liquid day with no setup at all,
          same stops and exits: a setup is only worth something if it beats it.
          Also: how often the high reached +5 / +10 / +20 / +50 % within 5
          trading days of the entry, before the 2-ATR stop.

paper     Paper journal of the RSI-under-30 rule (RSI 14 < 30, next open, stop 3 ATR,
          target 3R, at most 20 days): signals at closes from --since to --until and how
          each one stands now, recomputed from fresh EODHD daily bars on every run, so
          nothing has to be stored. Nothing is ordered.

Caveats: today's index members only (survivorship bias: stocks that dropped out or
went bust are missing, which flatters results); whole shares are ignored.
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
UA = "Mozilla/5.0 (compatible; day-trader-skill swing backtest)"
DATA = "data/eodhd_daily"
OUT = "backtest"
SETUPS = ["breakout_20d", "bull_flag", "reclaim_ma20", "oversold_bounce"]
STOPS = [1.5, 2.0, 3.0]
EXITS = ["2R", "3R", "5d", "10d"]
REACH = [5, 10, 20, 50]
ALL = SETUPS + ["alle", "zufall"]   # zufall = baseline without any setup


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def scan_mod():
    return _load("trader_scan_for_swing", os.path.join("trader-scanner", "scan.py"))


def eodhd_symbol(sym):
    s = sym.upper()
    return (s[:-3] if s.endswith(".DE") else s) + ".XETRA"


# ---------------------------------------------------------------- download

def fetch(sym, start, token):
    url = "https://eodhd.com/api/eod/%s?fmt=json&period=d&from=%s&api_token=%s" % (eodhd_symbol(sym), start, token)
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


def adjust(raw):
    """EODHD daily rows -> [[date, o, h, l, c, volume]] split/dividend adjusted, oldest first."""
    out = []
    for b in raw or []:
        c, ac = b.get("close"), b.get("adjusted_close")
        o, h, l = b.get("open"), b.get("high"), b.get("low")
        if not c or not ac or None in (o, h, l) or min(o, h, l, c) <= 0:
            continue
        f = ac / c
        out.append([b["date"], o * f, h * f, l * f, ac, (b.get("volume") or 0) / f])
    out.sort(key=lambda r: r[0])
    return out


def cmd_download(a):
    token = os.environ.get("EODHD_API_TOKEN", "").strip()
    if not token:
        print("swing.py: EODHD_API_TOKEN is not set in this environment.", file=sys.stderr)
        return 1
    syms = [s.strip().upper() for s in a.symbols.split(",")] if a.symbols else [s for s, _ in scan_mod().XETRA_UNIVERSE]
    os.makedirs(a.data, exist_ok=True)
    done = skipped = failed = 0
    for i, sym in enumerate(syms, 1):
        path = os.path.join(a.data, sym + ".json.gz")
        if os.path.exists(path) and not a.refresh:
            skipped += 1
            continue
        try:
            rows = adjust(fetch(sym, a.start, token))
        except RuntimeError as e:
            failed += 1
            print("  %s: %s" % (sym, e))
            continue
        with gzip.open(path, "wt", encoding="utf-8") as fh:
            json.dump(rows, fh, separators=(",", ":"))
        done += 1
        if i % 25 == 0 or i == len(syms):
            print("  %d of %d symbols" % (i, len(syms)))
        time.sleep(a.pause)
    print("Downloaded %d, skipped %d (already on disk), failed %d. Folder: %s" % (done, skipped, failed, a.data))
    return 0 if done + skipped else 1


# ---------------------------------------------------------------- the rules

def atr(rows, i, n=14):
    """Simple average true range of the n days ending at index i."""
    if i < n:
        return None
    s = 0.0
    for j in range(i - n + 1, i + 1):
        h, l, pc = rows[j][2], rows[j][3], rows[j - 1][4]
        s += max(h - l, abs(h - pc), abs(l - pc))
    return s / n


def simulate(rows, e, stop, target, hold, max_days):
    """Enter at the open of rows[e]. target None = time exit after `hold` days.
    Returns (exit price, outcome, days held)."""
    last = min(len(rows) - 1, e + (hold if target is None else max_days) - 1)
    for j in range(e, last + 1):
        o, h, l, c = rows[j][1], rows[j][2], rows[j][3], rows[j][4]
        if j > e and o <= stop:
            return o, "stop", j - e + 1          # gap through the stop
        if target is not None and j > e and o >= target:
            return o, "target", j - e + 1        # gap over the target
        if l <= stop:
            return stop, "stop", j - e + 1       # touching both counts as the stop
        if target is not None and h >= target:
            return target, "target", j - e + 1
    return rows[last][4], "time", last - e + 1


def reach(rows, e, stop, days=5):
    """Highest gain % from the entry within `days` days, counted only until the stop is hit."""
    entry, best = rows[e][1], 0.0
    for j in range(e, min(len(rows), e + days)):
        if (j > e and rows[j][1] <= stop) or rows[j][3] <= stop:
            break
        best = max(best, rows[j][2] / entry - 1)
    return best * 100


def signals(rows, mod, min_price, min_turnover):
    """[(i, tags)] for each day i whose close gives at least one setup (needs i+1 for the entry)."""
    closes = [r[4] for r in rows]
    out = []
    for i in range(40, len(rows) - 1):
        c = rows[i][4]
        if c < min_price:
            continue
        turn = sum(rows[j][4] * rows[j][5] for j in range(i - 19, i + 1)) / 20.0
        if turn < min_turnover:
            continue
        tags, _ = mod.find_setups(closes[i - 39:i + 1])
        tags = [t for t in tags if t in SETUPS]
        if i % 10 == 0:
            tags.append("zufall")    # baseline: every 10th liquid day, no setup needed
        if tags:
            out.append((i, tags))
    return out


def trades_for(rows, sigs, setup, m, ex, max_days):
    res, busy_until = [], -1
    for i, tags in sigs:
        if setup == "alle" and tags == ["zufall"]:
            continue
        if setup != "alle" and setup not in tags:
            continue
        e = i + 1
        if e <= busy_until:
            continue
        a = atr(rows, i)
        if not a:
            continue
        entry = rows[e][1]
        stop = entry - m * a
        if stop <= 0:
            continue
        risk = entry - stop
        target = entry + (2 if ex == "2R" else 3) * risk if ex in ("2R", "3R") else None
        hold = {"5d": 5, "10d": 10}.get(ex)
        px, outc, days = simulate(rows, e, stop, target, hold, max_days)
        busy_until = e + days - 1
        res.append({"date": rows[e][0], "r": (px - entry) / risk, "risk_pct": risk / entry,
                    "ret": px / entry - 1, "out": outc, "days": days})
    return res


def stats(trades, cost_pct, position):
    n = len(trades)
    if not n:
        return {"trades": 0}
    rs = [t["r"] - cost_pct / t["risk_pct"] for t in trades]
    eur = [position * (t["ret"] - cost_pct) for t in trades]
    mean = sum(rs) / n
    sd = math.sqrt(sum((r - mean) ** 2 for r in rs) / (n - 1)) if n > 1 else 0.0
    eq = peak = dd = 0.0
    for x in eur:
        eq += x
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    return {"trades": n,
            "target_pct": 100.0 * sum(t["out"] == "target" for t in trades) / n,
            "stop_pct": 100.0 * sum(t["out"] == "stop" for t in trades) / n,
            "time_pct": 100.0 * sum(t["out"] == "time" for t in trades) / n,
            "win_pct": 100.0 * sum(x > 0 for x in eur) / n,
            "gross_r": sum(t["r"] for t in trades) / n,
            "avg_r": mean, "ci95": 1.96 * sd / math.sqrt(n) if n > 1 else None,
            "cost_r": sum(cost_pct / t["risk_pct"] for t in trades) / n,
            "avg_eur": sum(eur) / n, "total_eur": sum(eur), "max_dd_eur": dd,
            "risk_pct": 100.0 * sum(t["risk_pct"] for t in trades) / n,
            "days": sum(t["days"] for t in trades) / n,
            "best_eur": max(eur), "worst_eur": min(eur)}


# ---------------------------------------------------------------- paper journal (RSI under 30)

def rsi_series(c, n=14):
    """Wilder RSI for every close (None until n+1 closes)."""
    out = [None] * len(c)
    if len(c) <= n:
        return out
    g = [max(0.0, c[i] - c[i - 1]) for i in range(1, len(c))]
    l = [max(0.0, c[i - 1] - c[i]) for i in range(1, len(c))]
    ag, al = sum(g[:n]) / n, sum(l[:n]) / n
    out[n] = 100 - 100 / (1 + ag / al) if al else 100.0
    for i in range(n, len(g)):
        ag = (ag * (n - 1) + g[i]) / n
        al = (al * (n - 1) + l[i]) / n
        out[i + 1] = 100 - 100 / (1 + ag / al) if al else 100.0
    return out


def paper_symbol(rows, since, until, k_atr=3.0, k_target=3.0, max_days=20, min_price=5.0, min_turnover=1e6):
    """Signals (RSI 14 < 30 at a close dated since..until, liquid) and how each paper trade stands.
    Entry = the next day's open (pending until that bar exists)."""
    c = [r[4] for r in rows]
    rs = rsi_series(c)
    out, busy = [], -1
    for i in range(30, len(rows)):
        d = rows[i][0]
        if d < since or d > until or rs[i] is None or rs[i] >= 30 or c[i] < min_price:
            continue
        turn = sum(rows[j][4] * rows[j][5] for j in range(i - 19, i + 1)) / 20.0
        if turn < min_turnover or i <= busy:
            continue
        a = atr(rows, i)
        t = {"signal": d, "rsi": rs[i], "close": c[i], "atr": a}
        if i + 1 >= len(rows):
            t.update(status="pending", stop=c[i] - k_atr * a, target=c[i] + k_atr * k_target * a)
            out.append(t)
            continue
        e = i + 1
        entry = rows[e][1]
        stop, risk = entry - k_atr * a, k_atr * a
        target = entry + k_target * risk
        t.update(entry_date=rows[e][0], entry=entry, stop=stop, target=target)
        done = False
        for j in range(e, min(len(rows), e + max_days)):
            o, h, l = rows[j][1], rows[j][2], rows[j][3]
            if j > e and o <= stop:
                t.update(status="stop", exit=o, exit_date=rows[j][0]); done = True; break
            if j > e and o >= target:
                t.update(status="target", exit=o, exit_date=rows[j][0]); done = True; break
            if l <= stop:
                t.update(status="stop", exit=stop, exit_date=rows[j][0]); done = True; break
            if h >= target:
                t.update(status="target", exit=target, exit_date=rows[j][0]); done = True; break
        if not done:
            if len(rows) - e >= max_days:
                j = e + max_days - 1
                t.update(status="time", exit=rows[j][4], exit_date=rows[j][0])
            else:
                t.update(status="open", exit=rows[-1][4], exit_date=rows[-1][0])
        busy = e + max_days if t["status"] == "open" else rows.index(next(r for r in rows if r[0] == t["exit_date"]))
        out.append(t)
    return out


def cmd_paper(a):
    token = os.environ.get("EODHD_API_TOKEN", "").strip()
    if not token:
        print("swing.py: EODHD_API_TOKEN is not set in this environment.", file=sys.stderr)
        return 1
    names = dict(scan_mod().XETRA_UNIVERSE)
    syms = [s.strip().upper() for s in a.symbols.split(",")] if a.symbols else list(names)
    start = (datetime.date.fromisoformat(a.since) - datetime.timedelta(days=200)).isoformat()
    cost = 2 * a.fee + a.position * a.spread_bps / 10000.0
    trades, failed, last = [], 0, None
    for sym in syms:
        try:
            rows = adjust(fetch(sym, start, token))
        except RuntimeError:
            failed += 1
            continue
        if len(rows) < 40:
            continue
        last = max(last or rows[-1][0], rows[-1][0])
        for t in paper_symbol(rows, a.since, a.until):
            t["sym"] = sym
            t["name"] = names.get(sym, sym)
            if "entry" in t:
                t["eur"] = a.position * (t["exit"] / t["entry"] - 1) - cost
            trades.append(t)
        time.sleep(a.pause)
    trades.sort(key=lambda t: (t["signal"], t["sym"]))
    print("Papier-Tagebuch RSI unter 30 (XETRA), Signale %s bis %s, Daten bis %s, %d Aktien%s." % (
        a.since, a.until, last, len(syms), (", %d ohne Daten" % failed) if failed else ""))
    print("Regel: RSI(14) unter 30 zum Schluss, Einstieg Eröffnung am nächsten Tag, Stop Einstieg - 3 ATR, "
          "Ziel 3R, höchstens 20 Tage. Je %.0f EUR, Kosten %.2f EUR pro Trade. Nur Papier, keine Order." % (a.position, cost))
    new = [t for t in trades if t["status"] == "pending"]
    print("\nNEU (Signal zum letzten Schluss, Einstieg heute zur Eröffnung): %d" % len(new))
    for t in new:
        print("  %s %s: Schluss %.2f EUR, RSI %.1f, Stop ca. %.2f, Ziel ca. %.2f (vom Schluss gerechnet)" % (
            t["sym"], t["name"], t["close"], t["rsi"], t["stop"], t["target"]))
    act = [t for t in trades if t["status"] != "pending"]
    print("\nLAUFEND UND ABGESCHLOSSEN: %d" % len(act))
    lab = {"open": "offen", "stop": "Stop", "target": "Ziel", "time": "Zeit"}
    for t in act:
        print("  %s %s: Signal %s, Einstieg %s zu %.2f, Stop %.2f, Ziel %.2f -> %s %s zu %.2f, %+.2f EUR" % (
            t["sym"], t["name"], t["signal"], t["entry_date"], t["entry"], t["stop"], t["target"],
            lab[t["status"]], t["exit_date"], t["exit"], t["eur"]))
    if act:
        closed = [t for t in act if t["status"] != "open"]
        print("\nSUMME: %d Trades, davon %d abgeschlossen (%+.2f EUR) und %d offen (%+.2f EUR Buchwert), zusammen %+.2f EUR." % (
            len(act), len(closed), sum(t["eur"] for t in closed), len(act) - len(closed),
            sum(t["eur"] for t in act if t["status"] == "open"), sum(t["eur"] for t in act)))
    if a.json:
        with open(a.json, "w") as fh:
            json.dump(trades, fh, indent=1)
    return 0


def cmd_run(a):
    files = sorted(f for f in os.listdir(a.data) if f.endswith(".json.gz")) if os.path.isdir(a.data) else []
    if not files:
        print("swing.py: no data in %s: run `swing.py download` first." % a.data, file=sys.stderr)
        return 1
    mod = scan_mod()
    cost_pct = 2 * a.fee / a.position + a.spread_bps / 10000.0
    variants = [(s, m, ex) for s in ALL for m in STOPS for ex in EXITS]
    pool = {v: [] for v in variants}
    reach_n = {s: [0, [0] * len(REACH)] for s in ALL}
    first = last = None
    for f in files:
        with gzip.open(os.path.join(a.data, f), "rt", encoding="utf-8") as fh:
            rows = [r for r in json.load(fh) if r[0] >= a.start]
        if len(rows) < 60:
            continue
        first = min(first or rows[0][0], rows[0][0])
        last = max(last or rows[-1][0], rows[-1][0])
        sigs = signals(rows, mod, a.min_price, a.min_turnover)
        for v in variants:
            pool[v].extend(trades_for(rows, sigs, v[0], v[1], v[2], a.max_days))
        for i, tags in sigs:
            e = i + 1
            at = atr(rows, i)
            if not at:
                continue
            g = reach(rows, e, rows[e][1] - 2 * at)
            for s in tags + (["alle"] if tags != ["zufall"] else []):
                reach_n[s][0] += 1
                for k, lvl in enumerate(REACH):
                    reach_n[s][1][k] += g >= lvl
    res = {}
    for v, ts in pool.items():
        tune = [t for t in ts if t["date"] < a.split]
        check = [t for t in ts if t["date"] >= a.split]
        years = {}
        for t in ts:
            years.setdefault(t["date"][:4], []).append(t)
        res["%s|%s|%s" % v] = {"setup": v[0], "atr": v[1], "exit": v[2],
                                "tune": stats(tune, cost_pct, a.position),
                                "check": stats(check, cost_pct, a.position),
                                "years": {y: stats(x, cost_pct, a.position) for y, x in sorted(years.items())}}
    o = {"created": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), "symbols": len(files),
         "first": first, "last": last, "split": a.split, "position": a.position, "fee": a.fee,
         "spread_bps": a.spread_bps, "cost_pct": cost_pct * 100, "max_days": a.max_days,
         "min_turnover": a.min_turnover, "results": res,
         "reach": {s: {"signals": n, "pct": {str(l): (100.0 * c / n if n else 0) for l, c in zip(REACH, cs)}}
                   for s, (n, cs) in reach_n.items()}}
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "swing_results.json"), "w") as fh:
        json.dump(o, fh, indent=1)
    md = render(o)
    with open(os.path.join(a.out, "swing_report.md"), "w") as fh:
        fh.write(md)
    print(md)
    return 0


def f3(x, spec="%+.3f"):
    return "–" if x is None else spec % x


def row(name, s):
    if not s.get("trades"):
        return "| %s | 0 | | | | | | | | |" % name
    return "| %s | %d | %.0f | %.0f / %.0f / %.0f | %.1f | %s | %s | %s ±%s | %s € |" % (
        name, s["trades"], s["win_pct"], s["target_pct"], s["stop_pct"], s["time_pct"], s["days"],
        f3(s["gross_r"]), f3(s["cost_r"], "%.3f"), f3(s["avg_r"]), f3(s["ci95"], "%.3f"), f3(s["avg_eur"], "%+.2f"))


HEAD = ("| Variante | Trades | Gewinn-Trades % | Ziel / Stop / Zeit % | Ø Tage | Ø R brutto | Kosten R | "
        "Ø R netto | Ø € pro Trade |\n| --- | --- | --- | --- | --- | --- | --- | --- | --- |")


def render(o):
    R = o["results"]
    L = ["# Backtest: Mehrtages-Trades auf XETRA (Tageskerzen)", "",
         "Erstellt %s. %d Aktien, Daten %s bis %s. Einstellungszeitraum bis %s, Prüfzeitraum ab %s." % (
             o["created"], o["symbols"], o["first"], o["last"], o["split"], o["split"]),
         "Position %.0f €, Gebühr %.2f € je Kauf und Verkauf, Spread %.0f Basispunkte: Kosten %.2f %% pro Trade. "
         "Einstieg zur Eröffnung am Tag nach dem Signal, höchstens %d Handelstage gehalten, Mindestumsatz %.0f € am Tag." % (
             o["position"], o["fee"], o["spread_bps"], o["cost_pct"], o["max_days"], o["min_turnover"]), "",
         "R = Ergebnis in Vielfachen des Risikos (Einstieg bis Stop). Ø R netto über 0 heißt: nach Kosten im Schnitt verdient. "
         "Stop = Einstieg − m × ATR(14). Ausstieg 2R/3R = Ziel, 5d/10d = Schlusskurs nach 5/10 Tagen (nur Stop, kein Ziel).", "",
         "## Je Setup: beste Variante im Einstellungszeitraum, dann ehrlich im Prüfzeitraum", "",
         "| Setup | gewählt | Zeitraum | Trades | Gewinn-Trades % | Ø R netto | ±95 % | Ø € pro Trade | Summe € | max. Rückgang € |",
         "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for s in ALL:
        cands = [v for v in R.values() if v["setup"] == s and v["tune"].get("trades", 0) >= 100]
        if not cands:
            continue
        best = max(cands, key=lambda v: v["tune"]["avg_r"])
        for per, lab in (("tune", "Einstellung"), ("check", "**Prüfung**")):
            st = best[per]
            if not st.get("trades"):
                continue
            L.append("| %s | %.1f ATR, %s | %s | %d | %.0f | %s | %s | %s | %s | %s |" % (
                s, best["atr"], best["exit"], lab, st["trades"], st["win_pct"], f3(st["avg_r"]), f3(st["ci95"], "%.3f"),
                f3(st["avg_eur"], "%+.2f"), f3(st["total_eur"], "%+.0f"), f3(st["max_dd_eur"], "%.0f")))
    L += ["", "## Wie oft wurde ein Kursziel innerhalb von 5 Handelstagen erreicht (vor einem Stop bei 2 ATR)?", "",
          "Höchstkurs ab Einstieg. Bei %.0f € Position entsprechen +50 %% einem Gewinn von %.0f € vor Kosten." % (
              o["position"], o["position"] * 0.5), "",
          "| Setup | Signale | " + " | ".join("+%d %%" % l for l in REACH) + " |",
          "| --- | --- | " + " | ".join("---" for _ in REACH) + " |"]
    for s in ALL:
        r = o["reach"][s]
        L.append("| %s | %d | %s |" % (s, r["signals"], " | ".join("%.1f %%" % r["pct"][str(l)] for l in REACH)))
    for per, lab in (("check", "Prüfzeitraum"), ("tune", "Einstellungszeitraum")):
        L += ["", "## Alle Varianten, %s" % lab, "", HEAD]
        for k in sorted(R, key=lambda k: ALL.index(R[k]["setup"])):
            v = R[k]
            L.append(row("%s %.1f ATR %s" % (v["setup"], v["atr"], v["exit"]), v[per]))
    L += ["", "Hinweise: Nur heutige Indexmitglieder (Aktien, die abgestiegen oder pleite sind, fehlen; das schönt die Ergebnisse). "
          "Ganze Stücke sind nicht berücksichtigt. Kurslücken über Nacht sind eingerechnet. Keine Prognose, keine Anlageberatung; "
          "vergangene Ergebnisse sagen nichts Sicheres über die Zukunft. Nichts wurde gehandelt.", ""]
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Multi-day backtest of the daily scanner setups on Xetra daily bars (EODHD).")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("download", help="EODHD daily bars -> data/eodhd_daily/")
    p.add_argument("--symbols")
    p.add_argument("--start", default="2005-01-01")
    p.add_argument("--data", default=DATA)
    p.add_argument("--pause", type=float, default=0.2)
    p.add_argument("--refresh", action="store_true")
    p = sub.add_parser("run", help="run the backtest -> backtest/swing_report.md")
    p.add_argument("--data", default=DATA)
    p.add_argument("--out", default=OUT)
    p.add_argument("--start", default="2010-01-01", help="first day used")
    p.add_argument("--split", default="2020-01-01", help="first day of the check period")
    p.add_argument("--position", type=float, default=500.0)
    p.add_argument("--fee", type=float, default=1.0, help="EUR per order (paid on the buy and on the sell)")
    p.add_argument("--spread-bps", type=float, default=10.0, help="round-trip spread in basis points")
    p.add_argument("--max-days", type=int, default=20)
    p.add_argument("--min-price", type=float, default=5.0)
    p.add_argument("--min-turnover", type=float, default=1000000.0)
    p = sub.add_parser("paper", help="paper journal of the RSI-under-30 rule (fresh EODHD data, nothing stored)")
    p.add_argument("--since", required=True, help="first signal date, YYYY-MM-DD")
    p.add_argument("--until", default="2099-12-31", help="last signal date, YYYY-MM-DD")
    p.add_argument("--symbols")
    p.add_argument("--position", type=float, default=500.0)
    p.add_argument("--fee", type=float, default=1.0)
    p.add_argument("--spread-bps", type=float, default=10.0)
    p.add_argument("--pause", type=float, default=0.1)
    p.add_argument("--json")
    a = ap.parse_args(argv)
    if a.cmd == "paper":
        return cmd_paper(a)
    if a.cmd == "download":
        return cmd_download(a)
    if a.cmd == "run":
        return cmd_run(a)
    ap.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
