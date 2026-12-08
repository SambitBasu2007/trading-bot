import os
import sys
import requests

TG_LIMIT = 4096
SYMBOLS = {
    "NIFTY 50": "^NSEI",
    "BANK NIFTY": "^NSEBANK",
    "INDIA VIX": "^INDIAVIX",
    "S&P 500": "^GSPC",
    "NASDAQ": "^IXIC",
}
FOOTER = "\n\nData: Yahoo Finance (unofficial, may be delayed). Not financial advice."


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


def plain_report(kind, snap):
    lines = [f"{kind.upper()} REPORT"]
    for name, d in snap.items():
        if d is None:
            lines.append(f"{name}: data unavailable")
        else:
            lines.append(f"{name}: {d['close']} ({d['chg_pct']:+.2f}%) as of {d['as_of']}")
    return "\n".join(lines)


def ai_report(kind, snap):
    key, model = os.getenv("GEMINI_API_KEY"), os.getenv("GEMINI_MODEL")
    if not key or not model:
        return None
    try:
        from google import genai
        client = genai.Client(api_key=key)
        prompt = (f"Write a short {kind} market note for an Indian trader. Use ONLY these "
                  f"numbers, invent none, say if data is stale or missing:\n{snap}")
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
    text = ai_report(kind, snap) or plain_report(kind, snap)
    tg_send(text + FOOTER)


if __name__ == "__main__":
    run(sys.argv[1] if len(sys.argv) > 1 else "")
