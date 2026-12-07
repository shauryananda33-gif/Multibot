"""Dated NSE/BSE futures backtesting gatekeeper.

Strictly enforces real dated historical futures contracts.
Never substitutes index spot candles for futures P&L.
"""
from __future__ import annotations

import glob
from pathlib import Path
from typing import Any

from nse_data.catalog import default_fno_dir


class DataUnavailableError(RuntimeError):
    """Raised when required dated historical futures data is not present."""


def check_dated_futures_available(
    symbol: str,
    fno_dir: str | Path | None = None,
) -> list[str]:
    sym = symbol.strip().upper()
    fdir = Path(fno_dir) if fno_dir else default_fno_dir()
    return sorted(glob.glob(str(fdir / "futures" / sym / "*.parquet")))


def run_futures_backtest(
    cfg: dict[str, Any],
    *,
    fno_dir: str | Path | None = None,
) -> dict[str, Any]:
    symbol = str(cfg.get("symbol") or "NIFTY").strip().upper()
    files = check_dated_futures_available(symbol, fno_dir=fno_dir)
    if not files:
        raise DataUnavailableError(
            f"Dated historical futures dataset unavailable for {symbol} under data/fno/futures/{symbol}/. "
            "Spot-proxy substitution is disabled to preserve financial accuracy."
        )
    raise DataUnavailableError(
        f"Dated futures contract runner requires contract-master roll mapping for {len(files)} files."
    )
