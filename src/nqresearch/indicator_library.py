"""Store the Pine sources for local chart indicators."""

from hashlib import sha256
from importlib.resources import files
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import Lock

from .chart_indicators import CHART_INDICATOR_MAX_BYTES, compile_indicator


MAX_INDICATORS = 24
_INDICATOR_ID = re.compile(r"[0-9a-f]{64}")


class IndicatorLibrary:
    """Share compiled, display-only indicator definitions across chart windows."""

    def __init__(self, directory: Path | None = None) -> None:
        self._directory = directory
        self._lock = Lock()
        self._indicators: dict[str, dict] = {}
        self._example = files("nqresearch").joinpath("examples", "live-indicators.pine").read_text(encoding="utf-8")
        if directory is not None and directory.exists():
            self._restore(directory)

    @staticmethod
    def _compile(source: str) -> tuple[dict, bytes]:
        if not isinstance(source, str):
            raise ValueError("Provide Pine Script text or upload a .pine file.")
        try:
            encoded = source.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("Pine Script must be valid UTF-8.") from None
        if len(encoded) > CHART_INDICATOR_MAX_BYTES:
            raise ValueError(f"Indicator scripts must be at most {CHART_INDICATOR_MAX_BYTES:,} bytes.")
        digest = sha256(encoded).hexdigest()
        return {**compile_indicator(source), "id": digest}, encoded

    def _restore(self, directory: Path) -> None:
        for path in sorted(directory.glob("*.pine")):
            if len(self._indicators) >= MAX_INDICATORS:
                break
            if _INDICATOR_ID.fullmatch(path.stem) is None or path.is_symlink() or not path.is_file():
                continue
            try:
                with path.open("rb") as stream:
                    source = stream.read(CHART_INDICATOR_MAX_BYTES + 1).decode("utf-8")
                indicator, _ = self._compile(source)
            except (ValueError, OSError):
                continue
            if indicator["id"] == path.stem:
                self._indicators[path.stem] = indicator

    def catalog(self) -> dict:
        with self._lock:
            return {"indicators": list(self._indicators.values()), "example": self._example}

    def import_source(self, source: str) -> dict:
        indicator, encoded = self._compile(source)
        key = indicator["id"]
        with self._lock:
            if key not in self._indicators:
                if len(self._indicators) >= MAX_INDICATORS:
                    raise ValueError(f"Remove an indicator before importing more than {MAX_INDICATORS} scripts.")
                if self._directory is not None:
                    self._save(key, encoded)
                self._indicators[key] = indicator
            return {"indicator": self._indicators[key]}

    def _save(self, key: str, encoded: bytes) -> None:
        directory = self._directory
        assert directory is not None
        directory.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with NamedTemporaryFile(dir=directory, prefix=".indicator-", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(directory / f"{key}.pine")
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def remove(self, key: str) -> dict:
        if not isinstance(key, str) or _INDICATOR_ID.fullmatch(key) is None:
            raise ValueError("Choose a saved indicator to remove.")
        with self._lock:
            if key in self._indicators:
                if self._directory is not None:
                    (self._directory / f"{key}.pine").unlink(missing_ok=True)
                del self._indicators[key]
        return {"id": key}
