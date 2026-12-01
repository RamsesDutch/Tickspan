# Start Tickspan

1. Install 64-bit Python 3.12 with the Python launcher if needed.
2. Extract the ZIP into a folder you can write to and double-click **Start-Tickspan.cmd**. The first launch installs dependencies and requires internet access.
3. Choose **T for Trading** to make the broker order switch available. Choose **C for Charts only** to use broker charts, Shadow, and the local paper simulator. Both modes use the same workspace.
4. Keep the terminal open while using Tickspan at [127.0.0.1:8766](http://127.0.0.1:8766). Press `Ctrl+C` in the terminal to stop it.

On macOS or Linux, run `python3 start_tickspan.py` from the extracted folder. The launcher keeps journals, strategies, and imports under `data/` beside it. To update a launcher workspace in a new folder, copy your existing `data/` directory into the new folder before launching. If you use the standard dashboard and its default local data, follow the [standard dashboard instructions](README.md#start-the-dashboard).

## Try it without a broker

Use **Research → Run sample backtest** for a synthetic example. Open **Shadow → Run breakout sample** to try the simulator and its journal. On **Market**, the local paper simulator lets you try the market order workflow.

## Connect your broker

Open **Connections & Activity** to connect your own account. In Trading mode, **Order placement** starts OFF. For TopstepX, confirm **This is my personal trading device** during setup. Turn on **Order placement** when the account and contract are ready. The main README covers broker setup and eligibility.

To change accounts on a connected TopstepX, cTrader, Interactive Brokers, or Tradovate card, choose **Switch account** and select another account. Tickspan uses the existing broker connection and turns order placement OFF when you switch.

For an explicit startup command, pass `--allow-broker-orders` to the launcher. For the optional MetaTrader 5 connector on Windows, add `--metatrader`. Share the original ZIP if you pass Tickspan along.
