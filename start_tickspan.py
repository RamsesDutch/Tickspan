"""Install and launch Tickspan in its own local profile."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
import venv


ROOT = Path(__file__).resolve().parent
VERSION = "1.39.0"
DEPENDENCY_CHECK = """\
from importlib.metadata import version
import sys

if version('nq-quant-research') != sys.argv[1]:
    raise SystemExit(1)
for dependency in sys.argv[2:]:
    version(dependency)
"""


def choose_trading_mode():
    print("\n[T] Trading — broker order controls available. Order placement starts OFF.")
    print("[C] Charts only — view broker accounts and use the local paper simulator.")
    while True:
        choice = input("Start Tickspan [T/C, Enter for charts only]: ").strip().lower()
        if choice in {"t", "trading"}:
            return True
        if choice in {"", "c", "charts only"}:
            return False
        print("Enter T for Trading or C for Charts only.")


def prepare_python(*, metatrader):
    environment = ROOT / ".venv"
    windows = os.name == "nt"
    python = environment / ("Scripts/python.exe" if windows else "bin/python")
    if not python.is_file():
        print("Creating the Tickspan environment…", flush=True)
        venv.EnvBuilder(with_pip=True).create(environment)

    required = ["websocket-client"]
    if windows:
        required.append("tzdata")
    if metatrader:
        required.append("MetaTrader5")
    check = subprocess.run([python, "-I", "-c", DEPENDENCY_CHECK, VERSION, *required],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    if check.returncode:
        extra = "brokers" if metatrader else "topstepx"
        print("Installing Tickspan and its dependencies. This requires internet access.", flush=True)
        subprocess.run([python, "-I", "-m", "pip", "--disable-pip-version-check", "install", f".[{extra}]"],
                       cwd=ROOT, check=True)
    return python


def dashboard_command(python, args):
    data = ROOT / "data"
    command = [python, "-I", "-m", "nqresearch", "dashboard", "--port", str(args.port),
               "--research-data-dir", data / "research-data", "--strategy-dir", data / "strategies",
               "--indicator-dir", data / "indicators", "--order-journal", data / "orders.jsonl",
               "--journal-db", data / "trade-journal.sqlite3", "--shadow-db", data / "shadow.sqlite3"]
    if not args.no_open:
        command.append("--open")
    if args.allow_broker_orders:
        command.append("--allow-broker-orders")
    return command


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8766, help="Local dashboard port (default 8766)")
    parser.add_argument("--no-open", action="store_true", help="Start without opening a browser")
    parser.add_argument("--metatrader", action="store_true", help="Install the optional MetaTrader 5 package")
    parser.add_argument("--allow-broker-orders", action="store_true", help="Open in Trading mode with order placement OFF")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("Choose a dashboard port between 0 and 65535.")
    if args.metatrader and os.name != "nt":
        parser.error("The MetaTrader 5 terminal integration requires Windows.")
    if sys.version_info < (3, 11):
        parser.error("Install Python 3.12 to start Tickspan.")

    try:
        if not argv and sys.stdin.isatty():
            args.allow_broker_orders = choose_trading_mode()
        python = prepare_python(metatrader=args.metatrader)
        environment = {key: value for key, value in os.environ.items()
                       if not key.upper().startswith("NQ_") and key.upper() != "OPENAI_API_KEY"}
        return subprocess.call(dashboard_command(python, args), cwd=ROOT, env=environment)
    except subprocess.CalledProcessError:
        print("Tickspan could not install its dependencies. Check your internet connection and run the launcher again.",
              file=sys.stderr)
    except OSError as error:
        print(f"Tickspan could not start. {error}", file=sys.stderr)
    except (EOFError, KeyboardInterrupt):
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
