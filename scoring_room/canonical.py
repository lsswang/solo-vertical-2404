from __future__ import annotations

import dataclasses
import hashlib
import json
import re
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any


def D(value: Any) -> Decimal:
    """Convert JSON-ish numeric input to an exact Decimal."""
    if isinstance(value, Decimal):
        return value
    if value is None:
        raise ValueError("numeric value is required")
    return Decimal(str(value))


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical_text(obj: Any) -> str:
    """Stable JSON text used for hashing declarations and batches."""
    return json.dumps(
        obj,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=lambda x: format(x, "f") if isinstance(x, Decimal) else str(x),
    )


def sha256_json(obj: Any) -> str:
    return sha256_text(canonical_text(obj))


def json_safe(obj: Any) -> Any:
    """Coerce values for *display* JSON (CLI stdout).

    Decimal is intentionally rendered as a float here: this path is only for
    human/tool output where the existing contract compares numeric values
    loosely. Persistence must use :func:`json_dumps_exact` / :func:`read_json`
    so ledger thresholds keep their full Decimal precision across disk
    round-trips (the D1_REOPEN contract).
    """
    if isinstance(obj, Decimal):
        return float(obj)
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {k: json_safe(v) for k, v in dataclasses.asdict(obj).items()}
    if isinstance(obj, dict):
        return {str(k): json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [json_safe(v) for v in obj]
    if isinstance(obj, Path):
        return str(obj)
    return obj


# Marker wrapping an exact Decimal before json.dumps runs.  The marker is a
# quoted string so the stdlib encoder accepts it; the post-process step strips
# the quotes and restores the Decimal's exact ``format(..., "f")`` literal as
# a bare JSON number.  The token is private and never appears in domain data.
_DECIMAL_TOKEN = "@@SCORING_ROOM_DECIMAL@@"
_DECIMAL_SUFFIX = "@@"
_DECIMAL_LITERAL_RE = re.compile(
    r'"'
    + re.escape(_DECIMAL_TOKEN)
    + r"(-?(?:\d+(?:\.\d*)?|\.\d+))"
    + re.escape(_DECIMAL_SUFFIX)
    + r'"'
)


def _prepare_exact(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return f"{_DECIMAL_TOKEN}{format(obj, 'f')}{_DECIMAL_SUFFIX}"
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {k: _prepare_exact(v) for k, v in dataclasses.asdict(obj).items()}
    if isinstance(obj, dict):
        return {str(k): _prepare_exact(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [_prepare_exact(v) for v in obj]
    if isinstance(obj, Path):
        return str(obj)
    return obj


def json_dumps_exact(obj: Any, *, indent: int | None = 2, ensure_ascii: bool = False) -> str:
    """Serialize like ``json.dumps`` but keep Decimal values as exact literals."""
    text = json.dumps(_prepare_exact(obj), ensure_ascii=ensure_ascii, indent=indent)
    return _DECIMAL_LITERAL_RE.sub(lambda match: match.group(1), text)


def write_json(path: str | Path, obj: Any) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json_dumps_exact(obj, indent=2) + "\n",
        encoding="utf-8",
    )
    tmp.replace(path)
    return path


def read_json(path: str | Path) -> Any:
    """Read a JSON ledger file.

    Floating-point literals are parsed as :class:`Decimal` so that persisted
    thresholds/losses reopen with exactly the precision they were written
    with.  Integer literals stay ``int`` and are accepted everywhere via
    :func:`D` (which also normalizes reloaded numeric values).
    """
    return json.loads(
        Path(path).read_text(encoding="utf-8"),
        parse_float=Decimal,
    )


def decimal_text(value: Decimal | float | int | str) -> str:
    return format(D(value), "f")
