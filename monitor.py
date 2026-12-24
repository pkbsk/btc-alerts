#!/usr/bin/env python3
"""Monitor alertów BTC: cena, ruch %, RSI, funding, open interest -> push przez ntfy.

Alerty są w alerts.json (edytuje je Claude). Stan (które alerty już wystrzeliły,
historia OI) jest w state.json, przenoszonym między uruchomieniami przez cache Actions.
Dane: Hyperliquid (perp BTC), zapasowo Gemini (cena spot).
"""
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone

HL = "https://api.hyperliquid.xyz/info"
GEMINI = "https://api.gemini.com/v1/pubticker/btcusd"
ALERTS_FILE = os.environ.get("ALERTS_FILE", "alerts.json")
# Przy długiej pętli czytamy alerts.json z gałęzi main co sprawdzenie, żeby
# zmiany z porannego raportu działały od razu, a nie od następnego przebiegu.
GITHUB_REPO = os.environ.get("GITHUB_REPOSITORY", "")
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
STATE_FILE = os.environ.get("STATE_FILE", "state.json")
NTFY_SERVER = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")
LOOP_SECONDS = int(os.environ.get("LOOP_SECONDS", "0"))  # 0 = jedno sprawdzenie
INTERVAL = int(os.environ.get("CHECK_INTERVAL", "60"))
DRY_RUN = os.environ.get("DRY_RUN") == "1"
INTERVAL_MS = {"5m": 300_000, "15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}


def now():
    return datetime.now(timezone.utc)


def http_json(url, payload=None, timeout=15):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json",
                                                          "User-Agent": "btc-alerts-monitor"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def notify(title, message, priority=4, tags=("chart_with_upwards_trend",)):
    print(f"[NOTIFY] {title} | {message}")
    if DRY_RUN or not NTFY_TOPIC:
        return
    body = {"topic": NTFY_TOPIC, "title": title, "message": message,
            "priority": priority, "tags": list(tags)}
    http_json(NTFY_SERVER, body)


class Market:
    """Leniwie pobiera dane, raz na sprawdzenie."""

    def __init__(self):
        self._ctx = None
        self._candles = {}

    def ctx(self):
        if self._ctx is None:
            meta, ctxs = http_json(HL, {"type": "metaAndAssetCtxs"})
            names = [u["name"] for u in meta["universe"]]
            self._ctx = ctxs[names.index("BTC")]
        return self._ctx

    def price(self):
        try:
            c = self.ctx()
            return float(c.get("midPx") or c["markPx"])
        except Exception as e:  # zapasowo Gemini spot
            print(f"Hyperliquid price failed ({e}), using Gemini")
            return float(http_json(GEMINI)["last"])

    def funding_8h_pct(self):
        return float(self.ctx()["funding"]) * 8 * 100  # HL podaje stawkę godzinową

    def oi_btc(self):
        return float(self.ctx()["openInterest"])

    def candles(self, interval, count):
        key = (interval, count)
        if key not in self._candles:
            start = int(time.time() * 1000) - INTERVAL_MS[interval] * (count + 2)
            rows = http_json(HL, {"type": "candleSnapshot",
                                  "req": {"coin": "BTC", "interval": interval, "startTime": start}})
            self._candles[key] = [float(r["c"]) for r in rows]
        return self._candles[key]

    def rsi(self, interval, period=14):
        closes = self.candles(interval, period * 15)
        gains = [max(b - a, 0) for a, b in zip(closes, closes[1:])]
        losses = [max(a - b, 0) for a, b in zip(closes, closes[1:])]
        ag = sum(gains[:period]) / period
        al = sum(losses[:period]) / period
        for g, l in zip(gains[period:], losses[period:]):
            ag = (ag * (period - 1) + g) / period
            al = (al * (period - 1) + l) / period
        return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)

    def move_pct(self, minutes):
        n = max(1, minutes // 5)
        closes = self.candles("5m", n + 1)
        ref = closes[-(n + 1)] if len(closes) > n else closes[0]
        return (self.price() / ref - 1) * 100


def compare(value, op, target):
    return {"<": value < target, "<=": value <= target, ">": value > target,
            ">=": value >= target}[op]


def oi_change_pct(state, hours, current):
    cutoff = time.time() - hours * 3600
    old = [p for p in state.get("oi_hist", []) if p[0] <= cutoff + 600]
    if not old:
        return None
    ref = old[-1][1]
    return (current / ref - 1) * 100


def evaluate(alert, m, state):
    """Zwraca (wartość, czy_spełniony, opis wartości)."""
    t = alert["type"]
    if t == "price":
        v = m.price()
        return v, compare(v, alert["op"], alert["value"]), f"cena {v:,.0f} USD"
    if t == "move":
        v = m.move_pct(int(alert.get("minutes", 60)))
        return v, abs(v) >= alert["value"], f"ruch {v:+.2f}% w {alert.get('minutes', 60)} min"
    if t == "rsi":
        iv = alert.get("interval", "4h")
        v = m.rsi(iv)
        return v, compare(v, alert["op"], alert["value"]), f"RSI14 {iv} = {v:.1f}"
    if t == "funding":
        v = m.funding_8h_pct()
        return v, compare(v, alert["op"], alert["value"]), f"funding {v:+.4f}%/8h (Hyperliquid)"
    if t == "oi":
        v = m.oi_btc()
        return v, compare(v, alert["op"], alert["value"]), f"OI {v:,.0f} BTC"
    if t == "oi_change":
        v = oi_change_pct(state, float(alert.get("hours", 4)), m.oi_btc())
        if v is None:
            return None, False, "brak historii OI"
        return v, compare(v, alert["op"], alert["value"]), f"OI {v:+.2f}% w {alert.get('hours', 4)} h"
    raise ValueError(f"nieznany typ alertu: {t}")


def load_alerts():
    if GITHUB_REPO and GITHUB_TOKEN:
        url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/{ALERTS_FILE}?ref=main"
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {GITHUB_TOKEN}",
                                                   "Accept": "application/vnd.github.raw+json",
                                                   "User-Agent": "btc-alerts-monitor"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return json.loads(r.read()).get("alerts", [])
        except Exception as e:
            print(f"Fetching {ALERTS_FILE} from main failed ({e}), using local copy")
    return load_json(ALERTS_FILE, {"alerts": []}).get("alerts", [])


def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def check_once(alerts, state):
    m = Market()
    ts = time.time()
    try:
        oi = m.oi_btc()
        hist = state.setdefault("oi_hist", [])
        if not hist or ts - hist[-1][0] >= 600:
            hist.append([ts, oi])
        state["oi_hist"] = [p for p in hist if ts - p[0] <= 26 * 3600]
    except Exception as e:
        print(f"OI fetch failed: {e}")

    fired = state.setdefault("fired", {})
    errors = 0
    for a in alerts:
        aid = a["id"]
        if not a.get("active", True):
            continue
        exp = a.get("expires")
        if exp and now() > datetime.fromisoformat(exp.replace("Z", "+00:00")):
            continue
        last = fired.get(aid)
        if last is not None:
            if not a.get("repeat", False):
                continue
            if ts - last < 60 * float(a.get("cooldown_min", 60)):
                continue
        try:
            _, ok, desc = evaluate(a, m, state)
        except Exception as e:
            errors += 1
            print(f"[{aid}] error: {e}")
            continue
        print(f"[{aid}] {desc} -> {'ALERT' if ok else 'ok'}")
        if ok:
            title = a.get("title") or f"BTC: {aid}"
            msg = desc + (f"\n{a['note']}" if a.get("note") else "")
            notify(title, msg, priority=int(a.get("priority", 4)), tags=a.get("tags", ["rotating_light"]))
            fired[aid] = ts

    # powiadom o awarii danych raz, po ~30 kolejnych nieudanych sprawdzeniach
    if errors and errors == len([a for a in alerts if a.get("active", True)]):
        state["fail_streak"] = state.get("fail_streak", 0) + 1
    else:
        state["fail_streak"] = 0
        state.pop("fail_notified", None)
    if state["fail_streak"] >= 30 and not state.get("fail_notified"):
        notify("Monitor BTC: brak danych", "Od dłuższego czasu nie mogę pobrać danych rynkowych.",
               priority=3, tags=["warning"])
        state["fail_notified"] = True


def main():
    if "--test" in sys.argv:
        notify("Monitor BTC działa ✅", f"Testowe powiadomienie, {now():%Y-%m-%d %H:%M} UTC",
               priority=3, tags=["white_check_mark"])
        return
    state = load_json(STATE_FILE, {})
    if not state.get("started") and NTFY_TOPIC:
        notify("Monitor BTC działa ✅", "Pierwsze uruchomienie. Od teraz alerty będą przychodzić tutaj.",
               priority=3, tags=["white_check_mark"])
        state["started"] = time.time()
    end = time.time() + LOOP_SECONDS
    while True:
        alerts = load_alerts()
        check_once(alerts, state)
        with open(STATE_FILE, "w") as f:
            json.dump(state, f)
        if time.time() + INTERVAL >= end:
            break
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
