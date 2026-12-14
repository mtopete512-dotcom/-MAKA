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

# --- HEADER ---
c_head, c_ref = st.columns([5, 1])
with c_head:
    st.title("Kraken Institutional Order-Flow Radar & Dual-Window Engine")
    st.caption("1H Sniper + 4H Swing + 1D Macro Trend | Volume Profile (POC/VAH/VAL) | 6-Bar Delta | $10,000 Account")
with c_ref:
    if st.button("Refresh Live Feed"):
        st.cache_data.clear()
        st.rerun()

# --- SIDEBAR ---
st.sidebar.header("1. Account & Risk Settings")
account_equity = st.sidebar.number_input("Total Balance ($)", min_value=500.0, value=10000.0, step=500.0)
max_daily_loss_pct = st.sidebar.slider("Max Daily Loss Limit (%)", 1.0, 5.0, 3.0, 0.5)
max_leverage_setting = st.sidebar.slider("Global Max Leverage Cap (x)", 1.0, 10.0, 10.0, 0.5)
min_margin_buffer_pct = st.sidebar.slider("Untouched Safety Cushion (%)", 25, 60, 35, 5)
max_daily_loss_dollars = account_equity * (max_daily_loss_pct / 100.0)

st.sidebar.divider()
st.sidebar.header("2. Phone Push Alerts (ntfy.sh)")
try:
    default_ntfy = st.secrets.get("NTFY_TOPIC", "")
except Exception:
    default_ntfy = ""
ntfy_topic = st.sidebar.text_input("Secret ntfy Topic Name", value=default_ntfy, placeholder="e.g. wf_kraken_9921")
if st.sidebar.button("Test Phone Alert"):
    if send_ntfy_alert(ntfy_topic, "Kraken Radar Connected", "Push alerts active for Green/Yellow/Red signals!"):
        st.sidebar.success("Sent! Check your phone.")
    else:
        st.sidebar.error("Enter a topic name above first.")

st.sidebar.divider()
st.sidebar.header("3. Trade Log Backup (CSV)")
df_trades = load_trades()
st.sidebar.download_button("Download Trade Log", data=df_trades.to_csv(index=False).encode("utf-8"), file_name="kraken_mtf_trades.csv", mime="text/csv")
up_file = st.sidebar.file_uploader("Restore Trade Log", type=["csv"])
if up_file is not None and st.session_state.get("restored_file_id") != (up_file.name, up_file.size):
    save_trade(pd.read_csv(up_file))
    st.session_state.restored_file_id = (up_file.name, up_file.size)
    st.sidebar.success("Restored!")
    st.rerun()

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

# ==========================================
# TOP WATCHER: COLOR-CODED GREEN / YELLOW / RED ALERTS
# ==========================================
if not open_trades.empty:
    st.subheader("LIVE OPEN POSITION WATCHER (GREEN / YELLOW / RED SIGNALS)")
    if "sent_alerts" not in st.session_state:
        st.session_state.sent_alerts = set()

    updated_tracking = False
    for idx, row in open_trades.iterrows():
        asset_name = row["Asset"]
        live = market_data.get(asset_name, {})
        if live.get("status") != "LIVE":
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

        sess_note = ""
        if in_killzone:
            if r_mult >= 1.0:
                sess_note = " | NEW SESSION: Take 50% partial profit or move exit to breakeven before killzone sweep."
            elif r_mult >= 0:
                sess_note = " | NEW SESSION: Keep full ATR exit untouched so opening volatility doesn't wick you out."
            else:
                sess_note = " | NEW SESSION (Underwater): Exit manually if price fails to reclaim 20 EMA this bar."

        if invalidated or flipped or time_expired:
            msg = f"🔴 FLASH RED — EXIT NOW ({asset_name} {row['Direction']}): Price ${curr_px:,.4f} | Safety Exit ${inv_px:,.4f} | Net P&L: ${pnl:,.2f}"
            st.error(msg)
            if f"red_{idx}" not in st.session_state.sent_alerts and send_ntfy_alert(ntfy_topic, f"EXIT NOW: {asset_name}", msg, "urgent"):
                st.session_state.sent_alerts.add(f"red_{idx}")
        elif r_mult >= 1.8 or hit_pool:
            msg = f"🟢 FLASH GREEN — TAKE PROFIT NOW ({asset_name}): Hit target/liquidity magnet (${curr_px:,.4f}) | Net P&L: ${pnl:,.2f}. Close manually before bots reverse!"
            st.success(msg)
            if f"tp_{idx}" not in st.session_state.sent_alerts and send_ntfy_alert(ntfy_topic, f"TAKE PROFIT: {asset_name}", msg, "high"):
                st.session_state.sent_alerts.add(f"tp_{idx}")
        elif ("A1+" in horizon_str or "SHORT-TERM" in horizon_str) and hours_held >= 4.0 and pnl > 0:
            msg = f"🟢 FLASH GREEN — WILLIAMS 50% BAILOUT ({asset_name}): In net profit (+${pnl:,.2f}) on new bar open. Close 50% on Kraken now & move exit to ${entry_px:,.4f}!"
            st.success(msg)
            if f"bail_{idx}" not in st.session_state.sent_alerts and send_ntfy_alert(ntfy_topic, f"50% BAILOUT: {asset_name}", msg, "high"):
                st.session_state.sent_alerts.add(f"bail_{idx}")
        elif r_mult >= 1.0:
            st.success(f"🟢 FLASH GREEN — PROFIT LOCK (+{r_mult:.2f}R) ({asset_name}): Current ${curr_px:,.4f} | Net P&L: ${pnl:,.2f}. Move mental exit to breakeven (${entry_px:,.4f}).{sess_note}")
        elif near_inv or orb_failed or delta_flip or in_killzone:
            st.warning(f"🟡 FLASH YELLOW — MONITOR CHART FOR EARLY EXIT ({asset_name}): Price ${curr_px:,.4f} | Safety Exit ${inv_px:,.4f} | Delta: {live['4h']['cum_delta_ratio']:+.2f}x.{sess_note}")
        else:
            st.info(f"SAFE / LET IT RUN ({asset_name} {row['Direction']}): Price ${curr_px:,.4f} ({r_mult:+.2f}R) | Safety Exit ${inv_px:,.4f} | Goal ${float(row['Target_Zone']):,.4f} | Net P&L: ${pnl:,.2f}")

    if updated_tracking:
        save_trade(df_trades)

# ==========================================
# NAVIGATION TABS
# ==========================================
tab_radar, tab_sniper, tab_short, tab_long, tab_close, tab_bt, tab_guide = st.tabs([
    "1. Live Radar & Strongest Bet",
    "2A. A1+ 1H Sniper (1–8h)",
    "2B. Short-Term 4H (1–3d)",
    "2C. Long-Term 1D (4–14d)",
    "3. 50% Bailout & Close Trades",
    "4. Stress-Test Backtester",
    "5. Plain-English Guide"
])

evaluations = {}
for name, cfg in ASSET_CONFIG.items():
    evaluations[name] = evaluate_asset_gatekeeper(
        name, cfg, market_data.get(name, {}), btc_bias, dxy_bias,
        rem_risk, is_sun_asia, is_weekend, in_killzone, df_trades, now_utc
    )

with tab_radar:
    sess_name = "Sunday Night Asia/China Open (6–10 PM CT)" if is_sun_asia else ("London Killzone (1–4 AM CT)" if is_london_kz else ("New York Killzone (7:30–10 AM CT)" if is_ny_kz else ("Weekend Thin Book" if is_weekend else "Active Global Session")))
    st.info(
        f"**West Fargo Clock:** {now_ct.strftime('%A %I:%M %p CT')} | **Session:** {sess_name} | "
        f"**BTC Daily Bias:** {btc_bias} | **US Dollar (DXY):** {dxy_bias} | **Daily Risk Budget Left:** ${rem_risk:,.2f} / ${max_daily_loss_dollars:,.2f}\n\n"
        f"**Fakeout Watch Schedule (CT):** Sun Asia Open (`6:00–10:00 PM CT`), London Open (`1:00–4:00 AM CT`), NY Open (`7:30–10:00 AM CT`). Wait for bots to spike `0.35x ATR` past PDH/PDL or ORB pools and close back inside before entering."
    )

    ranked_names = sorted(ASSET_CONFIG.keys(), key=lambda k: evaluations[k]["score"], reverse=True)
    top_name = ranked_names[0]
    top_ev = evaluations[top_name]
    st.subheader(f"#1 Strongest Bet Right Now: {top_name} ({top_ev['score']}/100) — {top_ev['light']} {top_ev['action']}")

    radar_rows = []
    for rank_i, name in enumerate(ranked_names, 1):
        cfg = ASSET_CONFIG[name]
        d = market_data.get(name, {})
        ev = evaluations[name]
        if d.get("status") != "LIVE":
            continue
        h4, d1 = d["4h"], d["1d"]
        vp = h4["vp"]

        if "A1+" in ev["horizon"]:
            r_pct, atr_m, l_cap = 0.005, 1.8, cfg["sniper_lev_cap"]
            ref_atr = d["1h"]["atr_14"]
        elif "LONG-TERM" in ev["horizon"]:
            r_pct = 0.020 if d1["fresh_sweep"] else 0.015
            atr_m, l_cap = max(2.5, cfg["base_atr_mult"] + 0.7), cfg["long_term_lev_cap"]
            ref_atr = d1["atr_14"]
        else:
            r_pct, atr_m, l_cap = 0.0075, cfg["base_atr_mult"] + 0.3, cfg["short_term_lev_cap"]
            ref_atr = h4["atr_14"]

        vol_scale = max(0.85, min(1.50, h4["vol_ratio"]))
        risk_scale = 1.0 / max(1.0, min(2.0, h4["vol_ratio"]))
        d_risk = min(account_equity * r_pct * risk_scale, rem_risk)
        u_size = min(d_risk / max(1e-9, ref_atr * atr_m * vol_scale), (account_equity * l_cap * risk_scale * 0.65) / h4["price"])
        size_str = f"{u_size:,.4f} (${u_size * h4['price']:,.0f} | ${d_risk:,.0f} risk)"

        last_sw = h4["last_sweep"]["time_str"] if h4["last_sweep"] else "None in 30 bars"

        radar_rows.append({
            "Rank": f"#{rank_i} ({ev['score']})",
            "Asset": name,
            "Signal Light": ev["light"],
            "Action": ev["action"],
            "Expected Timeframe": ev["horizon"],
            "Exact Entry Size": size_str,
            "Sweep Status & Last Hunt": f"{ev['sweep_status']} [Last: {last_sw}]",
            "Distance to Max Liquidity": f"High +${h4['bsl_pool']-h4['price']:,.2f} (+{h4['pct_to_bsl']:.2f}%) | Low -${h4['price']-h4['ssl_pool']:,.2f} (-{h4['pct_to_ssl']:.2f}%)",
            "Volume Profile (VAL | POC | VAH)": f"${vp['val']:,.2f} | ${vp['poc']:,.2f} | ${vp['vah']:,.2f}",
            "6-Bar Delta": f"{h4['cum_delta_ratio']:+.2f}x",
            "Target Magnet": h4["magnet_desc"]
        })

    st.dataframe(pd.DataFrame(radar_rows), width="stretch", hide_index=True)

def render_sizing_window(tab_mode, select_key):
    sel_asset = st.selectbox(f"Choose Asset ({tab_mode})", list(ASSET_CONFIG.keys()), key=select_key)
    cfg = ASSET_CONFIG[sel_asset]
    d = market_data.get(sel_asset, {})
    ev = evaluations[sel_asset]

    if d.get("status") != "LIVE":
        st.error("Live data unavailable.")
        return

    st.markdown(f"### {ev['light']} — {ev['action']} | Timing: `{ev['timing']}`")
    allowed = ev["a1"] if tab_mode == "A1" else (ev["st"] if tab_mode == "ST" else ev["lt"])

    d1, h4, h1, orb = d["1d"], d["4h"], d["1h"], d["orb"]
    px = h1["price"]

    if tab_mode == "A1":
        tf, base_r, base_m, cap_l, h_label = h1, 0.005, 1.8, cfg["sniper_lev_cap"], "A1+ 1-HOUR SNIPER (1–8 Hours)"
    elif tab_mode == "ST":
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

    if tab_mode in ["A1", "ST"] and eff_lev > 1.0:
        liq_px = px * (1.0 - 1.0 / eff_lev) if direction == "LONG" else px * (1.0 + 1.0 / eff_lev)
        macro_sweep = d1["ssl_sweep_zone"] if direction == "LONG" else d1["bsl_sweep_zone"]
        if (direction == "LONG" and liq_px >= macro_sweep) or (direction == "SHORT" and liq_px <= macro_sweep):
            safe_dist_pct = abs(px - macro_sweep) / px + 0.02
            safe_lev = max(1.0, 1.0 / safe_dist_pct)
            if safe_lev < eff_lev:
                eff_lev = safe_lev
                notional = account_equity * eff_lev
                final_units = notional / px
                st.warning(f"MACRO LIQUIDATION SHIELD ACTIVE: Leverage lowered to {eff_lev:.2f}x so an 11-Day macro sweep (${macro_sweep:,.4f}) cannot liquidate you.")

    open_fee = notional * (cfg["open_fee_pct"] / 100.0)
    rollover_4h = notional * (cfg["rollover_4h_pct"] / 100.0)
    pullback_zone = f"${tf['last_sweep']['midpoint']:,.4f} (50% Sweep Candle)" if tf["fresh_sweep"] else f"${tf['ema20'] - 0.25*tf['atr_14']:,.4f} – ${tf['ema20'] + 0.25*tf['atr_14']:,.4f} (20 EMA Value Zone)"

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Direction", direction)
    m2.metric("Exact Entry Size", f"{final_units:,.4f} {sel_asset}")
    m3.metric("Notional & Leverage", f"${notional:,.0f} ({eff_lev:.2f}x)")
    m4.metric("Safety Exit Line", f"${mental_inv:,.4f}")
    m5.metric("Profit Goal (2R)", f"${target_px:,.4f}")

    st.markdown(f"""
    * **Expected Liquidity Range & Pullback Entry Zone:** `{ev['horizon']}` | Optimal Pullback Entry: **{pullback_zone}** | Max Risk: **${dollar_risk:,.2f}**
    * **Fakeout Trap Zones:** Upper Pool **${tf['bsl_pool']:,.4f}** (+{tf['pct_to_bsl']:.2f}%, bot sweep **${tf['bsl_sweep_zone']:,.4f}**) | Lower Pool **${tf['ssl_pool']:,.4f}** (-{tf['pct_to_ssl']:.2f}%, bot sweep **${tf['ssl_sweep_zone']:,.4f}**)
    * **Multi-Tier Levels:** PDH **${d['pdh']:,.4f}** | PDL **${d['pdl']:,.4f}** | Weekly Range **${h4['wk_low']:,.4f} – ${h4['wk_high']:,.4f}** | Psychological Round **${tf['nearest_round']:,.2f}**
    * **Volume Profile & Order Flow:** VAL **${tf['vp']['val']:,.4f}** | **POC ${tf['vp']['poc']:,.4f}** | VAH **${tf['vp']['vah']:,.4f}** | 6-Bar Delta: **{tf['cum_delta_ratio']:+.2f}x**
    * **Book Triggers:** Williams Breakout Long **${h4['williams_buy']:,.4f}** / Short **${h4['williams_sell']:,.4f}** | Grimes Keltner Bands **${d1['keltner_lower']:,.4f} – ${d1['keltner_upper']:,.4f}**
    """)

    if not allowed:
        if ev["light"].startswith("🟢"):
            st.warning(f"This A+ setup belongs to another window: {ev['horizon']}. Nothing qualifies for this window right now.")
        else:
            st.error(f"ENTRY LOCKED BY GATEKEEPER: {ev['reason']} (Do not force a trade here).")
    else:
        if st.button(f"Log {h_label} — {sel_asset} {direction}", key=f"btn_{tab_mode}_{sel_asset}"):
            df = load_trades()
            new_row = pd.DataFrame([{
                "Open_Time": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                "Exit_Time": "", "Asset": sel_asset, "Group": cfg["group"], "Horizon": h_label,
                "Direction": direction, "Entry_Price": round(px, 4), "Mental_Invalidation": round(mental_inv, 4),
                "Highest_Since_Entry": round(px, 4), "Lowest_Since_Entry": round(px, 4),
                "Target_Zone": round(target_px, 4), "Units": round(final_units, 4),
                "Notional_Value": round(notional, 2), "Effective_Lev": round(eff_lev, 2),
                "Risk_Dollars": round(dollar_risk, 2), "Open_Fee": round(open_fee, 2),
                "Rollover_4H_Dollar": round(rollover_4h, 2), "Status": "OPEN", "Exit_Price": 0.0, "Net_PnL": 0.0
            }])
            save_trade(pd.concat([df, new_row], ignore_index=True))
            send_ntfy_alert(ntfy_topic, f"Entered {sel_asset} {direction}", f"{h_label} | Entry ${px:,.4f} | Safety Exit ${mental_inv:,.4f}", "default")
            st.success("Trade logged and live watcher activated!")
            st.rerun()

with tab_sniper:
    st.header("WINDOW 2A: A1+ 1-HOUR KILLZONE SNIPER (Hold 1–8 Hours)")
    render_sizing_window("A1", "sel_a1")

with tab_short:
    st.header("WINDOW 2B: SHORT-TERM 4-HOUR SWING (Hold 1–3 Days)")
    render_sizing_window("ST", "sel_st")

with tab_long:
    st.header("WINDOW 2C: LONG-TERM 1D MACRO TREND (Hold 4–14 Days)")
    render_sizing_window("LT", "sel_lt")

# ==========================================
# TAB 3: 50% PARTIAL BAILOUT & FULL CLOSE
# ==========================================
with tab_close:
    st.subheader("Close Position (50% Williams Partial Bailout or 100% Full Exit)")
    df = load_trades()
    open_df = df[df["Status"] == "OPEN"]
    if open_df.empty:
        st.info("No open positions currently tracked.")
    else:
        st.dataframe(open_df[["Open_Time", "Asset", "Horizon", "Direction", "Entry_Price", "Mental_Invalidation", "Target_Zone", "Units", "Risk_Dollars"]], width="stretch", hide_index=True)
        idx = st.selectbox("Select Trade to Close", open_df.index)
        close_mode = st.radio("Close Action", ["Close 50% Partial (Lock Profit & Move Exit to Breakeven)", "Close 100% Full Position"], horizontal=True)
        default_exit = market_data.get(open_df.loc[idx, "Asset"], {}).get("1h", {}).get("price", float(open_df.loc[idx, "Entry_Price"]))
        actual_exit = st.number_input("Actual Manual Exit Price ($)", min_value=0.0001, value=float(default_exit), format="%.4f")

        if st.button("Confirm & Record Exit"):
            row = df.loc[idx]
            opened_dt = pd.to_datetime(row["Open_Time"], utc=True)
            hours_held = max(0.0, (now_utc - opened_dt).total_seconds() / 3600.0)
            total_fees = float(row["Open_Fee"]) + (int(hours_held // 4) * float(row["Rollover_4H_Dollar"]))
            exit_ts = now_utc.strftime("%Y-%m-%d %H:%M:%S")

            if "50%" in close_mode:
                half_units = float(row["Units"]) * 0.5
                half_fees = total_fees * 0.5   # half of (open fee + rollover so far)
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
                st.success(f"Closed 50% of {row['Asset']} (+${net_pnl:,.2f} net) and moved safety exit to breakeven (${row['Entry_Price']})!")
                st.rerun()
            else:
                gross = (actual_exit - float(row["Entry_Price"])) * float(row["Units"]) if row["Direction"] == "LONG" else (float(row["Entry_Price"]) - actual_exit) * float(row["Units"])
                net_pnl = gross - total_fees
                df.at[idx, "Exit_Time"] = exit_ts
                df.at[idx, "Status"] = "CLOSED"
                df.at[idx, "Exit_Price"] = actual_exit
                df.at[idx, "Net_PnL"] = round(net_pnl, 2)
                save_trade(df)
                st.success(f"Closed 100% of {row['Asset']} | Net P&L after ${total_fees:.2f} fees: ${net_pnl:,.2f}")
                st.rerun()

    st.divider()
    closed_df = df[df["Status"] == "CLOSED"]
    if not closed_df.empty:
        st.metric("Cumulative Net Profit / Loss", f"${closed_df['Net_PnL'].sum():,.2f}")
        st.dataframe(closed_df, width="stretch", hide_index=True)

# ==========================================
# TAB 4: ZERO-LOOK-AHEAD STRESS-TEST BACKTESTER
# ==========================================
with tab_bt:
    st.subheader("Long-Term Macro Trend Backtester (Zero Look-Ahead + Chandelier Trailing Exit)")
    bc1, bc2, bc3, bc4 = st.columns(4)
    with bc1:
        bt_asset = st.selectbox("Asset to Backtest", list(ASSET_CONFIG.keys()), key="bt_asset")
    with bc2:
        bt_days = st.selectbox("Lookback Days", [180, 365], index=0)
    with bc3:
        bt_start_cap = st.number_input("Starting Capital ($)", min_value=1000.0, value=10000.0, step=1000.0)
    with bc4:
        stress_mode = st.checkbox("Stress Test (2x Fees + 0.10% Slippage)", value=True)

    if st.button("Run Simulation"):
        cfg = ASSET_CONFIG[bt_asset]
        with st.spinner(f"Simulating {bt_asset} over {bt_days} days..."):
            try:
                start_dt = (datetime.now(timezone.utc) - timedelta(days=bt_days + 170)).strftime("%Y-%m-%d")
                hist = yf.Ticker(cfg["yf_symbol"]).history(start=start_dt, interval="1d").rename(
                    columns={"Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "vol"}
                )
                if len(hist) < 120:
                    st.error("Not enough historical data for this symbol.")
                else:
                    bt_df, equity, max_dd, worst_streak = run_backtest(hist.tail(bt_days + 105), cfg, bt_start_cap, stress_mode, max_leverage_setting)
                    if bt_df.empty:
                        st.warning("No A+ Long-Term setups triggered during this period.")
                    else:
                        wins = bt_df[bt_df["Net P&L ($)"] > 0]
                        r1, r2, r3, r4, r5 = st.columns(5)
                        r1.metric("Final Balance", f"${equity:,.2f}", f"{((equity - bt_start_cap) / bt_start_cap) * 100:+.2f}%")
                        r2.metric("Total Trades", f"{len(bt_df)}")
                        r3.metric("Win Rate", f"{(len(wins) / len(bt_df)) * 100:.1f}%")
                        r4.metric("Max Drawdown", f"{max_dd:.2f}%")
                        r5.metric("Worst Losing Streak", f"{worst_streak}")
                        st.line_chart(bt_df.set_index("Exit")["Balance ($)"])
                        st.dataframe(bt_df, width="stretch", hide_index=True)
            except Exception as e:
                st.error(f"Simulation error: {e}")

# ==========================================
# TAB 5: PLAIN-ENGLISH GUIDE
# ==========================================
with tab_guide:
    st.header("Plain-English Guide to Your Institutional Trading Radar")
    st.markdown("""
    * **🟢 FLASH GREEN / 🟡 FLASH YELLOW / 🔴 FLASH RED:** Green means A+ entry ready (or take profit / 50% bailout on open trades). Yellow means bots are hunting stops nearby or a new session is starting—watch the chart closely. Red means blocked or exit immediately.
    * **Window 2A (`A1+ 1-Hour Sniper`):** 1–8 hour killzone sweeps ($50 max risk on $10k), exits on first profitable 1H bar open or +1.5R.
    * **Window 2B (`Short-Term 4H Swing`):** 1–3 day swings ($75 max risk on $10k), uses Williams 50% Bailout on profitable bar opens and Macro Liquidation Shield.
    * **Window 2C (`Long-Term 1D Macro Trend`):** 4–14 day trends ($150–$200 max risk on $10k, 1.5x–3.0x max leverage), requires 20/50/100 EMA stack + ADX >= 22 + pullback to 20 EMA (or 11-day sweep), and trails profits with a 2.5x ATR Chandelier stop.
    * **Volume Profile (`VAL | POC | VAH`) & 6-Bar Delta:** POC is the highest-volume price magnet where bots pull price back after a sweep; 6-Bar Delta shows whether buyers (+) or sellers (-) are dominating recent candles.
    """)
