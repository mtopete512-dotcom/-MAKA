import streamlit as st
import pandas as pd
import numpy as np
import ccxt
import yfinance as yf
import requests
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
import os

st.set_page_config(page_title="Kraken Institutional Radar & Order-Flow Engine", layout="wide")

CSV_FILE = "kraken_mtf_trades.csv"
CT_TZ = ZoneInfo("America/Chicago")

ASSET_CONFIG = {
    "BTC": {
        "source": "kraken", "symbol": "BTC/USD", "yf_symbol": "BTC-USD", "group": "CRYPTO",
        "tier": "Tier 1 - Major Crypto", "base_atr_mult": 1.6, "round_step": 1000.0,
        "sniper_lev_cap": 10.0, "short_term_lev_cap": 10.0, "long_term_lev_cap": 3.0,
        "open_fee_pct": 0.02, "rollover_4h_pct": 0.015,
        "plain_english": "Bitcoin leads all crypto. Bots sweep PDH/PDL and Sunday ORB levels during session opens before rotating toward POC."
    },
    "Gold (PAXG)": {
        "source": "kraken", "symbol": "PAXG/USD", "yf_symbol": "GC=F", "group": "MACRO",
        "tier": "Tier 1 - Gold (24/7 Kraken)", "base_atr_mult": 1.5, "round_step": 100.0,
        "sniper_lev_cap": 10.0, "short_term_lev_cap": 10.0, "long_term_lev_cap": 3.0,
        "open_fee_pct": 0.02, "rollover_4h_pct": 0.015,
        "plain_english": "Trades 24/7 on Kraken. Inversely correlated with US Dollar (DXY); watch Sunday 6:00 PM CT Opening Bar sweeps."
    },
    "Brent Crude": {
        "source": "yfinance", "symbol": "BZ=F", "yf_symbol": "BZ=F", "group": "MACRO",
        "tier": "Tier 1 - Global Oil (24/7 Kraken)", "base_atr_mult": 1.7, "round_step": 5.0,
        "sniper_lev_cap": 8.0, "short_term_lev_cap": 8.0, "long_term_lev_cap": 3.0,
        "open_fee_pct": 0.02, "rollover_4h_pct": 0.015,
        "plain_english": "Sensitive to DXY, Sunday evening futures open, and Wednesday EIA oil inventory reports."
    },
    "SOL": {
        "source": "kraken", "symbol": "SOL/USD", "yf_symbol": "SOL-USD", "group": "CRYPTO",
        "tier": "Tier 2 - High-Beta Altcoin", "base_atr_mult": 2.0, "round_step": 10.0,
        "sniper_lev_cap": 7.0, "short_term_lev_cap": 7.0, "long_term_lev_cap": 3.0,
        "open_fee_pct": 0.02, "rollover_4h_pct": 0.018,
        "plain_english": "Moves 2x–3x harder than BTC. Must align with BTC's Daily direction."
    },
    "LTC": {
        "source": "kraken", "symbol": "LTC/USD", "yf_symbol": "LTC-USD", "group": "CRYPTO",
        "tier": "Tier 2 - Legacy Altcoin", "base_atr_mult": 1.8, "round_step": 10.0,
        "sniper_lev_cap": 7.0, "short_term_lev_cap": 7.0, "long_term_lev_cap": 3.0,
        "open_fee_pct": 0.02, "rollover_4h_pct": 0.018,
        "plain_english": "Lags BTC breakouts then snaps fast toward Volume Profile POC."
    },
    "ZEC": {
        "source": "kraken", "symbol": "ZEC/USD", "yf_symbol": "ZEC-USD", "group": "CRYPTO",
        "tier": "Tier 2 - Mid-Cap Crypto", "base_atr_mult": 2.2, "round_step": 10.0,
        "sniper_lev_cap": 5.0, "short_term_lev_cap": 5.0, "long_term_lev_cap": 2.5,
        "open_fee_pct": 0.02, "rollover_4h_pct": 0.02,
        "plain_english": "Thinner order book; bots sweep 5%–8% past PDH/PDL before reverting."
    },
    "HYPE": {
        "source": "kraken", "symbol": "HYPE/USD", "yf_symbol": "HYPE32196-USD", "group": "CRYPTO",
        "tier": "Tier 3 - Hyper-Volatile", "base_atr_mult": 2.5, "round_step": 5.0,
        "sniper_lev_cap": 4.0, "short_term_lev_cap": 4.0, "long_term_lev_cap": 2.0,
        "open_fee_pct": 0.02, "rollover_4h_pct": 0.02,
        "plain_english": "Extreme pullbacks after impulse runs. Long-term holds capped at 2.0x leverage."
    },
    "TRUMP": {
        "source": "kraken", "symbol": "TRUMP/USD", "yf_symbol": "TRUMP-USD", "group": "CRYPTO",
        "tier": "Tier 3 - News/Catalyst Meme", "base_atr_mult": 2.8, "round_step": 1.0,
        "sniper_lev_cap": 3.0, "short_term_lev_cap": 3.0, "long_term_lev_cap": 1.5,
        "open_fee_pct": 0.02, "rollover_4h_pct": 0.02,
        "plain_english": "Strictly catalyst-driven. Without real volume, bots bleed price down steadily."
    }
}

def send_ntfy_alert(topic, title, message, priority="high"):
    clean_topic = topic.strip().lstrip("/")
    if not clean_topic:
        return False
    url = "https://" + "ntfy.sh/" + clean_topic
    try:
        resp = requests.post(
            url,
            data=message.encode("utf-8"),
            headers={"Title": title, "Priority": priority, "Tags": "bell,chart_with_upwards_trend"},
            timeout=5
        )
        return resp.status_code == 200
    except Exception:
        return False

def compute_volume_profile(df, n_bars=42, n_bins=24):
    sub = df.tail(n_bars)
    p_min, p_max = float(sub["low"].min()), float(sub["high"].max())
    if p_max <= p_min:
        mid = (p_max + p_min) / 2.0
        return {"val": mid, "poc": mid, "vah": mid}

    edges = np.linspace(p_min, p_max, n_bins + 1)
    mids = (edges[:-1] + edges[1:]) / 2.0
    vol_hist = np.zeros(n_bins)

    for _, r in sub.iterrows():
        lo, hi, v = float(r["low"]), float(r["high"]), float(r.get("vol", 0.0))
        touched = np.where((edges[1:] >= lo) & (edges[:-1] <= hi))[0]
        if len(touched) > 0:
            vol_hist[touched] += v / len(touched)

    poc_idx = int(np.argmax(vol_hist))
    poc = float(mids[poc_idx])
    total_v = float(vol_hist.sum())
    target_v = total_v * 0.70

    low_i, high_i = poc_idx, poc_idx
    acc_v = float(vol_hist[poc_idx])
    while acc_v < target_v and (low_i > 0 or high_i < n_bins - 1):
        left_v = vol_hist[low_i - 1] if low_i > 0 else -1
        right_v = vol_hist[high_i + 1] if high_i < n_bins - 1 else -1
        if right_v >= left_v and high_i < n_bins - 1:
            high_i += 1
            acc_v += float(vol_hist[high_i])
        elif low_i > 0:
            low_i -= 1
            acc_v += float(vol_hist[low_i])
        else:
            break

    return {"val": float(edges[low_i]), "poc": poc, "vah": float(edges[high_i + 1])}

def compute_opening_bar_orb(df_4h):
    df = df_4h.copy()
    if not isinstance(df.index, pd.DatetimeIndex):
        df.index = pd.to_datetime(df["ts"], unit="ms", utc=True)

    ct_idx = df.index.tz_convert(CT_TZ)
    session_opens = df[np.isin(ct_idx.hour, (18, 19))]  # first 4H bar at/after 6 PM CT (DST-safe)
    sunday_opens = session_opens[session_opens.index.tz_convert(CT_TZ).weekday == 6]  # Sunday evening CT

    if not sunday_opens.empty:
        orb_bar = sunday_opens.iloc[-1]
        orb_label = f"Sunday 6:00 PM CT Weekly Opening Bar ({str(sunday_opens.index[-1])[:10]})"
    elif not session_opens.empty:
        orb_bar = session_opens.iloc[-1]
        orb_label = f"Daily 6:00 PM CT Session Opening Bar ({str(session_opens.index[-1])[:16]} UTC)"
    else:
        orb_bar = df.iloc[-2]
        orb_label = "Prior 4-Hour Opening Bar"

    orb_high, orb_low = float(orb_bar["high"]), float(orb_bar["low"])
    orb_mid = (orb_high + orb_low) / 2.0
    curr_px = float(df.iloc[-1]["close"])

    if curr_px > orb_high:
        orb_state = "ABOVE Opening Bar High (Bullish Breakout)"
    elif curr_px < orb_low:
        orb_state = "BELOW Opening Bar Low (Bearish Breakdown)"
    else:
        orb_state = "INSIDE Opening Bar Range"

    return {"orb_label": orb_label, "orb_high": orb_high, "orb_low": orb_low, "orb_mid": orb_mid, "orb_state": orb_state}

def compute_adx(df, period=14):
    high, low, close = df["high"], df["low"], df["close"]
    plus_dm = high.diff().clip(lower=0)
    minus_dm = (-low.diff()).clip(lower=0)
    plus_dm, minus_dm = (np.where(plus_dm > minus_dm, plus_dm, 0.0),
                         np.where(minus_dm > plus_dm, minus_dm, 0.0))

    tr = pd.concat([high - low, (high - close.shift(1)).abs(), (low - close.shift(1)).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1/period, adjust=False).mean()
    plus_di = 100 * (pd.Series(plus_dm, index=df.index).ewm(alpha=1/period, adjust=False).mean() / atr.replace(0, np.nan))
    minus_di = 100 * (pd.Series(minus_dm, index=df.index).ewm(alpha=1/period, adjust=False).mean() / atr.replace(0, np.nan))
    dx = 100 * ((plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan))
    adx = dx.ewm(alpha=1/period, adjust=False).mean()
    return float(adx.iloc[-1]) if not np.isnan(adx.iloc[-1]) else 15.0

def analyze_timeframe(df, window_label="44-Hour", round_step=100.0, pdh=None, pdl=None):
    df = df.copy()
    df["prev_close"] = df["close"].shift(1)
    df["tr"] = df[["high", "prev_close"]].max(axis=1) - df[["low", "prev_close"]].min(axis=1)
    atr_14 = float(df["tr"].tail(14).mean())
    atr_5 = float(df["tr"].tail(5).mean())
    atr_20 = float(df["tr"].tail(20).mean())
    vol_ratio = atr_5 / atr_20 if atr_20 > 0 else 1.0

    df["ema20"] = df["close"].ewm(span=20, adjust=False).mean()
    df["ema50"] = df["close"].ewm(span=50, adjust=False).mean()
    df["ema100"] = df["close"].ewm(span=100, adjust=False).mean()
    adx_14 = compute_adx(df, 14)

    last, prev = df.iloc[-1], df.iloc[-2]
    price = float(last["close"])
    ema20, ema50, ema100 = float(last["ema20"]), float(last["ema50"]), float(last["ema100"])

    if price > ema20 and ema20 > ema50:
        bias = "Going Up (Bullish)"
    elif price < ema20 and ema20 < ema50:
        bias = "Going Down (Bearish)"
    else:
        bias = "Sideways / Choppy"

    full_bull_stack = (price > ema20 > ema50 > ema100) and (adx_14 >= 22)
    full_bear_stack = (price < ema20 < ema50 < ema100) and (adx_14 >= 22)

    # Volume & 6-Bar Cumulative Delta
    avg_vol = float(df["vol"].iloc[-21:-1].mean()) if "vol" in df.columns else 1.0
    avg_vol = max(avg_vol, 1e-9)
    rel_vol_completed = max(float(last["vol"]), float(prev["vol"])) / avg_vol
    last6 = df.tail(6)
    signed_vol = np.where(last6["close"] >= last6["open"], last6["vol"], -last6["vol"])
    cum_delta_ratio = float(signed_vol.sum()) / avg_vol

    # Scan backward 30 bars for most recent valid institutional sweep (0.15x ATR wick + 1.15x vol + CLV >= 0.65)
    last_sweep_info = None
    for offset in range(1, min(30, len(df) - 12)):
        idx_pos = len(df) - offset
        bar = df.iloc[idx_pos]
        prior_pool = df.iloc[idx_pos - 11:idx_pos - 1]
        sh, sl = float(prior_pool["high"].max()), float(prior_pool["low"].min())
        b_range = max(1e-9, float(bar["high"]) - float(bar["low"]))
        b_vol_rel = float(bar["vol"]) / avg_vol

        # Check Bullish Sweep
        bull_wick = sl - float(bar["low"])
        bull_clv = (float(bar["close"]) - float(bar["low"])) / b_range
        swept_pdl = (pdl is not None) and (float(bar["low"]) <= pdl - 0.15 * atr_14) and (float(bar["close"]) > pdl)
        if ((bull_wick >= 0.15 * atr_14 and float(bar["close"]) > sl) or swept_pdl) and b_vol_rel >= 1.15 and bull_clv >= 0.65:
            ts_str = bar.name.astimezone(CT_TZ).strftime("%b %d %I:%M %p CT") if isinstance(bar.name, pd.Timestamp) else f"{offset-1} bars ago"
            last_sweep_info = {
                "type": "BULLISH", "bars_ago": offset - 1, "sweep_px": float(bar["low"]),
                "midpoint": (float(bar["high"]) + float(bar["low"])) / 2.0,
                "time_str": ts_str, "swept_pd": swept_pdl, "giant_candle": b_range > 1.8 * atr_14
            }
            break

        # Check Bearish Sweep
        bear_wick = float(bar["high"]) - sh
        bear_clv = (float(bar["high"]) - float(bar["close"])) / b_range
        swept_pdh = (pdh is not None) and (float(bar["high"]) >= pdh + 0.15 * atr_14) and (float(bar["close"]) < pdh)
        if ((bear_wick >= 0.15 * atr_14 and float(bar["close"]) < sh) or swept_pdh) and b_vol_rel >= 1.15 and bear_clv >= 0.65:
            ts_str = bar.name.astimezone(CT_TZ).strftime("%b %d %I:%M %p CT") if isinstance(bar.name, pd.Timestamp) else f"{offset-1} bars ago"
            last_sweep_info = {
                "type": "BEARISH", "bars_ago": offset - 1, "sweep_px": float(bar["high"]),
                "midpoint": (float(bar["high"]) + float(bar["low"])) / 2.0,
                "time_str": ts_str, "swept_pd": swept_pdh, "giant_candle": b_range > 1.8 * atr_14
            }
            break

    recent_7, prev_7 = df.iloc[-7:], df.iloc[-14:-7]
    hh_hl = (recent_7["high"].max() > prev_7["high"].max()) and (recent_7["low"].min() > prev_7["low"].min())
    lh_ll = (recent_7["high"].max() < prev_7["high"].max()) and (recent_7["low"].min() < prev_7["low"].min())

    fresh_sweep = last_sweep_info is not None and last_sweep_info["bars_ago"] <= 1
    if fresh_sweep and last_sweep_info["type"] == "BULLISH":
        structure, direction = "Bullish Institutional Sweep", "LONG"
    elif fresh_sweep and last_sweep_info["type"] == "BEARISH":
        structure, direction = "Bearish Institutional Sweep", "SHORT"
    elif hh_hl and bias == "Going Up (Bullish)":
        structure, direction = "Clean Uptrend (Higher Highs)", "LONG"
    elif lh_ll and bias == "Going Down (Bearish)":
        structure, direction = "Clean Downtrend (Lower Lows)", "SHORT"
    else:
        structure, direction = "Trapped in Range (No Trend)", "WAIT"

    # Multi-Tier Liquidity Magnets & Volume Profile
    lookback_11 = df.iloc[-12:-1]
    bsl_pool, ssl_pool = float(lookback_11["high"].max()), float(lookback_11["low"].min())
    weekly_bars = df.tail(42)
    wk_high, wk_low = float(weekly_bars["high"].max()), float(weekly_bars["low"].min())
    vp = compute_volume_profile(df, n_bars=42)

    bsl_sweep_zone = bsl_pool + (0.35 * atr_14)
    ssl_sweep_zone = max(0.0001, ssl_pool - (0.35 * atr_14))
    pct_to_bsl = ((bsl_pool - price) / price) * 100
    pct_to_ssl = ((price - ssl_pool) / price) * 100

    nearest_round = round(price / round_step) * round_step
    near_pd = (pdh is not None and abs(pdh - price) <= 0.4 * atr_14) or (pdl is not None and abs(price - pdl) <= 0.4 * atr_14)
    in_trap_zone = (abs(bsl_pool - price) <= 0.5 * atr_14) or (abs(price - ssl_pool) <= 0.5 * atr_14) or near_pd

    # Primary Profit Magnet (PDH/PDL opposite extreme + POC)
    if direction == "LONG":
        primary_target_magnet = pdh if (pdh and pdh > price) else bsl_pool
        magnet_desc = f"PDH/High Pool ${primary_target_magnet:,.4f} (+{((primary_target_magnet-price)/price)*100:.2f}%) | POC ${vp['poc']:,.4f}"
    elif direction == "SHORT":
        primary_target_magnet = pdl if (pdl and pdl < price) else ssl_pool
        magnet_desc = f"PDL/Low Pool ${primary_target_magnet:,.4f} (-{((price-primary_target_magnet)/price)*100:.2f}%) | POC ${vp['poc']:,.4f}"
    else:
        primary_target_magnet = vp["poc"]
        magnet_desc = f"High Pool ${bsl_pool:,.4f} (+{pct_to_bsl:.2f}%) | Low Pool ${ssl_pool:,.4f} (-{pct_to_ssl:.2f}%)"

    # Williams Breakout & Grimes Keltner Pullback Zones
    williams_buy = float(last["open"]) + 0.5 * (float(prev["high"]) - float(prev["low"]))
    williams_sell = float(last["open"]) - 0.5 * (float(prev["high"]) - float(prev["low"]))
    keltner_upper, keltner_lower = ema20 + 2.0 * atr_14, ema20 - 2.0 * atr_14

    return {
        "price": price, "atr_14": atr_14, "vol_ratio": vol_ratio, "adx_14": adx_14,
        "ema20": ema20, "ema50": ema50, "ema100": ema100,
        "full_bull_stack": full_bull_stack, "full_bear_stack": full_bear_stack,
        "bias": bias, "structure": structure, "direction": direction,
        "rel_vol": rel_vol_completed, "cum_delta_ratio": cum_delta_ratio,
        "last_sweep": last_sweep_info, "fresh_sweep": fresh_sweep,
        "bsl_pool": bsl_pool, "ssl_pool": ssl_pool,
        "bsl_sweep_zone": bsl_sweep_zone, "ssl_sweep_zone": ssl_sweep_zone,
        "pct_to_bsl": pct_to_bsl, "pct_to_ssl": pct_to_ssl,
        "wk_high": wk_high, "wk_low": wk_low, "pdh": pdh, "pdl": pdl,
        "nearest_round": nearest_round, "vp": vp,
        "in_trap_zone": in_trap_zone, "primary_target_magnet": primary_target_magnet,
        "magnet_desc": magnet_desc, "williams_buy": williams_buy, "williams_sell": williams_sell,
        "keltner_upper": keltner_upper, "keltner_lower": keltner_lower
    }

@st.cache_data(ttl=120)
def scan_multi_timeframe():
    exchange = ccxt.kraken({"enableRateLimit": True})
    results = {}

    # Fetch US Dollar Index (DXY) for Gold & Oil Macro Anchor
    try:
        dxy_hist = yf.Ticker("DX-Y.NYB").history(period="3mo", interval="1d").tail(60).rename(
            columns={"Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "vol"}
        )
        dxy_1d = analyze_timeframe(dxy_hist, window_label="11-Day", round_step=1.0)
        results["__DXY__"] = dxy_1d["bias"]
    except Exception:
        results["__DXY__"] = "Sideways / Choppy"

    for name, cfg in ASSET_CONFIG.items():
        try:
            if cfg["source"] == "kraken":
                df_1d = pd.DataFrame(exchange.fetch_ohlcv(cfg["symbol"], "1d", limit=120), columns=["ts", "open", "high", "low", "close", "vol"])
                df_4h = pd.DataFrame(exchange.fetch_ohlcv(cfg["symbol"], "4h", limit=120), columns=["ts", "open", "high", "low", "close", "vol"])
                df_1h = pd.DataFrame(exchange.fetch_ohlcv(cfg["symbol"], "1h", limit=120), columns=["ts", "open", "high", "low", "close", "vol"])
                df_1d.index = pd.to_datetime(df_1d["ts"], unit="ms", utc=True)
                df_4h.index = pd.to_datetime(df_4h["ts"], unit="ms", utc=True)
                df_1h.index = pd.to_datetime(df_1h["ts"], unit="ms", utc=True)
            else:
                ticker = yf.Ticker(cfg["symbol"])
                df_1d = ticker.history(period="6mo", interval="1d").tail(120).rename(columns={"Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "vol"})
                raw_1h = ticker.history(period="1mo", interval="1h").rename(columns={"Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "vol"})
                raw_1h.index = raw_1h.index.tz_localize("UTC") if raw_1h.index.tz is None else raw_1h.index.tz_convert("UTC")
                df_1h = raw_1h.tail(120)
                df_4h = raw_1h.resample("4h", origin="epoch").agg({"open": "first", "high": "max", "low": "min", "close": "last", "vol": "sum"}).dropna()
                if len(df_4h) > 121:
                    df_4h = df_4h.iloc[1:]
                df_4h = df_4h.tail(120)

            pdh = float(df_1d.iloc[-2]["high"])
            pdl = float(df_1d.iloc[-2]["low"])

            d1 = analyze_timeframe(df_1d, "11-Day", cfg["round_step"], pdh, pdl)
            h4 = analyze_timeframe(df_4h, "44-Hour", cfg["round_step"], pdh, pdl)
            h1 = analyze_timeframe(df_1h, "11-Hour", cfg["round_step"], pdh, pdl)
            orb = compute_opening_bar_orb(df_4h)

            results[name] = {"status": "LIVE", "1d": d1, "4h": h4, "1h": h1, "orb": orb, "pdh": pdh, "pdl": pdl}
        except Exception as e:
            results[name] = {"status": "ERROR", "error": str(e)}
    return results

def evaluate_asset_gatekeeper(name, cfg, d, btc_bias, dxy_bias, rem_risk, is_sun_asia, is_weekend, in_killzone, df_trades, now_utc):
    if d.get("status") != "LIVE":
        return {"light": "🔴 FLASH RED", "action": "FEED ERROR", "horizon": "NONE", "reason": "Live data unavailable.", "timing": "N/A", "sweep_status": "N/A", "score": 0, "a1": False, "st": False, "lt": False}

    d1, h4, h1 = d["1d"], d["4h"], d["1h"]
    px = h4["price"]

    # 8-Hour Anti-Overtrading Cooldown Check
    if not df_trades.empty:
        closed_asset = df_trades[(df_trades["Asset"] == name) & (df_trades["Status"] == "CLOSED")]
        for _, r in closed_asset.iterrows():
            t_str = str(r.get("Exit_Time", "")) if pd.notna(r.get("Exit_Time", "")) and str(r.get("Exit_Time", "")).strip() else str(r.get("Open_Time", ""))
            if t_str:
                hrs_since = (now_utc - pd.to_datetime(t_str, utc=True)).total_seconds() / 3600.0
                if 0 <= hrs_since < 8.0:
                    return {"light": "🔴 FLASH RED", "action": f"COOLDOWN ({8.0 - hrs_since:.1f}h Left)", "horizon": "NONE", "reason": "8-hour anti-overtrading cooldown active after recent exit.", "timing": "COOLDOWN", "sweep_status": "LOCKED", "score": 0, "a1": False, "st": False, "lt": False}

    if rem_risk < 40:
        return {"light": "🔴 FLASH RED", "action": "STOP FOR TODAY (3% Limit)", "horizon": "NONE", "reason": "Daily $300 risk budget reached.", "timing": "LOCKED", "sweep_status": "LOCKED", "score": 0, "a1": False, "st": False, "lt": False}

    if is_weekend:
        return {"light": "🔴 FLASH RED", "action": "DO NOT TRADE (Weekend)", "horizon": "NONE", "reason": "Weekend thin order book — wait for Sunday 10 PM CT.", "timing": "WEEKEND", "sweep_status": "WAIT", "score": 10, "a1": False, "st": False, "lt": False}

    if is_sun_asia and not h4["fresh_sweep"]:
        return {"light": "🟡 FLASH YELLOW", "action": "WAIT (Sunday Asia Open)", "horizon": "NONE", "reason": "Let Sunday 6 PM–10 PM CT Opening Bar finish sweeping stops.", "timing": "TOO EARLY", "sweep_status": "WAIT FOR SWEEP", "score": 30, "a1": False, "st": False, "lt": False}

    # Determine Candidate Horizon & Direction
    lt_trend_ok = (d1["full_bull_stack"] and h4["bias"] == "Going Up (Bullish)") or (d1["full_bear_stack"] and h4["bias"] == "Going Down (Bearish)") or d1["fresh_sweep"]
    a1_sweep_ok = h1["fresh_sweep"] and in_killzone and (h1["direction"] in h4["bias"]) and (h1["direction"] in d1["bias"])
    st_setup_ok = h4["direction"] in ["LONG", "SHORT"]

    if a1_sweep_ok:
        horizon, tf_data, cand_dir = "A1+ 1-HOUR SNIPER (1–8 Hours)", h1, h1["direction"]
    elif lt_trend_ok and d1["direction"] in ["LONG", "SHORT"]:
        horizon, tf_data, cand_dir = "LONG-TERM 1D TREND (4–14 Days)", d1, d1["direction"]
    elif st_setup_ok:
        horizon, tf_data, cand_dir = "SHORT-TERM 4H SWING (1–3 Days)", h4, h4["direction"]
    else:
        sweep_lbl = f"Last sweep {h4['last_sweep']['bars_ago']} bars ago (Expired)" if h4["last_sweep"] else "No sweep yet"
        return {"light": "🔴 FLASH RED", "action": "WAIT (No A+ Setup)", "horizon": "NONE (WAIT)", "reason": "Market is choppy or waiting for a clean sweep/pullback.", "timing": "WAIT", "sweep_status": sweep_lbl, "score": 20, "a1": False, "st": False, "lt": False}

    # Macro Anchor Checks (BTC for Crypto, DXY for Gold/Oil)
    if cfg["group"] == "CRYPTO" and name != "BTC":
        if (cand_dir == "LONG" and btc_bias == "Going Down (Bearish)") or (cand_dir == "SHORT" and btc_bias == "Going Up (Bullish)"):
            return {"light": "🔴 FLASH RED", "action": "BLOCKED (BTC Conflict)", "horizon": horizon, "reason": f"Cannot {cand_dir} {name} against Bitcoin's Daily direction.", "timing": "BLOCKED", "sweep_status": "CONFLICT", "score": 15, "a1": False, "st": False, "lt": False}
    if cfg["group"] == "MACRO":
        if (cand_dir == "LONG" and dxy_bias == "Going Up (Bullish)") or (cand_dir == "SHORT" and dxy_bias == "Going Down (Bearish)"):
            return {"light": "🔴 FLASH RED", "action": "BLOCKED (US Dollar Conflict)", "horizon": horizon, "reason": f"US Dollar (DXY) is moving against {name}.", "timing": "BLOCKED", "sweep_status": "CONFLICT", "score": 15, "a1": False, "st": False, "lt": False}

    # Trap Zone Check (Too Early)
    if tf_data["in_trap_zone"] and not tf_data["fresh_sweep"]:
        return {"light": "🟡 FLASH YELLOW", "action": "WAIT (Bots Hunting Stops)", "horizon": horizon, "reason": "Price is right next to an unswept liquidity pool — wait for sweep wick.", "timing": "TOO EARLY — BOT HUNT", "sweep_status": "WAIT (TRAP ZONE)", "score": 45, "a1": False, "st": False, "lt": False}

    # Extension & Stale Sweep Check (Too Late)
    ema_dist_atr = abs(px - tf_data["ema20"]) / max(1e-9, tf_data["atr_14"])
    max_ext = 1.5 if "A1+" in horizon else (1.8 if "SHORT-TERM" in horizon else 2.2)
    giant_candle = tf_data["last_sweep"]["giant_candle"] if tf_data["fresh_sweep"] else False
    stale_sweep = (tf_data["last_sweep"] is not None) and (tf_data["last_sweep"]["bars_ago"] >= 2) and not tf_data["fresh_sweep"]

    if ema_dist_atr > max_ext or giant_candle:
        return {"light": "🔴 FLASH RED", "action": "TOO LATE (DO NOT CHASE)", "horizon": horizon, "reason": f"Price is extended ({ema_dist_atr:.2f}x ATR from 20 EMA) or giant exhaustion candle — wait for pullback.", "timing": "TOO LATE — WAIT FOR PULLBACK", "sweep_status": "TOO LATE", "score": 35, "a1": False, "st": False, "lt": False}

    # Long-Term Value Zone Pullback Check
    if "LONG-TERM" in horizon and not d1["fresh_sweep"] and abs(px - d1["ema20"]) > 0.65 * d1["atr_14"]:
        return {"light": "🟡 FLASH YELLOW", "action": "WAIT FOR PULLBACK TO 20 EMA", "horizon": horizon, "reason": f"Strong trend active, wait for pullback into Grimes Value Zone (${d1['ema20']:,.4f}).", "timing": "WAIT FOR PULLBACK", "sweep_status": "TREND ACTIVE", "score": 65, "a1": False, "st": False, "lt": False}

    # Volume Floor Check
    vol_floor = 1.0 if tf_data["fresh_sweep"] else 1.15
    if tf_data["rel_vol"] < vol_floor:
        return {"light": "🔴 FLASH RED", "action": "WAIT (Weak Volume)", "horizon": horizon, "reason": f"Relative volume ({tf_data['rel_vol']:.2f}x) is below {vol_floor:.2f}x institutional threshold.", "timing": "LOW VOLUME", "sweep_status": "WEAK FLOW", "score": 40, "a1": False, "st": False, "lt": False}

    # Compute A+ Setup Score (0-100)
    score = 40
    if tf_data["fresh_sweep"]:
        score += 30
    if d1["direction"] == h4["direction"] and d1["direction"] != "WAIT":
        score += 15
    if tf_data["rel_vol"] >= 1.25:
        score += 15

    sweep_status = f"SWEEP OCCURRED ({tf_data['last_sweep']['time_str']})" if tf_data["fresh_sweep"] else ("STALE SWEEP — PULLBACK ENTRY" if stale_sweep else "TREND CONTINUATION")
    boost_tag = " (A+ MACRO SWEEP BOOST)" if ("LONG-TERM" in horizon and d1["fresh_sweep"]) else ""

    return {
        "light": "🟢 FLASH GREEN",
        "action": f"ENTER {cand_dir}{boost_tag}",
        "horizon": horizon,
        "reason": f"A+ Institutional Setup confirmed ({tf_data['structure']} | {tf_data['rel_vol']:.2f}x Vol).",
        "timing": "PRIME TIMING (SWEET SPOT)",
        "sweep_status": sweep_status,
        "score": min(100, score),
        "a1": "A1+" in horizon,
        "st": "SHORT-TERM" in horizon,
        "lt": "LONG-TERM" in horizon
    }

def load_trades():
    if "trades_df" in st.session_state:
        return st.session_state.trades_df
    if os.path.exists(CSV_FILE):
        df = pd.read_csv(CSV_FILE)
    else:
        df = pd.DataFrame(columns=[
            "Open_Time", "Exit_Time", "Asset", "Group", "Horizon", "Direction",
            "Entry_Price", "Mental_Invalidation", "Highest_Since_Entry", "Lowest_Since_Entry",
            "Target_Zone", "Units", "Notional_Value", "Effective_Lev", "Risk_Dollars",
            "Open_Fee", "Rollover_4H_Dollar", "Status", "Exit_Price", "Net_PnL"
        ])
    st.session_state.trades_df = df
    return df

def save_trade(df):
    st.session_state.trades_df = df
    df.to_csv(CSV_FILE, index=False)

def run_backtest(hist, cfg, start_cap, stress, max_lev):
    fee_mult = 2.0 if stress else 1.0
    slip = 0.001 if stress else 0.0
    eq, peak, mdd, streak, worst = start_cap, start_cap, 0.0, 0, 0
    trades, pos = [], None
    for i in range(105, len(hist)):
        win = hist.iloc[i - 105:i]  # only bars BEFORE bar i: zero look-ahead
        sig = analyze_timeframe(win, "11-Day", cfg["round_step"], float(win.iloc[-2]["high"]), float(win.iloc[-2]["low"]))
        bar, d = hist.iloc[i], str(hist.index[i])[:10]
        o, h, l, c = (float(bar[k]) for k in ("open", "high", "low", "close"))
        if pos:
            pos["days"] += 1
            long = pos["dir"] == "LONG"
            stop_hit = (l <= pos["inv"]) if long else (h >= pos["inv"])
            tp_hit = (h >= pos["tp"]) if long else (l <= pos["tp"])
            px = reason = None
            if stop_hit:   # stop wins if both hit in one bar (conservative); gap-aware fill
                px, reason = (min(o, pos["inv"]) if long else max(o, pos["inv"])), "Chandelier / Safety Exit"
            elif tp_hit:
                px, reason = (max(o, pos["tp"]) if long else min(o, pos["tp"])), "Profit Goal Reached"
            elif (long and sig["bias"] == "Going Down (Bearish)") or ((not long) and sig["bias"] == "Going Up (Bullish)"):
                px, reason = c, "Daily Trend Reversed"
            if px is None:   # ratchet the trailing stop AFTER the bar; applies from next bar
                if long:
                    pos["ext"] = max(pos["ext"], h)
                    if h > pos["entry"] + pos["atr"]:
                        pos["inv"] = max(pos["inv"], pos["ext"] - 2.5 * pos["atr"])
                else:
                    pos["ext"] = min(pos["ext"], l)
                    if l < pos["entry"] - pos["atr"]:
                        pos["inv"] = min(pos["inv"], pos["ext"] + 2.5 * pos["atr"])
            else:
                fill = px * (1 - slip) if long else px * (1 + slip)
                fees = (pos["open_fee"] + pos["notional"] * (cfg["rollover_4h_pct"] / 100.0) * 6 * pos["days"]) * fee_mult
                gross = (fill - pos["entry"]) * pos["units"] if long else (pos["entry"] - fill) * pos["units"]
                net = gross - fees
                eq += net
                peak = max(peak, eq)
                mdd = max(mdd, (peak - eq) / peak * 100)
                streak = streak + 1 if net <= 0 else 0
                worst = max(worst, streak)
                trades.append({"Entry": pos["date"], "Exit": d, "Dir": pos["dir"], "Entry Px": round(pos["entry"], 4),
                               "Exit Px": round(fill, 4), "Reason": reason, "Fees ($)": round(fees, 2),
                               "Net P&L ($)": round(net, 2), "Balance ($)": round(eq, 2)})
                pos = None
        if pos is None:
            lt_ok = sig["full_bull_stack"] or sig["full_bear_stack"] or sig["fresh_sweep"]
            in_val = abs(sig["price"] - sig["ema20"]) <= 0.65 * sig["atr_14"]
            if lt_ok and sig["direction"] in ("LONG", "SHORT") and (in_val or sig["fresh_sweep"]):
                long = sig["direction"] == "LONG"
                fill = o * (1 + slip) if long else o * (1 - slip)
                atr, vr = sig["atr_14"], sig["vol_ratio"]
                vol_s = max(0.85, min(1.50, vr))
                risk_s = 1.0 / max(1.0, min(2.0, vr))
                r_pct = (0.020 if sig["fresh_sweep"] else 0.015) * risk_s
                inv_d = max(2.5, cfg["base_atr_mult"] + 0.7) * vol_s * atr
                inv = fill - inv_d if long else fill + inv_d
                tp = fill + 2.0 * inv_d if long else max(0.0001, fill - 2.0 * inv_d)
                lev = min(max_lev, cfg["long_term_lev_cap"]) * risk_s
                units = min(eq * r_pct / inv_d, eq * lev * 0.65 / fill)
                if units > 0:
                    pos = {"date": d, "dir": sig["direction"], "entry": fill, "inv": inv, "tp": tp, "ext": fill,
                           "atr": atr, "units": units, "notional": units * fill,
                           "open_fee": units * fill * cfg["open_fee_pct"] / 100.0, "days": 0}
    return pd.DataFrame(trades), eq, mdd, worst

# ==========================================================================
# ONE-PAGE LAYOUT (no tabs). Backend math above is unchanged.
# ==========================================================================
c_head, c_ref = st.columns([5, 1])
with c_head:
    st.title("Kraken Trade Radar")
    st.caption("One page. Green = enter now. Yellow = watch closely. Everything else is tucked away.")
with c_ref:
    if st.button("Refresh Live Feed"):
        st.cache_data.clear()
        st.rerun()

if st.session_state.get("flash"):
    st.success(st.session_state.pop("flash"))

# Page sections, in the order they appear on screen. They are filled in a different order below
# because the settings (balance, risk limits) must be read before anything is calculated.
watcher_box = st.container()
cards_box = st.container()
coins_box = st.container()
blocked_box = st.container()
settings_box = st.container()

df_trades = load_trades()

# ---------------- SETTINGS (rendered at the bottom of the page) ----------------
with settings_box:
    st.divider()
    with st.expander("Settings, Phone Alerts & Trade Log Backup"):
        st.markdown("#### Account & risk")
        s1, s2 = st.columns(2)
        with s1:
            account_equity = st.number_input("Total Balance ($)", min_value=500.0, value=10000.0, step=500.0)
            max_daily_loss_pct = st.slider("Max Daily Loss Limit (%)", 1.0, 5.0, 3.0, 0.5)
        with s2:
            max_leverage_setting = st.slider("Global Max Leverage Cap (x)", 1.0, 10.0, 10.0, 0.5)
            min_margin_buffer_pct = st.slider("Untouched Safety Cushion (%)", 25, 60, 35, 5)
        max_daily_loss_dollars = account_equity * (max_daily_loss_pct / 100.0)

        st.markdown("#### Phone alerts (ntfy.sh)")
        try:
            default_ntfy = st.secrets.get("NTFY_TOPIC", "")
        except Exception:
            default_ntfy = ""
        ntfy_topic = st.text_input("Secret ntfy topic name", value=default_ntfy, placeholder="e.g. wf_kraken_9921")
        if st.button("Send Test Alert"):
            if send_ntfy_alert(ntfy_topic, "Kraken Radar Connected", "Push alerts are active!"):
                st.success("Sent! Check your phone.")
            else:
                st.error("Enter a topic name above first.")

        st.markdown("#### Trade log backup")
        st.caption("Streamlit Cloud forgets saved files when the app restarts. Download a backup after trading and restore it here if needed.")
        b1, b2 = st.columns(2)
        with b1:
            st.download_button("Download Trade Log", data=df_trades.to_csv(index=False).encode("utf-8"),
                               file_name="kraken_mtf_trades.csv", mime="text/csv")
        with b2:
            up_file = st.file_uploader("Restore Trade Log", type=["csv"])
        if up_file is not None and st.session_state.get("restored_file_id") != (up_file.name, up_file.size):
            save_trade(pd.read_csv(up_file))
            st.session_state.restored_file_id = (up_file.name, up_file.size)
            st.success("Restored!")
            st.rerun()

        _closed = df_trades[df_trades["Status"] == "CLOSED"]
        if not _closed.empty:
            st.markdown("#### Closed trades")
            st.metric("Total Profit / Loss (after fees)", f"${_closed['Net_PnL'].sum():,.2f}")
            st.dataframe(_closed, width="stretch", hide_index=True)

# ---------------- LIVE DATA, CLOCK, DAILY RISK BUDGET ----------------
market_data = scan_multi_timeframe()
btc_bias = market_data.get("BTC", {}).get("1d", {}).get("bias", "Sideways / Choppy")
dxy_bias = market_data.get("__DXY__", "Sideways / Choppy")

now_utc = datetime.now(timezone.utc)
now_ct = now_utc.astimezone(CT_TZ)

ct_wd, ct_mins = now_ct.weekday(), now_ct.hour * 60 + now_ct.minute   # Mon=0 ... Sun=6
is_weekend = (ct_wd == 4 and ct_mins >= 16 * 60) or (ct_wd == 5) or (ct_wd == 6 and ct_mins < 18 * 60)
is_sun_asia = (ct_wd == 6 and 18 * 60 <= ct_mins < 22 * 60)
is_london_kz = (ct_wd < 5) and (1 * 60 <= ct_mins < 4 * 60)
is_ny_kz = (ct_wd < 5) and (7 * 60 + 30 <= ct_mins < 10 * 60)
in_killzone = is_sun_asia or is_london_kz or is_ny_kz

open_trades = df_trades[df_trades["Status"] == "OPEN"].copy()
_exit_ct = pd.to_datetime(df_trades["Exit_Time"], utc=True, errors="coerce").dt.tz_convert(CT_TZ).dt.date
closed_today = df_trades[(df_trades["Status"] == "CLOSED") & (_exit_ct == now_ct.date())]
realized_loss_today = abs(min(0.0, closed_today["Net_PnL"].sum())) if not closed_today.empty else 0.0
open_risk_total = open_trades["Risk_Dollars"].sum() if not open_trades.empty else 0.0
rem_risk = max(0.0, max_daily_loss_dollars - realized_loss_today - open_risk_total)

evaluations = {}
for name, cfg in ASSET_CONFIG.items():
    evaluations[name] = evaluate_asset_gatekeeper(
        name, cfg, market_data.get(name, {}), btc_bias, dxy_bias,
        rem_risk, is_sun_asia, is_weekend, in_killzone, df_trades, now_utc
    )


# ==========================================================================
# HELPERS (plain-English wording + trade actions)
# ==========================================================================
def unit_label(cfg):
    return cfg["symbol"].split("/")[0] if "/" in cfg["symbol"] else "units"

def mode_from_horizon(horizon):
    if "A1+" in horizon:
        return "A1"
    if "SHORT-TERM" in horizon:
        return "ST"
    if "LONG-TERM" in horizon:
        return "LT"
    return None

def hold_text(mode):
    return {"A1": "Quick trade — usually held 1 to 8 hours",
            "ST": "Swing trade — usually held 1 to 3 days",
            "LT": "Trend trade — usually held 4 to 14 days"}[mode]

def build_plan(name, mode, d):
    """Same sizing math as before (risk %, ATR distance, leverage caps, liquidation shield, fees)."""
    cfg = ASSET_CONFIG[name]
    d1, h4, h1 = d["1d"], d["4h"], d["1h"]
    px = h1["price"]

    if mode == "A1":
        tf, base_r, base_m, cap_l, h_label = h1, 0.005, 1.8, cfg["sniper_lev_cap"], "A1+ 1-HOUR SNIPER (1–8 Hours)"
    elif mode == "ST":
        tf, base_r, base_m, cap_l, h_label = h4, 0.0075, cfg["base_atr_mult"] + 0.3, cfg["short_term_lev_cap"], "SHORT-TERM 4H SWING (1–3 Days)"
    else:
        base_r = 0.020 if d1["fresh_sweep"] else 0.015
        tf, base_m, cap_l, h_label = d1, max(2.5, cfg["base_atr_mult"] + 0.7), cfg["long_term_lev_cap"], "LONG-TERM 1D TREND (4–14 Days)"

    direction = tf["direction"] if tf["direction"] in ["LONG", "SHORT"] else ("SHORT" if tf["bias"] == "Going Down (Bearish)" else "LONG")

    vol_scale = max(0.85, min(1.50, tf["vol_ratio"]))
    risk_scale = 1.0 / max(1.0, min(2.0, tf["vol_ratio"]))
    atr_mult = base_m * vol_scale
    risk_pct = base_r * risk_scale
    lev_cap = min(max_leverage_setting, cap_l) * risk_scale

    dollar_risk = min(account_equity * risk_pct, rem_risk)
    inv_dist = tf["atr_14"] * atr_mult
    mental_inv = px - inv_dist if direction == "LONG" else px + inv_dist
    target_px = px + (inv_dist * 2.0) if direction == "LONG" else max(0.0001, px - (inv_dist * 2.0))

    units_by_risk = dollar_risk / max(1e-9, inv_dist)
    max_notional = account_equity * lev_cap * (1.0 - min_margin_buffer_pct / 100.0)
    final_units = min(units_by_risk, max_notional / px)
    notional = final_units * px
    eff_lev = notional / account_equity

    shield_note = None
    if mode in ["A1", "ST"] and eff_lev > 1.0:
        liq_px = px * (1.0 - 1.0 / eff_lev) if direction == "LONG" else px * (1.0 + 1.0 / eff_lev)
        macro_sweep = d1["ssl_sweep_zone"] if direction == "LONG" else d1["bsl_sweep_zone"]
        if (direction == "LONG" and liq_px >= macro_sweep) or (direction == "SHORT" and liq_px <= macro_sweep):
            safe_dist_pct = abs(px - macro_sweep) / px + 0.02
            safe_lev = max(1.0, 1.0 / safe_dist_pct)
            if safe_lev < eff_lev:
                eff_lev = safe_lev
                notional = account_equity * eff_lev
                final_units = notional / px
                shield_note = f"Leverage was lowered to {eff_lev:.2f}x so a big 11-day price spike near ${macro_sweep:,.4f} can't liquidate you."

    open_fee = notional * (cfg["open_fee_pct"] / 100.0)
    rollover_4h = notional * (cfg["rollover_4h_pct"] / 100.0)
    pullback_zone = (f"${tf['last_sweep']['midpoint']:,.4f} (middle of the sweep candle)" if tf["fresh_sweep"]
                     else f"${tf['ema20'] - 0.25 * tf['atr_14']:,.4f} – ${tf['ema20'] + 0.25 * tf['atr_14']:,.4f} (around its average price)")
    return {"cfg": cfg, "tf": tf, "px": px, "direction": direction, "h_label": h_label, "mode": mode,
            "dollar_risk": dollar_risk, "mental_inv": mental_inv, "target_px": target_px, "units": final_units,
            "notional": notional, "eff_lev": eff_lev, "open_fee": open_fee, "rollover_4h": rollover_4h,
            "pullback_zone": pullback_zone, "shield_note": shield_note}

def plain_why(name, cfg, plan):
    tf, direction = plan["tf"], plan["direction"]
    vol = tf["rel_vol"]
    if tf["fresh_sweep"] and tf["last_sweep"]:
        sw = tf["last_sweep"]
        if sw["type"] == "BULLISH":
            low_txt = "yesterday's low" if sw["swept_pd"] else "the recent low"
            txt = f"Bots just swept {low_txt} (grabbing other traders' stop-losses) and buyers stepped in with {vol:.1f}x normal volume."
        else:
            high_txt = "yesterday's high" if sw["swept_pd"] else "the recent high"
            txt = f"Bots just pushed above {high_txt} (grabbing other traders' stop-losses) and sellers took over with {vol:.1f}x normal volume."
    else:
        word = "up" if direction == "LONG" else "down"
        txt = f"The trend is clearly {word} and price has pulled back near its average price (${tf['ema20']:,.4f}), a good spot to join it, with {vol:.1f}x normal volume."
    if cfg["group"] == "CRYPTO" and name != "BTC":
        if (direction == "LONG" and btc_bias == "Going Up (Bullish)") or (direction == "SHORT" and btc_bias == "Going Down (Bearish)"):
            txt += " Bitcoin's daily trend agrees."
    if cfg["group"] == "MACRO":
        if (direction == "LONG" and dxy_bias == "Going Down (Bearish)") or (direction == "SHORT" and dxy_bias == "Going Up (Bullish)"):
            txt += " The US dollar is moving the right way for this too."
    return txt

def plain_wait(name, ev, d):
    """Everyday-English version of the gatekeeper's reason (the rules themselves are unchanged)."""
    t = ev["timing"]
    if t == "TOO EARLY — BOT HUNT":
        return "Price is sitting right next to a spot where lots of traders' stop-losses are piled up. Bots often spike through it first, then snap back. Wait for that spike and reversal before entering."
    if t == "TOO EARLY":
        return "The Sunday evening market open (6–10 PM CT) is the wildest time of the week. Wait for the first spike to finish before entering."
    if t == "WAIT FOR PULLBACK":
        try:
            return f"The trend is strong but price has run ahead of its average price. Wait for it to come back to about ${d['1d']['ema20']:,.4f}, then it becomes a buy/sell setup."
        except Exception:
            return "The trend is strong but price has run ahead. Wait for a pullback toward its average price."
    if t == "COOLDOWN":
        return "Cooling off after your last exit on this coin, to stop over-trading. " + ev["action"].replace("COOLDOWN", "Time left").strip()
    if t == "LOCKED":
        return "Today's loss limit is used up. No more trades until tomorrow."
    if t == "WEEKEND":
        return "Weekend markets are thin and easy to push around. Wait for Sunday evening."
    if t == "BLOCKED":
        return "Bitcoin's daily trend points the other way, so this coin is a bad bet right now." if "BTC" in ev["action"] else "The US dollar is moving against this one right now."
    if t == "TOO LATE — WAIT FOR PULLBACK":
        return "Price has already run too far from its average. Chasing it is how people get stopped out — wait for a pullback."
    if t == "LOW VOLUME":
        return "Not enough trading volume behind the move to trust it."
    if t == "WAIT":
        return "No clear setup — the market is choppy or hasn't made its move yet."
    if t == "N/A":
        return "Live price data isn't available for this coin right now."
    return ev["reason"]

def action_text(name, direction):
    return f"BUY (LONG) {name}" if direction == "LONG" else f"SELL SHORT {name}"

def log_trade(name, plan):
    df = load_trades()
    cfg = plan["cfg"]
    new_row = pd.DataFrame([{
        "Open_Time": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        "Exit_Time": "", "Asset": name, "Group": cfg["group"], "Horizon": plan["h_label"],
        "Direction": plan["direction"], "Entry_Price": round(plan["px"], 4), "Mental_Invalidation": round(plan["mental_inv"], 4),
        "Highest_Since_Entry": round(plan["px"], 4), "Lowest_Since_Entry": round(plan["px"], 4),
        "Target_Zone": round(plan["target_px"], 4), "Units": round(plan["units"], 4),
        "Notional_Value": round(plan["notional"], 2), "Effective_Lev": round(plan["eff_lev"], 2),
        "Risk_Dollars": round(plan["dollar_risk"], 2), "Open_Fee": round(plan["open_fee"], 2),
        "Rollover_4H_Dollar": round(plan["rollover_4h"], 2), "Status": "OPEN", "Exit_Price": 0.0, "Net_PnL": 0.0
    }])
    save_trade(pd.concat([df, new_row], ignore_index=True))
    send_ntfy_alert(ntfy_topic, f"Entered {name} {plan['direction']}", f"{plan['h_label']} | Entry ${plan['px']:,.4f} | Safety Exit ${plan['mental_inv']:,.4f}", "default")
    st.session_state.flash = f"Logged: {action_text(name, plan['direction'])}. Live monitoring is on — watch the card at the top of the page."
    st.rerun()

def close_trade(idx, partial, actual_exit):
    """Same close math as before: 50% partial (rest moves to break-even) or 100% full exit."""
    df = load_trades()
    row = df.loc[idx]
    opened_dt = pd.to_datetime(row["Open_Time"], utc=True)
    hours_held = max(0.0, (now_utc - opened_dt).total_seconds() / 3600.0)
    total_fees = float(row["Open_Fee"]) + (int(hours_held // 4) * float(row["Rollover_4H_Dollar"]))
    exit_ts = now_utc.strftime("%Y-%m-%d %H:%M:%S")

    if partial:
        half_units = float(row["Units"]) * 0.5
        half_fees = total_fees * 0.5
        gross = (actual_exit - float(row["Entry_Price"])) * half_units if row["Direction"] == "LONG" else (float(row["Entry_Price"]) - actual_exit) * half_units
        net_pnl = gross - half_fees

        closed_half = row.copy()
        closed_half["Exit_Time"] = exit_ts
        closed_half["Units"] = round(half_units, 4)
        closed_half["Notional_Value"] = round(float(row["Notional_Value"]) * 0.5, 2)
        closed_half["Risk_Dollars"] = round(float(row["Risk_Dollars"]) * 0.5, 2)
        closed_half["Open_Fee"] = round(float(row["Open_Fee"]) * 0.5, 2)
        closed_half["Rollover_4H_Dollar"] = round(float(row["Rollover_4H_Dollar"]) * 0.5, 2)
        closed_half["Status"] = "CLOSED"
        closed_half["Exit_Price"] = actual_exit
        closed_half["Net_PnL"] = round(net_pnl, 2)

        df.at[idx, "Units"] = round(half_units, 4)
        df.at[idx, "Notional_Value"] = round(float(row["Notional_Value"]) * 0.5, 2)
        df.at[idx, "Risk_Dollars"] = round(float(row["Risk_Dollars"]) * 0.5, 2)
        df.at[idx, "Rollover_4H_Dollar"] = round(float(row["Rollover_4H_Dollar"]) * 0.5, 2)
        df.at[idx, "Open_Fee"] = round(float(row["Open_Fee"]) * 0.5, 2)
        df.at[idx, "Mental_Invalidation"] = float(row["Entry_Price"])

        df = pd.concat([df, pd.DataFrame([closed_half])], ignore_index=True)
        save_trade(df)
        st.session_state.flash = f"Closed 50% of {row['Asset']} ({net_pnl:+,.2f} dollars after fees). Your Safety Exit on the other half moved to your entry price (${float(row['Entry_Price']):,.4f})."
    else:
        gross = (actual_exit - float(row["Entry_Price"])) * float(row["Units"]) if row["Direction"] == "LONG" else (float(row["Entry_Price"]) - actual_exit) * float(row["Units"])
        net_pnl = gross - total_fees
        df.at[idx, "Exit_Time"] = exit_ts
        df.at[idx, "Status"] = "CLOSED"
        df.at[idx, "Exit_Price"] = actual_exit
        df.at[idx, "Net_PnL"] = round(net_pnl, 2)
        save_trade(df)
        st.session_state.flash = f"Closed 100% of {row['Asset']}. Result after ${total_fees:.2f} in fees: {net_pnl:+,.2f} dollars."
    st.rerun()

# ==========================================================================
# 1) LIVE OPEN-POSITION WATCHER (top of page)
# ==========================================================================
with watcher_box:
    if not open_trades.empty:
        st.subheader("Your Open Trades")
        if "sent_alerts" not in st.session_state:
            st.session_state.sent_alerts = set()

        updated_tracking = False
        for idx, row in open_trades.iterrows():
            asset_name = row["Asset"]
            live = market_data.get(asset_name, {})
            if live.get("status") != "LIVE":
                with st.container(border=True):
                    st.warning(f"**{asset_name}**: live price feed is down right now. Check this trade on Kraken directly.")
                continue

            curr_px = live["1h"]["price"]
            entry_px = float(row["Entry_Price"])
            inv_px = float(row["Mental_Invalidation"])
            horizon_str = str(row["Horizon"])

            hi_seen = max(float(row.get("Highest_Since_Entry", entry_px)), curr_px)
            lo_seen = min(float(row.get("Lowest_Since_Entry", entry_px)), curr_px)
            if hi_seen != float(row.get("Highest_Since_Entry", entry_px)) or lo_seen != float(row.get("Lowest_Since_Entry", entry_px)):
                df_trades.at[idx, "Highest_Since_Entry"] = hi_seen
                df_trades.at[idx, "Lowest_Since_Entry"] = lo_seen
                updated_tracking = True

            if "LONG-TERM" in horizon_str:
                d1_atr = live["1d"]["atr_14"]
                if row["Direction"] == "LONG" and curr_px > entry_px + d1_atr:
                    inv_px = max(inv_px, hi_seen - 2.5 * d1_atr)
                elif row["Direction"] == "SHORT" and curr_px < entry_px - d1_atr:
                    inv_px = min(inv_px, lo_seen + 2.5 * d1_atr)

            risk_dist = max(1e-9, abs(entry_px - float(row["Mental_Invalidation"])))
            opened_dt = pd.to_datetime(row["Open_Time"], utc=True)
            hours_held = max(0.0, (now_utc - opened_dt).total_seconds() / 3600.0)
            accrued_fees = float(row["Open_Fee"]) + (int(hours_held // 4) * float(row["Rollover_4H_Dollar"]))

            if row["Direction"] == "LONG":
                pnl = (curr_px - entry_px) * float(row["Units"]) - accrued_fees
                r_mult = (curr_px - entry_px) / risk_dist
                invalidated = curr_px <= inv_px
                hit_pool = curr_px >= float(row["Target_Zone"])
            else:
                pnl = (entry_px - curr_px) * float(row["Units"]) - accrued_fees
                r_mult = (entry_px - curr_px) / risk_dist
                invalidated = curr_px >= inv_px
                hit_pool = curr_px <= float(row["Target_Zone"])

            if "A1+" in horizon_str:
                flipped = (row["Direction"] == "LONG" and live["1h"]["bias"] == "Going Down (Bearish)") or (row["Direction"] == "SHORT" and live["1h"]["bias"] == "Going Up (Bullish)")
                time_expired = hours_held >= 8.0
            elif "SHORT-TERM" in horizon_str:
                flipped = (row["Direction"] == "LONG" and live["4h"]["bias"] == "Going Down (Bearish)") or (row["Direction"] == "SHORT" and live["4h"]["bias"] == "Going Up (Bullish)")
                time_expired = False
            else:
                flipped = (row["Direction"] == "LONG" and live["1d"]["bias"] == "Going Down (Bearish)") or (row["Direction"] == "SHORT" and live["1d"]["bias"] == "Going Up (Bullish)")
                time_expired = False

            delta_flip = (row["Direction"] == "LONG" and live["4h"]["cum_delta_ratio"] < -1.5) or (row["Direction"] == "SHORT" and live["4h"]["cum_delta_ratio"] > 1.5)
            orb = live["orb"]
            orb_failed = (row["Direction"] == "LONG" and curr_px < orb["orb_low"]) or (row["Direction"] == "SHORT" and curr_px > orb["orb_high"])
            near_inv = abs(curr_px - inv_px) <= (0.35 * live["4h"]["atr_14"])
            already_half = abs(float(row["Mental_Invalidation"]) - entry_px) < 1e-9   # exit already moved to break-even

            sess_note = ""
            if in_killzone:
                if r_mult >= 1.0:
                    sess_note = " A busy market session is open: consider taking 50% profit or moving your exit to break-even before a sudden spike."
                elif r_mult >= 0:
                    sess_note = " A busy market session is open: leave your exit where it is so a quick spike doesn't shake you out."
                else:
                    sess_note = " A busy market session is open and you're under water: close it yourself if price can't recover soon."

            direction_word = "BUY (long)" if row["Direction"] == "LONG" else "SELL SHORT"
            title = f"{asset_name} — {direction_word}"
            if invalidated or flipped or time_expired:
                level, head = "red", "🔴 CLOSE NOW"
                reasons = []
                if invalidated:
                    reasons.append("price hit your Safety Exit")
                if flipped:
                    reasons.append("the trend turned against you")
                if time_expired:
                    reasons.append("this quick trade has run longer than 8 hours")
                body = "Why: " + " and ".join(reasons) + "."
                push_key, push_title, push_pri = f"red_{idx}", f"CLOSE NOW: {asset_name}", "urgent"
            elif r_mult >= 1.8 or hit_pool:
                level, head = "green", "🟢 TAKE PROFIT NOW"
                body = "Price reached your Profit Target (or a big move in your favor). Close it, or at least half, before bots reverse the move."
                push_key, push_title, push_pri = f"tp_{idx}", f"TAKE PROFIT: {asset_name}", "high"
            elif ("A1+" in horizon_str or "SHORT-TERM" in horizon_str) and hours_held >= 4.0 and pnl > 0 and not already_half:
                level, head = "green", "🟢 TAKE 50% PROFIT"
                body = f"You're in profit after a full bar. Close half now and move your Safety Exit on the rest to your entry price (${entry_px:,.4f})."
                push_key, push_title, push_pri = f"bail_{idx}", f"TAKE 50% PROFIT: {asset_name}", "high"
            elif r_mult >= 1.0:
                level, head = "green", "🟢 SAFE — LET IT RUN"
                body = f"You're up {r_mult:.1f}x what you risked. Move your Safety Exit to your entry price (${entry_px:,.4f}) so this can't turn into a loss." + sess_note
                push_key = push_title = push_pri = None
            elif near_inv or orb_failed or delta_flip or in_killzone:
                level, head = "yellow", "🟡 WATCH CLOSELY"
                notes = []
                if near_inv:
                    notes.append("price is close to your Safety Exit")
                if orb_failed:
                    notes.append("price fell back through the weekly/daily opening range" if row["Direction"] == "LONG" else "price rose back through the weekly/daily opening range")
                if delta_flip:
                    notes.append("recent candles show the other side winning")
                body = ("Heads up: " + ", ".join(notes) + "." if notes else "Nothing is wrong yet.") + sess_note
                push_key = push_title = push_pri = None
            else:
                level, head = "green", "🟢 SAFE — LET IT RUN"
                body = "Nothing needs your attention. Price is between your Safety Exit and Profit Target." + (" Already took half — the rest is riding with a break-even exit." if already_half else "")
                push_key = push_title = push_pri = None

            with st.container(border=True):
                banner = f"### {head}\n**{title}** — {body}"
                (st.error if level == "red" else st.warning if level == "yellow" else st.success)(banner)
                k1, k2, k3, k4 = st.columns(4)
                k1.metric("Price now", f"${curr_px:,.4f}")
                k2.metric("Your profit / loss", f"${pnl:,.2f}", f"{r_mult:+.1f}x your risk")
                k3.metric("Safety Exit", f"${inv_px:,.4f}")
                k4.metric("Profit Target", f"${float(row['Target_Zone']):,.4f}")

                if push_key and push_key not in st.session_state.sent_alerts:
                    if send_ntfy_alert(ntfy_topic, push_title, f"{head} — {title}: {body}", push_pri):
                        st.session_state.sent_alerts.add(push_key)

                bx1, bx2, bx3 = st.columns([2, 1, 1])
                with bx1:
                    fill_px = st.number_input(f"Price you actually got on Kraken (trade {idx})", min_value=0.0001, value=float(curr_px), format="%.4f")
                with bx2:
                    st.write("")
                    do50 = st.button("Close 50%", key=f"c50_{idx}", width="stretch")
                with bx3:
                    st.write("")
                    do100 = st.button("Close 100%", key=f"c100_{idx}", width="stretch")
                st.caption("Do the trade on Kraken first, then press the button here so it gets recorded.")
                if do50:
                    close_trade(idx, True, float(fill_px))
                if do100:
                    close_trade(idx, False, float(fill_px))

        if updated_tracking:
            save_trade(df_trades)

# ==========================================================================
# 2) ACTION CARDS: only GREEN (enter now) and YELLOW (watch closely)
# ==========================================================================
sess_name = ("Sunday night Asia open" if is_sun_asia else "London open" if is_london_kz else "New York open" if is_ny_kz
             else "Weekend (thin market)" if is_weekend else "Regular hours")
greens = sorted([n for n in ASSET_CONFIG if evaluations[n]["light"].startswith("🟢")], key=lambda n: evaluations[n]["score"], reverse=True)
yellows = sorted([n for n in ASSET_CONFIG if evaluations[n]["light"].startswith("🟡")], key=lambda n: evaluations[n]["score"], reverse=True)
blocked = [n for n in ASSET_CONFIG if n not in greens and n not in yellows]
open_assets = set(open_trades["Asset"]) if not open_trades.empty else set()

with cards_box:
    st.subheader("Trades to Take Right Now")
    st.caption(f"{now_ct.strftime('%a %I:%M %p')} CT · {sess_name} · Risk left today: ${rem_risk:,.0f} of ${max_daily_loss_dollars:,.0f} · "
               f"Bitcoin trend: {btc_bias} · US dollar trend: {dxy_bias}")

    if not greens and not yellows:
        st.info("Nothing worth trading right now. That's normal — waiting is a position. Check back after the next refresh.")

    for name in greens:
        ev, d, cfg = evaluations[name], market_data[name], ASSET_CONFIG[name]
        plan = build_plan(name, mode_from_horizon(ev["horizon"]), d)
        with st.container(border=True):
            st.markdown(f"## 🟢 {action_text(name, plan['direction'])}")
            st.write(plain_why(name, cfg, plan))
            st.caption(f"{hold_text(plan['mode'])} · Setup strength {ev['score']}/100")
            n1, n2, n3, n4 = st.columns(4)
            n1.metric("Amount to trade", f"{plan['units']:,.4f} {unit_label(cfg)}")
            n2.metric("Most you can lose", f"${plan['dollar_risk']:,.2f}")
            n3.metric("Safety Exit Price", f"${plan['mental_inv']:,.4f}")
            n4.metric("Profit Target Price", f"${plan['target_px']:,.4f}")
            st.caption(f"Total position ≈ ${plan['notional']:,.0f} · {('set Kraken leverage to ' + format(plan['eff_lev'], '.2f') + 'x') if plan['eff_lev'] >= 1.0 else 'no leverage needed (your own money covers it)'} · "
                       f"price now ${plan['px']:,.4f} · best entry area: {plan['pullback_zone']}")
            if plan["shield_note"]:
                st.caption("Safety note: " + plan["shield_note"])
            if name in open_assets:
                st.info(f"You already have an open {name} trade — manage that one at the top of the page.")
            elif plan["dollar_risk"] <= 0 or plan["units"] <= 0:
                st.warning("No risk budget left today, so no new trades.")
            elif st.button("I Entered This on Kraken", key=f"log_{name}", type="primary"):
                log_trade(name, plan)

    for name in yellows:
        ev, d, cfg = evaluations[name], market_data[name], ASSET_CONFIG[name]
        with st.container(border=True):
            st.markdown(f"## 🟡 WATCH {name} — not yet")
            st.write(plain_wait(name, ev, d))
            st.caption("Don't enter yet. This card turns green by itself when the setup is ready — press Refresh Live Feed to re-check.")
            mode = mode_from_horizon(ev["horizon"])
            if mode:
                try:
                    p = build_plan(name, mode, d)
                    st.caption(f"If it turns green, the trade would be: {action_text(name, p['direction'])} · amount {p['units']:,.4f} {unit_label(cfg)} · "
                               f"most you can lose ${p['dollar_risk']:,.2f} · Safety Exit ${p['mental_inv']:,.4f} · Profit Target ${p['target_px']:,.4f}")
                except Exception:
                    pass

# ==========================================================================
# 3) BLOCKED / WAITING COINS (collapsed)
# ==========================================================================
with blocked_box:
    if blocked:
        st.caption(f"🔴 {len(blocked)} coin{'s' if len(blocked) != 1 else ''} not tradable right now: " + ", ".join(blocked))
        with st.expander("View Blocked / Waiting Coins"):
            st.dataframe(pd.DataFrame([{
                "Coin": n, "Status": evaluations[n]["action"], "Why": plain_wait(n, evaluations[n], market_data.get(n, {}))
            } for n in blocked]), width="stretch", hide_index=True)

# ==========================================================================
# 4) EVERY COIN, ONE TAB EACH (no dropdowns): all three trade windows visible at once
# ==========================================================================
WINDOWS = [
    ("A1", "a1", "Quick trade (1 to 8 hours)"),
    ("ST", "st", "Swing trade (1 to 3 days)"),
    ("LT", "lt", "Trend trade (4 to 14 days)"),
]

def render_backtest(name, cfg):
    st.markdown("#### Past test: how would the 1-day trend strategy have done on this coin?")
    harsh = st.checkbox("Harsh mode (double fees + slippage)", value=True, key=f"harsh_{name}")
    t1, t2, _sp = st.columns([1, 1, 4])
    with t1:
        go180 = st.button("Test last 180 days", key=f"bt180_{name}")
    with t2:
        go365 = st.button("Test last 365 days", key=f"bt365_{name}")
    days = 180 if go180 else (365 if go365 else None)
    if not days:
        return
    with st.spinner(f"Testing {name} over {days} days..."):
        try:
            start_dt = (datetime.now(timezone.utc) - timedelta(days=days + 170)).strftime("%Y-%m-%d")
            hist = yf.Ticker(cfg["yf_symbol"]).history(start=start_dt, interval="1d").rename(
                columns={"Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "vol"})
            if len(hist) < 120:
                st.error("Not enough historical data for this coin.")
                return
            bt_df, bt_eq, bt_dd, bt_streak = run_backtest(hist.tail(days + 105), cfg, account_equity, harsh, max_leverage_setting)
            if bt_df.empty:
                st.warning("No qualifying trend setups triggered in this period.")
                return
            wins = bt_df[bt_df["Net P&L ($)"] > 0]
            r1, r2, r3, r4, r5 = st.columns(5)
            r1.metric("Final Balance", f"${bt_eq:,.2f}", f"{((bt_eq - account_equity) / account_equity) * 100:+.2f}%")
            r2.metric("Total Trades", f"{len(bt_df)}")
            r3.metric("Win Rate", f"{(len(wins) / len(bt_df)) * 100:.1f}%")
            r4.metric("Worst Drop", f"{bt_dd:.2f}%")
            r5.metric("Worst Losing Streak", f"{bt_streak}")
            st.line_chart(bt_df.set_index("Exit")["Balance ($)"])
            st.dataframe(bt_df, width="stretch", hide_index=True)
        except Exception as e:
            st.error(f"Simulation error: {e}")

LIGHT_DOT = {"🟢": "🟢", "🟡": "🟡", "🔴": "🔴"}

with coins_box:
    st.subheader("Every Coin — click a coin, see everything")
    coin_names = list(ASSET_CONFIG.keys())
    tab_labels = [f"{evaluations[n]['light'][0]} {n}" for n in coin_names]
    for tab, name in zip(st.tabs(tab_labels), coin_names):
        with tab:
            cfg, ev, d = ASSET_CONFIG[name], evaluations[name], market_data.get(name, {})
            if d.get("status") != "LIVE":
                st.error("Live price data isn't available for this coin right now.")
                continue
            d1, h4, h1, orb = d["1d"], d["4h"], d["1h"], d["orb"]

            headline = f"{ev['light']} — {ev['action']}"
            (st.success if ev["light"].startswith("🟢") else st.warning if ev["light"].startswith("🟡") else st.error)(
                f"### {headline}\n{plain_wait(name, ev, d) if not ev['light'].startswith('🟢') else 'A setup is ready — see the highlighted window below.'}")
            st.caption(cfg["plain_english"])

            # ---- the three trade windows, all visible, stacked ----
            for mode, flag, title in WINDOWS:
                plan = build_plan(name, mode, d)
                ok = bool(ev[flag])
                with st.container(border=True):
                    st.markdown(f"#### {'🟢 ENTER NOW — ' + action_text(name, plan['direction']) if ok else '⚪ ' + title + ' — no setup right now'}")
                    if ok:
                        st.write(plain_why(name, cfg, plan))
                    st.caption(f"{title}. " + ("" if ok else "Numbers below are only what the trade WOULD look like, not a go-ahead."))
                    n1, n2, n3, n4, n5 = st.columns(5)
                    n1.metric("Direction", "BUY (long)" if plan["direction"] == "LONG" else "SELL SHORT")
                    n2.metric("Amount to trade", f"{plan['units']:,.4f} {unit_label(cfg)}")
                    n3.metric("Most you can lose", f"${plan['dollar_risk']:,.2f}")
                    n4.metric("Safety Exit Price", f"${plan['mental_inv']:,.4f}")
                    n5.metric("Profit Target Price", f"${plan['target_px']:,.4f}")
                    st.caption(f"Total position ≈ ${plan['notional']:,.0f} · "
                               f"{('set Kraken leverage to ' + format(plan['eff_lev'], '.2f') + 'x') if plan['eff_lev'] >= 1.0 else 'no leverage needed'} · "
                               f"price now ${plan['px']:,.4f} · best entry area: {plan['pullback_zone']}")
                    if plan["shield_note"]:
                        st.caption("Safety note: " + plan["shield_note"])
                    if ok:
                        if name in open_assets:
                            st.info(f"You already have an open {name} trade — manage it at the top of the page.")
                        elif plan["dollar_risk"] <= 0 or plan["units"] <= 0:
                            st.warning("No risk budget left today, so no new trades.")
                        elif st.button("I Entered This on Kraken", key=f"logtab_{name}_{mode}", type="primary"):
                            log_trade(name, plan)

            # ---- all the price levels, visible, plain names ----
            st.markdown("#### Price levels & market read")
            L, R = st.columns(2)
            vp = h4["vp"]
            with L:
                st.markdown(
                    f"* **Yesterday's high / low:** ${d['pdh']:,.4f} / ${d['pdl']:,.4f}\n"
                    f"* **Stop-loss pile above (bots may spike here first):** ${h4['bsl_pool']:,.4f} (+{h4['pct_to_bsl']:.2f}%), spike zone ${h4['bsl_sweep_zone']:,.4f}\n"
                    f"* **Stop-loss pile below:** ${h4['ssl_pool']:,.4f} (-{h4['pct_to_ssl']:.2f}%), spike zone ${h4['ssl_sweep_zone']:,.4f}\n"
                    f"* **This week's range:** ${h4['wk_low']:,.4f} – ${h4['wk_high']:,.4f}\n"
                    f"* **Nearest round number:** ${h4['nearest_round']:,.2f}\n"
                    f"* **Next price magnet:** {h4['magnet_desc']}")
            with R:
                st.markdown(
                    f"* **Price where the most trading happened:** ${vp['poc']:,.4f}\n"
                    f"* **Where 70% of trading happened:** ${vp['val']:,.4f} – ${vp['vah']:,.4f}\n"
                    f"* **Buyers vs sellers (last 6 candles):** {h4['cum_delta_ratio']:+.2f}x ({'buyers winning' if h4['cum_delta_ratio'] > 0 else 'sellers winning'})\n"
                    f"* **Opening range:** {orb['orb_state']} (high ${orb['orb_high']:,.4f}, low ${orb['orb_low']:,.4f})\n"
                    f"* **Breakout triggers (4-hour):** buy above ${h4['williams_buy']:,.4f} · sell below ${h4['williams_sell']:,.4f}\n"
                    f"* **Normal daily price channel:** ${d1['keltner_lower']:,.4f} – ${d1['keltner_upper']:,.4f}")
            st.markdown(
                f"**Trend now:** 1-day: {d1['bias']} · 4-hour: {h4['bias']} · 1-hour: {h1['bias']}  |  "
                f"**Last bot stop-hunt (4-hour chart):** {h4['last_sweep']['time_str'] if h4['last_sweep'] else 'none in the last 30 candles'}")

            st.divider()
            render_backtest(name, cfg)
