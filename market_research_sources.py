"""Pure parsers for independent, keyless market-data fallbacks."""
from __future__ import annotations

COINPAPRIKA_IDS = {
    "BTC": "btc-bitcoin",
    "ETH": "eth-ethereum",
    "SOL": "sol-solana",
    "XRP": "xrp-xrp",
    "DOGE": "doge-dogecoin",
    "BNB": "bnb-binance-coin",
    "HYPE": "hype-hyperliquid",
}


def coinpaprika_context_from_tickers(payload, asset: str) -> dict:
    """Return normalized market-cap context from CoinPaprika's public tickers list."""
    asset = str(asset or "").strip().upper()
    coin_id = COINPAPRIKA_IDS.get(asset)
    if not coin_id:
        raise ValueError("Unsupported CoinPaprika asset")
    if not isinstance(payload, list):
        raise ValueError("CoinPaprika tickers response was not a list")
    row = next((item for item in payload
                if isinstance(item, dict) and item.get("id") == coin_id), None)
    if row is None:
        # Exact symbol fallback is allowed only when it is unambiguous.
        matches = [item for item in payload
                   if isinstance(item, dict) and str(item.get("symbol") or "").upper() == asset]
        if len(matches) == 1:
            row = matches[0]
    if row is None:
        raise ValueError(f"CoinPaprika did not return {asset}")
    usd = ((row.get("quotes") or {}).get("USD") or {})
    if not isinstance(usd, dict) or not usd.get("price"):
        raise ValueError(f"CoinPaprika USD quote missing for {asset}")
    return {
        "source": "CoinPaprika",
        "price_usd": usd.get("price"),
        "market_cap_usd": usd.get("market_cap"),
        "market_cap_rank": row.get("rank"),
        "total_volume_usd": usd.get("volume_24h"),
        "circulating_supply": row.get("circulating_supply"),
        "change_1h_pct": usd.get("percent_change_1h"),
        "change_24h_pct": usd.get("percent_change_24h"),
        "change_7d_pct": usd.get("percent_change_7d"),
        "last_updated": row.get("last_updated"),
    }
