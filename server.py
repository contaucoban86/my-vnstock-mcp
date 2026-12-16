import os
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import JSONResponse

VN_TZ = timezone(timedelta(hours=7))
FINFO_BASE = "https://api-finfo.vndirect.com.vn/v4"
DCHART_BASE = "https://dchart-api.vndirect.com.vn/dchart"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://dstock.vndirect.com.vn/",
}

PORT = int(os.environ.get("PORT", "8000"))

mcp = FastMCP(
    "vnstock-mcp",
    host="0.0.0.0",
    port=PORT,
    streamable_http_path="/mcp",
    stateless_http=True,
)


@mcp.custom_route("/", methods=["GET"])
async def health_check(request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "service": "vnstock-mcp", "mcp_endpoint": "/mcp"})


def _today_vn() -> datetime:
    return datetime.now(VN_TZ)


def _finfo_get(path: str, params: dict[str, Any]) -> dict[str, Any]:
    with httpx.Client(timeout=20.0, headers=HEADERS, follow_redirects=True) as client:
        resp = client.get(f"{FINFO_BASE}/{path.lstrip('/')}", params=params)
        resp.raise_for_status()
        return resp.json()


def _dchart_get(path: str, params: dict[str, Any]) -> dict[str, Any]:
    with httpx.Client(timeout=20.0, headers=HEADERS, follow_redirects=True) as client:
        resp = client.get(f"{DCHART_BASE}/{path.lstrip('/')}", params=params)
        resp.raise_for_status()
        return resp.json()


def _latest_trading_date(floor: str = "HOSE") -> str:
    data = _finfo_get(
        "vnmarket_prices",
        {"sort": "date:desc", "size": 5, "q": "code:VNINDEX"},
    )
    rows = data.get("data", [])
    if rows:
        return rows[0].get("date", _today_vn().strftime("%Y-%m-%d"))
    return _today_vn().strftime("%Y-%m-%d")


@mcp.tool()
def get_market_indices(date: str = "") -> dict[str, Any]:
    """Get latest Vietnam market indices (VNINDEX, VN30, HNX, UPCOM) price, point change, percent change, and trading value."""
    target_date = date.strip() or _latest_trading_date()
    res = _finfo_get(
        "vnmarket_prices",
        {
            "sort": "date:desc",
            "size": 20,
            "q": f"code:VNINDEX,VN30,HNX,UPCOM~date:{target_date}",
        },
    )
    rows = res.get("data", [])
    if not rows:
        res = _finfo_get(
            "vnmarket_prices",
            {"sort": "date:desc", "size": 20, "q": "code:VNINDEX,VN30,HNX,UPCOM"},
        )
        rows = res.get("data", [])
    seen: dict[str, dict[str, Any]] = {}
    for r in rows:
        code = r.get("code")
        if code and code not in seen:
            seen[code] = {
                "code": code,
                "date": r.get("date"),
                "close": r.get("close"),
                "change": r.get("change"),
                "pctChange": r.get("pctChange"),
                "nmVolume": r.get("nmVolume"),
                "nmValue_bil": round((r.get("nmValue") or 0) / 1e9, 2),
                "totalValue_bil": round((r.get("totalValue") or r.get("nmValue") or 0) / 1e9, 2),
            }
    return {"date": target_date, "indices": list(seen.values())}


@mcp.tool()
def get_stock_price_history(symbol: str, days: int = 30) -> dict[str, Any]:
    """Get daily OHLCV price history for a Vietnamese stock symbol plus 20-session average volume, volume ratio (KL/TB20), and 20-session high/low breakout check."""
    code = symbol.strip().upper()
    end_dt = _today_vn()
    start_dt = end_dt - timedelta(days=max(days * 2, 45))
    res = _finfo_get(
        "stock_prices",
        {
            "sort": "date:desc",
            "size": max(days, 25),
            "q": f"code:{code}~date:gte:{start_dt.strftime('%Y-%m-%d')}~date:lte:{end_dt.strftime('%Y-%m-%d')}",
        },
    )
    rows = res.get("data", [])
    if not rows:
        return {"symbol": code, "error": "No price history found", "rows": []}

    latest = rows[0]
    prev_20 = rows[1:21] if len(rows) > 1 else rows
    avg_vol_20 = (
        sum((r.get("nmVolume") or 0) for r in prev_20) / len(prev_20)
        if prev_20
        else 0
    )
    latest_vol = latest.get("nmVolume") or 0
    vol_ratio = round(latest_vol / avg_vol_20, 2) if avg_vol_20 > 0 else None
    high_20 = max((r.get("high") or r.get("close") or 0) for r in prev_20) if prev_20 else None
    low_20 = min((r.get("low") or r.get("close") or 0) for r in prev_20) if prev_20 else None

    history = [
        {
            "date": r.get("date"),
            "open": r.get("open"),
            "high": r.get("high"),
            "low": r.get("low"),
            "close": r.get("close"),
            "pctChange": r.get("pctChange"),
            "nmVolume": r.get("nmVolume"),
            "nmValue_bil": round((r.get("nmValue") or 0) / 1e9, 2),
        }
        for r in rows[:days]
    ]
    return {
        "symbol": code,
        "floor": latest.get("floor"),
        "latest_date": latest.get("date"),
        "latest_close": latest.get("close"),
        "latest_pctChange": latest.get("pctChange"),
        "latest_nmVolume": latest_vol,
        "latest_nmValue_bil": round((latest.get("nmValue") or 0) / 1e9, 2),
        "avg_vol_20": round(avg_vol_20, 0),
        "vol_ratio_vs_avg20": vol_ratio,
        "high_20d": high_20,
        "low_20d": low_20,
        "breakout_20d_high": bool(high_20 and (latest.get("close") or 0) >= high_20),
        "history": history,
    }


@mcp.tool()
def get_intraday_candles(symbol: str, resolution: str = "15", days: int = 2) -> dict[str, Any]:
    """Get real-time / intraday OHLCV candles from VNDirect DChart (resolution: 1, 5, 15, 30, 60, or D)."""
    code = symbol.strip().upper()
    now_ts = int(_today_vn().timestamp())
    from_ts = now_ts - max(days, 1) * 86400
    data = _dchart_get(
        "history",
        {"symbol": code, "resolution": resolution, "from": from_ts, "to": now_ts},
    )
    if data.get("s") != "ok":
        return {"symbol": code, "status": data.get("s"), "candles": []}
    times = data.get("t", [])
    opens = data.get("o", [])
    highs = data.get("h", [])
    lows = data.get("l", [])
    closes = data.get("c", [])
    vols = data.get("v", [])
    candles = []
    for i in range(len(times)):
        dt_str = datetime.fromtimestamp(times[i], tz=VN_TZ).strftime("%Y-%m-%d %H:%M")
        candles.append(
            {
                "time": dt_str,
                "open": opens[i],
                "high": highs[i],
                "low": lows[i],
                "close": closes[i],
                "volume": vols[i],
            }
        )
    return {"symbol": code, "resolution": resolution, "count": len(candles), "candles": candles[-60:]}


@mcp.tool()
def screen_strong_stocks(
    floor: str = "ALL",
    min_value_billion: float = 20.0,
    min_pct_change: float = 0.0,
    min_vol_ratio: float = 1.5,
    date: str = "",
    limit: int = 25,
) -> dict[str, Any]:
    """Screen strong Vietnamese stocks across HOSE, HNX, UPCOM (or ALL) with trading value >= min_value_billion (VND billion), price gain >= min_pct_change, and volume vs 20-day average >= min_vol_ratio."""
    target_date = date.strip() or _latest_trading_date()
    floor_upper = floor.strip().upper()
    floors = ["HOSE", "HNX", "UPCOM"] if floor_upper in ("ALL", "") else [floor_upper]

    indices_info = get_market_indices(target_date)
    index_pct_map = {}
    for idx in indices_info.get("indices", []):
        if idx["code"] == "VNINDEX":
            index_pct_map["HOSE"] = idx.get("pctChange") or 0.0
        elif idx["code"] == "HNX":
            index_pct_map["HNX"] = idx.get("pctChange") or 0.0
        elif idx["code"] == "UPCOM":
            index_pct_map["UPCOM"] = idx.get("pctChange") or 0.0

    min_val_vnd = min_value_billion * 1e9
    candidates: list[dict[str, Any]] = []
    for fl in floors:
        res = _finfo_get(
            "stock_prices",
            {
                "sort": "nmValue:desc",
                "size": 120,
                "q": f"floor:{fl}~date:{target_date}~type:STOCK",
            },
        )
        for r in res.get("data", []):
            nm_val = r.get("nmValue") or 0
            pct = r.get("pctChange")
            if nm_val < min_val_vnd or pct is None:
                continue
            fl_idx_pct = index_pct_map.get(fl, 0.0)
            if pct < min_pct_change:
                continue
            candidates.append(
                {
                    "code": r.get("code"),
                    "floor": fl,
                    "date": r.get("date"),
                    "close": r.get("close"),
                    "pctChange": pct,
                    "outperform_index": round(pct - fl_idx_pct, 2),
                    "nmVolume": r.get("nmVolume") or 0,
                    "nmValue_bil": round(nm_val / 1e9, 2),
                }
            )

    # Fetch 20-day history in bulk for top candidates (up to 60) to compute KL/TB20 & 20d high
    candidates.sort(key=lambda x: (x["pctChange"], x["nmValue_bil"]), reverse=True)
    top_candidates = candidates[:60]
    if top_candidates:
        codes_str = ",".join(c["code"] for c in top_candidates if c.get("code"))
        start_dt = (datetime.strptime(target_date, "%Y-%m-%d") - timedelta(days=40)).strftime("%Y-%m-%d")
        hist_res = _finfo_get(
            "stock_prices",
            {
                "sort": "date:desc",
                "size": 1500,
                "q": f"code:{codes_str}~date:gte:{start_dt}~date:lt:{target_date}",
            },
        )
        by_code: dict[str, list[dict[str, Any]]] = {}
        for row in hist_res.get("data", []):
            c = row.get("code")
            if c:
                by_code.setdefault(c, []).append(row)

        enriched: list[dict[str, Any]] = []
        for c in top_candidates:
            prev_rows = by_code.get(c["code"], [])[:20]
            if prev_rows:
                avg20 = sum((x.get("nmVolume") or 0) for x in prev_rows) / len(prev_rows)
                high20 = max((x.get("high") or x.get("close") or 0) for x in prev_rows)
                vol_ratio = round(c["nmVolume"] / avg20, 2) if avg20 > 0 else None
            else:
                avg20 = 0
                high20 = None
                vol_ratio = None
            c["avg_vol_20"] = round(avg20, 0)
            c["vol_ratio_vs_avg20"] = vol_ratio
            c["high_20d"] = high20
            c["breakout_20d_high"] = bool(high20 and (c["close"] or 0) >= high20)
            if vol_ratio is not None and vol_ratio >= min_vol_ratio:
                enriched.append(c)

        enriched.sort(
            key=lambda x: ((x.get("vol_ratio_vs_avg20") or 0), x.get("pctChange") or 0),
            reverse=True,
        )
        return {
            "date": target_date,
            "floors": floors,
            "indices": indices_info.get("indices", []),
            "criteria": {
                "min_value_billion": min_value_billion,
                "min_pct_change": min_pct_change,
                "min_vol_ratio": min_vol_ratio,
            },
            "matched_count": len(enriched),
            "stocks": enriched[:limit],
            "top_by_value_fallback": top_candidates[:10] if not enriched else [],
        }

    return {
        "date": target_date,
        "floors": floors,
        "indices": indices_info.get("indices", []),
        "matched_count": 0,
        "stocks": [],
    }


@mcp.tool()
def get_foreign_trading(floor: str = "HOSE", days: int = 5, limit: int = 15) -> dict[str, Any]:
    """Get top foreign net-buy and net-sell stocks on a floor (HOSE, HNX, UPCOM) for the latest session and N-day cumulative streak."""
    latest_date = _latest_trading_date()
    start_dt = (datetime.strptime(latest_date, "%Y-%m-%d") - timedelta(days=max(days * 2, 10))).strftime("%Y-%m-%d")
    res = _finfo_get(
        "foreigns",
        {
            "sort": "tradingDate:desc",
            "size": 2000,
            "q": f"floor:{floor.strip().upper()}~tradingDate:gte:{start_dt}~tradingDate:lte:{latest_date}~type:STOCK",
        },
    )
    rows = res.get("data", [])
    dates = sorted({r.get("tradingDate") for r in rows if r.get("tradingDate")}, reverse=True)[:days]
    date_set = set(dates)

    agg: dict[str, dict[str, float]] = {}
    latest_day: dict[str, float] = {}
    for r in rows:
        d = r.get("tradingDate")
        c = r.get("code")
        if not c or d not in date_set:
            continue
        net_val = r.get("netVal") or ((r.get("buyVal") or 0) - (r.get("sellVal") or 0))
        entry = agg.setdefault(c, {"net_val_nday": 0.0, "net_vol_nday": 0.0})
        entry["net_val_nday"] += net_val
        entry["net_vol_nday"] += r.get("netVol") or 0
        if dates and d == dates[0]:
            latest_day[c] = latest_day.get(c, 0.0) + net_val

    items = [
        {
            "code": c,
            "latest_net_bil": round(latest_day.get(c, 0.0) / 1e9, 2),
            f"net_{len(dates)}d_bil": round(v["net_val_nday"] / 1e9, 2),
            f"net_{len(dates)}d_vol": round(v["net_vol_nday"], 0),
        }
        for c, v in agg.items()
    ]
    top_buy = sorted(items, key=lambda x: x[f"net_{len(dates)}d_bil"], reverse=True)[:limit]
    top_sell = sorted(items, key=lambda x: x[f"net_{len(dates)}d_bil"])[:limit]
    return {
        "floor": floor.strip().upper(),
        "dates": dates,
        "top_net_buy": top_buy,
        "top_net_sell": top_sell,
    }


@mcp.tool()
def get_financial_ratios(symbols: str) -> dict[str, Any]:
    """Get latest financial and valuation ratios (P/E, P/B, ROE, ROA, EPS, BVPS, MarketCap) for comma-separated Vietnamese stock symbols (e.g. 'VCB,CTG,MBB,TCB')."""
    codes = ",".join(s.strip().upper() for s in symbols.split(",") if s.strip())
    ratio_codes = (
        "PRICE_TO_EARNINGS,PRICE_TO_BOOK,ROAE_TR_AVG5Q,ROAA_TR_AVG5Q,"
        "EPS_TR,BVPS_CR,MARKETCAP"
    )
    res = _finfo_get(
        "ratios/latest",
        {
            "size": 500,
            "q": f"code:{codes}~ratioCode:{ratio_codes}",
        },
    )
    grouped: dict[str, dict[str, Any]] = {}
    for r in res.get("data", []):
        c = r.get("code")
        rc = r.get("ratioCode")
        if not c or not rc:
            continue
        item = grouped.setdefault(c, {"code": c, "reportDate": r.get("reportDate")})
        val = r.get("value")
        if rc == "MARKETCAP" and val is not None:
            item["marketCap_bil"] = round(val / 1e9, 2)
        else:
            item[rc] = round(val, 4) if isinstance(val, float) else val
    return {"symbols": codes, "ratios": list(grouped.values())}


@mcp.tool()
def get_company_events(symbol: str, limit: int = 10) -> dict[str, Any]:
    """Get recent corporate events (dividends, share issues, AGM, earnings announcements) for a Vietnamese stock symbol."""
    code = symbol.strip().upper()
    res = _finfo_get(
        "events",
        {"sort": "effectiveDate:desc", "size": limit, "q": f"code:{code}"},
    )
    events = [
        {
            "code": r.get("code"),
            "type": r.get("type"),
            "effectiveDate": r.get("effectiveDate"),
            "exDate": r.get("exDate"),
            "note": r.get("note") or r.get("localeContent") or r.get("eventDesc"),
        }
        for r in res.get("data", [])
    ]
    return {"symbol": code, "events": events}


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
