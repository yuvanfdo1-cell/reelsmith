"""Load the configured watchlist from CSVs, validating every file (fail closed per symbol)."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from .config import AppConfig
from .data import DataError, DataQuality, load_csv
from .market import parse_interval


def load_dir(app: AppConfig, directory: Path) -> tuple[dict[str, pd.DataFrame], dict[str, DataQuality], dict[str, str]]:
    frames, quality, errors = {}, {}, {}
    for sym, ac in app.watchlist.items():
        path = Path(directory) / f"{sym}.csv"
        if not path.exists():
            errors[sym] = f"missing file {path.name}"
            continue
        try:
            df, q = load_csv(path, parse_interval(app.interval_for(sym)), ac)
        except DataError as e:
            errors[sym] = str(e)
            continue
        frames[sym], quality[sym] = df, q
    return frames, quality, errors
