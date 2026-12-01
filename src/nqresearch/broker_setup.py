"""Validate local dashboard connection details and discover broker-owned choices."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from secrets import compare_digest, token_urlsafe
from threading import RLock
from time import monotonic

from .platforms import PLATFORMS, make_platform
from .platforms.base import Platform, PlatformError
from .trading import GateError


@dataclass(frozen=True, slots=True)
class Field:
    id: str
    label: str
    type: str = "text"
    help: str = ""
    options: tuple[str, ...] = ()
    default: str = ""
    required: bool = False
    private: bool = False


@dataclass(frozen=True, slots=True)
class Form:
    fields: tuple[Field, ...]
    targets: tuple[str, ...]
    note: str
    links: tuple[tuple[str, str], ...] = ()
    require_contract: bool = False


FORMS = {
    "topstepx": Form(
        (
            Field("TOPSTEPX_USERNAME", "TopstepX username", help="The trading username from TopstepX.", required=True, private=True),
            Field("TOPSTEPX_API_KEY", "API key", "password", required=True),
            Field("TOPSTEPX_ACCOUNT_ID", "Account ID", help="Choose a Practice account for your first test."),
            Field("TOPSTEPX_CONTRACT_ID", "Initial futures contract"),
            Field("TOPSTEPX_ALLOW_ORDERS", "This is my personal trading device", "checkbox",
                  help="Required for TopstepX order routing. The execution switch stays OFF after connecting."),
        ),
        ("TOPSTEPX_ACCOUNT_ID", "TOPSTEPX_CONTRACT_ID"),
        "Connect an eligible simulated account using enabled ProjectX API Access.",
        (("Topstep API settings", "https://topstepx.com/settings?tab=api"),
         ("Topstep API access guide", "https://help.topstep.com/en/articles/11187768-topstepx-api-access")),
        require_contract=True,
    ),
    "metatrader": Form(
        (
            Field("NQ_MT5_ACCOUNT_ID", "Account login", help="Leave blank to find the account open in the terminal."),
            Field("NQ_MT5_SERVER", "Broker server"),
            Field("NQ_MT5_PASSWORD", "Trading password", "password",
                  help="Optional for a terminal already signed in. For a new login, enter the account and server above."),
            Field("NQ_MT5_TERMINAL_PATH", "Terminal executable path",
                  help="Optional when MetaTrader 5 is installed in its usual location.", private=True),
            Field("NQ_MT5_SYMBOL", "NQ symbol"),
        ),
        ("NQ_MT5_ACCOUNT_ID", "NQ_MT5_SERVER", "NQ_MT5_SYMBOL"),
        "Open the MetaTrader 5 desktop terminal on 64-bit Windows. Install the MetaTrader connector extra.",
        (("MetaTrader Python integration", "https://www.mql5.com/en/docs/python_metatrader5"),),
    ),
    "ctrader": Form(
        (
            Field("CTRADER_CLIENT_ID", "Open API client ID", required=True, private=True),
            Field("CTRADER_CLIENT_SECRET", "Open API client secret", "password", required=True),
            Field("CTRADER_ACCESS_TOKEN", "OAuth access token", "password",
                  help="Paste an existing token or use the browser authorization button."),
            Field("CTRADER_ENVIRONMENT", "Environment", "select", options=("demo", "live"), default="demo"),
            Field("CTRADER_ACCOUNT_ID", "Open API account ID"),
            Field("CTRADER_SYMBOL_ID", "NQ symbol ID"),
            Field("CTRADER_SYMBOL", "NQ symbol"),
            Field("CTRADER_VOLUME_PER_CONTRACT", "Volume units per contract",
                  help="Required for orders. Confirm the API volume for one native NQ contract with your broker."),
        ),
        ("CTRADER_ACCOUNT_ID", "CTRADER_SYMBOL_ID"),
        "Use an approved Open API app. Install the cTrader connector extra.",
        (("Open API applications", "https://openapi.ctrader.com/apps"),
         ("cTrader authorization guide", "https://help.ctrader.com/open-api/account-authentication/")),
    ),
    "ibkr": Form(
        (
            Field("NQ_IBKR_MODE", "Environment", "select", options=("paper", "live"), default="paper"),
            Field("NQ_IBKR_CA_FILE", "Trusted certificate PEM path",
                  help="Optional if the local Gateway certificate is trusted by your operating system.", private=True),
            Field("NQ_IBKR_ACCOUNT_ID", "Account ID"),
            Field("NQ_IBKR_CONID", "NQ contract ID"),
        ),
        ("NQ_IBKR_ACCOUNT_ID", "NQ_IBKR_CONID"),
        "Start the local Client Portal Gateway and sign in there with IBKR. This dashboard checks the signed-in session.",
        (("Open local Gateway", "https://localhost:5000"),
         ("Gateway setup guide", "https://www.interactivebrokers.com/docs/web-api/getting-started")),
    ),
    "tradovate": Form(
        (
            Field("TRADOVATE_MODE", "Environment", "select", options=("demo", "live"), default="demo"),
            Field("TRADOVATE_ACCESS_TOKEN", "API access token", "password",
                  help="Paste a broker-issued token, or fill in the direct API credentials below."),
            Field("TRADOVATE_USERNAME", "Tradovate username", private=True),
            Field("TRADOVATE_PASSWORD", "Tradovate password", "password"),
            Field("TRADOVATE_APP_ID", "API application ID"),
            Field("TRADOVATE_APP_VERSION", "API application version"),
            Field("TRADOVATE_DEVICE_ID", "Registered device ID", private=True),
            Field("TRADOVATE_CID", "API client ID (CID)"),
            Field("TRADOVATE_SEC", "API secret (SEC)", "password"),
            Field("TRADOVATE_ACCOUNT_ID", "Account ID"),
            Field("TRADOVATE_CONTRACT", "NQ contract"),
            Field("TRADOVATE_OPERATOR_ID", "Approved operator ID",
                  help="Optional. Use only when required by your provider."),
        ),
        ("TRADOVATE_ACCOUNT_ID", "TRADOVATE_CONTRACT"),
        "Use Tradovate API access. The account login alone requires an API application and device credentials.",
        (("Tradovate API access", "https://api.tradovate.com/"),),
        require_contract=True,
    ),
}


@dataclass(frozen=True, slots=True)
class OAuthAttempt:
    state: str
    redirect_uri: str
    expires: float
    settings: dict[str, str]


def _private(field: Field) -> bool:
    return field.private or field.type == "password"


def _text(value, kind: str, *, keep_spaces: bool = False) -> str:
    if not isinstance(value, str) or len(value) > 8192 or any(ord(char) < 32 for char in value):
        raise GateError(f"Enter a valid {kind}.")
    return value if keep_spaces else value.strip()


class BrokerSetup:
    """Hold credential profiles for the life of one dashboard process."""

    def __init__(self, env: Mapping[str, str], factory: Callable = make_platform):
        self._factory = factory
        self._lock = RLock()
        self._details = {
            key: {field.id: env[field.id] for field in form.fields if env.get(field.id)}
            for key, form in FORMS.items()
        }
        self._adapters: dict[str, tuple[dict[str, str], Platform]] = {}
        self._oauth: OAuthAttempt | None = None
        self._oauth_status = ""

    @staticmethod
    def _form(platform: str) -> Form:
        if not isinstance(platform, str) or platform not in FORMS:
            raise GateError("Choose a supported broker.")
        return FORMS[platform]

    @staticmethod
    def _public(form: Form, settings: dict[str, str]) -> dict[str, str]:
        return {field.id: settings[field.id] for field in form.fields
                if not _private(field) and field.id in settings}

    def schema(self, platform: str) -> dict:
        form = self._form(platform)
        with self._lock:
            details = self._details[platform]
            if platform == "ctrader" and self._oauth and monotonic() >= self._oauth.expires:
                self._oauth = None
                self._oauth_status = "expired"
            fields = []
            for field in form.fields:
                display = {
                    "id": field.id, "label": field.label, "type": field.type,
                    "help": field.help, "required": field.required,
                    "private": _private(field),
                    "configured": bool(details.get(field.id)) if _private(field) else False,
                }
                if field.options:
                    display["options"] = [{"value": option, "label": option.title()} for option in field.options]
                if not _private(field):
                    display["value"] = details.get(field.id, field.default)
                fields.append(display)
            c_trader = platform == "ctrader"
            return {
                "platform": platform, "label": PLATFORMS[platform], "fields": fields,
                "note": form.note, "links": [{"label": name, "url": url} for name, url in form.links],
                "oauth": c_trader, "oauth_status": self._oauth_status if c_trader else "",
            }

    def _merge(self, platform: str, settings: dict, *, oauth: bool = False) -> dict[str, str]:
        form = self._form(platform)
        if not isinstance(settings, dict):
            raise GateError("Enter the broker connection details.")
        recognized = {field.id: field for field in form.fields}
        allowed = set(recognized)
        if oauth:
            allowed.add("trade_scope")
        if not settings.keys() <= allowed:
            raise GateError("The submitted form contains an unknown connection field.")
        values = {field.id: field.default for field in form.fields if field.default}
        values.update(self._details[platform])
        for field_id, raw in settings.items():
            if field_id == "trade_scope":
                continue
            field = recognized[field_id]
            value = _text(raw, field.label.lower(), keep_spaces=field_id in {
                "NQ_MT5_PASSWORD", "TRADOVATE_PASSWORD",
            })
            if field.options and value not in field.options:
                raise GateError(f"Choose a valid {field.label.lower()}.")
            if field.type == "checkbox" and value not in {"0", "1", ""}:
                raise GateError(f"Choose a valid setting for {field.label.lower()}.")
            if value or not _private(field):
                values[field_id] = value
        if platform == "tradovate" and settings.get("TRADOVATE_PASSWORD") and not settings.get("TRADOVATE_ACCESS_TOKEN"):
            values.pop("TRADOVATE_ACCESS_TOKEN", None)
        return values

    def _choices(self, form: Form, discovered: dict) -> dict:
        fields = discovered.get("fields", {})
        if not isinstance(fields, dict):
            raise PlatformError("The broker returned invalid connection choices.")
        public = {field.id for field in form.fields if not _private(field)}
        validated = {}
        for field, rows in fields.items():
            if field not in form.targets or not isinstance(rows, list):
                continue
            options = []
            seen = set()
            for row in rows[:250]:
                if not isinstance(row, dict):
                    continue
                value = row.get("value")
                label = row.get("label")
                if isinstance(value, str) and value and isinstance(label, str) and value not in seen:
                    option = {"value": value, "label": label}
                    if isinstance(row.get("values"), dict):
                        option["values"] = {key: item for key, item in row["values"].items()
                                            if key in public and isinstance(item, str)}
                    options.append(option)
                    seen.add(value)
            validated[field] = options
        return validated

    def prepare(self, platform: str, settings: dict) -> tuple[Platform | None, dict]:
        form = self._form(platform)
        with self._lock:
            details = self._merge(platform, settings)
            for field in form.fields:
                if field.required and not details.get(field.id):
                    raise GateError(f"Enter {field.label.lower()} before checking the connection.")
            adapter = self._candidate(platform, details)
            discovered = adapter.discover()
            fields = self._choices(form, discovered)
            selected = dict(details)
            needs_selection = []
            for key in form.targets:
                options = fields.get(key, [])
                current = selected.get(key)
                if current:
                    matching = next((option for option in options if option["value"] == current), None)
                    if matching is not None:
                        selected.update(matching.get("values", {}))
                elif len(options) == 1:
                    selected[key] = options[0]["value"]
                    selected.update(options[0].get("values", {}))
                elif len(options) > 1:
                    needs_selection.append(key)
            mandatory = form.targets if form.require_contract else form.targets[:1]
            missing = [key for key in mandatory if not selected.get(key)]
            waiting = bool(needs_selection or missing)
            if details != selected:
                adapter = self._with_settings(platform, selected, adapter)
            self._details[platform] = selected
            self._adapters[platform] = (selected, adapter)
            note = discovered.get("note", "")
            if (needs_selection or any(fields.get(key) for key in missing)):
                note = "Choose the highlighted account or contract, then check the connection again."
            result = {"fields": fields, "values": self._public(form, selected), "note": note, "staged": True}
            if waiting:
                return None, result
            return adapter, result

    def _with_settings(self, platform: str, details: dict[str, str], previous: Platform | None) -> Platform:
        rebind = getattr(previous, "with_choices", None)
        return rebind(details) if rebind else self._factory(platform, details)

    def _candidate(self, platform: str, details: dict[str, str]) -> Platform:
        cached = self._adapters.get(platform)
        if cached is None:
            return self._factory(platform, details)
        old_details, adapter = cached
        return adapter if details == old_details else self._with_settings(platform, details, adapter)

    def adapter(self, platform: str) -> Platform:
        self._form(platform)
        with self._lock:
            details = self._details[platform]
            adapter = self._candidate(platform, details)
            self._adapters[platform] = (details, adapter)
            return adapter

    def account_choices(self, platform: str, adapter: Platform) -> list[dict]:
        form = self._form(platform)
        list_accounts = getattr(adapter, "list_accounts", None)
        if adapter.key != platform or not callable(list_accounts):
            raise GateError("This connection does not support choosing another broker account.")
        field = form.targets[0]
        fields = self._choices(form, {"fields": {field: list_accounts()}})
        return fields.get(field, [])

    def prepare_account(self, platform: str, adapter: Platform, account: str,
                        instrument: str) -> tuple[Platform, Callable[[], None]]:
        form = self._form(platform)
        if adapter.key != platform or not callable(getattr(adapter, "list_accounts", None)):
            raise GateError("This connection does not support choosing another broker account.")
        if not isinstance(account, str) or not 0 < len(account) <= 96 or not account.isprintable():
            raise GateError("Select an account from the connected broker.")

        with self._lock:
            current = self._details[platform]
            if platform == "ctrader":
                cached = self._adapters.get(platform)
                if cached is None or cached[1] is not adapter:
                    raise GateError("Recheck the cTrader connection after changing its authorization.")
        # TopstepX snapshots can view a hidden account and Tradovate snapshots
        # can view an inactive account. Check the broker's selectable list too.
        # cTrader and IBKR snapshots already check the authorized account directory.
        if platform in {"topstepx", "tradovate"} and not any(
                choice["value"] == account for choice in self.account_choices(platform, adapter)):
            raise GateError("That account is no longer available. Refresh the broker account list.")

        details = {**current, form.targets[0]: account}
        if platform == "topstepx":
            # The chart can select an expiry after the setup form last saved one.
            details["TOPSTEPX_CONTRACT_ID"] = instrument
        elif platform == "ctrader":
            # Authorized accounts can belong to different brokers. Reconfirm
            # the protocol volume for one NQ contract on the selected account.
            details.pop("CTRADER_VOLUME_PER_CONTRACT", None)
        selected = self._with_settings(platform, details, adapter)

        def remember() -> None:
            with self._lock:
                if self._details[platform] is not current:
                    raise GateError("The saved broker connection changed. Refresh the broker account list.")
                self._details[platform] = details
                self._adapters[platform] = (details, selected)

        return selected, remember

    def forget(self, platform: str) -> None:
        self._form(platform)
        with self._lock:
            self._details[platform] = {}
            self._adapters.pop(platform, None)
            if platform == "ctrader":
                self._oauth = None
                self._oauth_status = ""

    def start_oauth(self, platform: str, settings: dict, redirect_uri: str) -> str:
        if platform != "ctrader":
            raise GateError("Browser authorization applies to cTrader.")
        from .platforms.ctrader import authorization_url

        with self._lock:
            details = self._merge(platform, settings, oauth=True)
            if not details.get("CTRADER_CLIENT_ID") or not details.get("CTRADER_CLIENT_SECRET"):
                raise GateError("Enter the cTrader Open API client ID and secret first.")
            trade_scope = settings.get("trade_scope", "0")
            if trade_scope not in ("0", "1"):
                raise GateError("Choose a valid cTrader access scope.")
            attempt = OAuthAttempt(token_urlsafe(32), redirect_uri, monotonic() + 300, details)
            url = authorization_url(details, redirect_uri, attempt.state, trade_scope=trade_scope == "1")
            self._oauth = attempt
            self._oauth_status = "pending"
            return url

    def finish_oauth(self, state: str, code: str) -> None:
        from .platforms.ctrader import exchange_code

        with self._lock:
            attempt = self._oauth
            if (attempt is None or monotonic() >= attempt.expires or not state.isascii()
                    or not compare_digest(attempt.state, state)):
                raise GateError("The cTrader authorization attempt could not be verified.")
            self._oauth = None
            if not code or len(code) > 1024:
                self._oauth_status = "failed"
                raise GateError("cTrader authorization was declined or incomplete.")
            try:
                token = exchange_code(attempt.settings, attempt.redirect_uri, code)
            except PlatformError:
                self._oauth_status = "failed"
                raise
            self._details["ctrader"] = {**attempt.settings, "CTRADER_ACCESS_TOKEN": token}
            self._adapters.pop("ctrader", None)
            self._oauth_status = "authorized"
