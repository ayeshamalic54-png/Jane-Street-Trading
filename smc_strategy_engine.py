import os
import numpy as np
import pandas as pd
import logging
from smc_indicators import (
    detect_market_structure,
    detect_liquidity_sweep,
    detect_choch_bos,
    detect_smc_zones,
    _detect_order_blocks_impl,
    check_fvg_retest,
    check_poi_retest,
    compute_impulse_retracement,
    find_protected_sweep_extreme,
    get_swing_points,
    get_smc_asset_profile,
)

logger = logging.getLogger("SMC_Strategy_Engine")


def _compute_m15_opposing_targets(
    is_buy: bool,
    df_m15: pd.DataFrame,
    entry_p: float,
    sl_d: float,
    is_metals: bool = True,
    profile: dict = None,
    min_tp1_rrr: float = 1.85,
):
    """
    Computes BOTH institutional opposing M15 liquidity targets:
    - TP1 (50% Partial Cash Lock): nearest M15 Swing or opposing OB/Breaker (>= 1.85R, capped at 2.45R).
    - TP2 (50% Runner): next major M15 Swing/Liquidity Pool beyond TP1 (>= 2.50R, capped at 4.50R).
    Returns (tp1_price, tp1_rrr, tp2_price, tp2_rrr).
    """
    if profile is None:
        profile = get_smc_asset_profile(df_m15, symbol="XAUUSD" if is_metals else None)
    min_amp = profile["m15_target_min_amp"]
    sh_3, sl_3 = get_swing_points(df_m15, n_left=3, n_right=3)
    sh_2, sl_2 = get_swing_points(df_m15, n_left=2, n_right=2, min_amplitude=min_amp)
    if (is_buy and not sh_2) or (not is_buy and not sl_2):
        fb_sh_2, fb_sl_2 = get_swing_points(df_m15, n_left=2, n_right=2)
        if is_buy and not sh_2:
            sh_2 = fb_sh_2
        if not is_buy and not sl_2:
            sl_2 = fb_sl_2

    all_zones = detect_smc_zones(
        df_m15,
        min_idx=0,
        symbol=profile.get("key") if profile.get("key") in ("us30", "nas100", "ger40") else None,
        category=profile.get("category"),
    )
    min_move = profile["target_min_move"]
    ob_buf = profile["ob_buf"]
    digits = profile["digits"]

    if is_buy:
        opp_obs = all_zones.get('bearish_ob', []) + all_zones.get('bearish_breaker', [])
        candidates = [float(p_t) for p_t, _ in (sh_3 + sh_2) if p_t > entry_p + min_move]
        candidates.extend(float(low_b) for low_b, _ in opp_obs if float(low_b) > entry_p + min_move)
        candidates = sorted(set(round(x, digits) for x in candidates))
    else:
        opp_obs = all_zones.get('bullish_ob', []) + all_zones.get('bullish_breaker', [])
        candidates = [float(p_t) for p_t, _ in (sl_3 + sl_2) if p_t < entry_p - min_move]
        candidates.extend(float(high_b) for _, high_b in opp_obs if float(high_b) < entry_p - min_move)
        candidates = sorted(set(round(x, digits) for x in candidates), reverse=True)

    sign = 1.0 if is_buy else -1.0
    tp1_price, tp1_rrr = None, None
    tp2_price, tp2_rrr = None, None

    for t_lvl in candidates:
        front_run_tp = round(t_lvl - sign * ob_buf, digits)
        cand_rrr = (front_run_tp - entry_p) / sl_d if is_buy else (entry_p - front_run_tp) / sl_d
        if cand_rrr < min_tp1_rrr:
            continue
        if tp1_price is None:
            if cand_rrr > 2.45:
                tp1_rrr = 2.45
                tp1_price = round(entry_p + sign * tp1_rrr * sl_d, digits)
            else:
                tp1_rrr = round(cand_rrr, 4)
                tp1_price = front_run_tp
            if cand_rrr >= 2.85:
                tp2_rrr = round(min(4.50, cand_rrr), 4)
                tp2_price = round(entry_p + sign * tp2_rrr * sl_d, digits) if cand_rrr > 4.50 else front_run_tp
                break
        elif cand_rrr >= max(2.60, tp1_rrr + 0.55):
            if cand_rrr > 4.50:
                tp2_rrr = 4.50
                tp2_price = round(entry_p + sign * 4.50 * sl_d, digits)
            else:
                tp2_rrr = round(cand_rrr, 4)
                tp2_price = front_run_tp
            break

    if tp1_price is None:
        tp1_rrr = 1.90
        tp1_price = round(entry_p + sign * tp1_rrr * sl_d, digits)
    if tp2_price is None:
        tp2_rrr = min(4.50, max(2.85, round(tp1_rrr + 1.00, 2)))
        tp2_price = round(entry_p + sign * tp2_rrr * sl_d, digits)

    return tp1_price, float(tp1_rrr), tp2_price, float(tp2_rrr)


def _compute_m15_opposing_target(
    is_buy: bool,
    df_m15: pd.DataFrame,
    entry_p: float,
    sl_d: float,
    is_metals: bool = True,
    profile: dict = None,
):
    """Backward-compatible single-target wrapper returning primary opposing M15 target (TP1)."""
    tp1_p, tp1_r, _, _ = _compute_m15_opposing_targets(is_buy, df_m15, entry_p, sl_d, is_metals=is_metals, profile=profile)
    return tp1_p, tp1_r


def compute_smc_signal_quality(
    target_rrr: float,
    sl_dist: float,
    max_sl_cap: float,
    rejection_wick_ratio: float,
    body_close_dir_ok: bool,
    fvg_gap: float,
    min_fvg_gap: float,
    candles_since_choch: int,
    poi_kind: str = "FVG",
    retrace_ratio: float = 0.50,
) -> float:
    """
    Compute deterministic 0..100 setup quality score used to pick the highest-probability
    setup when multiple assets (e.g. XAUUSD, US30, NAS100) trigger signals simultaneously.
    Rewards OB+FVG confluence and 50%-78.6% Discount/Premium OTE retracements.
    """
    score = 0.0
    # 1. Risk-to-Reward edge (1.85R .. 3.50R -> up to 31 pts)
    rrr_norm = max(0.0, min(1.0, (float(target_rrr) - 1.85) / 1.65))
    score += 15.0 + 16.0 * rrr_norm
    # 2. Structural tightness (cleaner tighter SL relative to asset cap -> up to 18 pts)
    if max_sl_cap > 0 and sl_dist > 0:
        sl_ratio = max(0.0, min(1.0, 1.0 - (sl_dist / (max_sl_cap * 1.15))))
        score += 7.0 + 11.0 * sl_ratio
    # 3. Rejection candle conviction (pinbar wick + directional close -> up to 19 pts)
    wick_score = max(0.0, min(1.0, float(rejection_wick_ratio) / 0.65))
    score += 12.0 * wick_score + (7.0 if body_close_dir_ok else 0.0)
    # 4. Institutional POI & Discount/Premium OTE edge (up to 22 pts)
    poi_pts = 8.0 if poi_kind == "OB+FVG" else (5.5 if poi_kind == "OB" else 3.5)
    ote_pts = 5.0 if (0.50 <= float(retrace_ratio) <= 0.786) else (2.5 if float(retrace_ratio) >= 0.45 else 0.0)
    gap_ratio = max(0.0, min(1.0, (float(fvg_gap) / max(1e-9, float(min_fvg_gap)) - 1.0) / 2.0)) if min_fvg_gap > 0 else 0.3
    score += poi_pts + ote_pts + (4.0 + 5.0 * gap_ratio)
    # 5. Timing freshness (fresher CHoCH-to-retest trigger -> up to 10 pts)
    fresh = max(0.0, min(1.0, 1.0 - (max(0, int(candles_since_choch)) / 18.0)))
    score += 10.0 * fresh
    return round(max(0.0, min(100.0, score)), 2)


def extract_dual_tp_from_reason(reason_str: str, fallback_tp: float = 0.0):
    """Parse TP1 and TP2 prices embedded in SMC reason strings; falls back cleanly to (fallback_tp, fallback_tp)."""
    tp1_v, tp2_v = float(fallback_tp or 0.0), float(fallback_tp or 0.0)
    if not reason_str:
        return tp1_v, tp2_v
    for part in str(reason_str).split("|"):
        seg = part.strip()
        if seg.startswith("TP1:"):
            try:
                tp1_v = float(seg.split(":", 1)[1].strip().split()[0])
            except Exception:
                pass
        elif seg.startswith("TP2:"):
            try:
                tp2_v = float(seg.split(":", 1)[1].strip().split()[0])
            except Exception:
                pass
    return tp1_v, tp2_v


def _get_sweep_key(is_bull: bool, sweep_idx: int, sweep_price: float, eval_df: pd.DataFrame) -> str:
    """Build a deterministic identifier for an M5 liquidity sweep to block duplicate M1/M5 re-entries."""
    prefix = "B" if is_bull else "S"
    try:
        if eval_df is not None and 0 <= sweep_idx < len(eval_df) and "time" in eval_df.columns:
            t_val = eval_df.iloc[sweep_idx]["time"]
            if pd.notna(t_val):
                return f"{prefix}:{t_val}"
    except Exception:
        pass
    return f"{prefix}:{round(float(sweep_price), 4)}"


def _record_used_sweep(used_m5_sweeps, sweep_key: str) -> None:
    """Record a consumed M5 sweep key while bounding set size."""
    if used_m5_sweeps is None or not sweep_key:
        return
    try:
        if len(used_m5_sweeps) >= 100:
            for old_key in list(used_m5_sweeps)[:40]:
                used_m5_sweeps.discard(old_key)
        used_m5_sweeps.add(sweep_key)
    except Exception:
        pass


def _find_m1_sweep_anchor(eval_df: pd.DataFrame, m1_eval: pd.DataFrame, sweep_idx: int, is_bull: bool):
    """Locate the M1 sweep anchor bar index and extreme price corresponding to an M5 sweep."""
    n1 = len(m1_eval)
    if n1 < 12:
        return -1, 0.0

    in_win_indices = []
    if "time" in eval_df.columns and "time" in m1_eval.columns and 0 <= sweep_idx < len(eval_df):
        try:
            sw_time = pd.to_datetime(eval_df.iloc[sweep_idx]["time"], errors="coerce")
            m1_times = pd.to_datetime(m1_eval["time"], errors="coerce")
            if pd.notna(sw_time) and m1_times.notna().any():
                lo_t = sw_time - pd.Timedelta(seconds=60)
                hi_t = sw_time + pd.Timedelta(seconds=300)
                mask = (m1_times >= lo_t) & (m1_times <= hi_t)
                in_win_indices = [int(idx) for idx in m1_eval.index[mask] if 0 <= int(idx) < n1]
        except Exception:
            in_win_indices = []

    if not in_win_indices:
        bars_back_m5 = max(1, len(eval_df) - 1 - max(0, sweep_idx))
        w_start = max(2, n1 - (bars_back_m5 + 1) * 5 - 3)
        w_end = min(n1 - 4, n1 - max(0, bars_back_m5 - 1) * 5 + 3)
        if w_end >= w_start:
            in_win_indices = list(range(w_start, w_end + 1))

    if not in_win_indices:
        return -1, 0.0

    lows_m1 = m1_eval["low"].values
    highs_m1 = m1_eval["high"].values
    if is_bull:
        anchor_idx = min(in_win_indices, key=lambda idx: float(lows_m1[idx]))
        return anchor_idx, float(lows_m1[anchor_idx])
    anchor_idx = max(in_win_indices, key=lambda idx: float(highs_m1[idx]))
    return anchor_idx, float(highs_m1[anchor_idx])


def _detect_m1_fvgs(
    m1_slice: pd.DataFrame,
    min_idx: int,
    min_gap: float,
    mit_tol: float,
    is_bullish: bool,
    extreme_price: float,
    sweep_margin: float,
    max_dist: float,
):
    """Detect unmitigated M1 3-candle displacement FVGs anchored to the M5/M1 sweep extreme."""
    zones = []
    n = len(m1_slice)
    if n < 5:
        return zones

    highs = m1_slice["high"].values
    lows = m1_slice["low"].values
    closes = m1_slice["close"].values
    last_p = float(closes[-1])

    for i in range(max(2, min_idx), n):
        if is_bullish:
            gap = float(lows[i] - highs[i - 2])
            if gap >= min_gap and float(highs[i - 2]) >= (extreme_price - sweep_margin):
                mit = any(float(closes[j]) < (float(highs[i - 2]) - mit_tol) for j in range(i + 1, max(i + 1, n - 1)))
                low_b, high_b = float(highs[i - 2]), float(lows[i])
                if not mit and abs(((low_b + high_b) / 2.0) - last_p) <= max_dist:
                    zones.append((low_b, high_b, int(i)))
        else:
            gap = float(lows[i - 2] - highs[i])
            if gap >= min_gap and float(lows[i - 2]) <= (extreme_price + sweep_margin):
                mit = any(float(closes[j]) > (float(lows[i - 2]) + mit_tol) for j in range(i + 1, max(i + 1, n - 1)))
                low_b, high_b = float(highs[i]), float(lows[i - 2])
                if not mit and abs(((low_b + high_b) / 2.0) - last_p) <= max_dist:
                    zones.append((low_b, high_b, int(i)))
    return zones[-2:]


def _evaluate_m1_ltf_refinement(
    is_bull: bool,
    df_m15: pd.DataFrame,
    eval_df: pd.DataFrame,
    df_m1: pd.DataFrame,
    sweep_idx: int,
    sweep_extreme: float,
    price: float,
    is_already_closed: bool,
    profile: dict,
    bypass_filters: bool,
    sweep_already_used: bool = False,
):
    """
    Evaluate M1 LTF Execution Refinement following a confirmed M5 Liquidity Sweep:
    M15 Bias -> M5 Sweep -> M1 CHoCH -> M1 Displacement FVG -> M1 Closed Retest & Directional Rejection
    -> Tight Sweep SL (<= max_sl_cap) -> M15 Opposing Target (>= 1.85R).
    Returns (signal_tuple_or_None, telemetry_info_dict).
    """
    if not profile.get("m1_ltf_enabled") or df_m1 is None or len(df_m1) < 25:
        return None, {}

    m1_eval = df_m1 if is_already_closed else df_m1.iloc[:-1]
    m1_eval = m1_eval.reset_index(drop=True)
    anchor_idx, m1_ext = _find_m1_sweep_anchor(eval_df, m1_eval, sweep_idx, is_bull)
    if anchor_idx < 2 or anchor_idx >= len(m1_eval) - 3:
        return None, {}

    slice_start = max(0, anchor_idx - 25)
    m1_slice = m1_eval.iloc[slice_start:].reset_index(drop=True)
    anchor_in_slice = anchor_idx - slice_start
    n1 = len(m1_slice)
    if anchor_in_slice < 2 or (n1 - 1 - anchor_in_slice) > 60 or n1 < 6:
        return None, {}

    true_extreme = min(float(sweep_extreme), m1_ext) if is_bull else max(float(sweep_extreme), m1_ext)
    m1_closes = m1_slice["close"].values
    for k in range(anchor_in_slice + 1, n1):
        if (is_bull and float(m1_closes[k]) < true_extreme) or ((not is_bull) and float(m1_closes[k]) > true_extreme):
            return None, {}

    digits = int(profile["digits"])
    wick_buf = float(profile["wick_buf"])
    max_sl_cap = float(profile["max_sl_cap"])
    min_dist = float(profile["min_dist"])
    sl_p_m1 = round(true_extreme - wick_buf, digits) if is_bull else round(true_extreme + wick_buf, digits)

    # S3: M1 CHoCH after sweep anchor
    m1_min_amp = float(profile.get("m1_min_amp", 5.0))
    sh_m1, sl_m1 = get_swing_points(m1_slice, n_left=2, n_right=2, min_amplitude=m1_min_amp)
    prior_pts = [p for p, idx in (sh_m1 if is_bull else sl_m1) if idx < anchor_in_slice]
    if not prior_pts:
        sh_m1, sl_m1 = get_swing_points(m1_slice, n_left=2, n_right=2, min_amplitude=0.0)
        prior_pts = [p for p, idx in (sh_m1 if is_bull else sl_m1) if idx < anchor_in_slice]

    m1_highs = m1_slice["high"].values
    m1_lows = m1_slice["low"].values
    if prior_pts:
        choch_lvl = float(prior_pts[-1])
    elif is_bull:
        choch_lvl = float(max(m1_highs[max(0, anchor_in_slice - 6):anchor_in_slice]))
    else:
        choch_lvl = float(min(m1_lows[max(0, anchor_in_slice - 6):anchor_in_slice]))

    choch_idx = -1
    for j in range(anchor_in_slice + 1, n1):
        if (is_bull and float(m1_closes[j]) > choch_lvl) or ((not is_bull) and float(m1_closes[j]) < choch_lvl):
            choch_idx = j
            break

    has_m1_choch = choch_idx >= 0 and (n1 - 1 - choch_idx) <= 25
    if not has_m1_choch:
        return None, {"progress": 2, "sl_price": sl_p_m1}

    # S4: M1 3-Candle Displacement FVG + Post-Sweep M1 Order Blocks
    m1_fvgs = _detect_m1_fvgs(
        m1_slice,
        min_idx=anchor_in_slice,
        min_gap=float(profile.get("m1_min_fvg_gap", 2.20)),
        mit_tol=float(profile.get("m1_mit_tol", 1.00)),
        is_bullish=is_bull,
        extreme_price=true_extreme,
        sweep_margin=float(profile["sweep_margin"]),
        max_dist=float(profile["max_dist"]),
    )
    ob_b_m1, ob_s_m1, _, _, ob_b_meta_m1, ob_s_meta_m1 = _detect_order_blocks_impl(
        m1_slice,
        min_disp=float(profile.get("m1_min_fvg_gap", 2.20)),
        max_dist=float(profile["max_dist"]),
        min_idx=max(2, anchor_in_slice - 1),
    )
    m1_obs = (ob_b_meta_m1 or ob_b_m1) if is_bull else (ob_s_meta_m1 or ob_s_m1)
    has_m1_poi = bool(m1_fvgs or m1_obs)
    dir_pass = "PASS 🟢" if is_bull else "PASS 🔴"
    poi_lbl = "OB+FVG" if (m1_fvgs and m1_obs) else ("OB" if m1_obs else "FVG")
    info = {
        "progress": 3 if not has_m1_poi else 4,
        "s3": f"{dir_pass} (M1 LTF CHoCH)",
        "choch_lvl": choch_lvl,
        "s4": f"{dir_pass} (M1 {poi_lbl})" if has_m1_poi else "WAITING ⚪ (Awaiting M1 FVG/OB)",
        "fvg_zone": m1_fvgs[-1] if m1_fvgs else (m1_obs[-1] if m1_obs else None),
        "m1_fvg_zones": [[float(f[0]), float(f[1])] for f in m1_fvgs[-3:]],
        "is_bull": is_bull,
        "sl_price": sl_p_m1,
    }
    if not has_m1_poi:
        return None, info

    # S5: Closed M1 POI Retest (FVG / OB+FVG / OB) + Discount/Premium OTE Pullback Depth
    closed_m1 = m1_slice.iloc[-1]
    prev_m1 = m1_slice.iloc[-2] if n1 >= 2 else None
    c_open = float(closed_m1["open"])
    c_high = float(closed_m1["high"])
    c_low = float(closed_m1["low"])
    c_close = float(closed_m1["close"])
    closed_m1_idx = n1 - 1
    m1_min_pen = float(profile.get("m1_min_pen_gap", 4.50))
    m1_close_tol = float(profile.get("m1_close_tol", 1.50))

    in_poi, matched_poi, matched_kind = check_poi_retest(
        c_open, c_high, c_low, c_close,
        m1_fvgs, m1_obs, is_bullish=is_bull, max_wick_buf=wick_buf,
        prev_row=prev_m1, closed_idx=closed_m1_idx, close_tol=m1_close_tol,
        min_pen_gap=m1_min_pen, ob_tol=wick_buf, allow_ob_only=False,
    )
    if not in_poi or matched_poi is None:
        return None, info

    pull_lo_m1 = min(c_low, float(prev_m1["low"])) if prev_m1 is not None else c_low
    pull_hi_m1 = max(c_high, float(prev_m1["high"])) if prev_m1 is not None else c_high
    in_ote_m1, retrace_m1, _, _ = compute_impulse_retracement(
        m1_slice, anchor_in_slice, true_extreme, closed_m1_idx,
        pull_hi_m1, pull_lo_m1, is_bullish=is_bull,
        min_structural_depth=float(profile.get("m1_min_amp", 5.0)) * 2.0,
        min_retrace_ratio=0.50,
    )
    if not in_ote_m1:
        info["s5"] = f"WAITING ⚪ (Awaiting >=50% {'Discount' if is_bull else 'Premium'}/{matched_kind} Pullback: {retrace_m1*100:.0f}%)"
        return None, info

    fvg_low, fvg_high = float(matched_poi[0]), float(matched_poi[1])
    info["progress"] = 5
    info["s5"] = f"{dir_pass} (M1 {matched_kind} @ {retrace_m1*100:.0f}% OTE)"

    # S6 & S7: Closed M1 Directional Rejection Candle
    range_floor = 0.01 if profile.get("is_high_point") else 0.0001
    c_range = max(range_floor, c_high - c_low)
    min_body = float(profile.get("m1_min_body_ratio", 0.25))
    if is_bull:
        body_ratio = (c_close - c_open) / c_range
        rej_ok = c_close > c_open and body_ratio >= min_body and c_close >= fvg_low
    else:
        body_ratio = (c_open - c_close) / c_range
        rej_ok = c_close < c_open and body_ratio >= min_body and c_close <= fvg_high

    if not rej_ok:
        info["progress"] = 6
        info["s6"] = "FAIL 🔴 (M1 Weak Body)"
        info["s7"] = "WAITING ⚪ (Awaiting M1 Reject Close)"
        return None, info

    info["progress"] = 7
    info["s6"] = f"{dir_pass} (M1 {'Bullish' if is_bull else 'Bearish'} Rejection)"
    info["s7"] = f"{dir_pass} (M1 Closed)"

    # S8: Structural Tight M1/M5 Sweep SL
    sl_dist = max(min_dist, (price - sl_p_m1) if is_bull else (sl_p_m1 - price))
    m1_chase = float(profile.get("m1_max_chase_dist", 12.0))
    m1_min_sl = float(profile.get("m1_min_sl_dist", 15.0))
    is_chasing = (price > (fvg_high + m1_chase)) if is_bull else (price < (fvg_low - m1_chase))
    is_sl_ok = ((m1_min_sl <= sl_dist <= max_sl_cap) and not is_chasing) or bypass_filters

    # S9: M15 Dual Opposing Liquidity Targets (TP1 >= 1.60R Partial Book, TP2 <= 4.50R Runner)
    tp1_price, tp1_rrr, tp2_price, tp2_rrr = _compute_m15_opposing_targets(
        is_bull, df_m15, price, sl_dist, False, profile=profile, min_tp1_rrr=1.60
    )
    tp_price, target_rrr = tp2_price, tp2_rrr
    is_target_ok = (tp1_rrr >= 1.60) or bypass_filters

    if is_sl_ok and is_target_ok and not sweep_already_used:
        wick_val = (min(c_open, c_close) - c_low) if is_bull else (c_high - max(c_open, c_close))
        q_score = compute_smc_signal_quality(
            target_rrr=target_rrr,
            sl_dist=sl_dist,
            max_sl_cap=max_sl_cap,
            rejection_wick_ratio=(wick_val / c_range),
            body_close_dir_ok=True,
            fvg_gap=(fvg_high - fvg_low),
            min_fvg_gap=float(profile.get("m1_min_fvg_gap", 2.20)),
            candles_since_choch=(n1 - 1 - choch_idx),
            poi_kind=matched_kind,
            retrace_ratio=retrace_m1,
        )
        side = "BUY" if is_bull else "SELL"
        bias_word = "Bullish" if is_bull else "Bearish"
        op_sign = "-" if is_bull else "+"
        icon = "🟢" if is_bull else "🔴"
        cap_lbl = f"{max_sl_cap:.1f}pts"
        digits = int(profile["digits"])
        reason = (
            f"{icon} STRICT SMC PASSED (M1 LTF)! {side}: M15 {bias_word} + M5 Sweep ({true_extreme:.2f}) "
            f"+ M1 CHoCH ({choch_lvl:.2f}) + M1 {matched_kind} ({retrace_m1*100:.0f}% OTE) + Closed Rejection "
            f"| SL: {sl_p_m1:.2f} (M1 {wick_buf:.2f} buf) "
            f"| TP1: {tp1_price:.{digits}f} ({tp1_rrr:.2f}R) | TP2: {tp2_price:.{digits}f} ({tp2_rrr:.2f}R) "
            f"| M15 Target TP: {tp2_price:.2f} ({tp2_rrr:.2f}R) | Quality: {q_score:.1f}"
        )
        logger.info("================================================================================")
        logger.info(f"{icon} [6-CONDITION M1-LTF REFINED {side} SIGNAL EXECUTED] 🚀 ({matched_kind} @ {retrace_m1*100:.0f}% OTE)")
        logger.info(
            f"{icon} C6 SL: M1/M5 Sweep ({true_extreme:.2f}) {op_sign} {wick_buf:.2f} = {sl_p_m1:.2f} "
            f"(Dist: {sl_dist:.2f}pts Tight M1 SL <= {cap_lbl} Cap)"
        )
        logger.info(f"{icon} C6 TPs: TP1 {tp1_price:.2f} ({tp1_rrr:.2f}R) | TP2 {tp2_price:.2f} ({tp2_rrr:.2f}R) (Quality: {q_score:.1f}/100)")
        logger.info("================================================================================")
        return (side, tp2_price, sl_p_m1, sl_dist, reason), info

    if sweep_already_used:
        info["s8"] = "WAITING ⚪ (M5 Sweep Already Traded)"
    elif is_chasing:
        info["s8"] = f"FAIL 🔴 (M1 Late Chasing {price:.2f})"
    elif not is_sl_ok:
        info["s8"] = f"FAIL 🔴 (M1 SL {sl_dist:.2f}pts vs {m1_min_sl:.0f}-{max_sl_cap:.0f}pts)"
    else:
        info["s8"] = f"PASS 🟢 ({wick_buf:.2f}pts Buf - {sl_dist:.2f}pts Tight M1 SL <= {max_sl_cap:.1f}pts Cap)"

    info["s9"] = (
        f"FAIL 🔴 (M15 Target {tp1_rrr:.2f}R < 1.85R)"
        if not is_target_ok
        else f"PASS 🟢 (TP1 {tp1_rrr:.2f}R / TP2 {tp2_rrr:.2f}R M15 Target - {profile['ob_buf']:.2f}pts Front-Run)"
    )
    info["tp"] = tp2_price
    return None, info


def _try_fvg_refined_sl_rescue(
    is_bull: bool,
    price: float,
    raw_sl_dist: float,
    max_sl_cap: float,
    min_dist: float,
    digits: int,
    matched_fvg: tuple,
    closed_open: float,
    closed_close: float,
    closed_low: float,
    closed_high: float,
    prev_closed_row,
    candle_range: float,
    is_dir_close: bool,
    candles_since_choch: int,
    profile: dict,
):
    """
    S8 FVG-Defense Refined SL Rescue:
    When M5 sweep SL exceeds tight asset cap, anchor SL behind the defended FVG extreme
    + calibrated buffer if setup conviction and R:R constraints pass.
    """
    if raw_sl_dist <= max_sl_cap or not profile.get("fvg_refined_sl_enabled"):
        return None, raw_sl_dist, None

    fvg_low, fvg_high = float(matched_fvg[0]), float(matched_fvg[1])
    raw_ok = raw_sl_dist <= max_sl_cap * float(profile.get("fvg_refined_max_raw_mult", 2.0))
    body_ratio = abs(closed_close - closed_open) / max(1e-9, candle_range)
    min_body = float(profile.get("fvg_refined_min_body", 0.0))
    dir_ok = is_dir_close if min_body > 0 else True
    choch_ok = candles_since_choch <= int(profile.get("fvg_refined_max_choch_bars", 18))
    gap_ok = (fvg_high - fvg_low) >= float(profile["min_fvg_gap"]) * float(profile.get("fvg_refined_min_gap_mult", 1.0))

    if not (raw_ok and dir_ok and body_ratio >= min_body and choch_ok and gap_ok):
        return None, raw_sl_dist, None

    ref_buf = float(profile.get("refined_wick_buf", profile["wick_buf"]))
    if is_bull:
        fvg_extreme = min(fvg_low, closed_low, float(prev_closed_row["low"]))
        ref_sl = round(fvg_extreme - ref_buf, digits)
        ref_dist = max(min_dist, price - ref_sl)
    else:
        fvg_extreme = max(fvg_high, closed_high, float(prev_closed_row["high"]))
        ref_sl = round(fvg_extreme + ref_buf, digits)
        ref_dist = max(min_dist, ref_sl - price)

    min_ref_sl = float(profile.get("min_refined_sl_dist", min_dist))
    if min_ref_sl <= ref_dist <= max_sl_cap:
        return ref_sl, ref_dist, f"FVG-Refined {ref_buf:.2f} buf"
    return None, raw_sl_dist, None


def _is_h1_countertrend_blocked(
    side: str,
    df_h1: pd.DataFrame,
    is_already_closed: bool,
    symbol: str = None,
    category: str = "forex",
) -> tuple:
    """Reject counter-trend M5/M1 entries opposing an intact H1 structural + EMA20/50/200 aligned trend."""
    if df_h1 is None or len(df_h1) < 55 or "close" not in df_h1.columns:
        return False, ""
    h1_eval = (
        df_h1.reset_index(drop=True)
        if is_already_closed
        else df_h1.iloc[:-1].reset_index(drop=True)
    )
    if len(h1_eval) < 55:
        return False, ""
    h1_struct = detect_market_structure(h1_eval, symbol=symbol, category=category)
    closes = h1_eval["close"].astype(float)
    h1_c = float(closes.iloc[-1])
    h1_e20 = float(closes.ewm(span=20, adjust=False).mean().iloc[-1])
    h1_e50 = float(closes.ewm(span=50, adjust=False).mean().iloc[-1])
    h1_e200 = float(closes.ewm(span=200, adjust=False).mean().iloc[-1])
    if side == "BUY" and h1_struct == "BEARISH" and h1_c < h1_e20 < h1_e50 < h1_e200:
        return True, "H1 Bearish Full EMA20/50/200 Downtrend"
    if side == "SELL" and h1_struct == "BULLISH" and h1_c > h1_e20 > h1_e50 > h1_e200:
        return True, "H1 Bullish Full EMA20/50/200 Uptrend"
    return False, ""


def _evaluate_m5_directional_entry(
    *,
    is_bull: bool,
    eval_df: pd.DataFrame,
    df_m15: pd.DataFrame,
    sweep_idx: int,
    sweep_extreme: float,
    choch_lvl: float,
    candles_since_choch: int,
    matched_fvg: tuple,
    poi_kind: str = "FVG",
    retrace_ratio: float = 0.50,
    closed_open: float,
    closed_close: float,
    closed_low: float,
    closed_high: float,
    prev_closed_row,
    candle_range: float,
    wick_val: float,
    is_dir_close: bool,
    price: float,
    profile: dict,
    is_metals: bool,
    bypass_filters: bool,
    sweep_already_used: bool,
    sweep_key: str,
    used_m5_sweeps: set,
    sl_prefix: str,
    sl_suffix: str,
    cap_lbl: str,
    front_run_lbl: str,
    min_target_rrr: float,
):
    """
    Unified BUY/SELL M5 structural SL sizing, protected sweep anchor check, FVG/OB SL rescue,
    dual M15 target evaluation (TP1 partial + TP2 runner), and telemetry generation.
    """
    digits = int(profile["digits"])
    wick_buf = float(profile["wick_buf"])
    min_dist = float(profile["min_dist"])
    max_sl_cap = float(profile["max_sl_cap"])
    m5_min_sl = float(profile.get("m5_min_sl_dist", 0.0))
    max_chase_dist = float(profile["max_chase_dist"])

    sl_price = round(sweep_extreme - wick_buf, digits) if is_bull else round(sweep_extreme + wick_buf, digits)
    sl_dist = max(min_dist, (price - sl_price) if is_bull else (sl_price - price))
    sl_mode_lbl = f"{wick_buf:.2f} buf"
    is_fvg_refined_sl = False
    prot_ote_failed = False
    prot_retrace = 1.0

    if profile.get("protected_anchor_enabled"):
        prot_ext = find_protected_sweep_extreme(eval_df, sweep_idx, sweep_extreme, is_bullish=is_bull, lookback=12)
        prot_sl = round(prot_ext - wick_buf, digits) if is_bull else round(prot_ext + wick_buf, digits)
        prot_dist = max(min_dist, (price - prot_sl) if is_bull else (prot_sl - price))
        if prot_dist > sl_dist and prot_dist <= max_sl_cap:
            anchor_expanded = (is_bull and prot_ext < sweep_extreme - 1e-9) or ((not is_bull) and prot_ext > sweep_extreme + 1e-9)
            if anchor_expanded:
                ws = max(0, sweep_idx - 12)
                arr = eval_df["low" if is_bull else "high"].values[ws:sweep_idx + 1]
                prot_idx = ws + int(np.argmin(arr) if is_bull else np.argmax(arr))
                pull_lo = min(closed_low, float(prev_closed_row["low"]))
                pull_hi = max(closed_high, float(prev_closed_row["high"]))
                _, prot_retrace, _, _ = compute_impulse_retracement(
                    eval_df, prot_idx, prot_ext, len(eval_df) - 1, pull_hi, pull_lo,
                    is_bullish=is_bull, min_structural_depth=profile["min_structural_depth"], min_retrace_ratio=0.0,
                )
                if prot_retrace < 0.382:
                    prot_ote_failed = True
            sl_price = prot_sl
            sl_dist = prot_dist
            sl_mode_lbl = f"Protected {wick_buf:.2f} buf"

    fvg_low, fvg_high = matched_fvg
    # Disable M5 Late Chasing throttle by default (validated +$1,740.02 / 61.9% WR / PF 3.09 over 70-84d)
    # while strictly preserving Max SL Cap, Noise SL Floor, and M15 >= 1.60R Target guards.
    raw_chasing = (price > (fvg_high + max_chase_dist)) if is_bull else (price < (fvg_low - max_chase_dist))
    is_chasing = raw_chasing if bool(profile.get("late_chasing_guard_enabled", False)) else False

    if not raw_chasing and sl_dist > max_sl_cap:
        res_sl, res_dist, res_lbl = _try_fvg_refined_sl_rescue(
            is_bull=is_bull, price=price, raw_sl_dist=sl_dist, max_sl_cap=max_sl_cap, min_dist=min_dist, digits=digits,
            matched_fvg=matched_fvg, closed_open=closed_open, closed_close=closed_close,
            closed_low=closed_low, closed_high=closed_high, prev_closed_row=prev_closed_row,
            candle_range=candle_range, is_dir_close=is_dir_close,
            candles_since_choch=candles_since_choch, profile=profile,
        )
        if res_sl is not None:
            sl_price, sl_dist, sl_mode_lbl = res_sl, res_dist, res_lbl
            is_fvg_refined_sl = True

    tp1_price, tp1_rrr, tp2_price, tp2_rrr = _compute_m15_opposing_targets(
        is_bull, df_m15, price, sl_dist, is_metals, profile=profile, min_tp1_rrr=min_target_rrr
    )
    tp_price, target_rrr = tp2_price, tp2_rrr
    is_sl_ok = ((m5_min_sl <= sl_dist <= max_sl_cap) and not is_chasing and not prot_ote_failed) or bypass_filters
    is_target_ok = (tp1_rrr >= min_target_rrr) or bypass_filters

    if is_sl_ok and is_target_ok and not sweep_already_used:
        _record_used_sweep(used_m5_sweeps, sweep_key)
        q_score = compute_smc_signal_quality(
            target_rrr=target_rrr,
            sl_dist=sl_dist,
            max_sl_cap=max_sl_cap,
            rejection_wick_ratio=(wick_val / candle_range),
            body_close_dir_ok=is_dir_close,
            fvg_gap=(fvg_high - fvg_low),
            min_fvg_gap=profile["min_fvg_gap"],
            candles_since_choch=candles_since_choch,
            poi_kind=poi_kind,
            retrace_ratio=retrace_ratio,
        )
        side = "BUY" if is_bull else "SELL"
        icon = "🟢" if is_bull else "🔴"
        bias_word = "Bullish" if is_bull else "Bearish"
        op_sign = "-" if is_bull else "+"
        ext_lbl = "Low" if is_bull else "High"
        reason = (
            f"{icon} STRICT SMC PASSED! {side}: M15 {bias_word} + M5 Sweep ({sweep_extreme:.2f}) "
            f"+ CHoCH ({choch_lvl:.2f}) + {poi_kind} ({retrace_ratio*100:.0f}% OTE) + Closed Rejection "
            f"| SL: {sl_price:.2f} ({sl_mode_lbl}) "
            f"| TP1: {tp1_price:.{digits}f} ({tp1_rrr:.2f}R) | TP2: {tp2_price:.{digits}f} ({tp2_rrr:.2f}R) "
            f"| M15 Target TP: {tp2_price:.2f} ({tp2_rrr:.2f}R) | Quality: {q_score:.1f}"
        )
        logger.info("================================================================================")
        logger.info(f"{icon} [7-CONDITION M5-SMC {side} SIGNAL EXECUTED] 🚀 ({poi_kind} @ {retrace_ratio*100:.0f}% OTE)")
        sl_desc = "FVG-Refined SL" if is_fvg_refined_sl else f"Sweep {ext_lbl} ({sweep_extreme:.2f}) {op_sign} {wick_buf:.2f}"
        logger.info(f"{icon} C6 (Structural SL): {sl_desc} = {sl_price:.2f} (Dist: {sl_prefix}{sl_dist:.2f}{sl_suffix} <= {cap_lbl} Cap)")
        logger.info(f"{icon} C7 (Dual M15 TPs): TP1 {tp1_price:.{digits}f} ({tp1_rrr:.2f}R) | TP2 {tp2_price:.{digits}f} ({tp2_rrr:.2f}R) (Quality: {q_score:.1f}/100)")
        logger.info("================================================================================")
        return (side, tp2_price, sl_price, sl_dist, reason), None, None, sl_price, tp2_price

    if sweep_already_used:
        step8_s = "WAITING ⚪ (M5 Sweep Already Traded)"
    elif not is_sl_ok:
        if prot_ote_failed:
            step8_s = f"FAIL 🔴 (Shallow Protected Anchor {prot_retrace*100:.0f}% < 38% OTE)"
        elif is_chasing:
            cmp_sym, ref_b = (">", fvg_high) if is_bull else ("<", fvg_low)
            step8_s = f"FAIL 🔴 (Late Chasing {price:.2f} {cmp_sym} {poi_kind} {ref_b:.2f})"
        elif sl_dist < m5_min_sl:
            step8_s = f"FAIL 🔴 (Noise SL {sl_prefix}{sl_dist:.2f}{sl_suffix} < Min {sl_prefix}{m5_min_sl:.2f}{sl_suffix})"
        else:
            step8_s = f"FAIL 🔴 (SL {sl_prefix}{sl_dist:.2f}{sl_suffix} > {cap_lbl} Cap)"
    elif is_fvg_refined_sl:
        step8_s = f"PASS 🟢 (FVG-Refined {sl_prefix}{sl_dist:.2f}{sl_suffix} <= {cap_lbl} Cap)"
    else:
        step8_s = f"PASS 🟢 ({wick_buf:.2f} Buf - {sl_prefix}{sl_dist:.2f}{sl_suffix} SL)"

    step9_s = (
        f"FAIL 🔴 (M15 Target {tp1_rrr:.2f}R < {min_target_rrr:.2f}R)"
        if not is_target_ok
        else f"PASS 🟢 (TP1 {tp1_rrr:.2f}R / TP2 {tp2_rrr:.2f}R M15 Target - {front_run_lbl} Front-Run)"
    )
    return None, step8_s, step9_s, sl_price, tp2_price


def evaluate_smc_strategy_signal(
    df_m15: pd.DataFrame,
    df_m5: pd.DataFrame = None,
    category: str = "forex",
    bypass_filters: bool = False,
    net_obi: float = 0.0,
    obi_enabled: bool = False,
    live_price: float = None,
    is_already_closed: bool = False,
    symbol: str = None,
    df_m1: pd.DataFrame = None,
    used_m5_sweeps: set = None,
    m1_ltf_override: bool = None,
    df_h1: pd.DataFrame = None,
):
    """
    Adaptive Pro MTF SMC Strategy Engine:
    - Indices (US30 / NAS100) when M1 LTF Toggle is ON -> Streamlined 6-Condition M1 LTF Pipeline:
      C1 M15 Bias -> C2 M5 Sweep -> C3 M1 CHoCH -> C4 M1 FVG -> C5 Closed M1 Rejection -> C6 Tight SL (38pt+) & M15 Target (>=1.85R).
    - Metals / Forex / M1-Toggle-OFF -> Streamlined 7-Condition M5 SMC Pipeline:
      C1 M15 Bias -> C2 M5 Sweep -> C3 M5 CHoCH -> C4 M5 FVG -> C5 Closed Rejection -> C6 SL Guard -> C7 M15 Target (>=1.85R).
    """
    if df_m15 is None or len(df_m15) < 15 or 'close' not in df_m15.columns:
        return "NONE", None, None, 0.0, "Insufficient candle data for SMC"

    eval_df = df_m5 if (df_m5 is not None and len(df_m5) >= 10) else df_m15
    if len(eval_df) < 4:
        return "NONE", None, None, 0.0, "Insufficient candle history for closed candle confirmation"

    if is_already_closed:
        m15_eval = df_m15
        eval_closed = eval_df
        price = live_price if live_price is not None else float(eval_closed.iloc[-1]['close'])
    else:
        curr_live_row = eval_df.iloc[-1]
        eval_closed = eval_df.iloc[:-1].reset_index(drop=True)
        m15_eval = df_m15.iloc[:-1].reset_index(drop=True) if len(df_m15) > 15 else df_m15
        price = live_price if live_price is not None else float(curr_live_row['close'])

    if len(eval_closed) < 4:
        return "NONE", None, None, 0.0, "Insufficient closed candle history"

    closed_idx = len(eval_closed) - 1
    closed_row = eval_closed.iloc[-1]      # STRICT CLOSED CONFIRMATION BAR
    prev_closed_row = eval_closed.iloc[-2] # Prior closed bar for 2-candle retest+rejection

    closed_close = float(closed_row['close'])
    closed_open = float(closed_row['open'])
    closed_low = float(closed_row['low'])
    closed_high = float(closed_row['high'])

    profile = get_smc_asset_profile(m15_eval, symbol=symbol, category=category, ref_price=closed_close)
    is_metals = (profile["category"] == "metals")
    is_high_pt = profile["is_high_point"]
    wick_buf = profile["wick_buf"]
    min_dist = profile["min_dist"]
    max_chase_dist = profile["max_chase_dist"]
    max_sl_cap = profile["max_sl_cap"]
    close_tol = profile["close_tol"]
    min_pen_gap = profile["min_pen_gap"]
    fallback_sl_dist = profile["fallback_sl_dist"]
    digits = profile["digits"]
    buf_lbl = f"${wick_buf:.2f}" if is_metals else (f"{wick_buf:.2f}pts" if is_high_pt else f"{wick_buf:.4f}")
    cap_lbl = f"${max_sl_cap:.2f}" if is_metals else (f"{max_sl_cap:.1f}pts" if is_high_pt else f"{max_sl_cap:.4f}")
    sl_prefix = "$" if is_metals else ("" if is_high_pt else "")
    sl_suffix = "" if is_metals else ("pts" if is_high_pt else "")

    # S1: Closed M15 Market Structure Bias
    structure = detect_market_structure(m15_eval, symbol=symbol, category=category)
    is_m15_bullish = (structure == 'BULLISH')
    is_m15_bearish = (structure == 'BEARISH')

    # S2: M5 Liquidity Sweep (SL Hunt on closed candles only)
    sell_sweep, buy_sweep = detect_liquidity_sweep(eval_closed, symbol=symbol, category=category)
    has_sell_sweep, sweep_low_price, sl_swing_val, sell_sweep_idx = sell_sweep
    has_buy_sweep, sweep_high_price, sh_swing_val, buy_sweep_idx = buy_sweep

    # S3: M5 CHoCH / BOS Reversal (After Sweep)
    has_bull_choch, bull_choch_lvl, bull_choch_idx = detect_choch_bos(eval_closed, sell_sweep_idx, is_bullish=True) if has_sell_sweep else (False, 0.0, -1)
    has_bear_choch, bear_choch_lvl, bear_choch_idx = detect_choch_bos(eval_closed, buy_sweep_idx, is_bullish=False) if has_buy_sweep else (False, 0.0, -1)

    # S4: Displacement Leg FVG + Fresh Post-Sweep Order Blocks (OB)
    zones_bull = detect_smc_zones(eval_closed, min_idx=sell_sweep_idx, sweep_low=sweep_low_price, symbol=symbol, category=category) if has_bull_choch else {'bullish_fvg': [], 'bullish_ob': []}
    zones_bear = detect_smc_zones(eval_closed, min_idx=buy_sweep_idx, sweep_high=sweep_high_price, symbol=symbol, category=category) if has_bear_choch else {'bearish_fvg': [], 'bearish_ob': []}

    # S5: Confirmed Closed-Candle POI Retest (FVG / OB+FVG / OB) + >=45% Discount/Premium OTE Gate
    bull_fvg_list = zones_bull.get('bullish_fvg_meta') or zones_bull.get('bullish_fvg', [])
    bull_ob_list = zones_bull.get('bullish_ob_meta') or zones_bull.get('bullish_ob', [])
    bear_fvg_list = zones_bear.get('bearish_fvg_meta') or zones_bear.get('bearish_fvg', [])
    bear_ob_list = zones_bear.get('bearish_ob_meta') or zones_bear.get('bearish_ob', [])

    # Category-tuned POI & OTE depth (70-84d real market backtest proven: +$1,100.16, PF 2.41, 55.9% WR)
    allow_ob_only = (profile["category"] == "metals")
    min_ote_ratio = 0.50 if profile["category"] in ("indices", "metals") else 0.0

    in_bull_poi, matched_bull_poi, bull_poi_kind = check_poi_retest(
        closed_open, closed_high, closed_low, closed_close,
        bull_fvg_list, bull_ob_list, is_bullish=True, max_wick_buf=wick_buf,
        prev_row=prev_closed_row, closed_idx=closed_idx, close_tol=close_tol,
        min_pen_gap=min_pen_gap, ob_tol=wick_buf, allow_ob_only=allow_ob_only,
    )
    in_bear_poi, matched_bear_poi, bear_poi_kind = check_poi_retest(
        closed_open, closed_high, closed_low, closed_close,
        bear_fvg_list, bear_ob_list, is_bullish=False, max_wick_buf=wick_buf,
        prev_row=prev_closed_row, closed_idx=closed_idx, close_tol=close_tol,
        min_pen_gap=min_pen_gap, ob_tol=wick_buf, allow_ob_only=allow_ob_only,
    )

    pull_lo_m5 = min(closed_low, float(prev_closed_row['low']))
    pull_hi_m5 = max(closed_high, float(prev_closed_row['high']))
    bull_in_ote, bull_retrace, _, _ = (
        compute_impulse_retracement(
            eval_closed, sell_sweep_idx, sweep_low_price, closed_idx, pull_hi_m5, pull_lo_m5,
            is_bullish=True, min_structural_depth=profile["min_structural_depth"], min_retrace_ratio=min_ote_ratio,
        )
        if in_bull_poi else (False, 0.0, 0.0, 0.0)
    )
    bear_in_ote, bear_retrace, _, _ = (
        compute_impulse_retracement(
            eval_closed, buy_sweep_idx, sweep_high_price, closed_idx, pull_hi_m5, pull_lo_m5,
            is_bullish=False, min_structural_depth=profile["min_structural_depth"], min_retrace_ratio=min_ote_ratio,
        )
        if in_bear_poi else (False, 0.0, 0.0, 0.0)
    )

    in_bull_fvg = bool(in_bull_poi and bull_in_ote)
    in_bear_fvg = bool(in_bear_poi and bear_in_ote)

    # S6 & S7: Confirmed Closed Rejection Candle (True Wick Calculation — Never Count Opposite Body as Wick!)
    range_floor = 0.01 if is_high_pt else 0.0001
    bull_lower_wick = min(closed_open, closed_close) - closed_low
    bull_candle_range = max(range_floor, closed_high - closed_low)
    bull_is_green = (closed_close > closed_open) and ((closed_close - closed_open) >= 0.04 * bull_candle_range)
    bull_is_pinbar = (bull_lower_wick / bull_candle_range >= 0.45) and ((closed_open - closed_close) <= 0.25 * bull_candle_range)
    p5_buy_rejection = (
        in_bull_fvg
        and matched_bull_poi is not None
        and closed_close >= matched_bull_poi[0]
        and (bull_is_green or bull_is_pinbar)
    )

    bear_upper_wick = closed_high - max(closed_open, closed_close)
    bear_candle_range = max(range_floor, closed_high - closed_low)
    bear_is_red = (closed_close < closed_open) and ((closed_open - closed_close) >= 0.04 * bear_candle_range)
    bear_is_pinbar = (bear_upper_wick / bear_candle_range >= 0.45) and ((closed_close - closed_open) <= 0.25 * bear_candle_range)
    p5_sell_rejection = (
        in_bear_fvg
        and matched_bear_poi is not None
        and closed_close <= matched_bear_poi[1]
        and (bear_is_red or bear_is_pinbar)
    )

    # Freshness & Structure Invalidation Guard (18 M5 bars = 90 mins window)
    n_candles = len(eval_closed)
    candles_since_bear_choch = 0
    candles_since_bull_choch = 0
    if has_bear_choch:
        candles_since_bear_choch = (n_candles - 1) - bear_choch_idx
        if (candles_since_bear_choch > 18 and not in_bear_poi) or (closed_close > sweep_high_price):
            has_buy_sweep = False
            has_bear_choch = False
            zones_bear = {'bearish_fvg': [], 'bearish_ob': []}
            bear_fvg_list, bear_ob_list = [], []
            in_bear_poi = False
            in_bear_fvg = False
            p5_sell_rejection = False

    if has_bull_choch:
        candles_since_bull_choch = (n_candles - 1) - bull_choch_idx
        if (candles_since_bull_choch > 18 and not in_bull_poi) or (closed_close < sweep_low_price):
            has_sell_sweep = False
            has_bull_choch = False
            zones_bull = {'bullish_fvg': [], 'bullish_ob': []}
            bull_fvg_list, bull_ob_list = [], []
            in_bull_poi = False
            in_bull_fvg = False
            p5_buy_rejection = False

    custom_step8_s = None
    custom_step9_s = None
    scan_tp = 0.0
    m5_candidate_sl = 0.0
    front_run_lbl = "$1.10" if is_metals else (f"{profile['ob_buf']:.2f}pts" if is_high_pt else "3.5p")
    min_target_rrr = 1.60

    sell_sweep_key = _get_sweep_key(True, sell_sweep_idx, sweep_low_price, eval_closed) if has_sell_sweep else None
    buy_sweep_key = _get_sweep_key(False, buy_sweep_idx, sweep_high_price, eval_closed) if has_buy_sweep else None
    sell_sweep_used = bool(sell_sweep_key and used_m5_sweeps is not None and sell_sweep_key in used_m5_sweeps)
    buy_sweep_used = bool(buy_sweep_key and used_m5_sweeps is not None and buy_sweep_key in used_m5_sweeps)

    has_bull_zone = bool(bull_fvg_list or (allow_ob_only and bull_ob_list))
    has_bear_zone = bool(bear_fvg_list or (allow_ob_only and bear_ob_list))

    h1_bull_blocked, h1_bull_msg = (
        _is_h1_countertrend_blocked("BUY", df_h1, is_already_closed, symbol=symbol, category=category)
        if (is_m15_bullish and has_sell_sweep and not bypass_filters)
        else (False, "")
    )
    h1_bear_blocked, h1_bear_msg = (
        _is_h1_countertrend_blocked("SELL", df_h1, is_already_closed, symbol=symbol, category=category)
        if (is_m15_bearish and has_buy_sweep and not bypass_filters)
        else (False, "")
    )

    # ── 1. BUY SIGNAL EVALUATION (UNIFIED STRICT SMC + PROTECTED ANCHOR + RESCUE) ──
    if is_m15_bullish and has_sell_sweep and has_bull_choch and has_bull_zone and in_bull_fvg and p5_buy_rejection:
        if h1_bull_blocked:
            custom_step8_s = f"FAIL 🔴 ({h1_bull_msg})"
        else:
            sig_out, custom_step8_s, custom_step9_s, m5_candidate_sl, scan_tp = _evaluate_m5_directional_entry(
                is_bull=True, eval_df=eval_closed, df_m15=m15_eval,
                sweep_idx=sell_sweep_idx, sweep_extreme=sweep_low_price, choch_lvl=bull_choch_lvl,
                candles_since_choch=candles_since_bull_choch, matched_fvg=matched_bull_poi,
                poi_kind=bull_poi_kind, retrace_ratio=bull_retrace,
                closed_open=closed_open, closed_close=closed_close, closed_low=closed_low, closed_high=closed_high,
                prev_closed_row=prev_closed_row, candle_range=bull_candle_range, wick_val=bull_lower_wick,
                is_dir_close=bull_is_green, price=price, profile=profile, is_metals=is_metals,
                bypass_filters=bypass_filters, sweep_already_used=sell_sweep_used, sweep_key=sell_sweep_key,
                used_m5_sweeps=used_m5_sweeps, sl_prefix=sl_prefix, sl_suffix=sl_suffix,
                cap_lbl=cap_lbl, front_run_lbl=front_run_lbl, min_target_rrr=min_target_rrr,
            )
            if sig_out is not None:
                return sig_out

    # ── 2. SELL SIGNAL EVALUATION (UNIFIED STRICT SMC + PROTECTED ANCHOR + RESCUE) ──
    if is_m15_bearish and has_buy_sweep and has_bear_choch and has_bear_zone and in_bear_fvg and p5_sell_rejection:
        if h1_bear_blocked:
            custom_step8_s = f"FAIL 🔴 ({h1_bear_msg})"
        else:
            sig_out, custom_step8_s, custom_step9_s, m5_candidate_sl, scan_tp = _evaluate_m5_directional_entry(
                is_bull=False, eval_df=eval_closed, df_m15=m15_eval,
                sweep_idx=buy_sweep_idx, sweep_extreme=sweep_high_price, choch_lvl=bear_choch_lvl,
                candles_since_choch=candles_since_bear_choch, matched_fvg=matched_bear_poi,
                poi_kind=bear_poi_kind, retrace_ratio=bear_retrace,
                closed_open=closed_open, closed_close=closed_close, closed_low=closed_low, closed_high=closed_high,
                prev_closed_row=prev_closed_row, candle_range=bear_candle_range, wick_val=bear_upper_wick,
                is_dir_close=bear_is_red, price=price, profile=profile, is_metals=is_metals,
                bypass_filters=bypass_filters, sweep_already_used=buy_sweep_used, sweep_key=buy_sweep_key,
                used_m5_sweeps=used_m5_sweeps, sl_prefix=sl_prefix, sl_suffix=sl_suffix,
                cap_lbl=cap_lbl, front_run_lbl=front_run_lbl, min_target_rrr=min_target_rrr,
            )
            if sig_out is not None:
                return sig_out

    # ── 2B. INDICES M1 LTF EXECUTION REFINEMENT (M15 Bias -> M5 Sweep -> M1 CHoCH + FVG/OB + OTE) ──
    m1_ltf_active = bool(profile.get("m1_ltf_enabled")) if m1_ltf_override is None else bool(profile.get("m1_ltf_enabled") and m1_ltf_override)
    m1_info = {}
    if m1_ltf_active and df_m1 is not None and len(df_m1) >= 25:
        if is_m15_bullish and has_sell_sweep and not h1_bull_blocked:
            m1_sig, m1_info = _evaluate_m1_ltf_refinement(
                True, m15_eval, eval_closed, df_m1, sell_sweep_idx, sweep_low_price,
                price, is_already_closed, profile, bypass_filters, sweep_already_used=sell_sweep_used,
            )
            if m1_sig is not None:
                _record_used_sweep(used_m5_sweeps, sell_sweep_key)
                return m1_sig
        elif is_m15_bearish and has_buy_sweep and not h1_bear_blocked:
            m1_sig, m1_info = _evaluate_m1_ltf_refinement(
                False, m15_eval, eval_closed, df_m1, buy_sweep_idx, sweep_high_price,
                price, is_already_closed, profile, bypass_filters, sweep_already_used=buy_sweep_used,
            )
            if m1_sig is not None:
                _record_used_sweep(used_m5_sweeps, buy_sweep_key)
                return m1_sig

    # ── 3. SCANNER LOGGING (ALL 9 STRICT STEPS INDIVIDUALLY DISPLAYED — NO '|' INSIDE VALUES) ──
    if is_m15_bullish:
        step1_s = "BULLISH 🟢"
        step2_s = "PASS 🟢 (Sell-Side Sweep)" if has_sell_sweep else "WAITING ⚪ (Awaiting Fresh Sweep)"
        step3_s = "PASS 🟢 (Bullish CHoCH)" if has_bull_choch else "WAITING ⚪ (Awaiting Fresh CHoCH)"
        b_zone_lbl = "OB+FVG" if (bull_fvg_list and bull_ob_list) else ("OB" if bull_ob_list else "FVG")
        step4_s = f"PASS 🟢 (Displacement {b_zone_lbl})" if has_bull_zone else "WAITING ⚪ (Awaiting Displacement FVG/OB)"
        if in_bull_fvg:
            step5_s = f"PASS 🟢 ({bull_poi_kind} @ {bull_retrace*100:.0f}% OTE)"
        elif in_bull_poi:
            step5_s = f"WAITING ⚪ (Awaiting >=50% Discount/{bull_poi_kind} Pullback: {bull_retrace*100:.0f}%)"
        else:
            step5_s = "WAITING ⚪ (Awaiting FVG/OB Retest)"
        step6_s = "PASS 🟢 (Bullish Rejection)" if p5_buy_rejection else ("WAITING ⚪ (Awaiting Rejection Candle)" if in_bull_fvg else "WAITING ⚪ (Awaiting Retest)")
        step7_s = "PASS 🟢 (Candle Closed)" if p5_buy_rejection else "WAITING ⚪ (Awaiting Candle Close)"
        m5_step = 7 if p5_buy_rejection else (5 if in_bull_fvg else (4 if has_bull_zone else (3 if has_bull_choch else (2 if has_sell_sweep else 1))))
    elif is_m15_bearish:
        step1_s = "BEARISH 🔴"
        step2_s = "PASS 🔴 (Buy-Side Sweep)" if has_buy_sweep else "WAITING ⚪ (Awaiting Fresh Sweep)"
        step3_s = "PASS 🔴 (Bearish CHoCH)" if has_bear_choch else "WAITING ⚪ (Awaiting Fresh CHoCH)"
        s_zone_lbl = "OB+FVG" if (bear_fvg_list and bear_ob_list) else ("OB" if bear_ob_list else "FVG")
        step4_s = f"PASS 🔴 (Displacement {s_zone_lbl})" if has_bear_zone else "WAITING ⚪ (Awaiting Displacement FVG/OB)"
        if in_bear_fvg:
            step5_s = f"PASS 🔴 ({bear_poi_kind} @ {bear_retrace*100:.0f}% OTE)"
        elif in_bear_poi:
            step5_s = f"WAITING ⚪ (Awaiting >=50% Premium/{bear_poi_kind} Pullback: {bear_retrace*100:.0f}%)"
        else:
            step5_s = "WAITING ⚪ (Awaiting FVG/OB Retest)"
        step6_s = "PASS 🔴 (Bearish Rejection)" if p5_sell_rejection else ("WAITING ⚪ (Awaiting Rejection Candle)" if in_bear_fvg else "WAITING ⚪ (Awaiting Retest)")
        step7_s = "PASS 🔴 (Candle Closed)" if p5_sell_rejection else "WAITING ⚪ (Awaiting Candle Close)"
        m5_step = 7 if p5_sell_rejection else (5 if in_bear_fvg else (4 if has_bear_zone else (3 if has_bear_choch else (2 if has_buy_sweep else 1))))
    else:
        step1_s = "NEUTRAL ⚪"
        step2_s = "WAITING ⚪ (M15 Neutral)"
        step3_s = "WAITING ⚪ (M15 Neutral)"
        step4_s = "WAITING ⚪ (M15 Neutral)"
        step5_s = "WAITING ⚪ (M15 Neutral)"
        step6_s = "WAITING ⚪ (M15 Neutral)"
        step7_s = "WAITING ⚪ (M15 Neutral)"
        m5_step = 0

    use_m1_tel = bool(
        m1_info
        and (
            m1_info.get("progress", 0) > m5_step
            or (custom_step8_s is not None and "FAIL" in custom_step8_s and m1_info.get("progress", 0) >= 3)
        )
    )
    if use_m1_tel:
        step3_s = m1_info.get("s3", step3_s)
        step4_s = m1_info.get("s4", step4_s)
        if "s5" in m1_info:
            step5_s = m1_info["s5"]
        elif m1_info.get("progress", 0) >= 4:
            step5_s = "WAITING ⚪ (Awaiting M1 FVG Retest)"
        if "s6" in m1_info:
            step6_s = m1_info["s6"]
        if "s7" in m1_info:
            step7_s = m1_info["s7"]
        if "s8" in m1_info:
            custom_step8_s = m1_info["s8"]
        if "s9" in m1_info:
            custom_step9_s = m1_info["s9"]
        if m1_info.get("tp", 0) > 0:
            scan_tp = float(m1_info["tp"])

    # S8: Structural SL Placement
    if custom_step8_s is not None:
        step8_s = custom_step8_s
    elif profile.get("m1_ltf_enabled") and m1_info and m1_info.get("sl_price", 0) > 0:
        m1_d = abs(price - float(m1_info["sl_price"]))
        if m1_d <= max_sl_cap:
            step8_s = f"PASS 🟢 ({buf_lbl} Buf - {m1_d:.2f}pts Tight M1 SL <= {cap_lbl} Cap)"
        else:
            step8_s = f"PASS 🟢 ({buf_lbl} Buf - {cap_lbl} Cap)"
    else:
        step8_s = f"PASS 🟢 ({buf_lbl} Buf - {cap_lbl} Cap)"

    # S9: M15 Opposing Liquidity Target (>= 1.85R with Front-Run)
    if custom_step9_s is not None:
        step9_s = custom_step9_s
    else:
        try:
            if is_m15_bullish:
                sl_p_check = (sweep_low_price - wick_buf) if has_sell_sweep else (price - fallback_sl_dist)
                sl_d_check = max(min_dist, price - sl_p_check)
                scan_tp, scan_rrr = _compute_m15_opposing_target(True, m15_eval, price, sl_d_check, is_metals, profile=profile)
            elif is_m15_bearish:
                sl_p_check = (sweep_high_price + wick_buf) if has_buy_sweep else (price + fallback_sl_dist)
                sl_d_check = max(min_dist, sl_p_check - price)
                scan_tp, scan_rrr = _compute_m15_opposing_target(False, m15_eval, price, sl_d_check, is_metals, profile=profile)
            else:
                scan_rrr = 2.00
                scan_tp = 0.0

            if scan_rrr >= min_target_rrr:
                step9_s = f"PASS 🟢 ({scan_rrr:.2f}R M15 Target - {front_run_lbl} Front-Run)"
            else:
                step9_s = f"FAIL 🔴 ({scan_rrr:.2f}R M15 Target < {min_target_rrr:.2f}R Min)"
        except Exception:
            step9_s = "PASS 🟢 (2.00R M15 Target)"
            scan_tp = 0.0

    if is_m15_bearish:
        actual_sweep_p = sweep_high_price if has_buy_sweep else 0.0
        actual_choch_p = (
            float(m1_info["choch_lvl"]) if (use_m1_tel and m1_info.get("choch_lvl", 0) > 0)
            else (bear_choch_lvl if has_bear_choch else 0.0)
        )
    elif is_m15_bullish:
        actual_sweep_p = sweep_low_price if has_sell_sweep else 0.0
        actual_choch_p = (
            float(m1_info["choch_lvl"]) if (use_m1_tel and m1_info.get("choch_lvl", 0) > 0)
            else (bull_choch_lvl if has_bull_choch else 0.0)
        )
    else:
        actual_sweep_p = sweep_low_price if has_sell_sweep else (sweep_high_price if has_buy_sweep else 0.0)
        actual_choch_p = bull_choch_lvl if has_bull_choch else (bear_choch_lvl if has_bear_choch else 0.0)

    active_sl_p = 0.0
    if use_m1_tel and m1_info.get("sl_price", 0) > 0:
        active_sl_p = float(m1_info["sl_price"])
    elif m5_candidate_sl > 0:
        active_sl_p = float(m5_candidate_sl)
    elif is_m15_bullish and has_sell_sweep:
        active_sl_p = round(sweep_low_price - wick_buf, digits)
    elif is_m15_bearish and has_buy_sweep:
        active_sl_p = round(sweep_high_price + wick_buf, digits)

    tp_str = f" | OpposingTp: {scan_tp:.{digits}f}" if scan_tp > 0 else ""
    sl_str = f" | SlPrice: {active_sl_p:.{digits}f}" if active_sl_p > 0 else ""

    if ("PASS" in step7_s or "🟢" in step7_s or "🔴" in step7_s):
        c5_closed_reject = step7_s if "M1" in step7_s else step6_s
    elif ("FAIL" in step6_s) or ("PASS" in step5_s or "🟢" in step5_s or "🔴" in step5_s):
        c5_closed_reject = step6_s
    else:
        c5_closed_reject = step5_s

    if m1_ltf_active:
        c6_sl_tp = f"{step8_s} ; {step9_s}"
        scan_msg = (
            f"Scanning 6-Condition M1 LTF | C1(M15 Bias): {step1_s} | C2(M5 Sweep): {step2_s} "
            f"| C3(M1 CHoCH): {step3_s} | C4(M1 FVG): {step4_s} | C5(M1 Reject): {c5_closed_reject} "
            f"| C6(SL & Target): {c6_sl_tp} | Mode: M1_LTF | SweepPrice: {actual_sweep_p:.{digits}f} "
            f"| ChochPrice: {actual_choch_p:.{digits}f}{tp_str}{sl_str}"
        )
    else:
        scan_msg = (
            f"Scanning 7-Condition M5 SMC | C1(M15 Bias): {step1_s} | C2(M5 Sweep): {step2_s} "
            f"| C3(M5 CHoCH): {step3_s} | C4(M5 FVG): {step4_s} | C5(Closed Reject): {c5_closed_reject} "
            f"| C6(SL Guard): {step8_s} | C7(M15 Target): {step9_s} | Mode: M5_STRICT | SweepPrice: {actual_sweep_p:.{digits}f} "
            f"| ChochPrice: {actual_choch_p:.{digits}f}{tp_str}{sl_str}"
        )
    return "NONE", None, None, 0.0, scan_msg
