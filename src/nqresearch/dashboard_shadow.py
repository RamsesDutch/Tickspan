"""Coordinate local shadow trading and expressly requested journal review."""

from collections import OrderedDict
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
from re import fullmatch
from sqlite3 import Error as LedgerError
from threading import Event, Lock, Thread

from .platforms.base import PlatformError
from .platforms.topstepx import is_tick_price
from .shadow import ShadowEngine
from .shadow_ai import DEFAULT_MODEL, ShadowAIError, draft_strategy, list_models, prepare_review, review_brief, review_session
from .shadow_auth import ChatGPTAuth
from .shadow_strategies import EXAMPLE_STRATEGY, ShadowStrategies, preview_strategy


SHADOW_RECOVERY_POLL = .5
SHADOW_RECOVERY_DELAY = 2
SHADOW_RECOVERY_MAX_DELAY = 30


def _utc(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("Select a shadow session with a recorded market window.")
    return value.astimezone(timezone.utc)


class DashboardShadow:
    def __init__(self, controller, market, journal, *, ledger: Path | None = None, registration: Path | None = None):
        self._controller = controller
        self._market = market
        self._journal = journal
        self._ledger = ledger
        self._engine = None
        self._registration = registration
        self._auth = None
        self._api_active = False
        self._strategies = None
        self._operations = Lock()
        self._reviewing = Lock()
        self._data_lock = Lock()
        self._lease = None
        self._observation_source = None
        self._watch_worker = None
        self._watch_stop = Event()
        self._models = []
        self._model_owner = None
        self._review = None
        self._review_is_automatic = False
        self._market_reviews = OrderedDict()
        self._market_review_activations = OrderedDict()
        self._closed = False

    @property
    def auth(self):
        with self._data_lock:
            if self._closed:
                raise ValueError("The dashboard is shutting down.")
            if self._auth is None:
                self._auth = ChatGPTAuth(self._registration)
            return self._auth

    def _get_engine(self):
        with self._data_lock:
            if self._closed:
                raise ValueError("The dashboard is shutting down.")
            if self._engine is None:
                self._engine = ShadowEngine(self._ledger)
            return self._engine

    def _get_strategies(self):
        with self._data_lock:
            if self._closed:
                raise ValueError("The dashboard is shutting down.")
            if self._strategies is None:
                path = self._ledger.with_suffix(".strategies.sqlite3") if self._ledger else None
                self._strategies = ShadowStrategies(path)
            return self._strategies

    def _current_account(self):
        source = self._controller.journal_source()
        return source[2] if source else None

    @staticmethod
    def _owner(auth):
        return (auth.get("identity") or {}).get("registration") if auth["status"] == "connected" else None

    @staticmethod
    def _api_key():
        token = os.environ.get("OPENAI_API_KEY", "").strip()
        return token if 12 <= len(token) <= 4096 and all(33 <= ord(char) <= 126 for char in token) else None

    def _auth_state(self):
        available = self._api_key() is not None
        status = {**self.auth.status(), "provider": "chatgpt", "api_key_available": available}
        with self._data_lock:
            active = self._api_active
        if active and available:
            status.update(provider="api", status="connected", message="Using your OpenAI API account.",
                          identity={"registration": "local-openai-api", "name": "OpenAI API account"})
        return status

    def state(self, session_id=None):
        engine = self._get_engine()
        session = engine.snapshot(session_id)
        source = self._controller.market_source()
        auth = self._auth_state()
        owner = self._owner(auth)
        with self._data_lock:
            models = self._models if owner and owner == self._model_owner else []
            report = self._review
            review = report[2] if report and report[:2] == (owner, session.get("session_id")) else None
        strategies = self._get_strategies().list()
        if session.get("strategy") is not None:
            approved = next((item for item in strategies if item["rule"] == session["strategy"]), None)
            if approved is not None:
                session["strategy_id"] = approved["id"]
        return {
            "session": session,
            "observation": self._observation(engine, source),
            "auth": auth,
            "connection": {"available": ShadowEngine.accepts_source(source),
                           "contract": source.contract if source else None,
                           "symbol": (source.instrument_name or source.symbol) if source else None},
            "journal_accounts": self._journal.comparison_accounts(self._current_account()),
            "models": models,
            "review": review,
            "strategies": strategies,
            "strategy_example": EXAMPLE_STRATEGY,
        }

    def market_highlight(self, *, panel=False, interval=None):
        """Serve the optional market sidebar without loading journal history."""
        with self._data_lock:
            engine = self._engine
        if engine is None and not panel:
            return {}
        source = self._controller.market_source()
        if source is None:
            if not panel:
                return {}
            status = self._observation(engine, source)
            return {"panel_status": "disconnected", "can_review": False, "shadow_status": status["status"],
                    "shadow_message": status["message"]}
        owner = self._owner(self._auth_state())
        if not owner and not panel:
            return {}
        if owner and engine is None:
            engine = self._get_engine()
        candidate = engine.market_review_candidate(source.contract) if panel and owner else None
        data = self._market_data(source, owner, engine, panel=panel, candidate=candidate)
        if interval is not None:
            data["range"] = self._market.market_range(source, interval)
        return data

    def _market_data(self, source, owner, engine, *, panel=False, candidate=None):
        with self._data_lock:
            report = self._review
            manual = not self._review_is_automatic
            reviewed = self._market_reviews.get((owner, candidate)) if candidate else None
        setup = engine.market_setup(source.contract, source.revision) if engine else None
        highlight = reviewed
        if highlight is None and (not panel or manual) and report and report[0] == owner:
            if report[3]["contract"] == source.contract:
                highlight = report[3]
        result = {"contract": source.contract, "revision": source.revision, "tick_size": source.tick_size,
                  "setup": setup, "review": highlight, "observing": bool(engine and engine.observing())}
        if panel:
            ready = bool(candidate and not reviewed)
            status = "sign_in" if not owner else "ready" if highlight or ready else "waiting"
            observation = self._observation(engine, source)
            result.update(panel_status=status, can_review=ready, shadow_status=observation["status"],
                          shadow_message=observation["message"])
        return result

    def market_review(self, data):
        activation = data.get("activation_id")
        if data.get("consent") is not True:
            raise ValueError("Confirm sharing a Shadow session summary with OpenAI.")
        if not isinstance(activation, str) or not fullmatch(r"[0-9a-f]{32}", activation):
            raise ValueError("Request a new AI review.")
        source = self._controller.market_source()
        if (source is None or data.get("contract") != source.contract or type(data.get("revision")) is not int
                or data["revision"] != source.revision):
            raise ValueError("The chart contract changed. Try AI recommendations on the current chart.")
        owner = self._owner(self._auth_state())
        if not owner:
            return self.market_highlight(panel=True)
        engine = self._get_engine()
        session_id = engine.market_review_candidate(source.contract)
        result = self._market_data(source, owner, engine, panel=True, candidate=session_id)
        if not result["can_review"]:
            return result
        key = (owner, activation)
        with self._data_lock:
            used = key in self._market_review_activations
        if used:
            return {**result, "panel_status": "used", "can_review": False}
        if not self._reviewing.acquire(blocking=False):
            raise ValueError("Another OpenAI request is running. Try again when it finishes.")
        try:
            # A second window may have completed this activation while this request selected a session.
            session_id = engine.market_review_candidate(source.contract)
            result = self._market_data(source, owner, engine, panel=True, candidate=session_id)
            if not result["can_review"]:
                return result
            with self._data_lock:
                if key in self._market_review_activations:
                    return {**result, "panel_status": "used", "can_review": False}
            session = engine.snapshot(session_id)
            current_owner, token, provider = self._active_owner()
            if owner != current_owner or self._controller.market_source() != source:
                raise ValueError("The OpenAI account or chart contract changed. Request a review for the current contract.")
            with self._data_lock:
                self._market_review_activations[key] = None
                if len(self._market_review_activations) > 256:
                    self._market_review_activations.popitem(last=False)
            self._generate_review(session, owner, token, provider, expected_source=source)
            return self.market_highlight(panel=True)
        finally:
            self._reviewing.release()

    def _release(self):
        if self._lease is not None:
            self._market.release_shadow(self._lease)
            self._lease = None
        self._observation_source = None

    def _observation(self, engine, source):
        intent = engine.observation_intent() if engine is not None else None
        if intent is None:
            return {"id": None, "status": "stopped", "message": "Start observation in Shadow.", "contract": None}
        status = engine.observation_status()
        verified = ShadowEngine.accepts_source(source)
        contract = source.contract if verified else intent["contract"]
        current = verified and (status.get("contract"), status.get("revision")) == (contract, source.revision)
        if status.get("pause_reason") == "persist_failed":
            mode, message = "paused", status["message"]
        elif not verified:
            mode, message = "waiting", "Connect a verified TopstepX instrument to resume Shadow."
        elif self._market.shadow_paused(source):
            mode, message = "waiting", "Start the market feed to resume observation."
        elif contract != intent["contract"]:
            name = source.instrument_name or source.symbol or contract
            mode, message = "switching", f"Waiting for verified trades on {name}."
        elif current and status.get("market_reopens_at"):
            mode, message = "waiting", "Observation resumes at the scheduled reopen."
        elif current and status.get("book_waiting"):
            mode, message = "reconnecting", "Waiting for a fresh bid and ask."
        elif current and status["active"] and status["received"]:
            mode, message = "live", "No fresh Shadow setup."
        else:
            mode, message = "reconnecting", "Waiting for verified trades. Shadow resumes automatically."
        return {"id": intent["observation_id"], "status": mode, "message": message, "contract": contract}

    def _warmup_bars(self, source, minutes):
        history = self._market.bars(f"{minutes}m")
        if (history.get("contract"), history.get("revision")) != (source.contract, source.revision):
            return ()
        return history.get("bars") or ()

    def _watch(self, engine):
        if self._watch_worker is None:
            worker = Thread(target=self._watch_observation, args=(engine,), name="shadow-observation", daemon=True)
            self._watch_worker = worker
            worker.start()

    def restore_observation(self):
        if self._ledger is None or not self._ledger.is_file():
            return
        try:
            engine = self._get_engine()
            if engine.observation_intent() is not None:
                self._watch(engine)
        except (LedgerError, OSError):
            # The rest of the dashboard can start even when Shadow storage is unavailable.
            return

    def _attach(self, source, observer, keep_alive, *, automatic=False):
        args = {"respect_pause": True} if automatic else {}
        self._market.observe_shadow(observer, expected_revision=source.revision, expected_contract=source.contract,
                                    keep_alive=keep_alive, **args)
        self._lease = observer
        self._observation_source = source

    def _watch_observation(self, engine):
        delay = SHADOW_RECOVERY_POLL
        while not self._watch_stop.wait(delay):
            try:
                self._recover_observation(engine)
            except (LedgerError, OSError, PlatformError, ValueError):
                delay = min(SHADOW_RECOVERY_MAX_DELAY, max(SHADOW_RECOVERY_DELAY, delay * 2))
            else:
                delay = SHADOW_RECOVERY_POLL

    def _recover_observation(self, engine):
        with self._operations:
            if self._watch_stop.is_set():
                return
            intent = engine.observation_intent()
            if intent is None:
                return
            source = self._controller.market_source()
            if engine.observing():
                if source != self._observation_source:
                    engine.pause_live("route_changed", "The verified TopstepX route changed.")
                    self._release()
                return
            if engine.observation_status().get("pause_reason") == "persist_failed":
                return
            self._release()
            if not ShadowEngine.accepts_source(source) or self._market.shadow_paused(source):
                return
            ready, broken = Event(), Event()

            def probe(event):
                if event.gap:
                    broken.set()
                    ready.set()
                elif not ready.is_set() and event.trade is not None and event.quote is not None:
                    prices = (event.trade.price, event.quote.bid, event.quote.ask)
                    if all(is_tick_price(price, source.tick_size) and price <= 1e9 for price in prices):
                        ready.set()

            self._attach(source, probe, lambda: not self._watch_stop.is_set() and not broken.is_set(), automatic=True)

        try:
            # Avoid creating empty sessions while the market is closed or the feed is down.
            while not ready.wait(SHADOW_RECOVERY_POLL):
                if (self._watch_stop.is_set() or self._lease is not probe
                        or self._controller.market_source() != source):
                    return
            if broken.is_set():
                raise PlatformError("The market feed was interrupted before Shadow could resume.")
            if self._watch_stop.is_set() or self._lease is not probe:
                return
            bars = self._warmup_bars(source, intent["timeframe_minutes"])
            with self._operations:
                if (self._watch_stop.is_set() or self._lease is not probe or broken.is_set()
                        or self._controller.market_source() != source or self._market.shadow_paused(source)):
                    return
                self._release()
                engine.resume_live(source, bars=bars)
                try:
                    self._attach(source, engine.observe, engine.observing, automatic=True)
                except (PlatformError, ValueError):
                    engine.pause_live("feed_gap", "Waiting for the verified market feed to reconnect.")
                    raise
        finally:
            with self._operations:
                if self._lease is probe:
                    self._release()

    def run(self, action, data):
        engine = self._get_engine()
        config = data.get("config", {})
        if not isinstance(config, dict):
            raise ValueError("Choose valid shadow rules.")
        if not self._operations.acquire(blocking=False):
            raise ValueError("A Shadow session is changing. Try again when it finishes.")
        try:
            strategy = None
            if action in ("start", "replay") and data.get("strategy_id") is not None:
                strategy = self._get_strategies().get(data["strategy_id"])["rule"]
            strategy_args = {"strategy": strategy} if strategy is not None else {}
            if action == "stop":
                engine.stop(data.get("session_id"), observation_id=data.get("observation_id"))
                self._release()
            elif action == "start":
                source = self._controller.market_source()
                if (not ShadowEngine.accepts_source(source)
                        or data.get("expected_contract", source.contract) != source.contract):
                    raise ValueError("Connect TopstepX and select a verified contract for Shadow.")
                if engine.observation_intent() is not None or engine.observing():
                    raise ValueError("Stop the live shadow session first.")
                self._release()
                # History warms only completed candles. Starting Shadow still
                # works when history is unavailable and warms on live trades.
                bars = self._warmup_bars(source, strategy["timeframe_minutes"] if strategy else 5)
                if self._controller.market_source() != source:
                    raise ValueError("The market connection changed. Select Start live shadow again.")
                engine.start_live(source, config, bars=bars, continuous=True, **strategy_args)
                self._watch(engine)
                try:
                    self._attach(source, engine.observe, engine.observing)
                except (PlatformError, ValueError):
                    engine.pause_live("feed_gap", "Waiting for the verified market feed to reconnect.")
            elif action == "demo":
                engine.run_demo(config)
                self._release()
            elif action == "replay":
                engine.run_replay(data.get("text"), config, contract=data.get("contract", "NQ replay"),
                                  tick_size=data.get("tick_size", 0.25), tick_value=data.get("tick_value", 5),
                                  **strategy_args)
                self._release()
            else:
                raise ValueError("Choose a valid Shadow action.")
        finally:
            self._operations.release()
        return self.state()

    def _active_owner(self):
        status = self._auth_state()
        before = self._owner(status)
        provider = status["provider"]
        token = self._api_key() if provider == "api" else self.auth.access_token()
        owner = self._owner(self._auth_state())
        if not owner or before != owner:
            raise ValueError("Connect OpenAI or allow ChatGPT plan usage to run this request.")
        return owner, token, provider

    @staticmethod
    def _provider_args(provider):
        return {"provider": provider} if provider == "api" else {}

    def _models_for(self, owner, token, provider, *, refresh=False):
        with self._data_lock:
            if not refresh and owner == self._model_owner and self._models:
                return self._models
        models = list_models(token, **self._provider_args(provider))
        if self._owner(self._auth_state()) != owner:
            raise ValueError("The ChatGPT connection changed. Try again with the selected account.")
        with self._data_lock:
            self._model_owner, self._models = owner, models
        return models

    def models(self):
        owner, token, provider = self._active_owner()
        self._models_for(owner, token, provider, refresh=True)
        return self.state()

    def start_chatgpt(self, callback, registration):
        url = self.auth.start(callback, registration)
        with self._data_lock:
            self._api_active = False
        return {"url": url}

    def connect_api(self):
        token = self._api_key()
        if not token:
            raise ValueError("Set OPENAI_API_KEY in the environment that starts Tickspan.")
        models = list_models(token, provider="api")
        if not models:
            raise ShadowAIError("This OpenAI API account has no supported model available.")
        with self._data_lock:
            self._api_active = True
            self._model_owner, self._models = "local-openai-api", models
            self._review = None
            self._market_reviews.clear()
        return self.state()

    def disconnect(self):
        with self._data_lock:
            api = self._api_active
            self._api_active = False
        if not api:
            self.auth.disconnect()
        with self._data_lock:
            self._review = self._model_owner = None
            self._models = []
            self._market_reviews.clear()
        return self.state()

    def strategy(self, action, data):
        if action == "preview":
            preview = preview_strategy(data.get("rule"))
            return {**preview, "draft": {"status": "ready", "explanation": preview["summary"],
                                        "questions": [], "strategy": preview["rule"]}}
        if action == "save":
            saved = self._get_strategies().save(data.get("rule"), name=data.get("name"),
                                                description=data.get("description", ""))
            return {**self.state(), "selected_strategy": saved["id"]}
        if action == "delete":
            self._get_strategies().delete(data.get("strategy_id"))
            return self.state()
        if action != "draft":
            raise ValueError("Choose a valid strategy action.")
        if data.get("consent") is not True:
            raise ValueError("Confirm sending your strategy description to OpenAI.")
        description = data.get("description")
        if not isinstance(description, str) or not description.strip() or len(description) > 8_000:
            raise ValueError("Enter your strategy description in up to 8,000 characters.")
        if not self._reviewing.acquire(blocking=False):
            raise ValueError("Another OpenAI request is already running.")
        try:
            owner, token, provider = self._active_owner()
            model = self._choose_model(owner, token, provider, data.get("model"))
            draft = draft_strategy(token, description, model=model, **self._provider_args(provider))
            if self._owner(self._auth_state()) != owner:
                raise ValueError("The OpenAI connection changed before the draft completed.")
            return {"draft": draft}
        finally:
            self._reviewing.release()

    def _choose_model(self, owner, token, provider, model):
        models = self._models_for(owner, token, provider)
        if not models:
            raise ShadowAIError("OpenAI offered no available models for this connection.")
        known = {entry["id"] for entry in models}
        model = model or (DEFAULT_MODEL if DEFAULT_MODEL in known else models[0]["id"])
        if not isinstance(model, str) or model not in known:
            raise ValueError("Choose a model available with the connected OpenAI account.")
        if self._owner(self._auth_state()) != owner:
            raise ValueError("The OpenAI connection changed.")
        return model

    def review(self, data):
        if data.get("consent") is not True:
            raise ValueError("Confirm sharing this session’s selected summary with OpenAI.")
        if not self._reviewing.acquire(blocking=False):
            raise ValueError("A ChatGPT review is already running.")
        try:
            owner, token, provider = self._active_owner()
            session = self._get_engine().snapshot(data.get("session_id"))
            self._generate_review(session, owner, token, provider, model=data.get("model"),
                                  include_journal=data.get("include_journal") is True, account=data.get("journal_account"))
            return self.state(session["session_id"])
        finally:
            self._reviewing.release()

    def _generate_review(self, session, owner, token, provider, *, model=None, include_journal=False,
                         account=None, expected_source=None):
        session_id = session.get("session_id")
        if not session_id or not (session.get("decisions") or session.get("trades")):
            raise ValueError("Run or select a Shadow session with recorded trade decisions first.")
        journal = self._matching_journal(session, account) if include_journal else []
        evidence = prepare_review(session, journal)
        model = self._choose_model(owner, token, provider, model)
        if expected_source is not None and self._controller.market_source() != expected_source:
            raise ValueError("The chart contract changed before the review started.")
        options = self._provider_args(provider)
        if expected_source is not None:
            options["compact"] = True
        report = review_session(token, evidence, model=model, **options)
        if self._owner(self._auth_state()) != owner:
            raise ValueError("The OpenAI connection changed before the review completed.")
        report["journal_trade_count"] = len(journal)
        report["journal_included"] = include_journal
        report["sample_counts"] = evidence["sample_counts"]
        report["evidence"] = [row for group in ("decisions", "shadow_trades", "journal_fills") for row in evidence[group]]
        finding = next(iter(report["findings"]), None)
        observation = finding["observation"] if finding else report["summary"]
        highlight = {"contract": session["contract"], "strategy": session.get("strategy_name"),
                     "at": session.get("last_at"), "observation": observation, "brief": review_brief(observation),
                     "next_test": finding["next_test"] if finding else None}
        with self._data_lock:
            self._review = owner, session_id, report, highlight
            self._review_is_automatic = expected_source is not None
            key = (owner, session_id)
            self._market_reviews[key] = highlight
            self._market_reviews.move_to_end(key)
            if len(self._market_reviews) > 40:
                self._market_reviews.popitem(last=False)

    def journal_overview(self, **scope):
        return self._get_engine().journal_overview(**scope)

    def _matching_journal(self, session, account):
        current = self._current_account()
        if not account and current:
            account = self._journal.key(current)
        if not account:
            options = self._journal.comparison_accounts(current)
            if len(options) == 1:
                account = options[0]["key"]
        if not isinstance(account, str) or not account.startswith("topstepx:"):
            raise ValueError("Select a TopstepX journal account to compare.")
        contract = session.get("contract")
        if not isinstance(contract, str) or not contract.startswith("CON."):
            raise ValueError("Choose a Shadow session with a dated TopstepX contract for journal comparison.")
        first = _utc(session.get("scoring_start_at") or session.get("first_at"))
        last = _utc(session.get("last_at"))
        return self._journal.comparison_trades(account, contract, first, last + timedelta(microseconds=1), current=current)

    def close(self):
        self._watch_stop.set()
        with self._operations:
            self._release()
            with self._data_lock:
                self._closed = True
                engine = self._engine
                strategies = self._strategies
                self._auth = None
            if engine is not None:
                engine.close()
            if strategies is not None:
                strategies.close()
        if self._watch_worker is not None:
            self._watch_worker.join(1)
