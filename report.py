import os
import re
import sys
import time

import requests

TG_LIMIT = 4096
MAX_STOCKS = 40
SYMBOL_RE = re.compile(r"^[A-Za-z0-9.^=&-]{1,20}$")
SYMBOLS = {
    "NIFTY 50": "^NSEI",
    "BANK NIFTY": "^NSEBANK",
    "INDIA VIX": "^INDIAVIX",
    "S&P 500": "^GSPC",
    "NASDAQ": "^IXIC",
}
FOOTER = ("\n\nData: Yahoo Finance (unofficial, may be delayed). vol = latest volume vs the "
          "average of the previous 5 sessions (partial while the market is open). "
          "Not financial advice.")


def chat_ids():
    raw = os.getenv("TELEGRAM_CHAT_IDS") or os.getenv("TELEGRAM_CHAT_ID") or ""
    return list(dict.fromkeys(c.strip() for c in raw.split(",") if c.strip()))


def tg_send(text):
    """Send to every chat id. One failure never blocks the others."""
    token = os.getenv("TELEGRAM_TOKEN")
    ids = chat_ids()
    if not token or not ids:
        raise RuntimeError("TELEGRAM_TOKEN or TELEGRAM_CHAT_IDS missing")
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    failed = []
    for chat in ids:
        try:
            for i in range(0, len(text), TG_LIMIT):
                r = requests.post(url, data={"chat_id": chat, "text": text[i:i + TG_LIMIT]}, timeout=20)
                r.raise_for_status()
        except requests.RequestException as e:
            code = getattr(getattr(e, "response", None), "status_code", None)
            failed.append(f"{chat} ({code or type(e).__name__})")
    if failed:
        raise RuntimeError("Telegram send failed for: " + ", ".join(failed))


def snapshot():
    import yfinance as yf
    out = {}
    for name, sym in SYMBOLS.items():
        try:
            h = yf.Ticker(sym).history(period="5d")
            if len(h) < 2:
                out[name] = None
                continue
            last, prev = float(h["Close"].iloc[-1]), float(h["Close"].iloc[-2])
            out[name] = {"close": round(last, 2),
                         "chg_pct": round((last / prev - 1) * 100, 2),
                         "as_of": str(h.index[-1].date())}
        except Exception:
            out[name] = None
    return out


def load_watchlist(path=None):
    """One symbol per line. Blank lines and # comments are ignored."""
    path = path or os.getenv("WATCHLIST_FILE", "watchlist.txt")
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        sym = line.split("#", 1)[0].strip()
        if not sym:
            continue
        if not SYMBOL_RE.match(sym):
            print(f"Skipping invalid watchlist line: {sym!r}", file=sys.stderr)
            continue
        out.append(sym)
    return list(dict.fromkeys(out))


def compute_stock(closes, vols, as_of):
    pts = [(c, v) for c, v in zip(closes, vols) if c == c]
    if len(pts) < 2 or pts[-2][0] <= 0:
        return None
    last, prev = pts[-1][0], pts[-2][0]
    d = {"close": round(last, 2), "chg_pct": round((last / prev - 1) * 100, 2), "as_of": as_of}
    if len(pts) >= 6 and pts[-6][0] > 0:
        d["chg5_pct"] = round((last / pts[-6][0] - 1) * 100, 2)
        base = [v for _, v in pts[-6:-1] if v == v and v > 0]
        lastv = pts[-1][1]
        if base and lastv == lastv and lastv >= 0:
            d["vol_x"] = round(lastv / (sum(base) / len(base)), 1)
    return d


def stock_snapshot(symbols):
    if not symbols:
        return {}
    import yfinance as yf
    out = {}
    for sym in symbols:
        try:
            h = yf.Ticker(sym).history(period="1mo")
            out[sym] = compute_stock(h["Close"].tolist(), h["Volume"].tolist(), str(h.index[-1].date()))
        except Exception:
            out[sym] = None
        time.sleep(0.2)
    return out


def currency(sym):
    return "\u20b9" if sym.upper().endswith((".NS", ".BO")) else "$"


def stock_lines(stocks):
    ok = {s: d for s, d in stocks.items() if d}
    bad = [s for s, d in stocks.items() if not d]
    lines = ["", "WATCHLIST (sorted by today's move)"]
    for s, d in sorted(ok.items(), key=lambda kv: kv[1]["chg_pct"], reverse=True):
        line = f"{s}: {currency(s)}{d['close']} ({d['chg_pct']:+.2f}%)"
        if "chg5_pct" in d:
            line += f" | 5d {d['chg5_pct']:+.2f}%"
        if "vol_x" in d:
            line += f" | vol {d['vol_x']}x"
        lines.append(line)
    for s in bad:
        lines.append(f"{s}: data unavailable")
    if ok:
        top = max(ok, key=lambda s: ok[s]["chg_pct"])
        bot = min(ok, key=lambda s: ok[s]["chg_pct"])
        lines += ["", f"Top gainer: {top} ({ok[top]['chg_pct']:+.2f}%)",
                  f"Top loser: {bot} ({ok[bot]['chg_pct']:+.2f}%)"]
        heavy = [s for s, d in ok.items() if d.get("vol_x", 0) >= 1.5]
        if heavy:
            lines.append("Unusual volume (1.5x or more): " + ", ".join(heavy))
    return lines


def plain_report(kind, snap, stocks=None):
    lines = [f"{kind.upper()} REPORT"]
    for name, d in snap.items():
        if d is None:
            lines.append(f"{name}: data unavailable")
        else:
            lines.append(f"{name}: {d['close']} ({d['chg_pct']:+.2f}%) as of {d['as_of']}")
    if stocks:
        lines += stock_lines(stocks)
    return "\n".join(lines)


def ai_report(kind, snap, stocks=None):
    key, model = os.getenv("GEMINI_API_KEY"), os.getenv("GEMINI_MODEL")
    if not key or not model:
        return None
    try:
        from google import genai
        client = genai.Client(api_key=key)
        prompt = (f"Write a short {kind} market note for an Indian trader. Use ONLY the numbers "
                  "below and invent none. Mention no news or events, since none are provided. "
                  "Describe what the numbers show (index moves, VIX direction, biggest movers, "
                  "unusual volume) and end with a short 'what to watch' list based only on these "
                  f"numbers. Say if data is stale or missing.\nINDICES: {snap}\nSTOCKS: {stocks or {}}")
        return client.models.generate_content(model=model, contents=prompt).text or None
    except Exception:
        return None


def run(kind):
    if kind == "test":
        tg_send("Test message: your trading bot is connected.")
        return
    if kind not in ("morning", "closing"):
        raise ValueError("kind must be test, morning or closing")
    snap = snapshot()
    symbols = load_watchlist()
    note = ""
    if len(symbols) > MAX_STOCKS:
        note = f"\n\nNote: watchlist capped at {MAX_STOCKS} of {len(symbols)} symbols."
        symbols = symbols[:MAX_STOCKS]
    stocks = stock_snapshot(symbols)
    text = ai_report(kind, snap, stocks) or plain_report(kind, snap, stocks)
    tg_send(text + note + FOOTER)


if __name__ == "__main__":
    run(sys.argv[1] if len(sys.argv) > 1 else "")
