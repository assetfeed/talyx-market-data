"""AssetFeed as a ``market.data_source`` for TALYX Market.

One daily bar per asset and day. Open, high, low and close all hold the AssetFeed Sentiment Index of that day (0 very
bearish, 100 very bullish) and volume holds how many times the asset was mentioned that day. Market does the paging,
the storing and the serving; this module only answers when asked. Every user pastes their own AssetFeed API key
in Market's Sources page.
"""

from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from talyx_sdk import ContractError
from talyx_sdk.declare import Module

module = Module("assetfeed")

SOURCE_ID = "assetfeed"
VENUE_ID = "assetfeed"
API_URL = "https://api.assetfeed.com/api/v2/get_chart_data"
KEY_NAME = "api_key"
DAY_NS = 86_400 * 10**9
WINDOWS = (7, 30, 90, 365)
CACHE_SECONDS = 6 * 3600
MAX_DAYS = WINDOWS[-1]

_CLASS_OF_ASSET = {"crypto": "crypto", "stock": "equity"}
_CACHE: dict[tuple[str, str, str, int], tuple[float, list[tuple[date, Decimal]]]] = {}


def load_assets() -> list[dict[str, str]]:
    """The assets this module offers, from assets.json next to this file."""
    with (Path(__file__).with_name("assets.json")).open(encoding="utf-8") as handle:
        return json.load(handle)


def find_asset(symbol: str) -> dict[str, str] | None:
    wanted = symbol.strip().upper()
    for asset in load_assets():
        if asset["symbol"].upper() == wanted:
            return asset
    return None


def window_for(start_ns: int, now_ns: int) -> int:
    """The smallest window AssetFeed offers that reaches back to ``start_ns``, at most a year."""
    needed = max(1, (now_ns - start_ns) // DAY_NS + 2)
    for days in WINDOWS:
        if needed <= days:
            return days
    return MAX_DAYS


def day_open_ns(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp()) * 10**9


def decimal_text(value: Any) -> str | None:
    """A number as the exact decimal text Market takes, or None when it is not a finite number."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    if not number.is_finite():
        return None
    text = format(number.normalize(), "f")
    return "0" if text == "-0" else text


def failure(status: int, body: Any) -> ContractError:
    """The Market error for a failed AssetFeed answer."""
    details: dict[str, Any] = {"status": status}
    error = body.get("error") if isinstance(body, dict) and isinstance(body.get("error"), dict) else {}
    if status == 429:
        resets = error.get("resets_at")
        if isinstance(resets, str):
            try:
                moment = datetime.fromisoformat(resets.replace("Z", "+00:00"))
                details["retryAt"] = str(int(moment.timestamp()) * 10**9)
            except ValueError:
                pass
        return ContractError("rate_limited", "Your AssetFeed credits are used up for this period", details,
                             execution="failed")
    if status in (401, 403):
        return ContractError("unauthorized", "AssetFeed did not accept the API key: check it in Market, Sources",
                             details, execution="failed")
    if status == 402:
        return ContractError("payment_required", "This needs a paid AssetFeed plan", details, execution="failed")
    if status == 404:
        return ContractError("not_found", "AssetFeed does not know this asset", details, execution="failed")
    if status == 422:
        return ContractError("no_data", "AssetFeed has no data for this asset", details, execution="failed")
    return ContractError("source_unavailable", f"AssetFeed answered with status {status}", details,
                         execution="failed")


async def get_json(params: dict[str, Any], key: str) -> tuple[int, Any]:
    """One GET to AssetFeed through TALYX's own network route (system proxy included)."""
    import aiohttp
    from talyx_sdk.network import system_client_session

    try:
        async with system_client_session(timeout=aiohttp.ClientTimeout(total=30)) as session:
            async with session.get(API_URL, params=params, headers={"X-Api-Token": key}) as response:
                try:
                    body = await response.json(content_type=None)
                except (ValueError, aiohttp.ClientError):
                    body = None
                return response.status, body
    except (aiohttp.ClientError, TimeoutError, OSError) as exc:
        raise ContractError("network_unreachable", f"AssetFeed could not be reached: {exc}",
                            execution="failed") from exc


async def fetch_series(key: str, asset: dict[str, str], kind: str, days: int) -> list[tuple[date, Decimal]]:
    """The daily values of one kind (``index`` or ``mentions``), oldest first. Answers are kept for a few hours,
    because the data is daily and every request costs credits."""
    cache_key = (asset["class"], asset["identifier"], kind, days)
    cached = _CACHE.get(cache_key)
    if cached is not None and time.monotonic() - cached[0] < CACHE_SECONDS:
        return cached[1]
    status, body = await get_json({"class": asset["class"], "identifier": asset["identifier"], "kind": kind,
                                   "days": days}, key)
    if status != 200 or not isinstance(body, dict) or body.get("success") is not True:
        raise failure(status, body)
    data = body.get("data")
    answered = data.get("asset") if isinstance(data, dict) else None
    if isinstance(answered, dict) and str(answered.get("identifier", "")).casefold() != asset["identifier"].casefold():
        raise ContractError("not_found", f"AssetFeed has no data for {asset['identifier']}", {"status": status},
                            execution="failed")
    rows = data.get("series") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ContractError("source_unavailable", "AssetFeed returned an answer this module does not understand",
                            {"status": status}, execution="failed")
    series: list[tuple[date, Decimal]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        text = decimal_text(row.get("value"))
        try:
            day = date.fromisoformat(str(row.get("date")))
        except ValueError:
            continue
        if text is not None:
            series.append((day, Decimal(text)))
    series.sort(key=lambda item: item[0])
    _CACHE[cache_key] = (time.monotonic(), series)
    return series


def build_columns(index: list[tuple[date, Decimal]], mentions: list[tuple[date, Decimal]], start: int,
                  end: int) -> dict[str, list[str | None]]:
    """Daily bars with the open in ``[start, end)``: the index as the price, the mentions as the volume. A day without
    an index value has no bar."""
    counts = dict(mentions)
    columns: dict[str, list[str | None]] = {name: [] for name in
                                            ("time", "closeTime", "open", "high", "low", "close", "volume")}
    for day, level in index:
        opened = day_open_ns(day)
        if not start <= opened < end:
            continue
        price = decimal_text(level)
        volume = counts.get(day)
        columns["time"].append(str(opened))
        columns["closeTime"].append(str(opened + DAY_NS))
        for name in ("open", "high", "low", "close"):
            columns[name].append(price)
        columns["volume"].append(None if volume is None else decimal_text(volume))
    return columns


async def describe(value: dict, call) -> dict:
    return {"rows": [{"scope": {"venues": [VENUE_ID]}, "kind": "bars",
                      "periods": [{"timeframe": "1d", "depth": f"P{MAX_DAYS}D", "requestRows": MAX_DAYS}],
                      "live": "none", "liveLimit": None, "publishDelay": None, "historyRole": "recent_only",
                      "delisted": False, "pointInTime": False}],
            "concurrency": 1, "requestsPerMinute": 10, "plan": None, "requestsPerDay": None,
            "subscriptionsPerConnection": None}


async def catalog(value: dict, call) -> dict:
    candidates = []
    for asset in load_assets():
        candidates.append({"type": "contract", "instrument": {
            "venueId": VENUE_ID, "venueName": "AssetFeed", "symbol": asset["symbol"],
            "displaySymbol": asset["symbol"], "marketType": "unknown", "calendarId": "24_7",
            "assetClass": _CLASS_OF_ASSET[asset["class"]], "name": asset["name"],
            "nativeId": asset["identifier"]}})
    return {"candidates": candidates, "nextCursor": None}


async def configure(value: dict, call) -> dict:
    platform = call.process.ctx.platform
    values = value.get("values") or {}
    if KEY_NAME in values:
        key = values[KEY_NAME]
        await platform.set_secret(KEY_NAME, key.strip() if isinstance(key, str) and key.strip() else None)
    return {"keyConfigured": bool(await platform.secret_configured(KEY_NAME))}


async def history(value: dict, call) -> dict:
    if value.get("kind") != "bars" or value.get("timeframe") not in (None, "1d"):
        raise ContractError("unsupported", "AssetFeed gives daily bars only", execution="not_started")
    instrument = value["target"]["instrument"]
    asset = find_asset(str(instrument.get("symbol", "")))
    if asset is None:
        raise ContractError("not_found", f"{instrument.get('symbol')} is not in this module's asset list",
                            execution="not_started")
    start, end = int(value["start"]), int(value["end"])
    if end <= start:
        return {"columns": {}, "next": None, "emptyReason": "source_has_none", "none": []}
    key = await call.process.ctx.platform.secret(KEY_NAME)
    if not key:
        raise ContractError("unauthorized", "Enter your AssetFeed API key in Market, Sources",
                            {"status": 401}, execution="not_started")
    days = window_for(start, int(time.time()) * 10**9)
    index = await fetch_series(key, asset, "index", days)
    try:
        mentions = await fetch_series(key, asset, "mentions", days)
    except ContractError as exc:
        if exc.code != "no_data":
            raise
        mentions = []
    columns = build_columns(index, mentions, start, end)
    if not columns["time"]:
        return {"columns": {}, "next": None, "emptyReason": "source_has_none", "none": []}
    return {"columns": columns, "next": None, "emptyReason": None, "none": []}


module.implement("market.data_source", SOURCE_ID,
                 actions={"describe": describe, "catalog": catalog, "history": history, "configure": configure})
