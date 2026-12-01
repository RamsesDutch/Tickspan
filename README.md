# Tickspan

A Python workspace for systematic backtesting and local futures trading. Test strategies on your own historical bars, chart and trade active contracts on an eligible TopstepX account, or practice with the paper simulator. The installed command remains `nqresearch` and the workspace uses your existing local data directory.

## Start the dashboard

On Windows, double-click **Start-Tickspan.cmd** and choose **Trading** for broker order controls or **Charts only** for read-only broker access. The launcher stores its workspace beside the program. See [START-HERE.md](START-HERE.md) for setup and upgrades.

From the extracted project folder in Windows Command Prompt, run the following commands with Python 3.12 installed. The research dashboard and paper simulator work without an installation or broker account.

```cmd
set "PYTHONPATH=src"
py -3.12 -m nqresearch dashboard --open
```

The server listens on [127.0.0.1:8765](http://127.0.0.1:8765). On macOS or Linux, use `PYTHONPATH=src python3 -m nqresearch dashboard --open`. After installing the package, the equivalent command is `nqresearch dashboard --open`.

| Page | What you can do |
| --- | --- |
| **Market** | Watch the selected TopstepX contract, choose a chart interval and display, and manage manual orders. |
| **Journal** | Review realized trades across current and past TopstepX accounts, with a P&L calendar and CSV export. |
| **Research** | Import historical bars for any single instrument, compare strategies, and evaluate a chronological holdout. |
| **Strategies** | Import rules, run backtests, and inspect simulated fills on the daily research chart. |
| **Shadow** | Replay recorded ticks or observe a live TopstepX contract, inspect simulated entries and exits, and optionally review a session with ChatGPT. |
| **Connections & Activity** | Connect to a broker, switch accounts, select a contract, and review recent connection and order activity. |
| **Settings** | Adjust dashboard text size, colors, and the chart background. |

The Research workspace includes a labeled synthetic dataset. Expand **Reference study** to inspect the standard benchmark report, or pass `--research-dir runs/nq` to use an existing completed run there. Navigation within the dashboard keeps the current broker connection open.

Open **Settings** to resize text or choose your dashboard palette. Upload a PNG, JPEG, WebP, or GIF for the chart background, then adjust its visibility and fit. **Fill chart** is the default. Use the **Horizontal** and **Vertical** controls or drag the preview to choose which part of the image to show. **Keep price and time scales clear** limits the image to the plot. The original image stays in the browser and appears in both the main chart and the pop-out. **Restore defaults** returns to 100% text size, the original colors, and the plain chart background. Keep using the same dashboard address and browser to retain these preferences.

### Order placement

Order placement starts **OFF** on every launch and after connecting, switching accounts or contracts, or refreshing the broker connection. In **Market**, turn it on, choose a side and size, and click **Place** to submit a paper market order. On a broker connection, the switch asks for confirmation and explains that orders go straight to the selected account. **Do not show me again** remembers your preference in the browser. The placement switch still starts **OFF**. Strategy Library backtests and trading use separate execution paths.

Choose **Trading** in the launcher, or start the standard dashboard with `--allow-broker-orders`, to permit in-app broker authorization. The order ticket starts at one contract and the launch cap defaults to 15 so all seven chart presets are available. Use `--max-contracts N` to start with a lower cap. With **Order placement** OFF, open **Order ticket → Routing & limits**, set **Maximum contracts** to a whole number from **1 to 15**, then click **Save limit**. This cap applies across the main window and the pop-out for the running dashboard session. The broker applies its own account limits separately.

OFF blocks new orders and price changes to working orders. Previously placed broker orders can still fill. An authorized TopstepX connection supports explicit cancellation and position close while order placement is OFF. **Place** sends one request with a unique ID. The dashboard verifies account and contract, checks exposure with one fresh broker preflight, and journals the send before dispatch. Sends are serialized. Duplicate request IDs cannot dispatch again, and an unverified outcome switches placement OFF until reconciliation.

The ticket shows that your market, limit, or stop order is sending while TopstepX processes the request. The dashboard reuses active TopstepX REST connections and can check independent account and contract data in parallel. The resulting order status comes from broker confirmation.

Several orders and positions can be open together. The dashboard applies **Maximum contracts** to each selected contract's net position and its possible exposure if working orders fill. TopstepX applies its own account limits. Entries with attached exits require a flat selected contract with no working orders. The dashboard also guards against opening another expiry of a product with existing exposure or working orders. Same-contract fills contribute to the broker's net position.

The default broker journal is `~/.nqresearch/orders.jsonl` under your home directory. If the dashboard shows an unresolved request, check the platform's account, order history, working orders, and positions directly. After verifying the outcome there, stop the dashboard and restart it with `--allow-broker-orders --reconciled-order REQUEST_ID`, using the exact ID displayed. This clears the journal entry and starts the dashboard with order placement OFF.

## Trade journal

Connect TopstepX and open **Journal**. The current account syncs recent history on connection and the open Journal refreshes when a broker fill arrives. History sync reconciles missed events, fees, and order linkage. Pick an account and month, then use **Sync history** to fill in older periods or import fills for an archived account that TopstepX still exposes. **All accounts** combines locally imported results. **All history** shows the full imported ledger. The calendar groups exits by UTC date and shows weekly and monthly P&L for the selected scope. The performance chart tracks cumulative realized P&L.

Select a date or filter the ledger by instrument and exit reason. Open a trade to inspect matched entry fills, exit price and time, contract quantity, costs, and the reason recorded for the close. Broker-confirmed reasons use order linkage. When TopstepX does not supply enough evidence, the journal shows **Unknown** and lets you add a reason and notes. Missing entry fills or costs are indicated in the ledger. [ProjectX trade history](https://gateway.docs.projectx.com/docs/api-reference/trade/trade-search/)

Position results combine confirmed partial exits within the selected period. For example, a position with net exits of −$50 and +$50 counts as one breakeven when it is fully closed. The ledger still shows both fills. A fully valued day, week, or month with zero net P&L is also marked **Breakeven**.

The journal saves fills, account history, and notes in `~/.nqresearch/trade-journal.sqlite3`. Use `--journal-db` to choose another location. Synced trades remain visible after disconnecting.

## Research workspace

Open **Research** and click **Run sample backtest** to test a momentum strategy and two benchmarks on synthetic data without a broker connection. **Holdout** shows results for the latest 30% of eligible bars after warmup. Open **Price & fills** to see simulated entries and exits. To compare trading costs, open **Capital, costs and exposure**, change the slippage from one tick to three, and click **Run backtest** again. The sample holdout return changes from 3.334% to 3.286%. **How to run an experiment** is available above the setup form.

Open **Research** and choose **Import data**. Select a GC export, choose the **GC** preset, and review the detected columns in the preview. Import one instrument per dataset. Use a built-in instrument preset or specify the symbol, minimum tick size, value of one full price point per unit, and currency. GC uses a tick size of 0.10 and a USD point value of 100, so one tick is USD 10 per contract. [CME gold contract specifications](https://www.cmegroup.com/markets/metals/precious/gold-futures.contractSpecs.html)

Research accepts CSV, TSV, delimited TXT, and JSON arrays of bar objects. It also reads gzip and ZIP files containing one supported data file. Map a date or timestamp, open, and close. High and low can be mapped together, and volume is optional. For timestamped data, confirm the source timezone and use aggregation if the raw bars are too numerous. Dates for an intraday test are inclusive UTC dates. To use local exchange time, provide timestamps with their offsets or choose the file's source timezone when importing. The Windows package installs timezone data for named zones such as `America/New_York`.

For a continuous futures series, use one symbol for the whole file. If you supply a column of changing contract IDs, also provide the outgoing contract open on each roll. Continuous and adjusted prices are simulated as supplied. Research uses a linear, whole-unit model with positive prices and one currency. The import limit is 128 MiB and 300,000 normalized bars per dataset. Each experiment can score up to 130,000 bars. Aggregate an intraday dataset or narrow the evaluation dates to fit.

Choose a built-in or saved strategy and any comparisons, then set the evaluation dates, holdout, starting capital, commission, slippage, and size limits. Lookback periods refer to bars in the selected dataset. You can change bars per year for annualized statistics. Switch between **Holdout**, **Development**, and **Full sample** to compare equity, drawdown, underlying prices, simulated fills, realized lot statistics, and slippage sensitivity. The chart samples long series for display. Metrics and CSV exports use the full simulation.

Saved Pine and JSON strategies from **Strategies** are available in the picker. Pine imports support the documented subset below. Research uses imported bars and local simulation. Dataset files are saved under `~/.nqresearch/research-data`. Use `--research-data-dir` to change that location.

## Shadow trading and ChatGPT review

Open **Shadow**, describe your strategy in plain English, and click **Draft with ChatGPT**. Include the candle timeframe, long or short entry conditions, and the points where you would exit. Tickspan asks for clarification if the description leaves an essential rule undefined or calls for a signal outside the supported rule set. Review the executable conditions and click **Approve and save**. You can also preview and approve your own rules JSON locally. **Run breakout sample** demonstrates the original breakout on synthetic ticks.

Approved strategies support groups of conditions for long and short entries and exits evaluated on ticks or completed candles. Conditions can use last trade price, completed candle prices, fixed levels, SMA, EMA, RSI, and rolling highs and lows. The simulator uses the saved rules with the separately configured session, contracts, stops, targets, fees, slippage, and loss cap. Approve a revised strategy as a new version so historical runs retain their own rules.

To run your own replay, load ascending CSV or JSONL ticks with `timestamp`, `price`, `bid`, and `ask`. Include an explicit UTC offset in each timestamp and enough earlier candles to warm up the averages. Use the exact dated contract ID and the correct tick size and tick value when comparing with an existing journal account. Replay accepts up to 100,000 ticks and 8 MiB. **Start observation** follows the verified TopstepX instrument selected on the chart until you click **Stop observation**. It works with order placement OFF and while the browser is closed, as long as Tickspan is running. Shadow records simulated fills and sends zero broker orders.

Use the **Decision log** to see why a crossing was skipped. For approved rules, Shadow records the first crossing per side per candle that passes the crossing conditions but fails another comparison or needs missing data. A later crossing in that candle can still qualify. If you begin observing mid-candle, its closing trade can update close-based averages. High and low references require a complete candle.

For TopstepX E-mini Nasdaq-100 (NQ), Shadow keeps verified completed candles across the regular CME maintenance break and weekend closure when the candle times align with the schedule. An active session can wait through the break and resume on a verified trade when the feed stays connected. A tick crossing uses two trades from the reopened market.

A feed interruption or chart instrument change ends the current session. Shadow starts a new session of the same strategy when verified trades and quotes arrive for the selected instrument. It uses that instrument's completed candles, tick size, and tick value. Fixed price levels and settings in ticks use their configured values on the new instrument. The New York daily loss count carries across switches. An open position stays unresolved in its original session. After a Tickspan restart, reconnect TopstepX to resume observation on the selected instrument. If you use **Pause feed** on the chart, select **Start feed** to let Shadow resume. Click **Stop observation** to turn off automatic recovery and unlock the strategy settings.

The **Shadow journal** opens folded to today's simulated closes. The **Instrument** column shows the ticker and expiry for each fill, and fill details include the exact contract ID. Filter the list by instrument to compare results separately. Use **Time zone** to switch Shadow timestamps and journal dates between New York and your browser's local time. Simulation session settings and the daily loss reset use New York time. **Expand journal** opens the performance metrics, equity curve, calendar and filters. **Sessions** opens a specific observation or replay. You can collapse that journal or return to the latest session from its header. **Decision log** shows the rule decisions for the selected session.

To enable strategy drafting and **ChatGPT review**, open **Shadow**, select **Continue with ChatGPT**, and approve ChatGPT plan usage on an eligible account. Sign-in runs on standard Python installations and opens OpenAI's browser consent flow. The local app keeps the OAuth tokens in memory for this run and remembers the registration so you can reconnect later. An alternative is to start Tickspan with `OPENAI_API_KEY` set and explicitly select the OpenAI API option. The API option uses separate OpenAI API billing. [Sign in with ChatGPT](https://developers.openai.com/siwc/token-sharing-open-source)

Choose a session, select **Send data and review**, and opt in to broker-journal comparison if you want it. Review sends a limited summary of recent trade decisions and fills, with the actual account identifiers, trade notes, credentials, and raw feed kept local. Select a dated-contract session to compare matching trades from a chosen local TopstepX journal account. OpenAI usage follows the plan and limits you authorize. Tickspan keeps research, charting, orders, Journal, and local Shadow available without ChatGPT.

Turn **AI recommendations** on in the Market toolbar or in the pop-out, including fullscreen. Both windows share the setting, which starts off. **Take long**, **Take short**, and **Wait** show whether the active approved Shadow strategy has a fresh simulated entry. An entry shows the matched condition. The range detector uses the latest 12 completed bars on the chart timeframe. It checks whether four-bar groups are stepping higher or lower and whether the last six closes have a sustained direction. It shows **Range** when price rotates without a sustained drift, and **Mixed** when the evidence is ambiguous. The high and low refer to the full 12-bar window. Missing intraday bars reset the lookback. The detector is informational and does not gate entries.

The panel updates as Shadow observes, waits for its contract, or reconnects. For an AI review of eligible activity, click **Review Shadow session**. This sends a limited session summary to the connected AI provider. Open **Review details** for the full finding and suggested follow-up. You can request older reviews and broker-journal comparisons from **Shadow**.

Shadow sessions and approved strategies are stored locally in separate databases under `~/.nqresearch`. Use `--shadow-db` to choose their location.

## Broker connections

Open **Connections & Activity**, click **Connect** on your broker, enter the requested details, and click **Check and connect**. The dashboard checks authentication and looks for eligible accounts and supported dated contracts. It picks a single eligible choice automatically. If it finds multiple accounts or contracts, select the ones you intend to use, then click **Check and connect** again. A provider may allow an account-only connection with order placement unavailable until it verifies a supported contract.

On your connected broker card, choose **Switch account**, select an account from the list, and confirm **Switch account**. TopstepX, cTrader, Interactive Brokers, and Tradovate use the existing connection to verify the selected account. On TopstepX the chart keeps its selected expiry. Working broker orders and positions stay with their account. For cTrader orders, use **Edit connection** to confirm the volume units per contract for the new account. IBKR order placement requires the matching account in the Gateway. MetaTrader 5 follows the account in your connected terminal.

Use **Refresh connection** to recheck the active connection and **Edit connection** to change the details. **Disconnect** on the active broker or **Forget** on an inactive broker clears its form settings from the running server. The dashboard keeps credentials entered in the form in local process memory. Re-enter them after restarting the server. Order placement starts **OFF** after checking, connecting, or refreshing. The paper simulator remains available without an account.

For cTrader or MetaTrader 5, install the broker dependencies. These commands run from the project directory in Windows Command Prompt.

```cmd
py -3.12 -m pip install ".[brokers]"
py -3.12 -m nqresearch dashboard --open
```

| Platform | What to enter and what the dashboard checks |
| --- | --- |
| **TopstepX** | Enter your TopstepX login username and API key from **Settings → API** after activating and linking ProjectX API Access. The dashboard lists eligible accounts and active futures, with NQ as the initial choice when available. Choose a **Practice** account to test. For orders, use your personal trading device and select **This is my personal trading device**. ProjectX order access is for eligible simulated accounts. [Topstep API access and restrictions](https://help.topstep.com/en/articles/11187768-topstepx-api-access) · [ProjectX account and contract discovery](https://gateway.docs.projectx.com/docs/getting-started/placing-your-first-order/) |
| **MetaTrader 5** | Install and open the desktop terminal on 64-bit Windows. Use its signed-in account or enter the account login, broker server, and password in the dashboard. If needed, specify the terminal executable path. The dashboard checks the account and lists native NQ instruments available in the terminal. Routing requires a USD exchange-netting account and terminal permission for external Python trading. [MetaTrader 5 terminal initialization](https://www.mql5.com/en/docs/python_metatrader5/mt5initialize_py) |
| **cTrader** | Register a cTrader Open API application and enter its client ID and secret. Register the exact redirect URL shown in the setup form with your approved application, then use **Authorize in cTrader**. If your app cannot use the local redirect URL, paste an account-authorized access token, such as a Playground token for your own demo account. Select the account environment and account returned by Open API. Routing requires trading scope, a netted account, verified native CME NQ metadata, and your broker-confirmed Open API volume for one NQ contract. [cTrader application registration](https://help.ctrader.com/open-api/api-application/) · [Authentication and Playground](https://help.ctrader.com/open-api/account-authentication/) |
| **Interactive Brokers** | Start the Client Portal Gateway and sign in at `https://localhost:5000` in a browser on the same machine. Choose paper or live in the dashboard. The dashboard verifies the Gateway's localhost certificate using system trust or the supplied CA file and lists the matching accounts. Complete sign-in, 2FA, and any broker order confirmation in IBKR. [Client Portal Web API setup](https://www.interactivebrokers.com/docs/web-api/getting-started) |
| **Tradovate** | Choose demo or live and enter a Tradovate-issued API access token, or use your Tradovate-issued API credentials in the form. Provide the application and device details, username, password, CID, and secret required for your API access. The dashboard checks the accounts and dated NQ contracts available to those credentials. Refresh an externally issued token when it expires. Enter an operator ID only if required by your provider. [Tradovate API](https://api.tradovate.com/) · [NinjaTrader API authentication](https://partner.ninjatrader.com/prop/overview/quick-setup/5-minute-quickstart) |

Local tests use the paper simulator and mocked provider responses. An authenticated connection depends on your broker granting API access and exposing compatible account and contract metadata. A Nasdaq-100 CFD can appear at the account level with NQ order routing disabled.

The existing environment-variable configuration remains available for scripted launches. Settings entered in the dashboard take precedence for the current session.

## TopstepX Market workspace

The account strip is visible by default on the main chart and in the pop-out, including fullscreen. Use the eye button to hide or restore it in both windows. **Balance** shows the latest broker-reported balance. **Realized P&L** uses the connected account's journal for the current TopstepX trading session. **Open P&L** estimates gross P&L for the chart's contract from fresh market data.

If the account has a fixed Daily Loss Limit, copy the amount from TopstepX into **Settings → Chart daily loss limit**. Tickspan stores it for the selected account and displays it as a reference. Leave it blank or use **Clear** to hide the DLL row. [TopstepX account data](https://gateway.docs.projectx.com/docs/realtime/)

From the project folder in Windows Command Prompt, install the TopstepX dependency and launch the dashboard on your personal trading device.

```cmd
py -3.12 -m pip install ".[topstepx]"
py -3.12 -m nqresearch dashboard --open --allow-broker-orders
```

If you already installed `.[brokers]`, it includes the same WebSocket client. In **Connections**, link TopstepX, choose a **Practice** account and an active futures expiry, and select **This is my personal trading device** if you intend to submit orders. For a charts-only session, omit `--allow-broker-orders`. ProjectX order routing is available to eligible simulated TopstepX accounts. [Topstep API access and restrictions](https://help.topstep.com/en/articles/11187768-topstepx-api-access)

### Chart futures

Use **Instrument** to search the active TopstepX catalog. For example, type `/M` to see matching products such as `/MNQ`, `/MGC`, and `/MES` when your subscription offers them. Pick the dated contract you want to use. The dashboard reuses the same login, switches the market subscription, and updates the chart and order ticket with the broker's tick size. Switching contracts clears the draft and turns order placement **OFF**. Broker orders already working on another contract can still fill. [ProjectX active contracts](https://gateway.docs.projectx.com/docs/api-reference/market-data/available-contracts/)

Open **Market**, click the feed status beside **Pop out**, then select **Start feed**. The chart loads bars from ProjectX and updates with trades received on the same stream as the live quotes. The subscription stays active when the window is minimized and the chart refreshes when you return. Use **Pause feed** to stop the subscription. TopstepX account events prompt a rate-limited refresh of the account table. Both broker feeds reuse the same API login. [ProjectX historical bars](https://gateway.docs.projectx.com/docs/api-reference/market-data/retrieve-bars/) · [ProjectX real-time data](https://gateway.docs.projectx.com/docs/realtime/)

**Last** displays the latest trade price the dashboard has received for the selected contract. It keeps that value when a quote updates only the bid or ask. While waiting for a first reported trade, the chart can show its most recent broker bar close and label it as historical. [ProjectX quote and trade fields](https://gateway.docs.projectx.com/docs/realtime/)

- Use **Chart type** to choose **Line**, **OHLC bars**, or **Candlesticks**. Open **View** for volume, chart colors, and New York, UTC, or local time.
- Use a pinned interval in the toolbar or open the timeframe dropdown to browse intervals. Recently viewed timeframes can reopen from a local chart cache, while a new timeframe shows the previous chart dimmed and labeled as it loads. For a seven-minute chart, choose **Custom…**, enter **7** and **Minutes**, then click **Apply**.
- When a live candle is forming, its price marker on the right axis shows the time remaining until the bar closes. Use **Latest** to bring it back into view after scrolling through history. The countdown is built into both chart windows.
- Open **View** to enable either moving average and set its length in bars. The default lengths are 8 and 200, using the chart's closing prices.
- Drag left or right through time and up or down through price. Dragging keeps the current zoom and price scale. Use **Auto scale** to fit visible prices again, or **Latest** to return to the newest bars and restore autoscaling. Inspect a bar to see its open, high, low, close, and volume.
- Scroll on the right price axis or hold the left mouse button there and drag up or down to zoom vertically. On the bottom time axis, scroll or hold the left mouse button and drag sideways to zoom the time view. Each axis control leaves the other scale in place.
- Use the drawing rail beside the chart for trend lines, horizontal levels, vertical markers, and rectangles. Use **Erase** or **Undo** to edit drawings. Switch back to **Pointer** to pan or interact with orders. Drawings save in the browser by contract and appear in the pop-out.
- In **Pointer** mode, click or right-click a line to open its controls. Use them to change its style, add a note, or create an alert for the selected level. Drag an unlocked drawing with the left mouse button to move it. Use the toolbar’s delete control or press **Delete** on the selected drawing to remove it.
- Open **Fibonacci** on the drawing rail. For a **Fibonacci retracement**, mark the start and end of the swing. For a **Fibonacci extension**, mark the same two points and then the end of the pullback. The chart draws labeled levels in distinct colors in either direction.
- Select **Ruler** in the drawing rail and drag from A to B to measure signed ticks, percent, and points. Percent is relative to A and ticks use the instrument's minimum price increment. Click **×** on the measurement to remove it. You can also use **Delete**, **Esc**, or the ruler button in the drawing rail.
- The chart uses your browser's local time zone by default. Change it from **View → Time zone**.
- Set **Positive** and **Negative** in Settings to recolor rising and falling chart elements. **View → Colors** can override individual candle, bar, volume, and order colors. Reset those chart overrides to inherit the dashboard colors again.
- Drag the divider between the chart and ticket to resize them, or drag the chart's bottom edge to change its height. Double-click a divider to reset it.
- Click **Pop out** to open a chart window on the same live feed and broker session. Use **Order ticket** to set the order placement switch and SL/TP distances. Right-click the chart to place orders, and use **Orders & positions** to manage them. Use **Fullscreen** to fill the display, then press **Esc** to exit.
- To enter a stop or limit price, type a price in the order ticket or select **Pick order price** from **View** and click a level on the chart.

### Import a live indicator

1. In **Market** or the pop-out, open **Indicators**. Upload a UTF-8 `.pine` file or paste a Pine Script v5 or v6 indicator from TradingView into the editor. It shows syntax colors and line numbers. Click **Load example** to try two EMA overlays.
2. Import the script. Its enabled plots update from the same contract bars and timeframe as the chart. Scripts using `indicator(..., overlay=true)` draw on the price chart. Other scripts, such as an RSI with `hline(30)` and `hline(70)`, get their own pane. [Pine pane and overlay behavior](https://www.tradingview.com/pine-script-docs/faq/visuals/)
3. Use **Indicators** to show, hide, recolor, or remove a saved script. The chart and pop-out share the same indicator library. Source files are stored locally under `~/.nqresearch/indicators`. Use `--indicator-dir` to set another directory.

The importer supports static `input.*()` defaults, price and volume series, numeric and Boolean expressions, line plots, horizontal levels, and selected `ta.*` functions. Fixed series offsets such as `high[1]` and `low[1]` read previous bars. Overlay scripts can use `plotshape()` for breakout markers and `table.new()` with `table.cell()` for supported trend labels and a bar countdown. The countdown uses the dashboard's active interval and local clock. Long averages need enough chart history, so the 200-bar SMA starts after 200 bars are available. Change input defaults in the source before importing. The importer runs a subset of Pine and reports unsupported syntax with a source line. [Pine history references](https://www.tradingview.com/pine-script-docs/language/operators/#history-referencing-operator)

When leaving the dashboard for the TopstepX website or another trading client, pause the feed before switching. The dashboard still needs API access for account and order requests. TopstepX applies its own concurrent-session limits. [TopstepX concurrent session guidance](https://help.topstepx.com/getting-started/concurrent-sessions-limit)

### Trade manually

1. From the main or pop-out chart, open the order ticket and turn on **Order placement**. Choose **Sell** beside the bid or **Buy** beside the ask, then select **Market**, **Limit**, or **Stop** and enter the number of contracts. Limit and stop orders require a tick-aligned price. **Contract economics** shows how the contract's tick value scales with the selected size. [CME futures tick value](https://www.cmegroup.com/education/courses/introduction-to-futures/calculating-futures-contract-profit-or-loss)
2. In **Attached exits**, enter both distances in ticks to attach a stop loss and take profit to a new position. Set the account's bracket mode to **Auto OCO Brackets** in TopstepX. The broker manages those brackets. [ProjectX order and bracket settings](https://gateway.docs.projectx.com/docs/api-reference/order/order-place/)
3. Click **Place** to submit the order. **Orders & positions** shows working orders and open positions under **All contracts**. Choose **Chart contract** for the current instrument or **View chart** to switch to an active contract. Drag a working price line and release to apply the change. Confirm cancellations from the chart or working orders table. Use the position **×** or **Close position** to review a full or partial close. Clear working orders on the contract being closed. [ProjectX open orders](https://gateway.docs.projectx.com/docs/api-reference/order/order-search-open/) · [ProjectX position close](https://gateway.docs.projectx.com/docs/api-reference/positions/close-positions/)

Right-click a chart price to open the action menu. The order submenus always show **1, 2, 3, 4, 5, 10, and 15** contracts. Presets above a custom cap open **Routing & limits** with the selected size filled in. Enter another whole quantity in the ticket. With placement **ON** and available, selecting **Place** in the submenu sends the order using the current SL/TP distances. With placement **OFF**, the menu stages a draft. A stop or limit uses the clicked price. Press **Shift+F10** on the focused chart to open the same menu.

The menu also lets you reset the view, copy a price, lock the vertical cursor, manage chart objects, toggle fill marks, and open chart settings.

### Audio alerts

Upload and preview an `.mp3` in **Settings → Alert sound**. Tickspan saves the clip in the browser and shares it with the pop-out. Choose a file up to 4 MiB and 60 seconds long. An alert plays up to the first 10 seconds.

Click **Alerts** or use the alert control on a selected chart line. Pick a fixed price, a drawn horizontal or trend line, a Fibonacci level, a moving average, or a supported price-overlay line. Choose **Cross above**, **Cross below**, **Candle closes above**, or **Candle closes below**. Select a sound and click **Add alert**. Use **Test sound** to check playback and enable sound in that window when the browser requires it.

Crossing alerts use fresh last trades. Candle-close alerts wait for a completed candle. Moving lines and candle-close alerts use the interval selected when you create them. An alert attached to a drawing follows its line or Fibonacci level as you drag it. Each alert fires once and displays a chart notification. Click **Dismiss** to stop the sound. Keep the chart visible with its live feed running for alerts to evaluate.

The chart’s **Trade** dropdown sets up **Buy stop**, **Sell stop**, **Buy limit**, and **Sell limit** drafts. Enter a price to see a dotted line, then drag its label to adjust the ticket price in the selected contract’s ticks. Drafting works with order placement OFF. Enter bracket distances to see and adjust the estimated stop and target before submission. To send a draft, enable order placement and click **Place** in the ticket. Releasing an eligible working order at a new chart price sends the change to the broker while order placement is ON. Click the **×** beside a draft to clear it locally, or beside a cancellable broker order to review its cancellation. The broker's working-order query includes working stops and limits that have yet to trigger, as well as suspended orders eligible for cancellation. For orders without a chart price, use the **Working orders** table. A broker cancellation always asks for confirmation. [ProjectX Gateway working orders and cancellation](https://api.topstepx.com/swagger/index.html)

With a position open, the chart shows an estimated gross unrealized P&L and its mark price. The default **USD** view totals all contracts. **Points** and **Ticks** show the move per contract. The estimate uses the bid for a long and ask for a short, with the last trade shown as a fallback. Fees and commissions are excluded. [CME futures P&L calculation](https://www.cmegroup.com/education/courses/introduction-to-futures/calculating-futures-contract-profit-or-loss)

SL and TP chart labels show signed estimated USD at their displayed prices when the chart knows the entry, size, and contract tick value. These amounts use the total position or draft size and exclude fees and slippage. [CME futures P&L calculation](https://www.cmegroup.com/education/courses/introduction-to-futures/calculating-futures-contract-profit-or-loss)

Drag an existing working stop or target and release it to send its new price. If the dashboard can match the bracket to the position's opening fill, it labels it **Broker SL** or **Broker TP** and also accepts a drag from the position line. TopstepX's position bracket control attaches broker-managed protection to an open position. Auto OCO attaches it to a new entry. [ProjectX order modification](https://gateway.docs.projectx.com/docs/api-reference/order/order-modify/) · [TopstepX chart brackets](https://help.topstepx.com/components/tradingview-tm-charts/take-profit-and-stop-loss-from-chart)

For an open position without working broker orders on the selected contract, turn on **Order placement**, start the live feed, and drag the position line. Release it at a valid price to arm dashboard-managed protection. Drag an armed dashboard SL or TP to update its price on release. When either level is hit by a live trade, the running dashboard requests a full market close of the verified position. The other trigger is cleared. The chart shows whether protection is armed, suspended, or has attempted a close. Both windows share the same selected contract and dashboard trigger.

Dashboard-managed exit levels set in v1.26 or later are saved beside the broker order journal. Reconnecting to the same verified position displays the levels as inactive. With order placement enabled and a fresh trade feed, use **Restore saved exits** to review and activate them again. TopstepX manages its own working brackets. The chart redraws those from the broker's current order data. [TopstepX position brackets](https://help.topstepx.com/settings/risk-settings/position-brackets)

Dashboard-managed SL/TP depends on the dashboard process, trading authorization, and the selected contract's live TopstepX trade feed. It suspends when you switch contracts. Broker-held stops and targets remain active on their own contracts. A dashboard-triggered market close can fill at a different price from the trigger. [ProjectX position close](https://gateway.docs.projectx.com/docs/api-reference/positions/close-positions/)

The expanded chart and trading controls use TopstepX. The paper simulator and other broker integrations support the market-order workflow. Local tests exercise broker behavior with mocked ProjectX responses. Verify market data and order behavior on a Practice account before relying on the workspace.

## Quick start

Use these commands from the repository directory in Windows Command Prompt with Python 3.12 installed.

```cmd
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install .
.venv\Scripts\python.exe -m nqresearch demo --out runs/demo
start "" "runs\demo\report.html"
```

On macOS or Linux, create the environment with `python3 -m venv .venv` and replace `.venv\Scripts\python.exe` with `.venv/bin/python` in the remaining Python commands. Open `runs/demo/report.html` in your browser.

You can also run the extracted source without installing a package. In Windows Command Prompt, use `set "PYTHONPATH=src"`, then `py -3.12 -m nqresearch demo --out runs/demo`. On macOS or Linux, run `PYTHONPATH=src python3 -m nqresearch demo --out runs/demo`.

The demo generates 2,400 synthetic sessions with seed `42`. Use `--seed` and `--sessions` to change it. Choose a fresh output directory for each run. After installing the package, use `unittest` to run the regression suite.

```cmd
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

| Output | Contents |
| --- | --- |
| `report.html` | Equity, drawdown, strategy and benchmark metrics, holdout and calendar-year results, and cost sensitivity |
| `metrics.csv` | Metrics for the full sample, periods, and slippage scenarios |
| `equity.csv` | Prior-close signal, target position, contracts held, P&L, costs, and equity for each full-sample session |
| `fills.csv` | Executed trades for the full sample, including both legs of held rolls |
| `run.json` | Run settings and input fingerprint |
| `demo_bars.csv` | Generated input data included in demo runs |

## Run on historical data

Use daily bars for each underlying NQ maturity. No market data is bundled. Mark each row with the exchange session date (`YYYY-MM-DD`) and use the same vendor definition of the session open and close throughout. Prices must be positive multiples of `0.25`. Use a specific quarterly contract symbol such as `NQH2025`, `NQM2025`, `NQU2025`, or `NQZ2025`. Two-digit years such as `NQH25` resolve to the matching year closest to the session year. Supply unadjusted executable prices from the underlying contracts.

If you already have a stitched active-contract file, pass it directly to `run`. The base schema is `session,contract,open,close,roll_exit_open`. Include `high` and `low` together to enable full bar and candlestick views. These illustrative rows include both fields.

```csv
session,contract,open,close,roll_exit_open,high,low
2025-03-13,NQH2025,19875.00,19900.00,,19950.00,19800.00
2025-03-14,NQM2025,20025.00,20110.00,19950.00,20150.00,19975.00
```

`roll_exit_open` is the outgoing contract’s raw open on the roll session. Leave it empty on sessions where the active contract stays the same. Use one ascending row per exchange session and include all sessions between the endpoints. For each row, supply both high and low from that contract session or leave both blank. The high must be at least the larger of open and close, and the low must be at most the smaller. Candles and OHLC bars require a complete set of daily ranges. Coverage of exchange sessions and the source of the roll schedule are the data provider’s or researcher’s responsibility.

Alternatively, create the active file from a multi-contract price export (`session,contract,open,close`, with optional `high` and `low`) and a separate schedule (`session,contract`). The schedule needs one ascending row per scored or warmup session, and each contract selection needs to be knowable before that session’s open. Both outgoing and incoming price rows must be available on a roll session. `prepare` carries the incoming contract’s high and low into the active file when supplied.

```cmd
.venv\Scripts\python.exe -m nqresearch prepare --contracts data/contracts.csv --schedule data/roll_schedule.csv --out data/nq_daily.csv
.venv\Scripts\python.exe -m nqresearch run --input data/nq_daily.csv --out runs/nq
```

The default starting equity is $1,000,000. Commission is $2.50 per contract per side and slippage is one tick per side. Allocation uses a 15% annual volatility target, a 20-session trailing estimator, and a 5% volatility floor. Gross notional is capped at twice marked equity with an absolute cap of 10 contracts. This example changes the cost settings. Preserve the resulting `run.json` with the metrics.

```cmd
.venv\Scripts\python.exe -m nqresearch run --input data/nq_daily.csv --out runs/nq-costs --commission 3.00 --slippage-ticks 2 --stress-ticks 0 2 4
```

## Strategies

| Strategy | Signal known at the session close | Sizing |
| --- | --- | --- |
| `tsmom` | Average the signs of the 63-, 126-, and 252-session linked price changes | Scale the volatility budget by the magnitude of the signal |
| `donchian` | Enter on a break of the prior 100-session closing range. Exit on an opposing break of the prior 50-session range. An opposite entry signal can reverse the position. | Volatility target |
| `vol-long` | Continuous long signal | Same volatility target as the trend strategies |
| `long-one` | Continuous long signal | One NQ contract, subject to the same hard limits |

The long-only volatility target isolates some of the effect of sizing from the effect of choosing long, short, or flat. The one-contract baseline shows the trade-off against simple NQ exposure under the same roll and cost assumptions.

### Strategy Library

1. Open **Strategies** in the local dashboard. Use **Download example JSON** for [ema-trend.json](src/nqresearch/examples/ema-trend.json), choose the file, and click **Import strategy**. The example goes long when the 20-session EMA is above the 100-session EMA and short when it is below.
2. Select **20/100 EMA trend** and click **Run backtest** to compare it with the volatility-targeted long and one-contract long baselines. The full-sample equity chart marks where the holdout begins. Hover over the chart or use its arrow keys to inspect a session. Use **Development** and **Holdout** to review separately initialized metrics. **Slippage sensitivity** shows full-sample results at zero, one, two and four ticks per side.
3. Use **Download strategy JSON** to share the definition or commit it to GitHub. The dashboard saves imported definitions locally under `~/.nqresearch/strategies`. Give changed rules a new `id` to preserve the earlier definition.

The Library identifies the seeded synthetic demo and user-supplied historical data in its results. To evaluate historical data, pass an active-contract CSV when launching the dashboard. The `--research-dir` flag separately selects any precomputed charts you want to view.

```cmd
set "PYTHONPATH=src"
py -3.12 -m nqresearch dashboard --open --strategy-data data/nq_daily.csv
```

After a backtest, **Historical NQ price** shows every loaded daily session, including the warmup. The chart plots each active contract’s raw prices and marks contract rolls, the start of evaluation, and the holdout boundary. Choose **Line (close)** or **Open/close** for any input. With complete daily ranges, choose **OHLC bars** or **Candlesticks**.

Use **3M**, **1Y**, or **All** to select a date range. Zoom with **+** or **−**, pan by dragging or using **Earlier** and **Later**, and use **Reset view** to reset the chart range. Hover over a session or use the arrow keys on the focused chart to inspect its prices. Toggle **Show simulated fills** to see the selected strategy’s executions. Inspect a roll session to see fills from both contracts when both legs execute.

From the installed CLI, include one strategy alongside all four built-in presets to export the usual report and audit files, including development and holdout metrics.

```cmd
.venv\Scripts\python.exe -m nqresearch run --input data/nq_daily.csv --out runs/nq-ema --strategy-file src/nqresearch/examples/ema-trend.json
```

The longest warmup among the selected strategies and the volatility estimator sets the first eligible session. The first eligible session can differ between the three-strategy Library comparison and the CLI comparison with all four presets. When sharing results, include the strategy definition and the run settings and data fingerprint from the report.

#### Import a TradingView Pine strategy

1. Open the strategy in TradingView’s **Pine Editor** and copy the entire source, including `//@version=5` or `//@version=6`. The dashboard’s **Download example Pine Script** link gives you [ema-cross.pine](src/nqresearch/examples/ema-cross.pine), a one-contract example that enters and reverses on EMA crossovers.
2. In the dashboard’s **Strategies** section, set **Definition format** to **TradingView Pine Script**. Paste the source or choose the saved `.pine` file, then click **Import strategy**. The source limit is 16 KiB. If the importer encounters unsupported syntax, it reports the relevant line so you can revise the script and re-import it.
3. Click **Run backtest** with the imported strategy selected. Use **Download original Pine Script** or **Download strategy JSON** to share the source or the normalized definition. Give a modified script a new `strategy()` title to save it as another version.

The importer supports a subset of Pine Script v5 and v6 for close-based strategies. It accepts simple variables, `input.int`, `input.float`, and `input.bool` with static defaults, comparisons and crossovers, and conditional market actions using `strategy.entry`, `strategy.close`, or `strategy.close_all`. Entries share one fixed whole-contract quantity and use one ID per direction. Use `if`/`else` when opposing actions could fire together. The supported indicator functions `ta.sma`, `ta.ema`, `ta.roc`, `ta.highest`, and `ta.lowest` use `close` or an alias of `close` as their source. If you adjusted an input in TradingView, set the same default in the source before importing.

A crossover entry changes the simulated position at the next daily open and keeps that direction until a supported reversal or close condition fires. Standalone display calls such as `plot` are skipped.

Testing uses daily NQ data, the configured contract rolls and costs, and the local engine’s fills. TradingView’s Strategy Tester uses its own chart data and broker emulator, so its figures can differ. Intraday time filters, external symbols or timeframes, limit and stop orders, and Pine’s runtime settings for intrabar fills are outside the importer’s scope. [TradingView Pine Editor](https://www.tradingview.com/pine-script-docs/primer/first-steps/) · [TradingView strategy execution model](https://www.tradingview.com/pine-script-docs/concepts/strategies/)

To use the same example from the CLI, pass its `.pine` path to `--strategy-file`.

```cmd
.venv\Scripts\python.exe -m nqresearch run --input data/nq_daily.csv --out runs/nq-pine --strategy-file src/nqresearch/examples/ema-cross.pine
```

#### JSON strategy format

| Field or expression | Supported values |
| --- | --- |
| `version`, `id`, `label` | `version` is `1`. Use a lowercase `id` such as `ema-trend`, up to 48 characters and starting with a letter. `label` is the display name and can be up to 80 printable characters. |
| `long`, `short` | `long` is required. `short` is optional. A match on one side selects that direction. A simultaneous match selects flat. |
| `position_mode` | Optional. The default `target` mode selects flat when neither entry matches. `hold` keeps the current direction between matching entry, reversal, and exit conditions. Pine imports use `hold`. |
| `exit_long`, `exit_short` | Optional conditions available in `hold` mode. When neither entry rule matches, the appropriate exit closes that side. |
| `fixed_contracts` | Optional whole-contract target from 1 to 100. An omitted value uses the engine’s volatility target. Both use the execution caps. |
| Comparisons | `{"op":"gt","left":VALUE,"right":VALUE}`. Operations are `gt`, `gte`, `lt`, `lte`, `eq`, `cross_above`, and `cross_below`. |
| Boolean conditions | `true`, `false`, `{"all":[CONDITIONS]}`, `{"any":[CONDITIONS]}`, or `{"not":CONDITION}`. |
| Values | A finite number, `{"indicator":"close"}`, or an indicator with an integer `window` from 1 to 1,000 sessions. The supported windowed indicators are listed below. |

| Indicator | Calculation on roll-linked closes |
| --- | --- |
| `sma`, `ema`, `ema_pine` | Moving averages through the current close. `ema` starts at the first window’s simple average. `ema_pine` starts at the first available close. |
| `roc`, `roc_percent` | Return over the lookback. `roc` expresses 5% as `0.05`. `roc_percent` expresses 5% as `5`. |
| `highest`, `lowest` | Extremes over the preceding window, ending at the prior close. |
| `highest_inclusive`, `lowest_inclusive` | Extremes over a window ending at the current close. |

`all` and `any` each take a nonempty array of conditions. Definitions are UTF-8 JSON files up to 16 KiB, with at most 12 levels of nested conditions, 128 condition and operand nodes in total, and 32 distinct indicator settings.

Conditions are evaluated at each completed session close. A crossover is true on the crossing session only. The JSON EMA example uses `gt` and `lt` to maintain its target while the trend condition holds. The `Strategy` API in `nqresearch.strategy` supplies signals. `nqresearch.engine.simulate` manages next-open execution, limits, rolls, costs and marked equity using those signals. The broker panel uses its own manual placement workflow.

Synthetic results exercise the workflow. To assess a historical edge, use dated NQ bars and retain a fresh sample for changes made after inspecting the 30% chronological holdout.

### Research basis

- Moskowitz, Ooi, and Pedersen documented time-series momentum across 58 liquid futures and forward instruments. Hurst, Ooi, and Pedersen studied a diversified trend-following portfolio over a much longer sample. These papers motivate testing trend rules. Their results do not establish the performance of these specific settings on NQ. [Time Series Momentum (2012)](https://doi.org/10.1016/j.jfineco.2011.11.003) · [A Century of Evidence on Trend-Following Investing (2017)](https://www.aqr.com/insights/research/journal-article/a-century-of-evidence-on-trend-following-investing)
- Brock, Lakonishok, and LeBaron studied trading-range breakout rules on the Dow Jones index. The 100-session entry, 50-session exit, and three momentum lookbacks in this repository are fixed project choices. Selecting rules or settings after viewing the holdout introduces data-snooping bias. [Simple Technical Trading Rules and the Stochastic Properties of Stock Returns (1992)](https://doi.org/10.1111/j.1540-6261.1992.tb04681.x) · [Data-Snooping, Technical Trading Rule Performance, and the Bootstrap (1999)](https://doi.org/10.1111/0022-1082.00163)

## Backtest mechanics

1. Update each signal from session closes available at that point. For strategies with a volatility target, estimate annualized volatility from trailing linked session returns using 252 sessions per year. Express the volatility budget as a dollar amount using prior-close equity. Divide by the estimated annualized dollar volatility per contract and round down, subject to the exposure caps.
2. Check hard exposure limits again at the following session open using equity marked at that open. Execute the position change at that open. Slippage moves the fill against the order side. Commission is charged per contract per fill. NQ is valued at $20 per index point with a 0.25-point minimum tick ($5 per contract). [CME contract specifications](https://www.cmegroup.com/markets/equities/nasdaq/e-mini-nasdaq-100.contractSpecs.html)
3. On a roll, carry the old position from its prior close to its current open. Close it at the old contract’s open and trade the new position at the new contract’s open. Both executed legs incur costs. The signal series compounds the old close-to-open return and the new open-to-close return. This keeps the price gap between different contracts out of the signal and P&L.
4. Mark the held position at the session close. The final equity includes unrealized P&L on any open contracts. Use the equity and fill CSVs to audit positions and executions.

The simulation uses one session open and close per date and assumes those opens are executable under the configured costs. Nonpositive equity forces liquidation at the first available modeled open and disables further entries. Collateral interest, exchange or broker margin, intraday drawdown limits, market impact, and order routing are outside the simulation’s scope.

## Evaluation

All strategies start on the same date after the common warmup. The default uses the first 253 session closes to initialize signals and requires at least 255 daily bars so the development and holdout each have an eligible session. The full sample, chronological development and holdout periods, and individual calendar-year periods share the fixed signal parameters. The last 30% of eligible sessions, rounded up, form the default holdout. Each scored period starts with a fresh flat account at the configured starting equity and uses prior-session data to initialize its signals. Calendar-year samples may be partial at either endpoint. Performance changes reflect both the market path and discrete NQ position sizes.

The cost sensitivity analysis repeats the full eligible sample at different per-fill slippage assumptions with commission held constant. Sharpe uses daily account returns, a zero risk-free rate, and 252 sessions per year. Drawdown uses net equity and includes the starting equity in the previous high-water mark. Annualized results from short segments can be volatile.

Synthetic data exercises the pipeline and its accounting assertions. Market performance requires a separately sourced, consistently timestamped, unadjusted NQ contract history and a roll schedule known before the fill. The chronological holdout is a historical comparison. Repeatedly changing rules after looking at it makes it part of development.

## Publish on GitHub

Create an empty GitHub repository, then run these commands from the extracted project directory. Substitute your GitHub username and repository name in the remote URL. The included workflow installs the package, runs the tests, and runs a demo on Windows and Ubuntu. Keep your vendor data in the ignored `data/` directory and research output in `runs/`.

```cmd
git init -b main
git add .
git commit -m "Initial release of Tickspan"
git remote add origin https://github.com/YOUR-USERNAME/tickspan.git
git push -u origin main
```

## License

[MIT](LICENSE)
