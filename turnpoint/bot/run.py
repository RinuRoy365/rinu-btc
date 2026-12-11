"""Turnpoint Telegram bot — run once per hour (GitHub Actions does this for you).

What it sends:
  * Signals on closed 4H and 1D bars: trail flips, 2σ zone entries/exits, σ centre crosses
  * Turn warnings: a projected growth/decline start within 24 h (4H chart) or 3 days (1D chart)
  * Bias or confidence-grade changes
  * A morning summary of the whole watchlist
It also answers /forecast BTC style commands on each run (so replies can take up to an hour).

Settings come from environment variables (GitHub repository secrets/variables):
  TELEGRAM_TOKEN    bot token from @BotFather            (required unless DRY_RUN=1)
  TELEGRAM_CHAT_ID  your chat or channel id               (required unless DRY_RUN=1)
  WATCHLIST         default "BTC,ETH,SOL,XRP,PAXG"
  ALERT_TFS         default "4h,1d"
  SUMMARY_HOUR_UTC  default "7"
  MIN_CYCLE_FIT     default "0.3" (turn warnings need at least this cycle fit)
  DRY_RUN=1         print messages instead of sending
  SAMPLE=1          use made-up prices (for testing without internet)
"""
import datetime as dt
import html
import json
import math
import os
import random
import sys
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(__file__))
import engine as E  # noqa: E402

TF_MS = {"1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000, "1w": 604_800_000}
TF_NAME = {"1h": "1H", "4h": "4H", "1d": "1D", "1w": "1W"}
TURN_WINDOW_H = {"1h": 6, "4h": 24, "1d": 72}
HOSTS = ["https://data-api.binance.vision", "https://api.binance.com", "https://api.binance.us"]
NAMES = {"BTC": "Bitcoin", "ETH": "Ethereum", "SOL": "Solana", "XRP": "XRP", "BNB": "BNB",
         "DOGE": "Dogecoin", "ADA": "Cardano", "LINK": "Chainlink", "PAXG": "Gold (PAXG)"}
STATE_FILE = os.path.join(os.path.dirname(__file__), "state.json")

TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
CHAT = os.environ.get("TELEGRAM_CHAT_ID", "")
DRY = os.environ.get("DRY_RUN") == "1"
MANUAL = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"  # pressed "Run workflow"
FAILED = []
SAMPLE = os.environ.get("SAMPLE") == "1"
WATCH = [s.strip().upper() for s in os.environ.get("WATCHLIST", "BTC,ETH,SOL,XRP,PAXG").split(",") if s.strip()]
ALERT_TFS = [s.strip() for s in os.environ.get("ALERT_TFS", "4h,1d").split(",") if s.strip() in E.TFW]
SUMMARY_HOUR = int(os.environ.get("SUMMARY_HOUR_UTC", "7"))
MIN_FIT = float(os.environ.get("MIN_CYCLE_FIT", "0.3"))  # skip turn warnings from weak cycle fits


# ---------- data ----------
def get_json(url, data=None, timeout=20):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "turnpoint-bot"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def klines(sym, tf, limit):
    if SAMPLE:
        return sample(sym, tf, limit)
    for h in HOSTS:
        try:
            j = get_json(f"{h}/api/v3/klines?symbol={sym}USDT&interval={tf}&limit={limit}")
            if isinstance(j, list) and len(j) > 150:
                j = j[:-1]  # drop the bar that is still forming
                return {"t": [k[0] for k in j], "o": [float(k[1]) for k in j], "h": [float(k[2]) for k in j],
                        "l": [float(k[3]) for k in j], "c": [float(k[4]) for k in j]}
        except Exception as e:  # try the next host
            print(f"  {h} {sym} {tf}: {e}", file=sys.stderr)
    return None


def sample(sym, tf, n):
    r = random.Random(f"{sym}{tf}")
    ms, v = TF_MS[tf], {"1h": .006, "4h": .012, "1d": .03, "1w": .08}[tf]
    now = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000) // ms * ms
    p1, p2, P1, P2 = r.random() * 6.28, r.random() * 6.28, 30 + r.random() * 20, 80 + r.random() * 40
    d = {k: [] for k in "tohlc"}
    w, prev = 0.0, 100.0
    for i in range(n):
        w += r.gauss(0, 1) * v * .8 + v * .02
        c = 100 * math.exp(w + .05 * math.sin(6.2832 * i / P1 + p1) + .09 * math.sin(6.2832 * i / P2 + p2))
        d["t"].append(now - (n - i) * ms); d["o"].append(prev); d["c"].append(c)
        d["h"].append(max(prev, c) * (1 + abs(r.gauss(0, 1)) * v * .4)); d["l"].append(min(prev, c) * (1 - abs(r.gauss(0, 1)) * v * .4))
        prev = c
    return d


# ---------- formatting ----------
def price(v):
    d = 0 if v >= 1000 else 2 if v >= 1 else 4
    return f"${v:,.{d}f}"


def when(ms, tf):
    t = dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc)
    return t.strftime("%-d %b") if tf in ("1d", "1w") else t.strftime("%-d %b %H:%M UTC")


def dur(ms):
    h = round(ms / 3_600_000)
    return f"{h} h" if h < 48 else f"{round(h / 24)} days"


def snapshot(sym, D, A, C):
    a, d = A["4h"] if "4h" in A else next(iter(A.values())), D["4h"] if "4h" in D else next(iter(D.values()))
    tf = "4h" if "4h" in A else next(iter(A))
    lines = [f"<b>{html.escape(NAMES.get(sym, sym))}</b>  {price(d['c'][-1])}",
             f"Bias <b>{C['bias']}</b> · confidence {C['grade']} · score {C['comp']:+.2f}"]
    rows = []
    for k in E.TFW:
        if k in A:
            x = A[k]
            trl = {1: "up", -1: "down", 0: "chop"}[x["trl"]]
            rows.append(f"{TF_NAME[k]}: trail {trl}, σ {x['zi']:+.1f}, cycle {'rising' if x['cy'] and x['cy']['rising'] else 'falling'}")
    lines.append(" | ".join(rows))
    if a["cy"] and a["cy"]["turns"]:
        t = a["cy"]["turns"][0]
        kind = "▲ growth start" if t["type"] == "low" else "▼ decline start"
        at = d["t"][-1] + t["k"] * TF_MS[tf]
        left = max(0, at - int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000))
        lines.append(f"Next {TF_NAME[tf]} turn: {kind} ≈ {when(at, tf)} (in {dur(left)}, cycle fit {a['cy']['R2']:.0%})")
    mk = "1d" if "1d" in A else tf
    m = A[mk]
    if m["mo"]:
        ch = m["mo"]["p"] / D[mk]["c"][-1] - 1
        bt = m["bt"]
        acc = f", past 1-month calls right {bt['mhit']:.0%} vs {bt['mbase']:.0%} baseline" if bt["mn"] else ""
        lines.append(f"1-month outlook ({when(m['mo']['t'], '1d')}): {price(m['mo']['p'])} ({ch:+.1%}), "
                     f"range {price(m['mo']['lo'])}–{price(m['mo']['hi'])}{acc}")
    if C["why"]:
        lines.append("Lower confidence: " + "; ".join(C["why"]))
    return "\n".join(lines)


# ---------- telegram ----------
def send(text, chat=None):
    chat = chat or CHAT
    for i in range(0, len(text), 3900):
        part = text[i:i + 3900]
        if DRY:
            print("---- message ----\n" + part)
            continue
        body = urllib.parse.urlencode({"chat_id": chat, "text": part, "parse_mode": "HTML",
                                       "disable_web_page_preview": "true"}).encode()
        try:
            get_json(f"https://api.telegram.org/bot{TOKEN}/sendMessage", body)
            print("  telegram message sent")
        except urllib.error.HTTPError as e:
            msg = e.read().decode(errors="replace")[:300]
            print(f"::error::Telegram refused the message ({e.code}): {msg}")
            FAILED.append(e.code)
        except Exception as e:
            print(f"::error::Could not reach Telegram: {e}")
            FAILED.append(0)


def commands(state, cache):
    """Answer /start, /help, /watchlist and /forecast SYM sent since the last run."""
    if DRY:
        return
    try:
        res = get_json(f"https://api.telegram.org/bot{TOKEN}/getUpdates?timeout=0&offset={state.get('offset', 0)}")
    except Exception as e:
        print(f"  getUpdates failed: {e}", file=sys.stderr)
        return
    for u in res.get("result", [])[:20]:
        state["offset"] = u["update_id"] + 1
        m = u.get("message") or u.get("channel_post") or {}
        text, chat = (m.get("text") or "").strip(), m.get("chat", {}).get("id")
        if not text.startswith("/") or not chat:
            continue
        cmd, *args = text.split()
        cmd = cmd.split("@")[0].lower()
        if cmd in ("/start", "/help"):
            send("Turnpoint forecasts market turns from price cycles.\n/forecast BTC — full read for one asset\n"
                 "/watchlist — assets with alerts\nReplies arrive on the next hourly run.\nEducation only, not financial advice.", chat)
        elif cmd == "/watchlist":
            send("Watching: " + ", ".join(WATCH), chat)
        elif cmd == "/forecast":
            sym = (args[0] if args else "BTC").upper().replace("USDT", "")
            r = cache.get(sym) or build(sym)
            send(snapshot(sym, *r) if r else f"No data for {html.escape(sym)}.", chat)


# ---------- main ----------
def build(sym):
    D = {k: klines(sym, k, 200 if k == "1w" else 1000) for k in TF_MS}
    A = {k: E.analyse(D[k], True, TF_MS[k]) for k in E.TFW if D[k] and len(D[k]["c"]) >= 200}
    if not A:
        return None
    wk = E.analyse(D["1w"], False) if D["1w"] and len(D["1w"]["c"]) > 30 else None
    C = E.combine(A, wk, "4h" if "4h" in A else next(iter(A)))
    return D, A, C


def main():
    if not DRY and (not TOKEN or not CHAT):
        print("::error::Secret TELEGRAM_TOKEN or TELEGRAM_CHAT_ID is missing or empty. "
              "Add both under Settings > Secrets and variables > Actions, spelled exactly like that.")
        sys.exit(1)
    try:
        with open(STATE_FILE) as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}
    state.setdefault("last", {}); state.setdefault("sent", []); state.setdefault("bias", {})
    now = dt.datetime.now(dt.timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    cache, alerts = {}, []

    for sym in WATCH:
        print(f"analysing {sym}")
        r = build(sym)
        if not r:
            continue
        cache[sym] = r
        D, A, C = r
        name = html.escape(NAMES.get(sym, sym))
        for tf in ALERT_TFS:
            if tf not in A:
                continue
            a, d, key = A[tf], D[tf], f"{sym}_{tf}"
            last_seen = state["last"].get(key)
            if last_seen is not None:
                for i in range(max(1, a["N"] - 3), a["N"]):
                    if d["t"][i] > last_seen:
                        for ev in E.bar_events(a, i):
                            alerts.append(f"<b>{name}</b> {TF_NAME[tf]} · {ev} · {price(d['c'][i])}")
            state["last"][key] = d["t"][-1]
            if a["cy"] and a["cy"]["R2"] >= MIN_FIT:
                for t in a["cy"]["turns"][:2]:
                    at = d["t"][-1] + t["k"] * TF_MS[tf]
                    tkey = f"{key}_{t['type']}_{at // (TF_MS[tf] * 3)}"
                    if 0 < at - now_ms <= TURN_WINDOW_H[tf] * 3_600_000 and tkey not in state["sent"]:
                        kind = "▲ Growth start" if t["type"] == "low" else "▼ Decline start"
                        alerts.append(f"<b>{name}</b> {TF_NAME[tf]} · {kind} expected ≈ {when(at, tf)} "
                                      f"(in {dur(at - now_ms)}, cycle fit {a['cy']['R2']:.0%})")
                        state["sent"].append(tkey)
        mood = f"{C['bias']}|{C['grade']}"
        old = state["bias"].get(sym)
        if old and old != mood:
            ob, og = old.split("|")
            alerts.append(f"<b>{name}</b> bias changed: {ob} ({og}) → <b>{C['bias']}</b> ({C['grade']})")
        state["bias"][sym] = mood

    if alerts:
        send("🔔 <b>Turnpoint alerts</b>\n" + "\n".join(alerts))
    today = now.strftime("%Y-%m-%d")
    if cache and (MANUAL or (now.hour >= SUMMARY_HOUR and state.get("summary_day") != today)):
        send(f"☀️ <b>Turnpoint morning summary</b> · {now.strftime('%-d %b')}\n\n"
             + "\n\n".join(snapshot(s, *cache[s]) for s in WATCH if s in cache)
             + "\n\n<i>Education only, not financial advice.</i>")
        state["summary_day"] = today
    commands(state, cache)
    state["sent"] = state["sent"][-300:]
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=1)
    print(f"done: {len(alerts)} alerts")
    if FAILED:
        hint = {400: "chat ID is wrong, or you haven't pressed Start in your bot",
                401: "token is wrong",
                403: "you haven't pressed Start in your bot (or blocked it)"}.get(FAILED[0], "see the error above")
        print(f"::error::Telegram problem: {hint}.")
        sys.exit(1)


if __name__ == "__main__":
    main()
