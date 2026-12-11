"""Shared configuration for v28 and v30, editable from the UI."""

from __future__ import annotations

import json
import os
from typing import Any

CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "editable_config.json")
DEFAULTS: dict[str, Any] = {
    "TRACKING_START": "09:15",
    "NO_NEW_ENTRY_AFTER": "11:00",
    "FORCE_EXIT": "14:50",
    "MTF_MODE": "AUTO",
    "MTF_INTERVAL": "5min",
    "MTF_STRICTNESS": 1,
    "FIXED_SL_POINTS": 25,
    "MAX_TRADES": 1,
    "ENABLE_MFE_EXIT": True,
    # Lots per run mode (quantity = lot size x lots). Read once when a session starts.
    "LIVE_LOTS": 1,
    "PAPER_LOTS": 1,
    "BACKTEST_LOTS": 1,
}
INT_KEYS = {"FIXED_SL_POINTS", "MAX_TRADES", "MTF_STRICTNESS", "LIVE_LOTS", "PAPER_LOTS", "BACKTEST_LOTS"}
LOTS_KEYS = ("LIVE_LOTS", "PAPER_LOTS", "BACKTEST_LOTS")
MAX_LOTS = 10   # safety cap on the lots a session may trade
LOTS_KEY_BY_MODE = {"LIVE_ORDER": "LIVE_LOTS", "PAPERTRADE_LIVE": "PAPER_LOTS", "BACKTEST": "BACKTEST_LOTS"}


def lots_for_mode(config: dict, run_mode: str) -> int:
    """Lots for a run mode (LIVE_ORDER / PAPERTRADE_LIVE / BACKTEST) from the config; 1 when unknown."""
    key = LOTS_KEY_BY_MODE.get(str(run_mode or "").strip().upper())
    try:
        lots = int(config.get(key, 1)) if key else 1
    except (TypeError, ValueError):
        lots = 1
    return lots if 1 <= lots <= MAX_LOTS else 1   # out of range: 1 lot, never more


def load_editable_config() -> dict[str, Any]:
    values = dict(DEFAULTS)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as config_file:
            saved = json.load(config_file)
        if isinstance(saved, dict):
            for key in DEFAULTS:
                if key not in saved:
                    continue
                value = saved[key]
                if key == "ENABLE_MFE_EXIT":
                    value = bool(value) if isinstance(value, bool) else str(value).strip().lower() in {"1", "true", "yes", "on"}
                elif key in INT_KEYS:
                    value = int(value)
                    if key in LOTS_KEYS and not 1 <= value <= MAX_LOTS:
                        value = DEFAULTS[key]   # an out-of-range saved value falls back to 1 lot
                else:
                    value = str(value).strip()
                if value != "":
                    values[key] = value
    except (OSError, TypeError, ValueError):
        pass
    return values


def save_editable_config(updates: dict[str, Any]) -> dict[str, Any]:
    values = load_editable_config()
    for key in DEFAULTS:
        if key in updates:
            value = updates[key]
            if key == "ENABLE_MFE_EXIT":
                value = value if isinstance(value, bool) else str(value).strip().lower() in {"1", "true", "yes", "on"}
            elif key in INT_KEYS:
                try:
                    number = float(value)
                except (TypeError, ValueError):
                    raise ValueError(f"{key} must be a whole number") from None
                try:
                    whole = int(number)   # OverflowError for inf, ValueError for nan
                except (OverflowError, ValueError):
                    raise ValueError(f"{key} must be a whole number") from None
                if number != whole:
                    raise ValueError(f"{key} must be a whole number")
                value = whole
            else:
                value = str(value).strip()
            if value == "" or value is None:
                raise ValueError(f"{key} cannot be empty")
            values[key] = value
    if values["MTF_MODE"] not in {"AUTO", "MANUAL"}:
        raise ValueError("MTF_MODE must be AUTO or MANUAL")
    if values["MTF_INTERVAL"] not in {"1min", "5min"}:
        raise ValueError("MTF_INTERVAL must be 1min or 5min")
    for key in ("TRACKING_START", "NO_NEW_ENTRY_AFTER", "FORCE_EXIT"):
        value = values[key]
        hours, minutes = value.split(":", 1)
        if not (hours.isdigit() and minutes.isdigit() and 0 <= int(hours) <= 23 and 0 <= int(minutes) <= 59):
            raise ValueError(f"{key} must use HH:MM format")
    if values["FIXED_SL_POINTS"] <= 0:
        raise ValueError("FIXED_SL_POINTS must be positive")
    if values["MAX_TRADES"] <= 0:
        raise ValueError("MAX_TRADES must be positive")
    for key in LOTS_KEYS:
        if not 1 <= values[key] <= MAX_LOTS:
            raise ValueError(f"{key} must be a whole number from 1 to {MAX_LOTS}")
    # Write a temp file and rename it into place: running paper/live sessions re-read this
    # file on every tick, and a read between truncate and write got invalid JSON and fell
    # back to DEFAULTS for that tick (e.g. MTF_MODE AUTO instead of the saved MANUAL).
    tmp_path = CONFIG_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as config_file:
        json.dump(values, config_file, indent=2)
        config_file.write("\n")
        config_file.flush()
        os.fsync(config_file.fileno())
    os.replace(tmp_path, CONFIG_PATH)
    return values
