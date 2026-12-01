"""Read a bounded, single-instrument history from a chart export."""

from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
import csv
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from decimal import Decimal, InvalidOperation
from gzip import GzipFile
from hashlib import sha256
from io import BufferedReader, BytesIO, RawIOBase, TextIOWrapper
from itertools import islice
import json
from math import isfinite
from pathlib import PurePosixPath
import re
from typing import BinaryIO, TextIO
from zipfile import BadZipFile, ZipFile
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from zlib import error as CompressionError

from .models import Bar


SUPPORTED_EXTENSIONS = (".csv", ".tsv", ".txt", ".json", ".gz", ".zip")
_TEXT_EXTENSIONS = SUPPORTED_EXTENSIONS[:4]
MAX_UPLOAD_BYTES = 128 * 1024 ** 2
MAX_EXPANDED_BYTES = 512 * 1024 ** 2
MAX_JSON_BYTES = 16 * 1024 ** 2
MAX_BARS = 300_000
MAX_INPUT_ROWS = 8_000_000
_MAX_COLUMNS = 120
_MAX_HEADER = 16384
_MAX_PRICE = 1_000_000_000_000
_DELIMITERS = {"comma": ",", "tab": "\t", "semicolon": ";", "pipe": "|"}
_ALIASES = {
    "timestamp": ("timestamp", "datetime", "dateandtime", "bardatetime", "opentime", "bartime", "unix", "epoch"),
    "date": ("date", "session", "tradingdate", "day", "pricedate", "yyyymmdd"),
    "time": ("time", "timeofday", "hhmmss"),
    "open": ("open", "o", "openprice", "pxopen"),
    "high": ("high", "h", "highprice", "pxhigh"),
    "low": ("low", "l", "lowprice", "pxlow"),
    "close": ("close", "c", "closeprice", "pxclose", "last", "lastprice", "pxlast"),
    "volume": ("volume", "vol", "v", "totalvolume", "tradevolume", "tickvol"),
    "contract": ("contract", "symbol", "ticker", "instrument", "contractid"),
    "roll_exit_open": ("rollexitopen", "outgoingopen", "previouscontractopen"),
}
_EPOCH_UNITS = {"epoch_s": 1, "epoch_ms": 1_000, "epoch_us": 1_000_000, "epoch_ns": 1_000_000_000}
_TIMESTAMP_FORMATS = {"auto", "iso", "us", "eu", *_EPOCH_UNITS}
_NUMERIC_TIME = re.compile(r"-?[0-9]{1,20}(?:\.[0-9]{1,12})?")
_DATE_PARTS = re.compile(r"([0-9]{1,4})[./-]([0-9]{1,2})[./-]([0-9]{1,4})")
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MINUTE_EPOCH = datetime(1, 1, 1, tzinfo=timezone.utc)


@dataclass(frozen=True, slots=True)
class ImportedBars:
    label: str
    instrument: str
    bars: tuple[Bar, ...]
    fingerprint: str
    interval_seconds: float | None
    input_rows: int
    format: str
    timezone: str
    aggregate_minutes: int


@dataclass(frozen=True, slots=True)
class _Options:
    instrument: str
    columns: dict[str, str | None]
    delimiter: str
    timestamp_format: str
    timezone: str
    zone: tzinfo
    aggregate_minutes: int
    decimal: str


def _label(name: object) -> str:
    if not isinstance(name, str):
        raise ValueError("Choose a historical bars file.")
    label = PurePosixPath(name.replace("\\", "/")).name.strip()
    if (not 4 <= len(label) <= 160 or not label.isprintable()
            or PurePosixPath(label).suffix.lower() not in SUPPORTED_EXTENSIONS):
        raise ValueError("Choose a CSV, TSV, TXT, JSON, gzip, or ZIP file with a valid name.")
    return label


def _zone(name: str) -> tzinfo:
    if name in ("UTC", "Etc/UTC", "Z"):
        return timezone.utc
    offset = re.fullmatch(r"(?:UTC)?([+-])([0-9]{2}):([0-9]{2})", name)
    if offset:
        sign, hours, minutes = offset.groups()
        if int(hours) <= 23 and int(minutes) <= 59:
            return timezone(timedelta(hours=int(hours), minutes=int(minutes)) * (-1 if sign == "-" else 1))
    try:
        return ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError):
        raise ValueError("Choose UTC, a fixed offset such as -05:00, or an installed IANA time zone.") from None


def _options(options: object) -> _Options:
    if options is None:
        options = {}
    if not isinstance(options, dict):
        raise ValueError("Choose valid import settings.")
    instrument = options.get("instrument", "")
    if not isinstance(instrument, str) or len(instrument) > 64 or (instrument and not instrument.isprintable()):
        raise ValueError("Instrument must use at most 64 printable characters.")
    columns = options.get("columns", {})
    if (not isinstance(columns, dict) or columns.keys() - _ALIASES.keys()
            or any(value is not None and (not isinstance(value, str) or len(value) > 120)
                   for value in columns.values())):
        raise ValueError("Choose a valid column mapping.")
    delimiter = options.get("delimiter", "auto")
    if not isinstance(delimiter, str) or delimiter not in {"auto", *_DELIMITERS}:
        raise ValueError("Choose Auto, Comma, Tab, Semicolon, or Pipe as the delimiter.")
    timestamp_format = options.get("timestamp_format", "auto")
    if (not isinstance(timestamp_format, str)
            or (timestamp_format not in _TIMESTAMP_FORMATS
                and (not 1 <= len(timestamp_format) <= 80 or "%" not in timestamp_format))):
        raise ValueError("Choose a supported timestamp format or a Python strptime pattern.")
    timezone_name = options.get("timezone", "UTC") or "UTC"
    if not isinstance(timezone_name, str) or not 1 <= len(timezone_name) <= 64:
        raise ValueError("Choose a supported input time zone.")
    aggregate = options.get("aggregate_minutes", 0)
    if type(aggregate) is not int or not 0 <= aggregate <= 1440:
        raise ValueError("Aggregation must use whole minutes between 1 and 1440, or 0 for native bars.")
    decimal = options.get("decimal", "dot")
    if decimal not in ("dot", "comma"):
        raise ValueError("Choose a dot or comma decimal separator.")
    return _Options(instrument.strip(), columns, delimiter, timestamp_format, timezone_name, _zone(timezone_name),
                    aggregate, decimal)


class _LimitedReader(RawIOBase):
    def __init__(self, source: BinaryIO, limit: int, message: str):
        self._source = source
        self._remaining = limit
        self._message = message

    def readable(self) -> bool:
        return True

    def readinto(self, target) -> int:
        data = self._source.read(min(len(target), self._remaining + 1))
        if len(data) > self._remaining:
            raise ValueError(self._message)
        target[:len(data)] = data
        self._remaining -= len(data)
        return len(data)


def _reader(source: bytes | str | BinaryIO) -> BinaryIO:
    if isinstance(source, str):
        try:
            source = source.encode("utf-8")
        except UnicodeError:
            raise ValueError("Use a valid UTF-8 export.") from None
    if isinstance(source, bytes):
        if len(source) > MAX_UPLOAD_BYTES:
            raise ValueError("The historical file exceeds the 128 MiB upload limit.")
        return BytesIO(source)
    if not hasattr(source, "read") or not source.seekable():
        raise ValueError("Choose a complete historical file.")
    source.seek(0, 2)
    if source.tell() > MAX_UPLOAD_BYTES:
        raise ValueError("The historical file exceeds the 128 MiB upload limit.")
    source.seek(0)
    return source


def _zip_file(source: BinaryIO) -> ZipFile:
    # Inspect the end record before ZipFile allocates a table for every entry.
    source.seek(0, 2)
    size = source.tell()
    source.seek(max(0, size - 65_557))
    tail = source.read(65_557)
    offset = tail.rfind(b"PK\x05\x06")
    if offset < 0 or len(tail) - offset < 22:
        raise ValueError("The ZIP archive has an invalid directory.")
    entries = int.from_bytes(tail[offset + 10:offset + 12], "little")
    directory_bytes = int.from_bytes(tail[offset + 12:offset + 16], "little")
    if not 1 <= entries <= 64 or directory_bytes > 1_048_576:
        raise ValueError("Use a regular ZIP archive containing one historical file.")
    source.seek(0)
    return ZipFile(source)


@contextmanager
def _contents(label: str, source: bytes | str | BinaryIO):
    stream = _reader(source)
    suffix = PurePosixPath(label).suffix.lower()
    try:
        if suffix == ".zip":
            with _zip_file(stream) as archive:
                files = [entry for entry in archive.infolist() if not entry.is_dir()
                         and PurePosixPath(entry.filename).suffix.lower() in _TEXT_EXTENSIONS
                         and "__MACOSX" not in PurePosixPath(entry.filename).parts]
                if len(files) != 1:
                    raise ValueError("A ZIP archive must contain exactly one CSV, TSV, TXT, or JSON file.")
                item = files[0]
                if item.file_size > MAX_EXPANDED_BYTES or item.flag_bits & 1:
                    raise ValueError("Use an unencrypted ZIP file that expands to no more than 512 MiB.")
                with archive.open(item) as extracted:
                    yield PurePosixPath(item.filename).suffix.lower(), extracted
        elif suffix == ".gz":
            inner = PurePosixPath(label[:-3]).suffix.lower()
            with GzipFile(fileobj=stream, mode="rb") as extracted:
                yield inner if inner in _TEXT_EXTENSIONS else ".csv", extracted
        else:
            yield suffix, stream
    except (BadZipFile, CompressionError, EOFError, NotImplementedError, RuntimeError) as exc:
        raise ValueError("The compressed history could not be read. Export an unencrypted file with standard compression.") from exc
    except OSError as exc:
        if suffix == ".gz":
            raise ValueError("The gzip history could not be decompressed.") from exc
        raise


@contextmanager
def _text(source: BinaryIO, suffix: str):
    limit = MAX_JSON_BYTES if suffix == ".json" else MAX_EXPANDED_BYTES
    message = "JSON history exceeds 16 MiB. Use CSV for larger files." if suffix == ".json" else (
        "The historical file exceeds the 512 MiB expanded size limit."
    )
    with BufferedReader(_LimitedReader(source, limit, message)) as buffered:
        prefix = buffered.peek(3)
        encoding = "utf-16" if prefix.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        with TextIOWrapper(buffered, encoding=encoding, newline="") as stream:
            try:
                yield stream
            except UnicodeError:
                raise ValueError("Use UTF-8 or a UTF-16 file with a byte-order mark.") from None


def _key(header: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", header.lower())


def _headers(headers: list[str]) -> list[str]:
    if (not 2 <= len(headers) <= _MAX_COLUMNS
            or any(not isinstance(value, str) or not 1 <= len(value.strip()) <= 120 for value in headers)):
        raise ValueError("The historical file needs a header with named columns.")
    headers = [value.strip() for value in headers]
    if len(headers) != len(set(headers)):
        raise ValueError("Column names must be unique.")
    return headers


def _columns(headers: list[str], choices: dict[str, str | None]) -> dict[str, str]:
    by_alias = {}
    for header in headers:
        by_alias.setdefault(_key(header), []).append(header)
    columns = {}
    for field, aliases in _ALIASES.items():
        for alias in aliases:
            matches = by_alias.get(alias, ())
            if len(matches) == 1:
                columns[field] = matches[0]
                break
    if "timestamp" not in columns and "date" not in columns and "time" in columns:
        columns["timestamp"] = columns.pop("time")
    for field, name in choices.items():
        if not name:
            columns.pop(field, None)
        elif name in headers:
            columns[field] = name
        else:
            raise ValueError(f"The mapped {field.replace('_', ' ')} column is missing from this file.")
    return columns


def _find_delimiter(first: str, requested: str, suffix: str) -> str:
    if requested != "auto":
        return requested
    choices = ["tab", "comma", "semicolon", "pipe"] if suffix == ".tsv" else list(_DELIMITERS)
    def score(name: str) -> int:
        try:
            return len(next(csv.reader([first], delimiter=_DELIMITERS[name], strict=True)))
        except csv.Error:
            return 0
    return max(choices, key=score)


def _display_name(label: str) -> str:
    stem = PurePosixPath(label).stem
    if PurePosixPath(stem).suffix.lower() in _TEXT_EXTENSIONS:
        stem = PurePosixPath(stem).stem
    return stem[:64]


def _delimited(stream: TextIO, suffix: str, options: _Options):
    first = ""
    header_lines = 0
    while not first.strip():
        first = stream.readline(_MAX_HEADER + 1)
        header_lines += 1
        if not first:
            raise ValueError("The historical file is empty.")
        if len(first) > _MAX_HEADER:
            raise ValueError("The historical file header is too long.")
    delimiter = _find_delimiter(first, options.delimiter, suffix)
    parsed = next(csv.reader([first], delimiter=_DELIMITERS[delimiter], strict=True))
    reader = csv.reader(stream, delimiter=_DELIMITERS[delimiter], strict=True)
    # A yfinance single-symbol export can prepend a second ticker row and an index name row.
    ticker = ""
    quote_fields = {"open", "high", "low", "close", "adjclose", "volume"}
    if len(parsed) >= 3 and _key(parsed[0]) == "price" and all(_key(name) in quote_fields for name in parsed[1:]):
        ticker_row, index_row = next(reader, []), next(reader, [])
        tickers = {value.strip() for value in ticker_row[1:] if value.strip()}
        if not ticker_row or _key(ticker_row[0]) != "ticker" or not index_row or _key(index_row[0]) not in {"date", "datetime"}:
            raise ValueError("Map a flat historical CSV with a timestamp, open, and close.")
        if len(tickers) != 1:
            raise ValueError("Export one instrument per historical file.")
        ticker = tickers.pop()
        parsed[0] = index_row[0]
    elif parsed and not parsed[0].strip():
        temporal = set().union(*(_ALIASES[name] for name in ("timestamp", "date", "time")))
        parsed[0] = "Index" if any(_key(name) in temporal for name in parsed[1:]) else "Timestamp"
    headers = _headers(parsed)

    def rows():
        for row in reader:
            if not row or len(row) == 1 and not row[0].strip():
                continue
            if len(row) != len(headers):
                raise ValueError(f"Row {reader.line_num + header_lines:,} does not match the file header.")
            yield reader.line_num + header_lines, row

    return headers, rows(), delimiter, ticker


def _json_records(stream: TextIO):
    try:
        records = json.load(stream)
    except (RecursionError, ValueError) as exc:
        raise ValueError("JSON history must be an array of objects with time and OHLC fields.") from exc
    if isinstance(records, dict):
        records = records.get("bars", records.get("data"))
    if not isinstance(records, list) or not records or not isinstance(records[0], dict):
        raise ValueError("JSON history must be a record array or an object containing bars or data.")
    keys = list(records[0])
    headers = _headers(keys)

    def rows():
        for line, record in enumerate(records, 1):
            if not isinstance(record, dict):
                raise ValueError(f"JSON record {line:,} must be an object.")
            yield line, [record.get(key) for key in keys]

    return headers, rows(), None, ""


@contextmanager
def _table(label: str, source: bytes | str | BinaryIO, options: _Options):
    with _contents(label, source) as (suffix, extracted), _text(extracted, suffix) as stream:
        try:
            fields = _json_records(stream) if suffix == ".json" else _delimited(stream, suffix, options)
            yield suffix.removeprefix("."), fields
        except csv.Error as exc:
            raise ValueError("Could not read the historical rows. Check the delimiter and quoting.") from exc


def inspect_research_data(name: str, source: bytes | str | BinaryIO, options: dict | None = None) -> dict:
    """Return mapping and sample rows from the leading portion of an export."""
    label = _label(name)
    config = _options(options)
    with _table(label, source, config) as (kind, (headers, rows, delimiter, ticker)):
        sample = [[None if value is None else str(value)[:120] for value in row] for _, row in islice(rows, 6)]
        return {"headers": headers, "columns": _columns(headers, config.columns), "sample": sample,
                "format": kind, "delimiter": delimiter, "instrument": config.instrument or ticker}


def _value(cell) -> str:
    if cell is None:
        return ""
    if type(cell) not in (str, int, float):
        raise ValueError("Mapped fields must contain text or numbers.")
    text = str(cell).strip()
    if len(text) > 120 or (text and not text.isprintable()):
        raise ValueError("A mapped field contains invalid text.")
    return text


def _price(cell, field: str, decimal: str, *, optional: bool = False) -> float | None:
    raw = cell
    if type(cell) not in (int, float):
        raw = _value(cell)
        if not raw and optional:
            return None
        if decimal == "comma":
            if "." in raw:
                raise ValueError(f"{field} uses an unexpected decimal separator.")
            raw = raw.replace(",", ".")
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"{field} must be a number.") from None
    if not isfinite(value) or value < 0 or (field != "volume" and not 0 < value <= _MAX_PRICE):
        label = "nonnegative" if field == "volume" else f"positive and at most {_MAX_PRICE:,}"
        raise ValueError(f"{field} must be finite and {label}.")
    return value


def _clock(raw: str) -> time:
    if raw.isdigit() and len(raw) in (3, 5):
        raw = "0" + raw
    return time.fromisoformat(raw)


def _local(moment: datetime, zone: tzinfo) -> datetime:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=zone)
        if isinstance(zone, ZoneInfo) and moment.utcoffset() != moment.replace(fold=1).utcoffset():
            raise ValueError("This local time is ambiguous or does not exist. Supply UTC or an explicit offset.")
    return moment.astimezone(timezone.utc)


def _date_part(text: str, fmt: str) -> date:
    if fmt in ("auto", "iso"):
        try:
            return date.fromisoformat(text)
        except ValueError:
            pass
    parts = _DATE_PARTS.fullmatch(text)
    if parts is None:
        raise ValueError("Use ISO dates or choose the date format matching the file.")
    a, b, c = parts.groups()
    first, second, third = map(int, (a, b, c))
    if len(a) == 4 and fmt in ("auto", "iso"):
        return date(first, second, third)
    if len(c) != 4 or fmt == "iso":
        raise ValueError("Use ISO dates or choose the date format matching the file.")
    if fmt == "us" or (fmt == "auto" and second > 12):
        return date(third, first, second)
    if fmt == "eu" or (fmt == "auto" and first > 12):
        return date(third, second, first)
    raise ValueError("Choose US or European date format for these dates.")


def _stamp(cell, time_cell, fmt: str, zone: tzinfo) -> date | datetime:
    raw, clock = _value(cell), _value(time_cell)
    if not raw:
        raise ValueError("A date or timestamp is required.")
    if fmt in _EPOCH_UNITS or (fmt == "auto" and not clock and _NUMERIC_TIME.fullmatch(raw)
                               and len(raw.lstrip("-").split(".")[0]) != 8):
        if clock or not _NUMERIC_TIME.fullmatch(raw):
            raise ValueError("Epoch timestamps must be numeric and occupy one column.")
        digits = len(raw.lstrip("-").split(".")[0])
        unit = _EPOCH_UNITS.get(fmt) or (1 if digits <= 11 else 1_000 if digits <= 14
                                         else 1_000_000 if digits <= 17 else 1_000_000_000)
        try:
            micros = int(Decimal(raw) * 1_000_000 / unit)
            return _EPOCH + timedelta(microseconds=micros)
        except (InvalidOperation, OverflowError):
            raise ValueError("The epoch timestamp lies outside the supported date range.") from None
    if fmt not in _TIMESTAMP_FORMATS:
        if clock and not any("%" + key in fmt for key in ("H", "I", "M", "S", "T", "X", "c")):
            return _local(datetime.combine(datetime.strptime(raw, fmt).date(), _clock(clock)), zone)
        moment = datetime.strptime(raw + (" " + clock if clock else ""), fmt)
        if clock or any("%" + key in fmt for key in ("H", "I", "M", "S", "T", "X", "c", "z")):
            return _local(moment, zone)
        return moment.date()
    if not clock and fmt in ("auto", "iso") and ("T" in raw or " " in raw):
        try:
            moment = datetime.fromisoformat(raw)
        except ValueError:
            pass
        else:
            return _local(moment, zone)
    if not clock:
        raw, _, clock = raw.replace("T", " ", 1).partition(" ")
    day = _date_part(raw, fmt)
    return _local(datetime.combine(day, _clock(clock.strip())), zone) if clock.strip() else day


def _fields(headers: list[str], options: _Options) -> dict[str, int]:
    columns = _columns(headers, options.columns)
    if "timestamp" in columns:
        columns.pop("date", None)
        columns.pop("time", None)
    if not (("timestamp" in columns or "date" in columns) and {"open", "close"} <= columns.keys()):
        raise ValueError("Map a timestamp or date, an open price, and a close price before importing.")
    if ("high" in columns) != ("low" in columns):
        raise ValueError("Map high and low together, or omit both.")
    if len(set(columns.values())) != len(columns):
        raise ValueError("Use a different source column for each mapped field.")
    return {key: headers.index(column) for key, column in columns.items()}


def _bar(row: list, fields: dict[str, int], instrument: str, options: _Options) -> Bar:
    def get(key):
        index = fields.get(key)
        return row[index] if index is not None else None

    stamp = _stamp(get("timestamp") if "timestamp" in fields else get("date"), get("time"),
                   options.timestamp_format, options.zone)
    contract = _value(get("contract")) if "contract" in fields else instrument
    if not contract:
        raise ValueError("A mapped contract cannot be blank.")
    return Bar(
        stamp, contract, _price(get("open"), "open", options.decimal), _price(get("close"), "close", options.decimal),
        roll_exit_open=_price(get("roll_exit_open"), "roll exit open", options.decimal, optional=True),
        high=_price(get("high"), "high", options.decimal, optional=True),
        low=_price(get("low"), "low", options.decimal, optional=True), tick_size=None,
        volume=_price(get("volume"), "volume", options.decimal, optional=True),
    )


def _check_step(earlier: Bar, later: Bar) -> None:
    if earlier.contract != later.contract and later.roll_exit_open is None:
        raise ValueError("A contract change needs the outgoing contract's open in roll_exit_open. "
                         "Use one symbol for a continuous price series.")
    if earlier.contract == later.contract and later.roll_exit_open is not None:
        raise ValueError("Only include a roll_exit_open on a contract change.")


@dataclass(slots=True)
class _Bucket:
    key: tuple[int, str]
    first: Bar
    last: Bar
    high: float | None
    low: float | None
    volume: float | None

    @classmethod
    def from_bar(cls, key: tuple[int, str], bar: Bar):
        return cls(key, bar, bar, bar.high, bar.low, bar.volume)

    def add(self, bar: Bar, descending: bool) -> None:
        if descending:
            self.first = bar
        else:
            self.last = bar
        self.high = max(self.high, bar.high) if self.high is not None and bar.high is not None else None
        self.low = min(self.low, bar.low) if self.low is not None and bar.low is not None else None
        self.volume = self.volume + bar.volume if self.volume is not None and bar.volume is not None else None

    def bar(self) -> Bar:
        return Bar(self.first.session, self.first.contract, self.first.open, self.last.close, self.first.roll_exit_open,
                   self.high, self.low, tick_size=None, volume=self.volume)


def _bucket_key(bar: Bar, minutes: int) -> tuple[int, str]:
    offset = bar.session - _MINUTE_EPOCH
    return (offset.days * 1440 + offset.seconds // 60) // minutes, bar.contract


def _history(rows: Iterator, fields: dict[str, int], instrument: str, options: _Options):
    bars = []
    count = 0
    previous = None
    bucket = None
    ascending = None
    for line, row in rows:
        count += 1
        if count > MAX_INPUT_ROWS:
            raise ValueError(f"Each history is limited to {MAX_INPUT_ROWS:,} source bars.")
        try:
            bar = _bar(row, fields, instrument, options)
            intraday = isinstance(bar.session, datetime)
            if previous is not None:
                if type(previous.session) is not type(bar.session):
                    raise ValueError("Use either daily dates or timestamps throughout one file.")
                if previous.session == bar.session:
                    raise ValueError("Two bars have the same timestamp. Export one instrument with unique bars.")
                step = previous.session < bar.session
                if ascending is not None and step != ascending:
                    raise ValueError("Sort the file by timestamp, oldest first or newest first.")
                ascending = step
                earlier, later = (previous, bar) if ascending else (bar, previous)
                _check_step(earlier, later)
            if options.aggregate_minutes and intraday:
                key = _bucket_key(bar, options.aggregate_minutes)
                if bucket is None or key != bucket.key:
                    if bucket is not None:
                        bars.append(bucket.bar())
                    bucket = _Bucket.from_bar(key, bar)
                else:
                    bucket.add(bar, ascending is False)
            else:
                bars.append(bar)
            previous = bar
        except (OverflowError, ValueError) as exc:
            raise ValueError(f"Row {line:,}: {exc}") from None
        if len(bars) > MAX_BARS:
            raise ValueError(f"The normalized history exceeds {MAX_BARS:,} bars. Pick a larger aggregation interval.")
    if bucket is not None:
        bars.append(bucket.bar())
    if len(bars) > MAX_BARS:
        raise ValueError(f"The normalized history exceeds {MAX_BARS:,} bars. Pick a larger aggregation interval.")
    if len(bars) < 2:
        raise ValueError("A historical dataset needs at least two bars after aggregation.")
    if ascending is False:
        bars.reverse()
    if bars[0].roll_exit_open is not None:
        raise ValueError("Leave roll_exit_open blank on the earliest bar.")
    return tuple(bars), count


def _describe(bars: tuple[Bar, ...], instrument: str, aggregate_minutes: int):
    digest = sha256(instrument.encode("utf-8") + b"\n")
    frequencies = Counter()
    previous = None
    for bar in bars:
        record = (bar.session.isoformat(), bar.contract, bar.open, bar.close, bar.roll_exit_open,
                  bar.high, bar.low, bar.volume)
        digest.update(json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n")
        if previous is not None:
            delta = (bar.session - previous).total_seconds()
            frequencies[delta] += 1
        previous = bar.session
    interval, times = frequencies.most_common(1)[0]
    if aggregate_minutes and isinstance(bars[0].session, datetime):
        interval = float(aggregate_minutes * 60)
    elif times * 2 < len(bars) - 1:
        interval = None
    return digest.hexdigest(), interval


def parse_research_data(name: str, source: bytes | str | BinaryIO, options: dict | None = None) -> ImportedBars:
    """Validate chronological chart history and optionally aggregate UTC buckets."""
    label = _label(name)
    config = _options(options)
    with _table(label, source, config) as (kind, (headers, rows, _, ticker)):
        instrument = config.instrument or ticker or _display_name(label)
        bars, count = _history(rows, _fields(headers, config), instrument, config)
    if not config.instrument and not ticker and all(bar.contract == bars[0].contract for bar in bars):
        instrument = bars[0].contract
    aggregation = config.aggregate_minutes if isinstance(bars[0].session, datetime) else 0
    fingerprint, interval = _describe(bars, instrument, aggregation)
    return ImportedBars(label, instrument, bars, fingerprint, interval, count,
                        kind, config.timezone, aggregation)
