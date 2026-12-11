# Turnpoint

Market-turn forecasts from price cycles: a web app for GitHub Pages plus a free Telegram alert bot.

## What's in here

| Path | What it is |
|---|---|
| `index.html` | The web app, served at `https://<you>.github.io/<your-repo>/turnpoint/` |
| `bot/engine.py` | The forecast engine (same maths as the web app) |
| `bot/run.py` | The Telegram bot: alerts, morning summary, `/forecast` command |
| `bot/requirements.txt` | Python packages (just numpy) |
| `.github/workflows/turnpoint.yml` | Runs the bot every hour on GitHub Actions |

## 1. Put the web app online

1. Create a GitHub repository (for example `turnpoint`) and upload all these files, keeping the folders.
2. Go to **Settings → Pages**, set **Source** to *Deploy from a branch*, choose `main` and `/ (root)`, then **Save**.
3. After a minute your app is live at `https://<your-username>.github.io/turnpoint/`, with live Binance prices.

## 2. Set up the Telegram bot

1. In Telegram, message **@BotFather**, send `/newbot`, follow the prompts and copy the **token**.
2. Send any message to your new bot. Then open
   `https://api.telegram.org/bot<TOKEN>/getUpdates` in a browser and copy the number after `"chat":{"id":`. That is your **chat id**.
   (For a channel: add the bot as an admin and use the channel id, which starts with `-100`.)
3. In your GitHub repository go to **Settings → Secrets and variables → Actions**:
   - **Secrets**: add `TELEGRAM_TOKEN` and `TELEGRAM_CHAT_ID`.
   - **Variables** (optional): `WATCHLIST` (e.g. `BTC,ETH,SOL,XRP,PAXG`), `ALERT_TFS` (`4h,1d`), `SUMMARY_HOUR_UTC` (`7`), `MIN_CYCLE_FIT` (`0.3`).
4. Go to **Actions → Turnpoint bot → Run workflow** to test it. After that it runs every hour by itself.

The first run only records where things stand and sends the morning summary; signal alerts start from the next new bar.

### Bot commands

`/forecast BTC` · `/watchlist` · `/help`. GitHub Actions runs hourly, so replies can take up to an hour.
For instant replies, run `python bot/run.py` on an always-on machine (a Raspberry Pi or a small cloud server) every few minutes instead.

### Test without Telegram or internet

```
pip install numpy
SAMPLE=1 DRY_RUN=1 python bot/run.py
```

## How the forecast works

- **Trail**: ATR trailing line (10 bars, 3×ATR). Grey when the 20-bar efficiency ratio is below 0.2 (chop).
- **σ filter**: log distance from the 20-bar average, z-scored over 100 bars, smoothed with a 3-bar EMA. ±2σ is stretched.
- **Cycle forecast**: last 256 bars, log prices, linear trend removed, Hann-windowed periodogram (periods 8 to 128 bars). The three strongest separate cycles are fitted by least squares and projected forward with half the trend. Projected lows are *growth starts*, projected highs are *decline starts*.
- **Score per chart** = (1.3 × tanh(σ) + 1.0 × trail + 1.0 × cycle direction × fit) ÷ 3.3.
- **Bias** = weighted score (1H 0.6, 4H 1.0, 1D 1.4): above +0.2 bullish, below −0.2 bearish.
- **Grade**: High if all charts agree and |score| ≥ 0.45, Moderate if |score| ≥ 0.2. It drops a level if the weekly trail disagrees, if σ is beyond ±2, or if past turn calls didn't beat a coin flip.
- **Track record**: the cycle model is re-run every 6 bars in the past and its first turn call is checked against the price move afterwards.

For analysis and education only. Forecasts come from past prices, ignore news, and are often wrong. Not financial advice.
