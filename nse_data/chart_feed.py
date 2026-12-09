"""Unified stored-data chart feed: one bar contract for every asset we hold.

Sources, all read-only and never modified:

* ``data/fno/index/<SYMBOL>.parquet``              1-minute index bars
* ``data/fno/options/<SYMBOL>/<expiry>.parquet``    1-minute option bars
* ``data/candles/<SYMBOL>__<tf>.csv``               5m / 30m / 1h / 1d bars

No broker, exchange or market-data API is called from this module. A request
for an interval or contract the dataset does not hold fails with an explicit
``ValueError``/``FileNotFoundError`` instead of being filled in from another
source.

Bar contract (what the chart engine consumes)::

    {"time": <UTC seconds>, "open": .., "high": .., "low": .., "close": ..,
     "volume": <int>, "oi": <int, option series only>}

Duplicate exact records are resolved with exactly one policy everywhere:

    KEEP_HIGHEST_VOLUME_THEN_OI_THEN_CLOSE

i.e. per bar timestamp, keep the row with the highest volume, then the highest
open interest, then the highest close. This matches
``nse_data.catalog.query_chart_candles``.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from config import DATA_DIR
from nse_data.catalog import DATASET_PROVENANCE, SUPPORTED_SYMBOLS, open_duckdb

logger = logging.getLogger(__name__)

CSV_DIR = Path(DATA_DIR) / "candles"
FNO_DIR = Path(os.getenv("MULTIBOT_FNO_DIR") or (Path(DATA_DIR) / "fno"))
INDEX_DIR = FNO_DIR / "index"
OPTIONS_DIR = FNO_DIR / "options"

INDEX_ASSETS: tuple[str, ...] = tuple(SUPPORTED_SYMBOLS)

INTERVAL_SECONDS: dict[str, int] = {
    "1m": 60,
    "3m": 180,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "4h": 14400,
    "1d": 86400,
    "1w": 604800,
}
INTRADAY_INTERVALS: tuple[str, ...] = ("1m", "3m", "5m", "15m", "30m", "1h", "4h")

# Engine codes (what a DataFeed request carries) mapped to our tokens.
_ENGINE_INTERVAL_ALIASES: dict[str, str] = {
    "D": "1d",
    "1D": "1d",
    "W": "1w",
    "1W": "1w",
    "60": "1h",
    "240": "4h",
}

IST_OFFSET = 19800
SESSION_OPEN_IST = 33300  # 09:15 IST in seconds of day
SESSION_CLOSE_IST = 55740  # 15:29 IST
SESSION_ANCHOR_UTC = 13500  # 03:45 UTC == 09:15 IST

#: exchanges whose bars must stay inside the 09:15-15:29 IST session
SESSION_EXCHANGES = frozenset({"NSE", "IDX", "NFO"})

OPTION_TOKEN_RE = re.compile(r"^(?P<symbol>[A-Z]+)\|(?P<expiry>\d{4}-\d{2}-\d{2})\|(?P<strike>\d+)\|(?P<otype>CE|PE)$")
_SAFE_SYMBOL_RE = re.compile(r"^[A-Za-z0-9^.=_\-|]+$")
_SAFE_EXPIRY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_MAX_BARS = 20000
_ASSET_TTL_SECONDS = 60.0

_cache_lock = threading.Lock()
_asset_cache: tuple[float, dict[str, Any]] | None = None
_strike_cache: dict[tuple[str, str], list[int]] = {}


# --------------------------------------------------------------------------- #
# interval helpers
# --------------------------------------------------------------------------- #
def normalize_interval(value: str | None) -> str:
    """Accept ``5m``/``D``/``1D`` and return our canonical token."""
    token = str(value or "").strip()
    if not token:
        raise ValueError("interval is required")
    token = _ENGINE_INTERVAL_ALIASES.get(token, token)
    if token in INTERVAL_SECONDS:
        return token
    lowered = token.lower()
    if lowered in INTERVAL_SECONDS:
        return lowered
    raise ValueError(f"Unsupported interval: {token}")


def _seconds(token: str) -> int:
    return INTERVAL_SECONDS[token]


# --------------------------------------------------------------------------- #
# asset discovery
# --------------------------------------------------------------------------- #
def _display_name(symbol: str) -> str:
    name = symbol
    if name.startswith("^"):
        name = name[1:]
    for suffix in (".NS", ".BO", "=X", "-USD", "=F"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
            break
    return name.upper()


def classify_symbol(symbol: str) -> tuple[str, str]:
    """Return ``(kind, exchange)`` for a stored CSV symbol."""
    if symbol.startswith("^"):
        return "index", "YF"
    if symbol.endswith("=X"):
        return "forex", "FX"
    if symbol.endswith("-USD"):
        return "crypto", "CRYPTO"
    if symbol.endswith("=F"):
        return "commodity", "COMMODITY"
    return "equity", "NSE"


def _csv_index() -> dict[str, set[str]]:
    """``{symbol: {tf, ...}}`` from the CSV store, filename only."""
    found: dict[str, set[str]] = {}
    if not CSV_DIR.is_dir():
        return found
    for path in CSV_DIR.glob("*__*.csv"):
        symbol, _, tf = path.stem.partition("__")
        if symbol and tf in INTERVAL_SECONDS:
            found.setdefault(symbol, set()).add(tf)
    return found


def _option_expiries(symbol: str) -> list[str]:
    folder = OPTIONS_DIR / symbol
    if not folder.is_dir():
        return []
    out = []
    for path in folder.glob("*.parquet"):
        if _SAFE_EXPIRY_RE.match(path.stem):
            out.append(path.stem)
    return sorted(out)


def list_assets(*, max_age: float = _ASSET_TTL_SECONDS) -> dict[str, Any]:
    """Every asset the dataset can chart, with the intervals it can serve."""
    global _asset_cache
    now = time.monotonic()
    with _cache_lock:
        if _asset_cache and now - _asset_cache[0] < max_age:
            return _asset_cache[1]

    assets: list[dict[str, Any]] = []
    for symbol, tfs in sorted(_csv_index().items()):
        kind, exchange = classify_symbol(symbol)
        intervals = [tf for tf in INTERVAL_SECONDS if tf in tfs]
        # A stored daily file can serve a weekly bar; an intraday file can serve
        # any coarser intraday interval up to the session length.
        if "1d" in tfs and "1w" not in intervals:
            intervals.append("1w")
        finest = min(tfs, key=_seconds) if tfs else None
        if finest and _seconds(finest) < 86400:
            for candidate in INTRADAY_INTERVALS:
                if _seconds(candidate) >= _seconds(finest) and candidate not in intervals:
                    intervals.append(candidate)
        assets.append(
            {
                "symbol": symbol,
                "exchange": exchange,
                "name": _display_name(symbol),
                "kind": kind,
                "source": "csv",
                "native_timeframe": finest,
                "intervals": sorted(set(intervals), key=_seconds),
            }
        )

    for symbol in INDEX_ASSETS:
        if not (INDEX_DIR / f"{symbol}.parquet").is_file():
            continue
        assets.append(
            {
                "symbol": symbol,
                "exchange": "IDX",
                "name": symbol,
                "kind": "index",
                "source": "parquet",
                "native_timeframe": "1m",
                "intervals": list(INTERVAL_SECONDS),
            }
        )

    options = {symbol: _option_expiries(symbol) for symbol in INDEX_ASSETS}
    payload = {
        "ok": True,
        "assets": assets,
        "intervals": list(INTERVAL_SECONDS),
        "session": "09:15-15:29 IST for NSE/IDX/NFO, 24h for FX/CRYPTO/COMMODITY",
        "options": {symbol: {"expiries": expiries, "types": ["CE", "PE"]} for symbol, expiries in options.items()},
        "provenance": DATASET_PROVENANCE,
    }
    with _cache_lock:
        _asset_cache = (now, payload)
    return payload


def available_intervals(symbol: str, exchange: str) -> list[str]:
    exchange = str(exchange or "").upper()
    if exchange in ("IDX", "NFO"):
        return list(INTERVAL_SECONDS)
    for asset in list_assets()["assets"]:
        if asset["symbol"] == symbol and asset["exchange"] == exchange:
            return list(asset["intervals"])
    return []


# --------------------------------------------------------------------------- #
# SQL pieces
# --------------------------------------------------------------------------- #
def _session_predicate(column: str) -> str:
    return (
        f"(((CAST(EPOCH({column}) AS BIGINT) + {IST_OFFSET}) % 86400) "
        f"BETWEEN {SESSION_OPEN_IST} AND {SESSION_CLOSE_IST})"
    )


def _bucket_expr(epoch_col: str, interval: str, session: bool) -> str:
    """Bucket an epoch-seconds column. ``epoch_col`` is already BIGINT UTC seconds."""
    if interval in ("1d", "1w"):
        unit = "day" if interval == "1d" else "week"
        if session:
            return (
                f"CAST(EPOCH(DATE_TRUNC('{unit}', to_timestamp({epoch_col}) AT TIME ZONE 'Asia/Kolkata') "
                f"AT TIME ZONE 'Asia/Kolkata') AS BIGINT)"
            )
        return f"CAST(EPOCH(DATE_TRUNC('{unit}', to_timestamp({epoch_col}))) AS BIGINT)"
    width = _seconds(interval)
    anchor = SESSION_ANCHOR_UTC if session else 0
    return (
        f"(CAST(FLOOR(({epoch_col} - {anchor}) / {width}.0) AS BIGINT)"
        f" * {width} + {anchor})"
    )


def _dedup_clause() -> str:
    return (
        "QUALIFY ROW_NUMBER() OVER ("
        "PARTITION BY ts ORDER BY COALESCE(volume, -1) DESC, "
        "COALESCE(open_interest, -1) DESC, close DESC"
        ") = 1"
    )


def _csv_columns(path: Path) -> set[str]:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as handle:
            header = handle.readline()
    except OSError:
        return set()
    return {part.strip().lower() for part in header.split(",")}


def _framed(
    source_sql: str,
    *,
    interval: str,
    session: bool,
    start_ts: int | None,
    end_ts: int | None,
    count_back: int | None,
    include_oi: bool,
    has_volume: bool = True,
    extra_where: str | None = None,
) -> tuple[str, list[Any]]:
    """Build the dedupe -> bucket -> aggregate query for one source."""
    where = []
    params: list[Any] = []
    if start_ts is not None:
        where.append("CAST(EPOCH(timestamp) AS BIGINT) >= ?")
        params.append(int(start_ts))
    if end_ts is not None:
        where.append("CAST(EPOCH(timestamp) AS BIGINT) <= ?")
        params.append(int(end_ts))
    if session and interval not in ("1d", "1w"):
        where.append(_session_predicate("timestamp"))
    if extra_where:
        where.append(extra_where)
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""

    bucket = _bucket_expr("ts", interval, session)
    # A daily or weekly bar is a whole session, so a clock filter would drop a
    # file whose rows are stamped at one fixed time of day (our CSV daily bars
    # are stamped 05:30 IST). The bucket alone is the right window there.
    oi_pick = "LAST(open_interest ORDER BY src_ts) AS oi" if include_oi else "NULL::BIGINT AS oi"
    oi_col = ", open_interest" if include_oi else ", NULL::BIGINT AS open_interest"
    vol_sel = "volume" if has_volume else "0::BIGINT AS volume"
    # Every request is bucketed; a 1m request buckets to itself.
    sql = f"""
        WITH base AS (
            SELECT CAST(EPOCH(timestamp) AS BIGINT) AS ts, open, high, low, close, {vol_sel}{oi_col}
            FROM {source_sql}{where_sql}
        ),
        dedup AS (
            SELECT * FROM base
            {_dedup_clause()}
        ),
        bucketed AS (
            SELECT ts AS src_ts, {bucket} AS bts, open, high, low, close, volume, open_interest
            FROM dedup
        )
        SELECT
            bts,
            FIRST(open ORDER BY src_ts) AS open_px,
            MAX(high) AS high_px,
            MIN(low) AS low_px,
            LAST(close ORDER BY src_ts) AS close_px,
            SUM(COALESCE(volume, 0))::BIGINT AS vol_sum,
            {oi_pick}
        FROM bucketed
        GROUP BY bts
        ORDER BY bts {'DESC' if count_back else 'ASC'}
        {('LIMIT ' + str(int(count_back))) if count_back else ''}
    """
    return sql, params


def _rows_to_bars(rows: list[tuple[Any, ...]], *, reverse: bool) -> list[dict[str, Any]]:
    if reverse:
        rows = list(reversed(rows))
    bars: list[dict[str, Any]] = []
    for bts, open_px, high_px, low_px, close_px, vol, oi in rows:
        if bts is None or open_px is None or close_px is None:
            continue
        bar: dict[str, Any] = {
            "time": int(bts),
            "open": float(open_px),
            "high": float(high_px),
            "low": float(low_px),
            "close": float(close_px),
            "volume": int(vol or 0),
        }
        if oi is not None:
            bar["oi"] = int(oi)
        bars.append(bar)
    return bars


# --------------------------------------------------------------------------- #
# source resolution
# --------------------------------------------------------------------------- #
def parse_option_token(symbol: str) -> tuple[str, str, int, str]:
    match = OPTION_TOKEN_RE.match(str(symbol or "").strip())
    if not match:
        raise ValueError(
            "Option contract symbol must look like NIFTY|2026-04-28|24000|CE"
        )
    underlying = match.group("symbol")
    if underlying not in INDEX_ASSETS:
        raise ValueError(f"Option contracts exist for {', '.join(INDEX_ASSETS)} only; got {underlying}")
    return underlying, match.group("expiry"), int(match.group("strike")), match.group("otype")


def option_token(symbol: str, expiry: str, strike: int | str, option_type: str) -> str:
    return f"{symbol.upper()}|{expiry}|{int(strike)}|{option_type.upper()}"


def _csv_path(symbol: str, interval: str) -> Path:
    return CSV_DIR / f"{symbol}__{interval}.csv"


def _csv_base_interval(symbol: str, interval: str) -> tuple[Path, str]:
    """Pick the stored CSV file a request is served (or derived) from."""
    available = sorted(_csv_index().get(symbol, set()), key=_seconds)
    if not available:
        raise FileNotFoundError(f"No stored candles for {symbol}")
    if interval in available:
        return _csv_path(symbol, interval), interval
    if interval == "1w" and "1d" in available:
        return _csv_path(symbol, "1d"), "1d"
    finer = [tf for tf in available if _seconds(tf) <= _seconds(interval)]
    if not finer:
        raise ValueError(
            f"{interval} is finer than the stored data for {symbol}; stored: {', '.join(available)}"
        )
    base = max(finer, key=_seconds)
    return _csv_path(symbol, base), base


def _resolve_source(symbol: str, exchange: str, interval: str) -> dict[str, Any]:
    exchange = str(exchange or "").upper()
    if not _SAFE_SYMBOL_RE.match(str(symbol or "")):
        raise ValueError("Invalid symbol")
    if exchange == "NFO":
        underlying, expiry, strike, otype = parse_option_token(symbol)
        if not _SAFE_EXPIRY_RE.match(expiry):
            raise ValueError("Invalid expiry")
        path = OPTIONS_DIR / underlying / f"{expiry}.parquet"
        if not path.is_file():
            raise FileNotFoundError(f"Option Parquet missing for {underlying} {expiry}")
        return {
            "kind": "option",
            "path": path,
            "session": True,
            "include_oi": True,
            "where": f"strike = {int(strike)} AND option_type = '{otype}'",
            "underlying": underlying,
        }
    if exchange in ("IDX", "") and str(symbol).upper() in INDEX_ASSETS:
        path = INDEX_DIR / f"{str(symbol).upper()}.parquet"
        if not path.is_file():
            raise FileNotFoundError(f"Index Parquet missing for {symbol}")
        return {"kind": "index", "path": path, "session": True, "include_oi": False, "where": None}
    path, base = _csv_base_interval(str(symbol), interval)
    kind, csv_exchange = classify_symbol(str(symbol))
    if exchange and exchange not in (csv_exchange, "CSV"):
        raise ValueError(f"{symbol} is stored on exchange {csv_exchange}, not {exchange}")
    return {
        "kind": "csv",
        "path": path,
        "session": csv_exchange in SESSION_EXCHANGES,
        "include_oi": False,
        "where": None,
        "base_interval": base,
        "csv_exchange": csv_exchange,
        "asset_kind": kind,
        "has_volume": "volume" in _csv_columns(path),
    }

# --------------------------------------------------------------------------- #
# public API
# --------------------------------------------------------------------------- #
def load_bars(
    symbol: str,
    exchange: str,
    interval: str,
    *,
    start_ts: int | None = None,
    end_ts: int | None = None,
    count_back: int | None = None,
) -> dict[str, Any]:
    """Bars for one asset, deduplicated and bucketed to ``interval``."""
    token = normalize_interval(interval)
    source = _resolve_source(symbol, exchange, token)
    if count_back is not None:
        try:
            count_back = max(1, min(int(count_back), _MAX_BARS))
        except (TypeError, ValueError):
            raise ValueError("countback must be a whole number") from None

    if source["kind"] == "csv":
        source_sql = f"read_csv_auto('{source['path']}', header=true)"
        interval_for_sql = token
    else:
        source_sql = f"read_parquet('{source['path']}')"
        interval_for_sql = token

    sql, params = _framed(
        source_sql,
        interval=interval_for_sql,
        session=bool(source["session"]),
        start_ts=start_ts,
        end_ts=end_ts,
        count_back=count_back,
        include_oi=bool(source["include_oi"]),
        has_volume=bool(source.get("has_volume", True)),
        extra_where=source["where"],
    )
    con = open_duckdb()
    try:
        rows = con.execute(sql, params).fetchall()
    finally:
        con.close()
    bars = _rows_to_bars(rows, reverse=bool(count_back))
    if token in ("1d", "1w"):
        session_label = "IST day bucket" if source["session"] else "UTC day bucket"
    else:
        session_label = "09:15-15:29 IST" if source["session"] else "24h"
    return {
        "ok": True,
        "symbol": symbol,
        "exchange": exchange or source.get("csv_exchange", ""),
        "interval": token,
        "source_kind": source["kind"],
        "stored_file": source["path"].name,
        "session": session_label,
        "dedup_policy": "KEEP_HIGHEST_VOLUME_THEN_OI_THEN_CLOSE",
        "count": len(bars),
        "bars": bars,
    }


def distinct_strikes(symbol: str, expiry: str) -> list[int]:
    """Strikes present in one stored expiry file (cached, no market data)."""
    underlying, parsed_expiry, _, _ = parse_option_token(option_token(symbol, expiry, 0, "CE"))
    key = (underlying, parsed_expiry)
    cached = _strike_cache.get(key)
    if cached:
        return cached
    path = OPTIONS_DIR / underlying / f"{parsed_expiry}.parquet"
    if not path.is_file():
        raise FileNotFoundError(f"Option Parquet missing for {underlying} {parsed_expiry}")
    con = open_duckdb()
    try:
        rows = con.execute(
            f"SELECT DISTINCT strike FROM read_parquet('{path}') ORDER BY strike"
        ).fetchall()
    finally:
        con.close()
    strikes = [int(row[0]) for row in rows if row[0] is not None]
    _strike_cache[key] = strikes
    return strikes


def _match_asset(asset: dict[str, Any], needle: str) -> bool:
    return needle in asset["symbol"].lower() or needle in asset["name"].lower()


def search_assets(query: str, *, limit: int = 40) -> dict[str, Any]:
    """Symbol lookup for the chart's search box: stored assets + option tokens."""
    needle = str(query or "").strip().lower()
    limit = max(1, min(int(limit or 40), 100))
    matches: list[dict[str, Any]] = []
    for asset in list_assets()["assets"]:
        if not needle or _match_asset(asset, needle):
            matches.append(
                {
                    "symbol": asset["symbol"],
                    "exchange": asset["exchange"],
                    "name": asset["name"],
                    "kind": asset["kind"],
                    "intervals": asset["intervals"],
                }
            )
        if len(matches) >= limit:
            break

    # Option contracts: only the three nearest stored expiries per index, so a
    # search never walks hundreds of files.
    for underlying in INDEX_ASSETS:
        if len(matches) >= limit:
            break
        if needle and underlying.lower() not in needle:
            continue
        expiries = _option_expiries(underlying)[-3:]
        for expiry in reversed(expiries):
            if len(matches) >= limit:
                break
            digits = re.findall(r"\d{4,5}", needle)
            strikes: list[int] = []
            try:
                strikes = distinct_strikes(underlying, expiry)
            except (FileNotFoundError, ValueError):
                continue
            wanted = [int(d) for d in digits if len(d) in (4, 5)]
            if wanted:
                strikes = [s for s in strikes if any(str(w) in str(s) for w in wanted)]
            for strike in strikes[: max(6, limit - len(matches))]:
                for otype in ("CE", "PE"):
                    token = option_token(underlying, expiry, strike, otype)
                    matches.append(
                        {
                            "symbol": token,
                            "exchange": "NFO",
                            "name": f"{underlying} {expiry} {strike} {otype}",
                            "kind": "option",
                            "intervals": list(INTERVAL_SECONDS),
                        }
                    )
                    if len(matches) >= limit:
                        break
                if len(matches) >= limit:
                    break
    return {"ok": True, "query": query, "count": len(matches), "matches": matches}
