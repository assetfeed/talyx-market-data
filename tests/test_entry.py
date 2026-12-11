"""Tests of the AssetFeed data source. They need the TALYX SDK on the path (``talyx_sdk``) and no network."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from talyx_sdk import ContractError  # noqa: E402

from backend import entry  # noqa: E402

DAY = entry.DAY_NS


class FakePlatform:
    def __init__(self, key: str | None = "test-key"):
        self.secrets = {} if key is None else {entry.KEY_NAME: key}

    async def secret(self, name):
        return self.secrets.get(name)

    async def set_secret(self, name, value):
        if value is None:
            self.secrets.pop(name, None)
        else:
            self.secrets[name] = value

    async def secret_configured(self, name):
        return name in self.secrets


def make_call(key: str | None = "test-key"):
    return SimpleNamespace(process=SimpleNamespace(ctx=SimpleNamespace(platform=FakePlatform(key))))


def run(coroutine):
    return asyncio.run(coroutine)


def day_ns(day: date) -> int:
    return entry.day_open_ns(day)


def chart(kind: str, values: dict[date, object]):
    return {"success": True, "data": {"kind": kind, "series": [
        {"date": day.isoformat(), "value": value} for day, value in values.items()]}, "meta": None}


@pytest.fixture(autouse=True)
def clean_cache():
    entry._CACHE.clear()
    yield
    entry._CACHE.clear()


@pytest.fixture
def api(monkeypatch):
    """Stands in for AssetFeed: ``api.answers[kind]`` is ``(status, body)``; ``api.requests`` records the calls."""
    state = SimpleNamespace(answers={}, requests=[])

    async def fake(params, key):
        state.requests.append({**params, "key": key})
        return state.answers[params["kind"]]

    monkeypatch.setattr(entry, "get_json", fake)
    return state


def history_value(symbol="BTC", start=None, end=None, **extra):
    now = int(time.time()) * 10**9
    return {"sourceId": "assetfeed", "kind": "bars", "timeframe": "1d",
            "target": {"instrument": {"symbol": symbol, "venueId": "assetfeed"}, "codes": [], "sourceKey": None,
                       "environment": None},
            "start": str(start if start is not None else now - 10 * DAY),
            "end": str(end if end is not None else now + DAY), **extra}


def test_describe_is_one_daily_row_for_the_assetfeed_venue():
    result = run(entry.describe({"sourceId": "assetfeed"}, make_call()))
    row = result["rows"][0]
    assert row["scope"] == {"venues": ["assetfeed"]}
    assert row["kind"] == "bars"
    assert row["periods"][0]["timeframe"] == "1d"
    assert row["live"] == "none"
    assert result["concurrency"] == 1


def test_catalog_lists_every_asset_with_the_fields_market_resolves_by():
    result = run(entry.catalog({"sourceId": "assetfeed", "scope": {}, "environment": None, "cursor": None},
                               make_call()))
    assert result["nextCursor"] is None
    symbols = {item["instrument"]["symbol"] for item in result["candidates"]}
    assert {"BTC", "ETH", "AAPL"} <= symbols
    for item in result["candidates"]:
        assert item["type"] == "contract"
        instrument = item["instrument"]
        assert instrument["venueId"] == "assetfeed"
        assert instrument["displaySymbol"] == instrument["symbol"]
        assert instrument["marketType"] == "unknown"
        assert instrument["calendarId"] == "24_7"
    classes = {item["instrument"]["symbol"]: item["instrument"]["assetClass"] for item in result["candidates"]}
    assert classes["BTC"] == "crypto"
    assert classes["AAPL"] == "equity"


def test_configure_keeps_the_key_and_reports_it():
    call = make_call(key=None)
    assert run(entry.configure({"sourceId": "assetfeed", "values": {"api_key": "  abc  "}}, call)) == {
        "keyConfigured": True}
    assert call.process.ctx.platform.secrets[entry.KEY_NAME] == "abc"


def test_configure_with_an_empty_key_removes_it():
    call = make_call(key="abc")
    assert run(entry.configure({"sourceId": "assetfeed", "values": {"api_key": ""}}, call)) == {
        "keyConfigured": False}


def test_configure_without_the_key_changes_nothing():
    call = make_call(key="abc")
    assert run(entry.configure({"sourceId": "assetfeed", "values": {}}, call)) == {"keyConfigured": True}


def test_history_turns_the_index_into_the_price_and_mentions_into_the_volume(api):
    first = date.today() - timedelta(days=3)
    days = [first + timedelta(days=n) for n in range(3)]
    api.answers["index"] = (200, chart("index", {days[0]: 55, days[1]: 58, days[2]: 61.5}))
    api.answers["mentions"] = (200, chart("mentions", {days[0]: 1184, days[1]: 1240, days[2]: 900}))
    result = run(entry.history(history_value(), make_call()))
    columns = result["columns"]
    assert columns["time"] == [str(day_ns(day)) for day in days]
    assert columns["closeTime"] == [str(day_ns(day) + DAY) for day in days]
    for name in ("open", "high", "low", "close"):
        assert columns[name] == ["55", "58", "61.5"]
    assert columns["volume"] == ["1184", "1240", "900"]
    assert result["next"] is None
    assert result["emptyReason"] is None


def test_history_asks_for_the_right_asset_with_the_key(api):
    day = date.today() - timedelta(days=1)
    api.answers["index"] = (200, chart("index", {day: 50}))
    api.answers["mentions"] = (200, chart("mentions", {day: 10}))
    run(entry.history(history_value("AAPL"), make_call("secret-123")))
    assert {request["kind"] for request in api.requests} == {"index", "mentions"}
    for request in api.requests:
        assert request["class"] == "stock"
        assert request["identifier"] == "AAPL"
        assert request["key"] == "secret-123"


def test_history_keeps_only_bars_inside_the_asked_range(api):
    days = [date.today() - timedelta(days=n) for n in (4, 3, 2, 1)]
    api.answers["index"] = (200, chart("index", {day: 50 + n for n, day in enumerate(days)}))
    api.answers["mentions"] = (200, chart("mentions", {day: 10 for day in days}))
    value = history_value(start=day_ns(days[1]), end=day_ns(days[3]))
    columns = run(entry.history(value, make_call()))["columns"]
    assert columns["time"] == [str(day_ns(days[1])), str(day_ns(days[2]))]


def test_a_day_without_mentions_has_no_volume_and_a_day_without_index_has_no_bar(api):
    first, second, third = (date.today() - timedelta(days=n) for n in (3, 2, 1))
    api.answers["index"] = (200, chart("index", {first: 50, second: 52, third: None}))
    api.answers["mentions"] = (200, chart("mentions", {second: 7, third: 9}))
    columns = run(entry.history(history_value(), make_call()))["columns"]
    assert columns["time"] == [str(day_ns(first)), str(day_ns(second))]
    assert columns["volume"] == [None, "7"]


def test_no_mentions_at_all_still_gives_bars_with_empty_volume(api):
    day = date.today() - timedelta(days=1)
    api.answers["index"] = (200, chart("index", {day: 50}))
    api.answers["mentions"] = (422, {"success": False, "error": {"code": "no_data"}})
    columns = run(entry.history(history_value(), make_call()))["columns"]
    assert columns["close"] == ["50"]
    assert columns["volume"] == [None]


@pytest.mark.parametrize(("age_days", "window"), [(2, 7), (5, 7), (6, 30), (28, 30), (29, 90), (88, 90), (89, 365),
                                                   (400, 365), (20000, 365)])
def test_history_asks_for_the_smallest_window_that_reaches_back(api, age_days, window):
    day = date.today() - timedelta(days=1)
    api.answers["index"] = (200, chart("index", {day: 50}))
    api.answers["mentions"] = (200, chart("mentions", {day: 10}))
    start = int(time.time()) * 10**9 - age_days * DAY
    run(entry.history(history_value(start=start), make_call()))
    assert {request["days"] for request in api.requests} == {window}


def test_the_second_ask_for_the_same_series_costs_no_request(api):
    day = date.today() - timedelta(days=1)
    api.answers["index"] = (200, chart("index", {day: 50}))
    api.answers["mentions"] = (200, chart("mentions", {day: 10}))
    run(entry.history(history_value(), make_call()))
    asked = len(api.requests)
    run(entry.history(history_value(), make_call()))
    assert len(api.requests) == asked == 2


def test_no_data_in_the_range_is_an_empty_answer_with_a_reason(api):
    day = date.today() - timedelta(days=1)
    api.answers["index"] = (200, chart("index", {day: 50}))
    api.answers["mentions"] = (200, chart("mentions", {day: 10}))
    far = int(time.time()) * 10**9 - 300 * DAY
    result = run(entry.history(history_value(start=far, end=far + DAY), make_call()))
    assert result == {"columns": {}, "next": None, "emptyReason": "source_has_none", "none": []}


def test_an_end_before_the_start_is_an_empty_answer_without_a_request(api):
    now = int(time.time()) * 10**9
    result = run(entry.history(history_value(start=now, end=now - DAY), make_call()))
    assert result["emptyReason"] == "source_has_none"
    assert api.requests == []


def test_history_without_a_key_says_unauthorized_and_asks_nothing(api):
    with pytest.raises(ContractError) as caught:
        run(entry.history(history_value(), make_call(key=None)))
    assert caught.value.code == "unauthorized"
    assert api.requests == []


def test_credits_used_up_is_rate_limited_with_the_reset_moment(api):
    api.answers["index"] = (429, {"success": False, "error": {
        "code": "credits_exhausted", "message": "no credits", "resets_at": "2027-01-01T00:00:00Z"}})
    with pytest.raises(ContractError) as caught:
        run(entry.history(history_value(), make_call()))
    assert caught.value.code == "rate_limited"
    assert caught.value.details["status"] == 429
    assert caught.value.details["retryAt"] == "1798761600000000000"


@pytest.mark.parametrize(("status", "code"), [(401, "unauthorized"), (403, "unauthorized"), (402, "payment_required"),
                                               (404, "not_found"), (422, "no_data"), (500, "source_unavailable"),
                                               (503, "source_unavailable")])
def test_other_failures_become_market_errors(api, status, code):
    api.answers["index"] = (status, {"success": False, "error": {"code": "x"}})
    with pytest.raises(ContractError) as caught:
        run(entry.history(history_value(), make_call()))
    assert caught.value.code == code
    assert caught.value.details["status"] == status


def test_an_answer_this_module_does_not_understand_is_source_unavailable(api):
    api.answers["index"] = (200, {"success": True, "data": {"series": "oops"}})
    with pytest.raises(ContractError) as caught:
        run(entry.history(history_value(), make_call()))
    assert caught.value.code == "source_unavailable"


def test_a_symbol_outside_the_asset_list_is_not_found(api):
    with pytest.raises(ContractError) as caught:
        run(entry.history(history_value("ZZZZ"), make_call()))
    assert caught.value.code == "not_found"
    assert api.requests == []


def test_only_daily_bars_are_offered(api):
    with pytest.raises(ContractError) as caught:
        run(entry.history(history_value(timeframe="1h"), make_call()))
    assert caught.value.code == "unsupported"
    with pytest.raises(ContractError) as caught:
        run(entry.history(history_value(kind="trades"), make_call()))
    assert caught.value.code == "unsupported"


def test_decimal_text_is_exact_and_refuses_what_is_not_a_number():
    assert entry.decimal_text(58) == "58"
    assert entry.decimal_text(61.5) == "61.5"
    assert entry.decimal_text(100) == "100"
    assert entry.decimal_text(0.0) == "0"
    assert entry.decimal_text("12.50") == "12.5"
    assert entry.decimal_text(None) is None
    assert entry.decimal_text(True) is None
    assert entry.decimal_text("abc") is None
    assert entry.decimal_text(float("nan")) is None


def test_the_manifest_declares_what_the_module_answers():
    manifest = json.loads((ROOT / "talyx.module.json").read_text(encoding="utf-8"))
    assert manifest["manifestVersion"] == 5
    assert manifest["entries"] == {"backend": "backend.entry"}
    assert manifest["requires"] == {"market": {}}
    descriptor = manifest["provides"]["market.data_source"][0]["descriptor"]
    assert descriptor["sourceIds"] == [entry.SOURCE_ID]
    assert {"catalog", "history", "configure"} <= set(descriptor["supports"])
    assert descriptor["credentials"] == "optional"
    assert descriptor["settings"][0]["name"] == entry.KEY_NAME
    assert descriptor["settings"][0]["secret"] is True
    assert manifest["provides"]["market.data_source"][0]["id"] == entry.SOURCE_ID


def test_an_answer_about_another_asset_than_asked_is_not_found(api):
    """AssetFeed answers an unknown name with the closest known asset, so the answer must be about the asked one."""
    today = date.today()
    body = chart("index", {today - timedelta(days=1): 40})
    body["data"]["asset"] = {"class": "crypto", "identifier": "ethereum", "name": "Ethereum"}
    api.answers["index"] = (200, body)
    api.answers["mentions"] = (200, chart("mentions", {today - timedelta(days=1): 100}))
    with pytest.raises(ContractError) as caught:
        run(entry.history(history_value("BTC"), make_call()))
    assert caught.value.code == "not_found"


def test_an_answer_about_the_asked_asset_passes_whatever_the_letter_case(api):
    today = date.today()
    body = chart("index", {today - timedelta(days=1): 40})
    body["data"]["asset"] = {"class": "stock", "identifier": "aapl", "name": "Apple Inc."}
    api.answers["index"] = (200, body)
    api.answers["mentions"] = (200, chart("mentions", {today - timedelta(days=1): 100}))
    columns = run(entry.history(history_value("AAPL"), make_call()))["columns"]
    assert columns["close"] == ["40"]


def test_the_package_carries_the_contract_talyx_reads_on_install():
    manifest = json.loads((ROOT / "talyx.module.json").read_text(encoding="utf-8"))
    contract = json.loads((ROOT / "public" / "contract.json").read_text(encoding="utf-8"))
    assert contract["module"] == manifest["id"]
