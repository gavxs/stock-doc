# Stock Doc

A second opinion on a stock: nine classic daily strategies in four weighted families, five
intraday ones, a market-regime check, a walk-forward backtester and a paper account.

Python standard library only — no pip install, no API key, no database.

```bash
python stockdoc.py --serve            # web UI on http://127.0.0.1:8777
python stockdoc.py AAPL MSFT NVDA     # one-shot table in the terminal
python stockdoc.py --backtest KO      # walk-forward test, every strategy
python stockdoc.py --selftest         # asserts on the maths and the guard rails
```

Needs Python 3.8+ (3.10+ if you want the optional AI assistant).

## What it does

| Tab | What is there |
|---|---|
| **Overview** | Market regime, how the scores are spread, and your own book if you import one |
| **Screener** | Every ticker scored −1 to +1, with a radar of the four families and a per-strategy explanation |
| **Day trading** | VWAP, opening range, 9/20 EMA, day range and gap on five-minute bars |
| **Paper account** | Imaginary $100k, risk-based position sizing, and a lab that tests every rule across your whole watchlist |
| **Learn** | Plain-English reference for all fourteen strategies, and an assistant that answers from your live numbers |

Scores come from nine strategies grouped so no family can shout louder than its weight:
trend 40% (50/200 cross, ADX, 52-week range), momentum 25% (12-1 momentum, relative strength),
confirmation 20% (MACD, OBV), mean reversion 15% (RSI, Bollinger). Position sizes are inverse
volatility, capped at 25%, scaled by whether the S&P 500 is above its own 200-day average.

## Data

Three years of daily bars from Yahoo's chart API (dividend and split adjusted, two hosts tried),
falling back to Nasdaq's historical API, plus 30 days of five-minute bars for the intraday tab.
Every series is validated before scoring: 260+ sessions, nothing over a week stale, no impossible
bars, split artefacts counted, and a sanity check against the live quote. A failed refresh serves
the last good data with a warning rather than dropping the ticker.

## Your data stays in your browser

Your watchlist, your paper account and any broker CSV you drop on the page are parsed and stored
**in the browser**, never sent to or kept on the server — so the same deployment can be shared
without sharing anyone's positions.

The two things that *are* server-side, and only if you set them:

- `ANTHROPIC_API_KEY` — enables free-text questions in Learn. Everyone using the site spends it.
- `APCA_API_KEY_ID` / `APCA_API_SECRET_KEY` — read-only Alpaca positions, shown to every visitor.

Set either of those and you should also set `STOCKDOC_TOKEN`; the site then needs `?key=<token>`
once per browser. With neither key set, there is nothing private on the server and the link is
safe to hand out.

## Deploying it

The Dockerfile has no dependencies to install, so it works anywhere that runs a container —
Render, Koyeb, Hugging Face Spaces, Fly.

**Render free tier**, which `render.yaml` sets up for you:

1. Push this folder to a GitHub repo.
2. [render.com](https://render.com) → **New** → **Blueprint** → pick the repo → Apply.
3. Open the service's **Environment** tab, copy the generated `STOCKDOC_TOKEN`, and visit
   `https://<your-service>.onrender.com/?key=<that token>`.

Free instances sleep after 15 minutes idle and take about a minute to wake, so the first visit is
slow. `STOCKDOC_UNIVERSE` in `render.yaml` keeps the default scan short to help that.

**A caveat worth knowing before you bother:** Yahoo rate-limits datacenter IPs much harder than
home ones. Hosted, you may see "refresh failed, showing cached prices" where it works perfectly on
your own machine. Running it at home behind a free Cloudflare tunnel avoids that entirely:

```bash
cloudflared tunnel --url http://localhost:8777
```

## Environment variables

| Variable | Default | Does what |
|---|---|---|
| `PORT` / `HOST` | `8777` / `127.0.0.1` | Where to listen. Hosts set these for you. |
| `STOCKDOC_TOKEN` | unset | Locks the site behind `?key=…` |
| `STOCKDOC_UNIVERSE` | 48 large caps and sector ETFs | Default watchlist, space separated |
| `ANTHROPIC_API_KEY` | unset | Free-text assistant (needs `pip install anthropic`) |
| `APCA_API_KEY_ID`, `APCA_API_SECRET_KEY` | unset | Read-only Alpaca positions |

## What this is not

Every number here is computed from past prices. It knows nothing about earnings, debt, products,
lawsuits or the news. Press **Test across your watchlist** in the Paper tab: most of these rules
trail simply buying and holding, on most stocks, before tax and spread. That result is the point —
the tool is for learning how the indicators behave and noticing when a book has drifted, not for
outsourcing decisions. It is not investment advice, and nobody involved is a licensed adviser.
