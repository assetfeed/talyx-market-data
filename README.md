# AssetFeed for TALYX Market

A third-party data source for [TALYX](https://github.com/TalyxTerminal/TalyxTerminal) Market. It brings in how much people talk about a coin or a US stock, and whether the tone is positive or negative, as a daily series you can plot in Chart. The data comes from the [AssetFeed API](https://assetfeed.com/market-data/api).

## What you get

Every asset has one daily bar per day:

| Bar field | What it holds |
| --- | --- |
| open, high, low, close | The AssetFeed Sentiment Index of that day, from 0 (very bearish) to 100 (very bullish) |
| volume | How many times the asset was mentioned that day |

The data is daily and the history reaches back up to 365 days. There is no live stream. A day without an index value has no bar, and a day without a mention count has an empty volume.

Assets are written as `ASSETFEED:SYMBOL`, for example `ASSETFEED:BTC`, `ASSETFEED:ETH` or `ASSETFEED:AAPL`. In a Chart indicator you can read them like any other symbol:

```
request.security("ASSETFEED:BTC", timeframe.period, close)
```

## Install

1. Create an AssetFeed account and an API key. The [API docs](https://assetfeed.com/market-data/api) show how.
2. Download this repository as a ZIP (Code, then Download ZIP).
3. In TALYX open Community, then Installed, then Install from file, and pick the ZIP.
4. Open Market, then Sources, find AssetFeed and paste your key.

Each user uses their own key. It is kept in TALYX's secret storage and is only sent to AssetFeed.

## Good to know

- The asset list is in `backend/assets.json`. To add an asset, add a line with the symbol, the class (`crypto` or `stock`) and the identifier AssetFeed uses for it (`bitcoin`, `AAPL`).
- Reading the history of one asset makes two requests to the AssetFeed API, one for the index and one for the mentions. Answers are kept in memory for six hours, because the data is daily.
- The module works without a key being checked at start-up (`credentials` is `optional`) because of the Market restart issue described in [TALYX issue 4](https://github.com/TalyxTerminal/TalyxTerminal/issues/4). It will move to `required` when that is fixed.

## Tests

The tests run without a network. They need the TALYX SDK on the path:

```
PYTHONPATH=<path to TalyxTerminal>/sdk python -m pytest tests
```

## Links

- AssetFeed: https://assetfeed.com
- API reference: https://assetfeed.com/market-data/api

## License

MIT, see [LICENSE](LICENSE).
