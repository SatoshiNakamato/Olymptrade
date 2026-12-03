"""Validated, file-backed configuration for the EUR/USD liquidity strategy."""
from __future__ import annotations

import json
from pathlib import Path

CONFIG_PATH = Path(__file__).with_name("liquidity_sweep_config.json")


def load_config(path=CONFIG_PATH):
    with Path(path).open(encoding="utf-8") as handle:
        config = json.load(handle)
    if config.get("symbol") != "EUR/USD":
        raise ValueError("This strategy is restricted to EUR/USD")
    if float(config["pip"]) != 0.0001:
        raise ValueError("PIP must remain exactly 0.0001")
    return config


CONFIG = load_config()
