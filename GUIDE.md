# Guide

This dashboard gives advice only. It never connects to eToro and never places an order. You place every trade yourself on your eToro **demo** account and record it here.

The Today page tells you what to buy and when to sell. The same messages can also go to WhatsApp (section 4).

Read this first: in the backtest, the short-term trading part did **not** beat simply holding index funds (see the Backtest report page), and **day trading lost money after costs in every version tested**, badly so from a pound balance (see the Day-trading backtest page). Treat every idea as research to learn from, not as a way to make money.

**What changed on 19 Nov 2026:** monetary policy features (section 2, Market Regime), a Day Trading section (section 12), news every minute in market hours, WhatsApp alerts back with stricter rules (section 4), automatic retraining every 4 trading days and an accuracy report for every bot (section 13), and the dashboard now runs and restarts itself through Windows Task Scheduler (section 7).

[TOC]

## 1. The big picture

Your money is split into two pots.

| Pot | Default share | What it holds | Who decides |
|---|---|---|---|
| Core | 85% | Long-term index ETFs (VUSA and VWRL, London-listed, real shares) | You buy once and leave it |
| Active | 15% | Short-term trade ideas in US shares | The agents suggest, you decide |

Every limit (risk per trade, most in one stock, most invested) is a percentage of the **active pot**, not of the whole account.

Once a day, after the US market closes, the agents analyse the watchlist. The result is the answer on the Today page: invest today, or not, and why.

**Money is in pounds.** Every amount, profit, loss and limit on the dashboard is in pounds, because you trade from a pound balance. Share prices for US stocks (the entry range and the stop-loss and take-profit levels) stay in dollars, because that is how eToro shows them. Each buy of a US share is converted from pounds, and each sale back, so the conversion fee is paid twice per trade; the backtest includes it.

## 2. The agents

Each agent has one job. They pass messages to each other, and you can read every message on the Agent log page.

### Market Regime Agent
- **Job:** decide whether the whole market is calm, choppy or stressed.
- **Data:** daily prices of SPY, a fund that tracks the S&P 500.
- **How it decides:** calm means SPY is above its 200-day average and its volatility is under 20% a year. Stressed means SPY is below that average with volatility over 25%, or SPY is more than 15% below its one-year high. Anything else is choppy.
- **Example:** SPY is above its 200-day average but volatility is 22%. That is choppy, so every position size is halved.
- **Monetary policy (added 19 Nov 2026).** Four numbers from FRED, each using only what was public that day:
  - **Fed funds trend:** the change in the Fed's rate over 3 months. Above zero means the Fed is raising rates.
  - **Yield curve:** 10-year minus 2-year Treasury yield. Below zero ("inverted") has come before most US recessions (Estrella and Mishkin, 1998).
  - **CPI trend:** inflation over 12 months, minus the same figure 3 months earlier. Above zero means inflation is speeding up.
  - **Taylor rule gap:** the actual Fed rate minus what the Taylor rule says it should be. Rule rate = 2% + inflation + 0.5 × (inflation − 2%) + 0.5 × output gap (Taylor, 1993), with core PCE inflation and real GDP against the CBO's potential GDP. Above zero means policy is tighter than the rule.
- **Which ones are used, and why.** Each was tested as an "only buy when…" filter on the swing strategy, 2017 to the held-out year, in pounds and dollars. Kept: **no new swing buys while the Fed is raising rates or while inflation is speeding up**. Both helped in both halves of the period, in both currencies, on their own and together. Dropped: the yield curve (it only helped in the first half) and the Taylor gap (it made results worse). None of the four helped day trading. Your own study (Monetary_Policy_Stock_effects.ipynb) found that the monthly change in the Fed rate has no significant effect on S&P 500 returns (p = 0.66). That fits: these filters cut losing trades a little, they are not a reason to buy. On the hand-picked stock list they lowered the dollar result, so treat the evidence as weak.
- **Example:** 19 Nov 2026: the Fed rate is up 0.25 points over 3 months and inflation is up 0.30 points on 3 months ago. Both filters block new swing buys: "The Fed is raising rates."

### Quant Agent
- **Job:** score each ticker from 0 to 100 and say INVEST, WAIT or AVOID.
- **Data:** daily prices and volume for that ticker.
- **How it decides:** points for trend (up to 40), momentum (30), low volatility (15) and volume (15). INVEST needs an uptrend, an entry setup and a score of 60 or more. AVOID means a downtrend or a score under 35. Everything else is WAIT.
- **The two setups:** a *breakout* is a new 55-day high on volume at least 1.2 times normal. A *pullback* is RSI dipping below 45 inside an uptrend, then a close above the previous day's high.
- **Example:** a stock closes at $210, above its 200-day average of $190, at a new 55-day high, on volume 1.6 times normal, score 78. Decision: INVEST (breakout).

### News Agent
- **Job:** collect news and scheduled events, and tag each item.
- **Data:** company and market news and the earnings calendar from Finnhub; the economic calendar (section 12).
- **How often:** every minute while the US market is open: market news, everything you hold, and the next 10 watchlist tickers in turn, so each ticker is checked every few minutes. That is about 12 Finnhub calls a minute, inside the free limit of 60. Finnhub's news websocket is a paid feature, so this polls. Outside market hours: everything, every 15 minutes.
- **How it decides:** word lists give each headline a sentiment from -1 to +1. Keyword rules give it a type (earnings, lawsuit, M&A and so on) and an importance (low, medium, high). No paid AI is used, so the tags are rough.
- **Duplicates and tags:** the same story from several sources or tickers is stored once and tagged with every watchlist company it names. The News feed shows each story's age ("4 min ago").
- **Re-checks:** a new high-importance story about something you hold triggers a position review straight away. One about a watchlist ticker triggers a fresh day-trading scan.
- **News only ever blocks.** It stops an idea when the company reports earnings within 2 trading days, when a Fed decision or major data release is today or tomorrow, or when there was important bad news in the last 48 hours. Good news never creates an idea.
- **Example:** NVDA shows INVEST on Friday, but it reports earnings on Tuesday. The idea is vetoed: "NVDA reports earnings on 2026-11-17, within 2 trading days."

### Market History Agent
- **Job:** find unusual days in each ticker's past and measure what happened next.
- **Data:** the full daily price history.
- **How it decides:** a dip or spike is a one-day move 2.5 times bigger than that stock's normal daily move. It also marks gaps, volume three times normal, and falls of 20% from the one-year high. For each one it records the return 5, 20 and 60 trading days later.
- **Example:** a stock fell 9% in one day. Twenty days later it was up 6%, and it got back above the pre-fall price. The Market history page shows this when you click the dot.
- **What it found:** after a big dip, prices were higher 20 days later about 61% of the time. After any ordinary day the figure was also 61%. A dip on its own is not a reason to buy.

### Pattern Agent
- **Job:** look for repeatable patterns in closed trades.
- **Data:** two separate sources, never mixed: the simulated trades from the backtest, and the real trades you record.
- **How it decides:** it groups trades by ticker, weekday, holding period, market regime and setup. It looks for a pattern in the first 70% of trades and checks it on the last 30%. Only a pattern that is clear in the first part and points the same way in the second "holds up".
- **Example:** in your first 70 trades breakouts averaged +1.5% and pullbacks -0.2%. In the last 30 the gap vanished. Verdict: noise.

### Risk Manager Agent
- **Job:** set the size, stop and target for every idea, and veto any that break a rule.
- **Data:** the active pot's value, cash, what is already invested, the stock's ATR, and the market regime.
- **How it decides:** the stop goes a set number of ATRs below the price, and the target at least twice that distance above. The amount is the smallest of: the amount that risks 1% of the pot, 10% of the pot, and the room left under the 60% invested limit. Sizes are halved in a choppy market. Nothing is allowed in a stressed market.
- **Example:** active pot £11,353. Stock at $200, ATR $4. Stop at 2 ATR: $192, which is 4% below. Risking 1% (£114) would allow £2,838, but the 10% cap is £1,135, so the amount is £1,135. At $1.32 to the pound that buys about 7.49 shares. If the stop is hit you lose about £45.

### Position Review Agent
- **Job:** say hold, trim, add or exit for each open position.
- **When:** once a week, and straight away when important news hits a stock you hold.
- **How it decides, in order:** exit if the stop or target is reached, the trend has turned down, or it has been held longer than the tested period. Trim if it is over the size limit or the news filter raises a warning. Add only if a new setup appears while it is in profit and under its limit. Otherwise hold. Core positions are always "hold".
- **Example:** you hold a stock bought at $100 that is now $93 with a stop at $94. Action: EXIT, "price is at or below your stop-loss".

### Coordinator Agent
- **Job:** combine everything into an exact order for you to place, with a reason.
- **How it decides:** it takes each INVEST from the Quant Agent, asks the News Agent whether to block it, then asks the Risk Manager to size it. What survives becomes a buy idea. Everything that is blocked is recorded as a veto with the reason.
- **Example reason:** "Apple broke above its 55-day high on volume 1.6x normal. It scores 78/100... The amount is set so a stop-out costs about £45, which is 0.4% of the active pot."
- **Alerts:** every idea goes into the alert log and is scored automatically afterwards. It goes to WhatsApp only if it passes the four alert rules (section 4).

### Day Trading Agent (added 19 Nov 2026)
- **Job:** scan the day-trading watchlist every minute while the US market is open, and log every setup it sees.
- **Data:** intraday bars from Yahoo Finance (section 12).
- **How it decides:** the setting chosen by the walk-forward backtest (section 12). Every signal is logged and scored at the close. It becomes a WhatsApp alert only if it passes the alert rules and your day-trading risk rules.
- **Right now:** the backtest found no setting that makes money after costs from a pound balance, so it **tracks only and never alerts**. The tracking still feeds the accuracy report, so you can see whether that holds.

### Retrainer and Accuracy (added 19 Nov 2026)
- **Retrainer:** every 4 trading days it re-tunes the swing and day-trading settings on recent data and switches only if the new version clearly does better. Details in section 13.
- **Accuracy:** every 4 trading days it checks every bot against what actually happened. Details in section 13.

## 3. What the numbers mean

| Number | Plain meaning | Good | Bad |
|---|---|---|---|
| Total return | Growth from start to end, after costs | Above the lazy portfolio | Below it |
| Per year | The same growth as a yearly rate | Above the lazy portfolio | Below it |
| Worst drop (drawdown) | The biggest fall from a peak to a later low | Smaller than -10% | Deeper than -20% |
| Sharpe ratio | Return earned per unit of bumpiness | Above 1 | Below 0.5 |
| Win rate | Share of trades that made money | Depends on win size; 45% is fine if wins are bigger than losses | Low with small wins |
| Average win and loss | Typical size of each | Win at least 1.5 times the loss | Loss bigger than win |
| Expectancy | Average profit per trade after costs | Clearly above zero over 50+ trades | Zero or below |
| R | One R is the amount you risk if the stop is hit. +2R means you made twice your risk | Expectancy above +0.2R | Below 0R |
| Profit factor | Total won divided by total lost | Above 1.5 | Below 1.1 |
| Score | The Quant Agent's 0 to 100 rating | 60 or more | Under 35 |
| RSI | Momentum from 0 to 100 | 40 to 70 in an uptrend | Over 70 is stretched; under 30 is weak |
| MACD | Whether momentum is rising or falling | Rising | Falling |
| ATR | The stock's typical daily move, in dollars | Under 2% of the price is calm | Over 3.5% is jumpy |
| 50-day and 200-day average | The average price over that many days | Price and 50-day above the 200-day | Both below it |
| Volume ratio | Today's volume against the 20-day average | Above 1.2 on a breakout | Below 0.8 |
| Cash % | Share of the account not invested | Always some | 0% leaves no cushion |

Expectancy is unreliable with few trades. The dashboard shows a warning until you have 50 closed trades.

## 4. How to read a buy plan

When the answer is Yes, the Today page shows a green card for each idea. The same card is on the Shortlist. It has five steps.

1. **When to buy.** The day and time to buy (just after the US market opens, normally 14:30 UK time) and the price range. Buy only if the price is inside that range when you look, and only in the first half-hour. Otherwise skip it.
2. **How much.** The amount in dollars and roughly how many shares, plus what you lose if the stop-loss is hit.
3. **What to set on eToro.** The stop-loss and take-profit, given as percentages of the price you pay (for example "4.0% below"), with the approximate share prices at the last close. Set both in the same order.
4. **When to sell.** A small table of the four ways the trade ends:
   - the price falls to the stop-loss: eToro sells it for you;
   - the price rises to the take-profit: eToro sells it for you;
   - neither has happened by the **sell-by date**: you sell it by hand before the US close that day;
   - the Today page says **SELL** for it: you sell it that day.
5. **Record it.** Press **I bought it: record it** and enter the units and price you actually got. Leave the stop-loss and take-profit boxes empty and they are worked out from your price.

Under **Why this idea, and when not to buy** is the reason, built from the real numbers, and the conditions that would make it a "don't buy".

**The "What to do" box** at the top of the Today page lists everything that needs action that day: **BUY** for new ideas, **SELL** for positions that have hit their sell-by date or a sell rule, and **FIX** for a position with no stop-loss. If nothing needs doing, it says so.

**Open positions** on the Today page show each position's stop-loss, take-profit, sell-by date, trading days left, and today's instruction (HOLD, SELL or FIX).

### WhatsApp messages (optional)

If switched on in Settings, the same information is sent to your phone through CallMeBot, a free third-party service that sees the message text:

- **BUY:** the full plan: ticker, price, entry range, amount in pounds and dollars and as a % of the active pot, stop-loss and take-profit, setup type and that setup's backtest win rate, the reason, what would cancel it, and the sell-by date.
- **DAY TRADE BUY:** the same for an intraday setup, plus "sell by" a time before the US close.
- **SELL:** sent the evening before a position's sell-by date, or when a position has crossed its stop or target and may not have been closed.
- **POSITION REVIEW:** a trim, add or exit from the weekly review.
- **KILL SWITCH:** the active pot fell 10% from its peak and ideas have stopped.
- **ACCURACY REPORT:** one line per bot and the overall verdict, every 4 trading days.
- **ALERTS PAUSED:** a setup or bot was switched off because its live accuracy fell well below its backtest.

Every message ends with "Advice only. Place trades yourself." Messages never contain your keys, your balance or any account details.

**The four alert rules (added 19 Nov 2026).** A trade alert is sent only when all four hold:

1. **Confidence** is at or above the threshold the backtest set for that setup. That is the lowest level above which backtest trades made money after costs. For swing ideas, confidence is the Quant score. For day trades, it is the backtest win rate of trades with similar relative volume and gap.
2. **Expectancy after costs** for that setup type was positive in the backtest, in your currency.
3. The **Risk Manager** approved it.
4. **No high-risk event** (Fed, Bank of England, CPI, jobs report) is due in the next 30 minutes.

Ideas that fail a rule still show on the dashboard and in the alert log with the reason ("held back"), and are scored like the rest. **Right now no setup passes rule 2 from a pound balance**, so expect WhatsApp to stay quiet apart from reports and reminders. That is the rule working, not a fault.

**Delivery:** quiet hours 22:00–07:00 UK time. Reports and notices wait until 07:00, and trade alerts are dropped because they would be stale by morning. At most 5 messages a UK day; urgent sell reminders and the kill switch still go after that. The Alerts page shows every message, sent, waiting or dropped.

**Why alerts stopped (fixed 19 Nov 2026):** the WhatsApp switch had been turned off directly in the database after the 16 Nov PG message (no Settings change was logged). Even when on, alerts only came from the once-a-day run, which found no ideas after 16 Nov. Quiet hours and the daily cap had never actually been built. The test message on 19 Nov went through, and the switch is back on.

**Automatic switch-off:** once a setup type has 10 or more scored alerts and its live win rate is clearly below its backtest win rate (a 1-in-20 test), its alerts stop and you get a message. Switch it back on in Settings.

**Setting it up:** send `I allow callmebot to send me messages` on WhatsApp to the number on CallMeBot's "Free API for WhatsApp messages" page; it replies with a key. Put your own WhatsApp number (with country code, for example `+447700900123`) after `CALLMEBOT_PHONE=` and the key after `CALLMEBOT_APIKEY=` in `.env`, restart the dashboard, press **Send a test WhatsApp message** in Settings, then tick the WhatsApp box and save.

## 5. The strategy

The Strategy page explains the whole strategy in one paragraph, then exactly when to buy, when to sell, what to expect, the risk limits, and when not to invest. In short:

- **Buy** only when the market is healthy, the share is in an uptrend and has a fresh entry setup, and the news does not block it. Buy at the next US open, inside the entry zone, for the amount shown.
- **Sell** when the stop-loss or take-profit is hit (automatic), or by hand on the sell-by date, whichever comes first.
- **Expect** fewer than half of trades to win, with wins larger than losses. The edge in the backtest was thin.

### Ask the advisor

The **Ask the advisor** page answers questions in plain English, in two sections:

- **Short-term trades:** should I buy anything today, the best candidates, when to sell what you hold, the stop-loss for a ticker ("What stop-loss for AAPL?"), how risky the market is, upcoming events, how long trades last, and how the strategy has done.
- **Long-term investing:** where to leave your money, how long to invest for, whether to use a stop-loss on long-term funds, what crashes looked like and how long they took to recover, lump sum or monthly, likely growth, costs, and how to split your money.

Type a question or tap one of the suggestions. It is rule-based, not a chatbot: it recognises the topic and fills in a prepared answer with your live numbers and the price history, so it costs nothing to run. If it doesn't recognise a question, it lists what it can answer.

## 6. Settings

| Setting | What it changes | Safe default |
|---|---|---|
| Pause all trading | Stops every new idea at once. Open positions are untouched | Off |
| Core share | How much stays in long-term index ETFs. The rest is the active pot | 85% |
| Real-life pot size | Sizes ideas as if your pot were this amount, so demo trades match what you could really afford | Empty (uses the demo balance) |
| Risk per trade | The most you lose on one trade if the stop is hit, as a share of the active pot | 1% |
| Most in one stock | Cap on any single position | 10% |
| Most invested at once | Cap on the active pot's total invested | 60% |
| Daily loss limit | A one-day loss this big stops new ideas until the next day | 2% |
| Kill switch | A fall this far below the active pot's peak stops ideas until you reset it on the Risk page | 10% |
| Skip earnings within | No new idea this close to an earnings report | 2 trading days |
| News refresh | How often news is fetched while the US market is open (every 15 minutes outside) | 1 minute |
| Currency | "I trade in pounds" charges eToro's 0.75% conversion on every US buy and every sale. "I hold dollars" charges it once | I trade in pounds (your account is in GBP) |
| Watchlist | The tickers analysed each day | The starter list |
| Day-trading watchlist | The tickers scanned every minute in market hours | SPY, QQQ and 8 large US stocks |
| Send WhatsApp messages | Whether alerts, reminders, reviews, the kill switch and the accuracy report go to your phone | On since 19 Nov 2026 |
| Fed decision days | Extra days when new ideas pause. Fed, Bank of England, CPI and jobs dates now load automatically (section 12) | The dates listed |
| Model versions | Every retrained version, the one in use, and a roll-back button | The latest that passed |
| Paused alerts | Setups or bots switched off for poor live accuracy, each with a "Switch back on" button | Nothing paused |
| System status | When the dashboard last ran, and any downtime | — |

**Costs, as modelled (checked 19 Nov 2026).** eToro's fee page lists **0.75%** for converting a UK local-currency (GBP) account to USD. That is charged on each buy and each sale of a US share, so about 1.5% per round trip, plus the market spread (modelled at 0.10% each way). eToro adds no spread fee on real shares. The page says a "$1 or $2" commission "may apply" per open and close depending on country. You see no fee before ordering, so it is modelled at $0, and every backtest also shows a $1 version. Prices are shown in dollars, as eToro shows them; amounts, profit and loss are in pounds. Source: etoro.com/trading/fees/conversion and etoro.com/trading/fees.
| Cash balance | Your cash on eToro, in pounds. Correct it here if it drifts | Your real figure |

Raising any risk limit makes losses bigger. The form refuses values outside a sensible range.

## 7. Keeping it up to date

The dashboard updates itself, but **only while it is running and the computer is awake**.

| What | When |
|---|---|
| Prices and the daily analysis | 16:30 New York time on weekdays (21:30 UK time; 20:30 for a few weeks in March and October/November, when the clocks change on different dates) |
| Day-trading scan, signals and their results | Every minute, 09:30–16:05 New York time (14:30–21:05 UK) |
| News | Every minute while the US market is open, every 15 minutes otherwise |
| Weekly position review | With the first daily analysis each week |
| Intraday bar archive | With the daily analysis (Yahoo only keeps 30–60 days, so the archive grows from 19 Nov 2026) |
| Retraining and the accuracy report | Every 4 trading days, after the daily analysis |
| Economic calendar | Rebuilt weekly |
| Waiting WhatsApp messages | Sent at 07:00 UK, when quiet hours end |

- **Catching up:** if the computer was asleep or the dashboard was closed, missed work runs within a minute of it starting or waking.
- **Holidays:** on a US market holiday there is no new close. It retries every hour, and the page shows a yellow note until the next trading day's prices arrive.
- **Warning banner:** every page checks itself. A yellow or red "Data may be out of date" banner appears if prices fall behind, news stops refreshing, a download fails, or the background updates stop. The Today page has a "Data status" box with the next update time.

**How it keeps running: Windows Task Scheduler** (set up 19 Nov 2026). This was chosen over a Windows service, which needs administrator rights and runs even when you are logged out. The task is called **Trading dashboard** and has three triggers:

- **At log-in:** starts the dashboard without a window.
- **Every 5 minutes:** starts it again if it has stopped (a crash, or you closed it). If it is already running, nothing happens: the task ignores a second start, and `run.py` exits straight away if the dashboard is already serving.
- **14:25 UK, Monday to Friday:** wakes the laptop before the US open. For this to work, Windows must allow wake timers (Control Panel → Power Options → Change plan settings → Change advanced power settings → Sleep → Allow wake timers → Enable), and the laptop must be plugged in, not shut down.

Any gap of more than 3 minutes in the minute-by-minute heartbeat is logged as downtime, with the likely cause (asleep, or not running), on the Settings page under System status. To set the task up again on a new computer, run this once in PowerShell from the `trading-dashboard` folder:

```
powershell -ExecutionPolicy Bypass -File scripts\autostart.ps1
```

Add `-Remove` on the end to undo it. When it runs without a window, messages go to `data\server.log`.

## 8. Your routine

**Each weekday evening (about 5 minutes, after 9:30pm UK time)**
1. Open the Today page and read the **What to do** box.
2. If it says BUY, read that idea's plan, including "why" and "don't buy if".
3. Next day, just after 14:30 UK time, check the price. If it is inside the entry zone, buy on your eToro demo account with the stop-loss and take-profit set in the same order.
4. Press **I bought it: record it** and enter what you actually got.

**Each weekday at some point (1 minute)**
- If the What to do box says SELL for a position, sell it on eToro before the US close and close it on the Trades page.

**When a stop or target is hit on eToro**
- Close the position on the Trades page with the real exit price.

**Each weekday before 14:30 UK (2 minutes, only if you want to day-trade)**
1. Open **Day trading: today's setup**. If it says **Stay-out day**, you are done.
2. Check the **Economic calendar** for release times today (shown in UK time).
3. During the session, act only on a **DAY TRADE BUY** WhatsApp alert, and sell by the time it gives. Record each day trade on **My day trades**.

**Every 4 trading days (5 minutes)**
1. Read the **ACCURACY REPORT** on WhatsApp, or open the Accuracy page.
2. Any red light means that bot's alerts were paused. Read why before switching it back on in Settings.
3. Settings → Model versions: see whether retraining switched versions, and why.

**Each weekend (about 15 minutes)**
1. Today page: read the weekly review beside each open position.
2. Risk page: check how far the active pot is below its peak.
3. Patterns page: check expectancy on your own trades.
4. Compare your account line with the lazy portfolio line on the Today page.
5. Settings → System status: check for long downtime.

**Each January**
- Nothing to add by hand any more: Fed, Bank of England, CPI and jobs dates load automatically. Check the Economic calendar shows the new year.

## 9. A full example, start to finish

1. **News comes in.** At 3pm the News Agent fetches headlines. One says a company you are watching "beats earnings". It is tagged earnings, positive, high importance, and appears on the News feed page.
2. **The market closes.** At 4:30pm New York time the scheduler downloads the day's prices.
3. **The agents analyse.** Market Regime says calm. Quant finds the stock at a new 55-day high on strong volume, score 78: INVEST.
4. **News check.** The earnings report is now in the past and no Fed day is near, so the News Agent does not block it.
5. **Risk Manager checks it.** It sets a stop 2 ATR below the price, a target three times that distance above, and an amount of £1,135, which is 10% of the active pot. Approved.
6. **The plan appears.** The Today page says Yes and shows the idea's buy plan: buy tomorrow after 14:30 UK time between two prices, how much, the stop-loss and take-profit distances, and a sell-by date.
7. **You place the trade.** Next day the stock opens inside the entry zone. You buy it on your eToro demo account and set the stop-loss and take-profit there.
8. **You record it.** Press "I bought it: record it" and enter the units and price you actually got. The stop, target and sell-by date are filled in from your price.
9. **It shows on the dashboard.** The position appears on the Today and Trades pages with its sell-by date and days left, the Risk page shows the new exposure, and the Agent log shows each step above.
10. **It ends.** eToro sells it at the stop or the target, or the Today page says SELL on the sell-by date and you sell it by hand. Either way, close it on the Trades page. The Pattern Agent and the expectancy tracker pick it up.

## 10. Troubleshooting

| Problem | What to do |
|---|---|
| The Today page shows an old date | Settings, then "Run the analysis now". If it fails, read the latest "System" message on the Agent log page. Yahoo Finance is sometimes down for a few hours |
| No analysis on a US holiday | Normal. The market was closed, so there is no new day |
| News stops updating | Settings shows when news last refreshed and how many errors. "HTTP 401" or "403" in the Agent log means the Finnhub key was rejected: get a new key from Finnhub, paste it into `.env`, restart |
| "HTTP 429" in the Agent log | Too many requests. Raise the news refresh setting to 30 minutes |
| The calendar is empty | The FRED or Finnhub key is missing or expired. Run `.venv\Scripts\python -m scripts.check_keys` to see which |
| An API key expired | Put the new key in `.env`, save, restart the dashboard, and run the key check above |
| A banner says the kill switch is on | Read the Risk page. Reset it there only after you have looked at what went wrong |
| WhatsApp messages stopped | Press "Send a test WhatsApp message" in Settings. If it fails, send CallMeBot the opt-in message again for a new key and put it in `.env`. Check the box is ticked and trading is not paused. Then open the Alerts page: "held back" ideas failed an alert rule (normal from a pound balance), and the outbox shows messages dropped by quiet hours or the daily cap |
| The live watchlist is empty in market hours | Yahoo Finance may be slow or down. The Agent log shows "day trading scan failed" with the reason; it retries every minute |
| An accuracy light is red | Open the Accuracy page. That bot's alerts are paused. Switch them back on in Settings only once you understand why |
| A retrain made things worse | Settings → Model versions → "Roll back to the previous version" |
| Long downtime in System status | The laptop slept or was shut down. Check wake timers are allowed (section 7) and that it is plugged in |
| Forgot the dashboard password | Stop the dashboard and run `.venv\Scripts\python -m scripts.set_password` |
| A price or profit looks wrong | Prices are end-of-day closes, not live. Correct your cash figure in Settings if it has drifted from eToro |
| The page will not open | Start the dashboard again with `.venv\Scripts\python run.py` and open http://127.0.0.1:8000. To stop this happening, set up the automatic start in section 7 |
| Red banner: "Automatic updates are not running" | The background schedule stopped. Close the dashboard and start it again. If it keeps happening, read `data\server.log` |
| Yellow banner: a close is missing | Normal on a US market holiday. Otherwise it retries every hour; if it is still missing the next morning, press "Run the analysis now" in Settings |

## 11. Glossary

- **ATR (average true range):** a stock's typical daily move.
- **Backtest:** replaying the rules on past prices to see what would have happened.
- **Breakout:** a price moving above its recent highs.
- **CFD:** a bet on a price without owning the share. Not used here.
- **Core and satellite:** most money in long-term funds (core), a small part for active trades (satellite, called the active pot here).
- **Drawdown:** a fall from a peak to a later low.
- **ETF:** a fund that trades like a share and usually tracks an index.
- **Expectancy:** the average profit per trade.
- **Holdout:** the final year of data, kept hidden and tested once.
- **Lazy portfolio:** buying index ETFs in regular amounts and leaving them.
- **Leverage:** trading with borrowed money. Not used here.
- **Moving average:** the average price over a number of days.
- **Pullback:** a small fall inside a rising trend.
- **R:** the amount risked on a trade. Results are measured in multiples of it.
- **Regime:** the overall state of the market.
- **Sharpe ratio:** return compared with how bumpy the ride was.
- **Slippage:** the difference between the price you expected and the price you got.
- **Spread:** the gap between the buying and selling price.
- **Stop-loss:** an order that sells if the price falls to a set level.
- **Take-profit:** an order that sells if the price rises to a set level.
- **Walk-forward test:** choosing settings on past data, testing them on the following months, then repeating.
- **VWAP:** the day's average traded price, weighted by volume.
- **Opening range:** the high and low of the first minutes after the US open.
- **Relative volume:** volume so far today against the usual volume by the same time of day.
- **Gap:** how far today's opening price is from yesterday's close.
- **Taylor rule:** a formula for where the central bank's rate "should" be, given inflation and the economy.
- **Yield curve:** the gap between long-term and short-term government bond yields.
- **FOMC:** the Federal Reserve committee that sets US interest rates, eight times a year.
- **Monte Carlo test:** re-running the results many times in a random order or mix to see the range of luck.
- **Traffic light:** the accuracy report's verdict per bot (green, amber, red, grey).

## 12. Day trading

**The answer first: day trading did not beat doing nothing after costs.** From your pound balance it lost on every setup, because eToro's 0.75% conversion on each buy and each sale costs more than an intraday move usually makes. The walk-forward test, allowed to sit out, sat out of all 19 test windows. Even from a dollar balance it lost a little. So the Day Trading Agent tracks signals and does not alert. Full numbers are on the **Day-trading backtest** page.

### The pages
- **Today's setup:** "Day-trading day" or "Stay-out day", with the reasons (the backtest result, regime, today's events with UK times, monetary policy).
- **Live watchlist:** price, VWAP, relative volume, gap %, opening range, pre-market high and the current signal for each ticker. It reloads every minute.
- **Intraday charts:** 5-minute prices and VWAP, with the entry, stop and target marked for any signal or alert.
- **Economic calendar:** Fed, Bank of England, CPI, jobs and GDP releases with New York and UK times, and how the market moved on such days since 1993.
- **Day-trading backtest:** every test, in pounds and dollars, against doing nothing.
- **My day trades:** record your own day trades. Shows win rate, expectancy, average hold time, and best and worst hour.

### Your day-trading rules
- Risk at most **0.5%** of the active pot per trade. The position is also capped at 10% of the pot, and that cap usually binds because intraday stops are close.
- At most **3 day trades a day**. Stop for the day after **2 losses** or a **1.5%** loss.
- No entries after 15:30 New York time. **Everything is sold by 15:50**, before the US close.
- No entries from 30 minutes before to 5 minutes after a Fed, Bank of England, CPI or jobs release.
- Real shares only, no leverage, buys only. Shorting on eToro is a CFD, which your rules exclude.

### The data, and its limits (tested 19 Nov 2026)
| Source (free plan) | 1-minute bars | 5-minute bars | Notes |
|---|---|---|---|
| Finnhub | No (paid) | No (paid) | News and live quotes are free (60 calls a minute) |
| Alpha Vantage | No (paid) | No (paid) | Intraday is a "premium endpoint" |
| Yahoo Finance (yfinance) | About 30 days | 60 days | 1-hour bars for 2 years; pre-market from 04:00. Unofficial: can break or slow down |

So the main test uses **1-hour bars over about 2 years** (489 sessions). The 5-minute bars (about 2 months) are only a check, too short to trust. Every day's bars are now archived, so the history grows.

### The formulas, what they mean, and where they come from
| Formula | Calculation | What it tells you | Source |
|---|---|---|---|
| **VWAP** | Σ(typical price × volume) ÷ Σ volume since 09:30, with typical price = (high + low + close) ÷ 3 | The average price paid today. Above it, today's buyers are in profit | Berkowitz, Logue and Noser (1988), "The Total Cost of Transactions on the NYSE", *Journal of Finance* 43(1), which introduced the day's VWAP as a benchmark |
| **Opening range breakout** | The high and low of the first N minutes (5, 15, 30 or 60). Signal: the first close above the range high. Stop at the range low | An early push through the morning range often carries on | Toby Crabel (1990), *Day Trading with Short Term Price Patterns and Opening Range Breakout*; tested on US stocks by Zarattini, Barbon and Aziz (2024), "A Profitable Day Trading Strategy for the U.S. Equity Market", SSRN 4729284 |
| **Intraday ATR** | Wilder's average of the true range, max(high − low, \|high − previous close\|, \|low − previous close\|), over 14 bars | How far the price usually moves in one bar. Used for an "ATR stop" of 2 × ATR | J. Welles Wilder (1978), *New Concepts in Technical Trading Systems* |
| **Relative volume** | Volume so far today ÷ the average volume by the same time of day over the previous 10 sessions | Above 1.5 means unusual interest ("in play") | Zarattini, Barbon and Aziz (2024) above, who rank stocks by it (they use 14 days) |
| **Gap %** | Today's 09:30 open ÷ yesterday's 16:00 close − 1 | A big gap means overnight news | The standard trader's definition; no single academic source |
| **Pre-market high / low** | Highest and lowest price from 04:00 to 09:30 New York time | A level many traders watch | A traders' convention; no academic source |

Monetary policy formulas (Taylor rule, yield curve, Fed funds and CPI trends) are in section 2 under Market Regime. Further sources: Taylor (1993), "Discretion versus policy rules in practice", *Carnegie-Rochester Conference Series on Public Policy* 39; Estrella and Mishkin (1998), "Predicting U.S. Recessions", *Review of Economics and Statistics* 80(1); Bernanke and Kuttner (2005), "What Explains the Stock Market's Reaction to Federal Reserve Policy?", *Journal of Finance* 60(3); Savor and Wilson (2013), "How Much Do Investors Care About Macroeconomic Risk?", *JFQA* 48(2).

### What the tests found
- **Costs decide it.** From pounds, a round trip costs about 1.7% (0.75% conversion each way plus spread). On a typical intraday stop that is **1.3–3 R per trade**: more than the whole planned risk. From dollars it is about 0.15–0.35R.
- **No setup had an edge before costs either.** In dollars the final rules made about +0.06R a trade before costs and −0.09R after.
- **Kept, but only as "less bad":** the ATR stop, relative volume at least 1.5, a gap up of at least 0.5%, and a signal above the pre-market high. Each raised the result per trade in both currencies on 1-hour bars, but every version still lost money.
- **Dropped:** signal above VWAP (no change) and all four macro filters (no help intraday).
- **Event days:** on S&P 500 days since 1993 the daily range was **21% bigger on Fed days** (t = 3.0) and **12% bigger on jobs-report days** (t = 3.1). CPI days were normal (t = 0.9). Fed days also averaged +0.29% against +0.04% (t = 2.3), matching the "announcement premium" in the research. In the intraday test, skipping event days lost slightly less than trading them, but nothing made it profitable.
- **Fed surprises:** on 141 Fed days, a 10 basis-point jump in the 2-year yield went with −0.27% on the S&P 500 (t = −1.1, not significant). That echoes your notebook: rate moves do not reliably predict stock returns.
- **Why the published study made money and this did not:** Zarattini and colleagues traded the 20 most "in play" stocks out of 7,000 each day, most with fresh news, in dollars at a few cents per share. This watchlist is 35 large, efficiently priced stocks, traded through a 0.75% currency fee.
- **Monte Carlo** (resampling whole days): in pounds, a 0% chance of beating doing nothing. In dollars, 12%.

### Held-out data
The last 10 intraday sessions (5–18 Nov 2026) are locked away. They have not been tested yet: that happens once, when the rules are final.

## 13. Learning and accuracy

### Retraining every 4 trading days
- **What:** the swing settings (stop, target, holding period, setups) and the day-trading setting (setup, stop, target, filters), plus each setup's alert numbers. Fixed-rule bots are not retrained, only measured.
- **How:** the newest test window is set aside (60 trading days for swing, 10 sessions for day trading). A challenger is tuned on the window before it and compared with the current version on the test window, which neither has seen. It is switched on only if it is better by more than the day-to-day noise (more than one standard error). Otherwise the current version stays and the reason is logged.
- **Never on the held-out data:** the swing held-out year (14 Nov 2025 – 13 Nov 2026) and the 10 held-out intraday sessions are skipped. New data from 14 Nov 2026 counts as fresh. Swing retraining therefore waits until there are 60 fresh trading days (around February 2027) and logs "kept" until then.
- **Every version is kept** in `data\models\`. Settings → Model versions shows them all, with a roll-back button.

### The accuracy report
Every 4 trading days, after the daily analysis:

| Bot | Checked against what happened |
|---|---|
| News Agent | Did the sentiment's direction match the move 1 and 5 trading days later? (compared with 50%: there is no long news history) |
| Market History Agent | Each unusual day gets the call its history suggests, "buying chance" or "warning". Did the price go that way over 5 days? |
| Quant Agent | Did INVEST beat SPY, and AVOID lag it, over 5 trading days? |
| Pattern Agent | Do the backtest's patterns still point the same way on new trades? |
| Risk Manager | Would the vetoed trades have lost? (compared with how often approved backtest trades lost) |
| Portfolio Advisor | Hold or add right if the price rose over 5 days; trim or exit right if it fell |
| Coordinator + WhatsApp alerts | Win rate, expectancy after costs, average R, per setup type, for every idea sent or held back |
| Day trading | The same, for every live intraday signal |

For each bot: this period, the previous period, since launch (13 Nov 2026), and the backtest figure. Under 30 predictions shows "too few to trust". The light uses the since-launch numbers:

- 🟢 **green:** at or above the backtest.
- 🟠 **amber:** below it.
- 🔴 **red:** clearly below it, with 30+ predictions (a 1-in-20 test). Alerts that bot drives are paused until you switch them back on.
- ⚪ **grey:** too few to trust.

The report appears in three places: the **Accuracy page** (with a chart per bot over time), a short **WhatsApp** message, and the note **Projects\Trading Assistant - Accuracy Reports** in your Obsidian vault, newest first. It also lists what changed since the last report: retraining, settings changes, new features.
