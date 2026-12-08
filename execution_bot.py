import MetaTrader5 as mt5
import datetime
import json
import logging
import os
import tempfile
import time
from database import log_trade_entry, log_trade_exit, get_connection, utc_now_naive, resolve_active_login, get_account_branding, send_discord_message

logger = logging.getLogger("SMC_Forex_Bot")
MAGIC_NUMBER = 992026           # Unique magic number for Jane Street system trades

_BROKER_UTC_OFFSET_CACHE = {"offset_sec": None, "last_tick_time": None}
_BROKER_OFFSET_FILE = os.path.join(tempfile.gettempdir(), "js_mt5_broker_offset.json")


def _load_persisted_broker_offset_sec():
    try:
        if os.path.exists(_BROKER_OFFSET_FILE):
            with open(_BROKER_OFFSET_FILE, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            off = data.get("offset_sec")
            if off is not None and -43200 <= int(off) <= 50400:
                return int(off)
    except Exception:
        pass
    return None


def _save_persisted_broker_offset_sec(offset_sec: int):
    try:
        with open(_BROKER_OFFSET_FILE, "w", encoding="utf-8") as fh:
            json.dump({"offset_sec": int(offset_sec), "saved_at": time.time()}, fh)
    except Exception:
        pass


def _detect_mt5_broker_offset_sec(symbol=None):
    """Detects MT5 broker server timezone offset in seconds vs UTC, caching live readings."""
    env_off = os.getenv("MT5_SERVER_OFFSET_HOURS")
    if env_off is not None and str(env_off).strip() != "":
        try:
            return int(round(float(env_off) * 3600))
        except Exception:
            pass

    now_utc_ts = time.time()
    candidates = []
    for sym in (symbol, "XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "US30", "BTCUSD"):
        if sym and sym not in candidates:
            candidates.append(sym)

    tick_times = []
    for sym in candidates:
        try:
            tk = mt5.symbol_info_tick(sym)
            if tk and getattr(tk, "time", 0) and float(tk.time) > 1_000_000_000:
                tick_times.append(float(tk.time))
        except Exception:
            pass

    # Fallback: if broker uses symbol suffixes (e.g., XAUUSDm / EURUSD.pro), probe active positions or visible symbols
    if not tick_times:
        try:
            for p in (mt5.positions_get() or ()):
                psym = getattr(p, "symbol", None)
                if psym:
                    tk = mt5.symbol_info_tick(psym)
                    if tk and getattr(tk, "time", 0) and float(tk.time) > 1_000_000_000:
                        tick_times.append(float(tk.time))
            if not tick_times and hasattr(mt5, "symbols_get"):
                for s_info in (mt5.symbols_get() or [])[:30]:
                    if getattr(s_info, "visible", False):
                        tk = mt5.symbol_info_tick(s_info.name)
                        if tk and getattr(tk, "time", 0) and float(tk.time) > 1_000_000_000:
                            tick_times.append(float(tk.time))
                            if len(tick_times) >= 3:
                                break
        except Exception:
            pass

    if tick_times:
        ref_tick_time = max(tick_times)
        diff = ref_tick_time - now_utc_ts
        prev_tick = _BROKER_UTC_OFFSET_CACHE.get("last_tick_time")
        prev_off = _BROKER_UTC_OFFSET_CACHE.get("offset_sec")
        tick_advanced = (prev_tick is not None and ref_tick_time > prev_tick)

        if -43200 <= diff <= 50400 and (tick_advanced or prev_off is None):
            utc_now = datetime.datetime.now(datetime.timezone.utc)
            utc_wd, utc_hr = utc_now.weekday(), utc_now.hour
            # Cover both NY EDT (21:00 UTC) and EST (22:00 UTC) FX weekend rollovers
            is_fx_weekend = (utc_wd == 5) or (utc_wd == 4 and utc_hr >= 21) or (utc_wd == 6 and utc_hr < 22)
            # If the freshest tick is genuinely recent (e.g., weekend crypto or Sunday open), trust it
            tick_is_fresh = abs(diff) <= 50400 and (not is_fx_weekend or tick_advanced or (now_utc_ts - ref_tick_time) < 7200)
            if tick_advanced or tick_is_fresh or not is_fx_weekend:
                est = int(round(diff / 1800.0) * 1800)
                _BROKER_UTC_OFFSET_CACHE["offset_sec"] = est
                _BROKER_UTC_OFFSET_CACHE["last_tick_time"] = ref_tick_time
                _save_persisted_broker_offset_sec(est)
                return est
        elif prev_tick is None or ref_tick_time > prev_tick:
            _BROKER_UTC_OFFSET_CACHE["last_tick_time"] = ref_tick_time

    if _BROKER_UTC_OFFSET_CACHE["offset_sec"] is not None:
        return _BROKER_UTC_OFFSET_CACHE["offset_sec"]
    persisted_off = _load_persisted_broker_offset_sec()
    if persisted_off is not None:
        _BROKER_UTC_OFFSET_CACHE["offset_sec"] = persisted_off
        return persisted_off
    return 0


def mt5_epoch_to_utc_naive(epoch_ts, symbol=None):
    """Converts MT5 broker-server-shifted epoch timestamp into a true naive UTC datetime."""
    if epoch_ts is None or float(epoch_ts) <= 0:
        return utc_now_naive()
    offset_sec = _detect_mt5_broker_offset_sec(symbol)
    utc_epoch = float(epoch_ts) - offset_sec
    return datetime.datetime.fromtimestamp(utc_epoch, datetime.timezone.utc).replace(tzinfo=None)

def is_retcode_success(res):
    """Returns True if MT5 order_send result (or raw int retcode) represents a successful fill."""
    if res is None:
        return False
    if isinstance(res, int):
        return res in [mt5.TRADE_RETCODE_DONE, 10009]
    retcode = getattr(res, 'retcode', None)
    comment = str(getattr(res, 'comment', '') or '').lower()
    if retcode in [mt5.TRADE_RETCODE_DONE, 10009]:
        return True
    if retcode is None and comment in ["done", "request executed", "order executed"]:
        return True
    return False

def estimate_sl_loss_usd(symbol, order_type, volume, entry_price, sl_price, info=None):
    """
    Returns conservative worst-case USD loss if position (volume) hits sl_price from entry_price.
    Checks MT5 order_calc_profit alongside trade_tick_value / trade_tick_value_loss.
    """
    try:
        vol = float(volume or 0.0)
        ep = float(entry_price or 0.0)
        sp = float(sl_price or 0.0)
        if vol <= 0 or ep <= 0 or sp <= 0:
            return 0.0
        dist = abs(ep - sp)
        if dist <= 0:
            return 0.0

        sym_u = str(symbol or "").upper()
        info_obj = info or (mt5.symbol_info(symbol) if mt5 else None)
        losses = []

        if info_obj is not None:
            t_sz = float(getattr(info_obj, "trade_tick_size", 0.0) or 0.0)
            t_val = max(
                float(getattr(info_obj, "trade_tick_value", 0.0) or 0.0),
                float(getattr(info_obj, "trade_tick_value_loss", 0.0) or 0.0),
            )
            if t_sz > 0 and t_val > 0:
                losses.append(vol * dist * (t_val / t_sz))
            elif "XAU" in sym_u or "GOLD" in sym_u:
                losses.append(vol * dist * 100.0)
            elif "XAG" in sym_u or "SILVER" in sym_u:
                losses.append(vol * dist * 5000.0)

        if hasattr(mt5, "order_calc_profit"):
            try:
                calc_pnl = mt5.order_calc_profit(order_type, symbol, vol, ep, sp)
                if calc_pnl is not None and float(calc_pnl) < 0:
                    losses.append(abs(float(calc_pnl)))
            except Exception:
                pass

        if not losses:
            is_idx = any(k in sym_u for k in ("US30", "DJ30", "WS30", "DOW", "NAS100", "USTEC", "US100", "NDX", "US500", "SPX", "GER40", "GER30", "DAX", "DE40", "DE30"))
            return None if is_idx else 0.0
        return max(losses)
    except Exception:
        return None


def send_order(symbol, order_type, price, volume, sl, tp, comment, max_risk_usd=None):
    """Submits order to MT5. Enforces optional max_risk_usd cap on fresh tick & retcode 10014 retries."""
    # Ensure symbol is active and selected in MT5 Market Watch
    mt5.symbol_select(symbol, True)
    
    # Always refresh live market tick price to prevent 10021 (No prices / Off quotes)
    tick = mt5.symbol_info_tick(symbol)
    if tick:
        live_p = tick.ask if order_type == mt5.ORDER_TYPE_BUY else tick.bid
        if live_p > 0:
            price = live_p
            
    # Dynamically detect broker's exact supported filling mode and tick precision for this symbol
    info = mt5.symbol_info(symbol)
    digits = int(info.digits) if (info and getattr(info, "digits", None) is not None) else None
    if digits is not None:
        price = round(float(price), digits)
        if sl and float(sl) > 0:
            sl = round(float(sl), digits)
        if tp and float(tp) > 0:
            tp = round(float(tp), digits)
    filling_modes = []
    if info and hasattr(info, "filling_mode"):
        fm = info.filling_mode
        # Bitmask check: Bit 0 (1)=FOK, Bit 1 (2)=IOC, Bit 2 (4)=RETURN
        if fm & 1:
            filling_modes.append(mt5.ORDER_FILLING_FOK)
        if fm & 2:
            filling_modes.append(mt5.ORDER_FILLING_IOC)
        if fm & 4:
            filling_modes.append(mt5.ORDER_FILLING_RETURN)
            
    if not filling_modes:
        filling_modes = [mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_RETURN]

    request = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": symbol,
        "volume": volume,
        "type": order_type,
        "price": price,
        "sl": sl,
        "tp": tp,
        "deviation": 20,
        "magic": MAGIC_NUMBER,
        "comment": comment,
        "type_time": mt5.ORDER_TIME_GTC,
    }
    
    result = None
    for mode in filling_modes:
        # Re-fetch ultra-fresh tick price before sending to eliminate retcode 10021 (No prices)
        tick = mt5.symbol_info_tick(symbol)
        if tick:
            fresh_p = tick.ask if order_type == mt5.ORDER_TYPE_BUY else tick.bid
            if fresh_p > 0:
                request["price"] = round(float(fresh_p), digits) if digits is not None else fresh_p

        if max_risk_usd is not None and float(max_risk_usd) > 0 and sl and float(sl) > 0:
            chk_p = float(request["price"])
            chk_sl = float(sl)
            if (order_type == mt5.ORDER_TYPE_BUY and chk_sl >= chk_p) or (order_type == mt5.ORDER_TYPE_SELL and chk_sl <= chk_p):
                logger.error(f"🛑 [MAX RISK GUARD] Aborted {symbol}: SL {chk_sl} already crossed live entry {chk_p} before send.")
                return None
            curr_vol = float(request["volume"])
            vol_step = float(getattr(info, "volume_step", 0.01) or 0.01) if info else 0.01
            vol_min = float(getattr(info, "volume_min", 0.01) or 0.01) if info else 0.01
            step_s = f"{vol_step:.8f}".rstrip("0")
            step_dec = len(step_s.split(".")[1]) if "." in step_s else 0
            while curr_vol >= vol_min:
                est_loss = estimate_sl_loss_usd(symbol, order_type, curr_vol, chk_p, chk_sl, info=info)
                if est_loss is None:
                    logger.error(f"🛑 [MAX RISK GUARD] Aborted {symbol}: broker returned no tick_value or order_calc_profit.")
                    return None
                if est_loss <= float(max_risk_usd) + 1e-6:
                    break
                next_vol = round(curr_vol - vol_step, step_dec)
                if next_vol >= curr_vol:
                    break
                curr_vol = next_vol
            final_loss = estimate_sl_loss_usd(symbol, order_type, curr_vol, chk_p, chk_sl, info=info)
            if curr_vol < vol_min or final_loss is None or final_loss > float(max_risk_usd) + 1e-6:
                logger.error(f"🛑 [MAX RISK GUARD] Aborted {symbol}: even min_vol={vol_min} risks > ${float(max_risk_usd):.2f} at entry {chk_p}, SL {chk_sl}.")
                return None
            request["volume"] = curr_vol

        request["type_filling"] = mode
        result = mt5.order_send(request)
        
        if result is None:
            logger.error(f"MT5 order_send returned None for mode {mode}. Error: {mt5.last_error()}")
            continue
            
        if is_retcode_success(result):
            logger.info(f"Order filled successfully using mode {mode} (retcode={result.retcode}, comment='{result.comment}')")
            return result
            
        # Check if volume is invalid; NEVER bump up to volume_min if it violates max_risk_usd
        if result.retcode == 10014:
            info = mt5.symbol_info(symbol)
            if info:
                corrected_vol = float(info.volume_min)
                if max_risk_usd is not None and float(max_risk_usd) > 0 and sl and float(sl) > 0:
                    min_loss = estimate_sl_loss_usd(symbol, order_type, corrected_vol, request["price"], sl, info=info)
                    if min_loss is None or min_loss > float(max_risk_usd) + 1e-6:
                        logger.error(f"🛑 [MAX RISK GUARD] Aborted retcode 10014 retry for {symbol}: broker volume_min={corrected_vol} risks {min_loss} > ${float(max_risk_usd):.2f} cap!")
                        return None
                logger.warning(f"[VOLUME HEAL] Retrying order for {symbol} with broker min volume: {corrected_vol}")
                request["volume"] = corrected_vol
                res_retry = mt5.order_send(request)
                if is_retcode_success(res_retry):
                    logger.info(f"Order filled successfully after volume auto-correction.")
                    return res_retry
            logger.error(f"Order rejected due to invalid volume: {result.comment}")
            return None
            
        # Reject cleanly if stops are invalid instead of ever submitting a naked sl=0.0 order
        if result.retcode == 10016:
            logger.error(f"[SAFETY] Order rejected for {symbol} due to invalid broker stops level ({result.comment}); refusing to retry with sl=0.0.")
            return None

        # Check if error is due to insufficient margin (10019 "No money")
        comment_str = result.comment or ""
        if result.retcode == 10019 or "No money" in comment_str or "not enough money" in comment_str.lower():
            info = mt5.symbol_info(symbol)
            acc = mt5.account_info()
            min_vol = info.volume_min if info else 0.01
            step_vol = info.volume_step if info else 0.01
            free_m = acc.margin_free if acc else 0.0
            req_m = mt5.order_calc_margin(request["action"], symbol, request["volume"], price) or 1.0
            if req_m > 0 and free_m > 0:
                # 2-part split ("JS_TP") uses 39% per leg (78% combined); single/netting uses max 78% under Blue Guardian's 80% margin cap
                margin_fraction = 0.39 if "JS_TP" in str(comment) else 0.78
                scaled_vol = request["volume"] * (free_m * margin_fraction / req_m)
                scaled_vol = max(min_vol, round(scaled_vol / step_vol) * step_vol)
                scaled_vol = round(scaled_vol, 2)
                if scaled_vol < request["volume"]:
                    logger.warning(f"[MARGIN HEAL] Insufficient margin ({result.comment}). Auto-scaling volume {request['volume']} -> {scaled_vol}")
                    request["volume"] = scaled_vol
                    res_retry = mt5.order_send(request)
                    if is_retcode_success(res_retry):
                        logger.info(f"Order filled successfully after margin auto-scaling.")
                        return res_retry
            logger.error(f"Order rejected due to insufficient margin: {result.comment}")
            return None

        # Check if the error is due to disabled auto-trading on client or server
        if "AutoTrading disabled" in comment_str or result.retcode in [10022, 10026, 10027, 10034]:
            logger.error(f"⚠️ [ALGO TRADING DISABLED] Order rejected (retcode={result.retcode}): Enable 'Algo Trading' button in MT5 top toolbar! Details: {result.comment}")
            return None
            
        logger.warning(f"Order mode {mode} failed (retcode={result.retcode}): {result.comment}. Trying next filling mode...")
        
    if result:
        logger.error(f"Order failed after trying all filling modes: retcode={result.retcode} ({result.comment})")
    return None


def execute_three_part_trade(symbol, is_long, entry_price, sl_price, total_lots, tp1, tp2, tp3, signal_id=None):
    """
    Executes a trade split into three parts (TP1, TP2, TP3) for scaling out.
    Also logs the trade entry to the PostgreSQL database.
    Returns (success_boolean, total_filled_lots).
    """
    order_type = mt5.ORDER_TYPE_BUY if is_long else mt5.ORDER_TYPE_SELL
    part_lots = round(total_lots / 3.0, 2)
    
    # Ensure lot size satisfies broker minimums and volume step (e.g. 1.0 share step for Stock CFDs)
    from risk_safeguards import round_volume
    part_lots = round_volume(symbol, part_lots)

    logger.info(f"Executing 3-part quantitative trade | Total Lots: {total_lots} | Part Lots: {part_lots}")
    logger.info(f"Entry: {entry_price:.5f} | SL: {sl_price:.5f}")
    logger.info(f"TP1: {tp1:.5f} | TP2: {tp2:.5f} | TP3: {tp3:.5f}")

    parts = [("TP1", tp1), ("TP2", tp2), ("TP3", tp3)]
    success = False
    total_filled_lots = 0.0

    for part_name, tp_val in parts:
        # Pass the actual tp_val so the MT5 broker server executes the target exit reliably!
        res = send_order(symbol, order_type, entry_price, part_lots, sl_price, tp_val, f"JS_{part_name}")
        if is_retcode_success(res):
            ticket = res.order
            filled_lots = getattr(res, 'volume', part_lots)
            if filled_lots <= 0:
                filled_lots = part_lots
            filled_lots = round_volume(symbol, filled_lots)
            total_filled_lots += filled_lots

            if filled_lots < part_lots:
                logger.warning(f"[MARGIN AUTO-RESCALE] {part_name} volume was auto-scaled from {part_lots} to {filled_lots}. Adjusting subsequent TP parts to {filled_lots} lots.")
                part_lots = filled_lots

            log_trade_entry(
                ticket=ticket,
                symbol=symbol,
                order_type="BUY" if is_long else "SELL",
                lots=filled_lots,
                entry_price=entry_price,
                entry_time=utc_now_naive(),
                comment=f"JaneStreet {part_name}",
                signal_id=signal_id
            )
            logger.info(f"🟢 [ENTRY SUCCESS] Ticket #{ticket} | Symbol: {symbol} | Type: {'BUY' if is_long else 'SELL'} | {part_name} Volume: {filled_lots} Lots | Target TP: {tp_val:.5f} | SL: {sl_price:.5f}")
            success = True
        else:
            err_msg = res.comment if res else "No response"
            logger.error(f"❌ [ENTRY FAILED] {part_name} Order Execution Error: {err_msg}")

            
    return success, total_filled_lots

def execute_three_part_hedge_trade(symbol, is_long, entry_price, total_lots, sl_price=0.0, tp_price=0.0, signal_id=None):
    """
    Executes Leg B hedge split into 3 matching hedge orders (JS_HEDGE_TP1, JS_HEDGE_TP2, JS_HEDGE_TP3)
    for 1:1 order mapping architecture with Hard Broker Stop Loss protection on MT5.
    """
    order_type = mt5.ORDER_TYPE_BUY if is_long else mt5.ORDER_TYPE_SELL
    part_lots = round(total_lots / 3.0, 2)
    from risk_safeguards import round_volume
    part_lots = round_volume(symbol, part_lots)
    
    parts = ["TP1", "TP2", "TP3"]
    success = False
    total_filled_lots = 0.0

    for part_name in parts:
        res = send_order(symbol, order_type, entry_price, part_lots, sl_price, tp_price, f"JS_HEDGE_{part_name}")
        if is_retcode_success(res):
            ticket = res.order
            filled_lots = getattr(res, 'volume', part_lots)
            if filled_lots <= 0:
                filled_lots = part_lots
            filled_lots = round_volume(symbol, filled_lots)
            total_filled_lots += filled_lots

            log_trade_entry(
                ticket=ticket,
                symbol=symbol,
                order_type="BUY" if is_long else "SELL",
                lots=filled_lots,
                entry_price=entry_price,
                entry_time=utc_now_naive(),
                comment=f"JaneStreet HEDGE_{part_name}",
                signal_id=signal_id
            )
            logger.info(f"🟢 [HEDGE ENTRY SUCCESS] Ticket #{ticket} | Symbol: {symbol} | Type: {'BUY' if is_long else 'SELL'} | HEDGE_{part_name} Volume: {filled_lots} Lots")
            success = True
        else:
            err_msg = res.comment if res else "No response"
            logger.error(f"❌ [HEDGE ENTRY FAILED] HEDGE_{part_name} Order Execution Error: {err_msg}")

    return success, total_filled_lots

def close_all_positions(symbol, comment_filter="JS_"):
    """Closes all active positions matching the magic number and symbol."""
    if symbol == "ALL" or not symbol:
        positions = mt5.positions_get()
    else:
        positions = mt5.positions_get(symbol=symbol)
        if not positions:
            from data_ingestion import resolve_broker_symbol
            resolved = resolve_broker_symbol(symbol)
            if resolved != symbol:
                positions = mt5.positions_get(symbol=resolved)
        if not positions:
            all_pos = mt5.positions_get()
            if all_pos:
                base_sym = symbol.split('.')[0].upper()
                positions = [p for p in all_pos if p.symbol.split('.')[0].upper() == base_sym]
        
    if not positions:
        return
        
    filling_modes = [
        mt5.ORDER_FILLING_FOK,
        mt5.ORDER_FILLING_IOC,
        mt5.ORDER_FILLING_RETURN
    ]

    for pos in positions:
        if pos.magic == MAGIC_NUMBER and comment_filter in pos.comment:
            order_type = mt5.ORDER_TYPE_SELL if pos.type == mt5.ORDER_TYPE_BUY else mt5.ORDER_TYPE_BUY
            
            # Fetch latest price for the specific symbol
            tick = mt5.symbol_info_tick(pos.symbol)
            if tick is None:
                continue
            price = tick.bid if pos.type == mt5.ORDER_TYPE_BUY else tick.ask
            
            request = {
                "action": mt5.TRADE_ACTION_DEAL,
                "symbol": pos.symbol,
                "volume": pos.volume,
                "type": order_type,
                "position": pos.ticket,
                "price": price,
                "deviation": 10,
                "magic": MAGIC_NUMBER,
                "comment": "JS Drawdown Emergency Exit",
                "type_time": mt5.ORDER_TIME_GTC,
            }
            
            closed_ok = False
            for mode in filling_modes:
                request["type_filling"] = mode
                res = mt5.order_send(request)
                if res and res.retcode == mt5.TRADE_RETCODE_DONE:
                    logger.info(f"Emergency closed position ticket: {pos.ticket} using mode {mode}")
                    check_closed_trades(pos.symbol)
                    closed_ok = True
                    break
            if not closed_ok:
                err_msg = res.comment if res else "No response"
                logger.error(f"Failed to close position ticket {pos.ticket}: {err_msg}")

def _sync_open_sl_to_db(ticket, new_sl):
    """Immediately updates SL for an OPEN ticket in PostgreSQL so dashboard/chart reflect Breakeven."""
    conn = None
    try:
        conn = get_connection()
        cur = conn.cursor()
        cur.execute("UPDATE trades SET sl = %s WHERE ticket = %s AND status = 'OPEN'", (float(new_sl), int(ticket)))
        conn.commit()
        cur.close()
    except Exception as e:
        logger.debug(f"Could not sync updated SL to DB for ticket {ticket}: {e}")
    finally:
        if conn:
            conn.close()


def modify_position_sl(ticket, symbol, new_sl):
    """
    Modifies the Stop Loss of an active MT5 position to new_sl (e.g. Breakeven / Entry +/- fee buffer).
    Enforces broker digits rounding, stops-level safety, and strictly forward SL ratcheting.
    """
    try:
        mt5.symbol_select(symbol, True)
        positions = mt5.positions_get(ticket=ticket)
        if not positions:
            all_pos = mt5.positions_get(symbol=symbol)
            if all_pos:
                positions = [p for p in all_pos if p.ticket == ticket]
        if not positions:
            logger.warning(f"Could not find position ticket {ticket} ({symbol}) to modify SL.")
            return False

        pos = positions[0]
        info = mt5.symbol_info(symbol)
        tick = mt5.symbol_info_tick(symbol)
        is_metals = any(m in symbol.upper() for m in ("XAU", "GOLD", "XAG", "SILVER"))
        digits = int(info.digits) if (info and getattr(info, "digits", None) is not None) else (2 if is_metals else 5)
        point = float(info.point) if (info and getattr(info, "point", 0.0)) else (10 ** -digits)
        stops_level = float(getattr(info, "trade_stops_level", 0) or 0) if info else 0.0
        min_stop_dist = stops_level * point + point

        rounded_sl = round(float(new_sl), digits)
        curr_sl = float(getattr(pos, "sl", 0.0) or 0.0)
        tp_val = round(float(pos.tp), digits) if (getattr(pos, "tp", 0.0) or 0.0) > 0 else 0.0
        pos_type = int(getattr(pos, "type", 0))

        eps = point * 0.5
        tick_bid = float(getattr(tick, "bid", 0.0) or 0.0) if tick else 0.0
        tick_ask = float(getattr(tick, "ask", 0.0) or 0.0) if tick else 0.0
        entry_open = float(getattr(pos, "price_open", 0.0) or 0.0)
        if pos_type == mt5.ORDER_TYPE_BUY:
            if tick_bid > 0 and rounded_sl > tick_bid - min_stop_dist:
                # If price is just above entry + stops_level, clamp safely instead of skipping BE lock
                clamped = round(tick_bid - min_stop_dist, digits)
                if entry_open > 0 and clamped >= entry_open:
                    rounded_sl = clamped
                else:
                    return False
            if curr_sl > 0.0 and rounded_sl <= curr_sl + eps:
                return False
        else:
            if tick_ask > 0 and rounded_sl < tick_ask + min_stop_dist:
                clamped = round(tick_ask + min_stop_dist, digits)
                if entry_open > 0 and clamped <= entry_open:
                    rounded_sl = clamped
                else:
                    return False
            if curr_sl > 0.0 and rounded_sl >= curr_sl - eps:
                return False

        request = {
            "action": mt5.TRADE_ACTION_SLTP,
            "position": ticket,
            "symbol": symbol,
            "sl": rounded_sl,
            "tp": tp_val,
            "magic": MAGIC_NUMBER,
        }
        res = mt5.order_send(request)
        if is_retcode_success(res):
            logger.info(f"🛡️ [BREAKEVEN SL ACTIVATED] Moved Stop Loss for ticket {ticket} ({symbol}) to {rounded_sl:.{digits}f}")
            _sync_open_sl_to_db(ticket, rounded_sl)
            return True
        else:
            err_c = res.comment if res else mt5.last_error()
            logger.error(f"Failed to modify SL for ticket {ticket}: {err_c}")
            return False
    except Exception as e:
        logger.error(f"Error modifying SL for ticket {ticket}: {e}")
        return False


_SPLIT_ROLE_BY_TICKET = {}
_NETTING_TP1_TARGETS = {}
_HYDRATED_NETTING_TICKETS = set()


def register_split_tickets(tp1_ticket=None, tp2_ticket=None):
    """Remember TP1/TP2 ticket roles so BE triggers reliably even if the broker strips comments."""
    global _SPLIT_ROLE_BY_TICKET
    if len(_SPLIT_ROLE_BY_TICKET) > 200:
        _SPLIT_ROLE_BY_TICKET = dict(list(_SPLIT_ROLE_BY_TICKET.items())[-100:])
    if tp1_ticket:
        _SPLIT_ROLE_BY_TICKET[int(tp1_ticket)] = "TP1"
    if tp2_ticket:
        _SPLIT_ROLE_BY_TICKET[int(tp2_ticket)] = "TP2"


def promote_ticket_to_single(ticket):
    """Demotes a split TP1 ticket to SINGLE role if Leg 2 failed/skipped so BE protection still guards it."""
    if ticket:
        _SPLIT_ROLE_BY_TICKET[int(ticket)] = "SINGLE"


def register_netting_tp1_target(ticket, symbol, tp1_price, tp1_lots, is_long, entry_price):
    """Tracks a synthetic TP1 partial-close target for Netting MT5 accounts (1 MT5 position == 1 DB row)."""
    global _NETTING_TP1_TARGETS
    if not ticket or float(tp1_price or 0.0) <= 0 or float(tp1_lots or 0.0) <= 0:
        return
    if len(_NETTING_TP1_TARGETS) > 100:
        _NETTING_TP1_TARGETS = dict(list(_NETTING_TP1_TARGETS.items())[-50:])
    _NETTING_TP1_TARGETS[int(ticket)] = {
        "symbol": str(symbol),
        "tp1_price": float(tp1_price),
        "tp1_lots": float(tp1_lots),
        "is_long": bool(is_long),
        "entry_price": float(entry_price),
        "completed": False,
    }


def hydrate_netting_tp1_targets_from_db(active_positions, login_id=None):
    """Rebuilds _NETTING_TP1_TARGETS from Postgres after bot restarts for open netting/single trades."""
    global _HYDRATED_NETTING_TICKETS
    if not active_positions:
        return 0
    unseen = []
    for pos in active_positions:
        tid = int(getattr(pos, "ticket", 0) or 0)
        if tid > 0 and tid not in _NETTING_TP1_TARGETS and tid not in _HYDRATED_NETTING_TICKETS:
            unseen.append((tid, pos))
    if not unseen:
        return 0

    if len(_HYDRATED_NETTING_TICKETS) > 200:
        _HYDRATED_NETTING_TICKETS = set(list(_HYDRATED_NETTING_TICKETS)[-100:])

    added = 0
    login_val = resolve_active_login(login_id)
    acc_info = mt5.account_info() if mt5 else None
    hedging_mode = getattr(mt5, "ACCOUNT_MARGIN_MODE_RETAIL_HEDGING", 2)
    is_hedging_acc = bool(acc_info and getattr(acc_info, "margin_mode", hedging_mode) == hedging_mode)

    conn = None
    try:
        conn = get_connection()
        cur = conn.cursor()
        for tid, pos in unseen:
            _HYDRATED_NETTING_TICKETS.add(tid)
            if login_val > 0:
                cur.execute(
                    """
                    SELECT t.symbol, t.order_type, t.entry_price, t.comment, s.tp1
                    FROM trades t
                    LEFT JOIN signals s ON t.signal_id = s.id
                    WHERE t.ticket = %s AND t.mt5_login = %s AND t.status = 'OPEN'
                    LIMIT 1
                    """,
                    (tid, login_val),
                )
            else:
                cur.execute(
                    """
                    SELECT t.symbol, t.order_type, t.entry_price, t.comment, s.tp1
                    FROM trades t
                    LEFT JOIN signals s ON t.signal_id = s.id
                    WHERE t.ticket = %s AND t.status = 'OPEN'
                    LIMIT 1
                    """,
                    (tid,),
                )
            row = cur.fetchone()
            if not row:
                continue
            db_sym, db_side, db_ep, db_cmt, sig_tp1 = row
            cmt_u = str(db_cmt or "").upper()
            # Skip positions whose TP1 was already booked (JS_TP2_NETTING / JS_TP2) or non-netting fallback
            if "TP2" in cmt_u:
                _SPLIT_ROLE_BY_TICKET[tid] = "TP2"
                continue
            if "TP1" in cmt_u:
                _SPLIT_ROLE_BY_TICKET[tid] = "TP1"
                continue
            if cmt_u not in ("JS_SMC_NETTED", "JS_SMC_STRUCTURE"):
                continue
            if sig_tp1 is None or float(sig_tp1) <= 0:
                continue

            sym = str(getattr(pos, "symbol", db_sym) or db_sym)
            pos_vol = float(getattr(pos, "volume", 0.0) or 0.0)
            entry_px = float(getattr(pos, "price_open", 0.0) or db_ep or 0.0)
            is_long = (str(db_side or "").upper() == "BUY") or (getattr(pos, "type", 0) == 0)
            tp1_f = float(sig_tp1)
            if entry_px <= 0 or ((is_long and tp1_f <= entry_px) or ((not is_long) and tp1_f >= entry_px)):
                continue

            info = mt5.symbol_info(sym) if mt5 else None
            min_vol = float(getattr(info, "volume_min", 0.01) or 0.01) if info else 0.01
            vol_step = float(getattr(info, "volume_step", 0.01) or 0.01) if info else 0.01
            tp1_lots = max(min_vol, round(round((pos_vol * 0.5) / vol_step) * vol_step, 2))
            if pos_vol - tp1_lots < min_vol - 1e-9:
                continue

            register_netting_tp1_target(tid, sym, tp1_f, tp1_lots, is_long, entry_px)
            added += 1
            logger.info(f"🔄 [NETTING HYDRATE] Restored TP1 partial target for #{tid} ({sym}) @ {tp1_f:.5f} ({tp1_lots:.2f}/{pos_vol:.2f} lots)")
        cur.close()
        conn.close()
    except Exception as e_hy:
        logger.debug(f"Netting TP1 DB hydration skipped: {e_hy}")
        try:
            if conn:
                conn.close()
        except Exception:
            pass
    return added


def _get_ticket_role(pos) -> str:
    """Resolve position role ('TP1', 'TP2', or 'SINGLE') via MT5 comment, memory registry, or DB."""
    cmt = str(getattr(pos, "comment", "") or "").upper()
    if "TP1" in cmt:
        return "TP1"
    if "TP2" in cmt:
        return "TP2"
    ticket_raw = getattr(pos, "ticket", None)
    if ticket_raw is None:
        return "SINGLE"
    tid = int(ticket_raw)
    if tid in _SPLIT_ROLE_BY_TICKET:
        return _SPLIT_ROLE_BY_TICKET[tid]
    try:
        login_val = resolve_active_login()
        conn = get_connection()
        cur = conn.cursor()
        if login_val > 0:
            cur.execute("SELECT comment FROM trades WHERE ticket = %s AND mt5_login = %s LIMIT 1", (tid, login_val))
        else:
            cur.execute("SELECT comment FROM trades WHERE ticket = %s LIMIT 1", (tid,))
        row = cur.fetchone()
        cur.close()
        conn.close()
        if row and row[0]:
            db_c = str(row[0]).upper()
            role = "TP1" if "TP1" in db_c else ("TP2" if "TP2" in db_c else "SINGLE")
            _SPLIT_ROLE_BY_TICKET[tid] = role
            return role
    except Exception:
        pass
    return "SINGLE"


def manage_netting_tp1_partial_and_be(active_positions, modify_fn=None, login_id=None):
    """
    On Netting accounts (1 combined MT5 position), automatically closes 50% at TP1 price,
    updates remaining volume in DB, promotes ticket role to TP2, and moves SL to Breakeven.
    """
    if not active_positions:
        return False
    hydrate_netting_tp1_targets_from_db(active_positions, login_id=login_id)
    if not _NETTING_TP1_TARGETS:
        return False

    any_partial = False
    active_by_ticket = {int(getattr(p, "ticket", 0) or 0): p for p in active_positions}
    login_val = resolve_active_login(login_id)
    _, _, _, acct_banner = get_account_branding(login_val)

    for tid, target in list(_NETTING_TP1_TARGETS.items()):
        pos = active_by_ticket.get(tid)
        if pos is None:
            _NETTING_TP1_TARGETS.pop(tid, None)
            continue
        if target.get("completed"):
            continue

        sym = str(getattr(pos, "symbol", target["symbol"]))
        tick = mt5.symbol_info_tick(sym) if mt5 else None
        if tick is None:
            continue

        curr_p = float(tick.bid if target["is_long"] else tick.ask)
        tp1_p = float(target["tp1_price"])
        hit_tp1 = (curr_p >= tp1_p) if target["is_long"] else (curr_p <= tp1_p)
        if not hit_tp1:
            continue

        info = mt5.symbol_info(sym) if mt5 else None
        min_vol = float(getattr(info, "volume_min", 0.01) or 0.01) if info else 0.01
        pos_vol = float(getattr(pos, "volume", 0.0) or 0.0)
        partial_vol = min(float(target["tp1_lots"]), round(pos_vol - min_vol, 2))
        if partial_vol < min_vol or pos_vol <= min_vol:
            target["completed"] = True
            _SPLIT_ROLE_BY_TICKET[tid] = "TP2"
            continue

        closed_ok = close_position_by_ticket(sym, tid, partial_vol, check_closed=False)
        if closed_ok:
            target["completed"] = True
            _SPLIT_ROLE_BY_TICKET[tid] = "TP2"
            any_partial = True
            rem_vol = max(min_vol, round(pos_vol - partial_vol, 2))
            try:
                conn = get_connection()
                cur = conn.cursor()
                if login_val > 0:
                    cur.execute("UPDATE trades SET lots = %s, comment = 'JS_TP2_NETTING' WHERE ticket = %s AND mt5_login = %s", (rem_vol, tid, login_val))
                else:
                    cur.execute("UPDATE trades SET lots = %s, comment = 'JS_TP2_NETTING' WHERE ticket = %s", (rem_vol, tid))
                conn.commit()
                cur.close()
                conn.close()
            except Exception as e_db:
                logger.warning(f"Failed updating netting partial volume in DB for #{tid}: {e_db}")

            logger.info(f"💰 [NETTING TP1 PARTIAL CLOSED] {acct_banner} Ticket #{tid} ({sym}) | Closed {partial_vol:.2f} lots @ {curr_p:.5f} | Remaining: {rem_vol:.2f} lots -> Promoting SL to Breakeven")
            try:
                send_discord_message(
                    f"{acct_banner}\n"
                    f"💰 **[ TP1 PARTIAL BOOKED — 50% SECURED ]**\n"
                    f"📊 **ASSET:** `{sym}` | **Ticket:** `#{tid}`\n"
                    f"📦 **BOOKED:** `{partial_vol:.2f} Lots` @ `{curr_p:.5f}` | **Runner:** `{rem_vol:.2f} Lots` (SL Moving to BE 🛡️)",
                    login_id=login_val,
                )
            except Exception:
                pass

    if any_partial:
        refreshed = mt5.positions_get() if mt5 else active_positions
        apply_pure_breakeven_guard(refreshed or active_positions, modify_fn=modify_fn, login_id=login_val)

    return any_partial


def apply_pure_breakeven_guard(active_positions, floating_profit=0.0, peak_floating_profit=0.0, modify_fn=None, login_id=None):
    """
    Post-TP1 & High-R Pure Risk-Free Breakeven Protection (NO Trailing Stop, NO Stagnation Guard):
    1. While JS_TP1 is still open on the same symbol, neither leg moves SL prematurely (TP1 hits cleanly).
    2. The moment JS_TP1 closes in profit (no longer in active_positions), JS_TP2 runner SL moves IMMEDIATELY
       to Entry +/- fee buffer cleanly (handling broker comment stripping & stops_level clamping).
    3. Unsplit SINGLE fallback trades shift SL proportionally at >= 1.4R+ ($72 on 10K / $180 on 25K).
    Returns True if any position currently sits risk-free at/past Breakeven SL.
    """
    if not active_positions:
        return False

    import risk_safeguards
    is_be_enabled = getattr(risk_safeguards, "BREAKEVEN_GUARD_ENABLED", True)
    risk_prof = risk_safeguards.get_account_risk_profile(login_id)
    be_trigger_usd = float(risk_prof["be_trigger_usd"])
    acct_scale = float(risk_prof["scale"])
    acct_banner = risk_prof["banner"]
    acct_login = risk_prof["login"]
    gold_buf = float(getattr(risk_safeguards, "BREAKEVEN_GOLD_BUFFER", 0.25))
    fx_buf = float(getattr(risk_safeguards, "BREAKEVEN_FX_BUFFER", 0.00020))
    is_stag_enabled = bool(getattr(risk_safeguards, "STAGNATION_GUARD_ENABLED", False))
    stag_mins = float(getattr(risk_safeguards, "STAGNATION_BE_MINUTES", 0.0))

    sl_modifier = modify_fn or modify_position_sl
    now_utc = utc_now_naive()
    any_be_active = False

    roles_by_idx = [_get_ticket_role(pos) for pos in active_positions]
    open_tp1_syms = {
        str(getattr(pos, "symbol", "")).split('.')[0].upper()
        for pos, role in zip(active_positions, roles_by_idx)
        if role == "TP1"
    }

    for p, pos_role in zip(active_positions, roles_by_idx):
        sym = str(getattr(p, "symbol", ""))
        sym_up = sym.upper()
        base_sym = sym_up.split('.')[0]
        if any(c in sym_up for c in ("BTC", "ETH", "SOL", "BNB", "XRP", "USDT")):
            continue

        entry_p = float(getattr(p, "price_open", 0.0) or 0.0)
        if entry_p <= 0.0:
            continue

        is_gold = any(m in sym_up for m in ("XAU", "GOLD"))
        is_silver = any(m in sym_up for m in ("XAG", "SILVER"))
        is_metals = is_gold or is_silver
        is_indices = any(idx in sym_up for idx in (
            "US30", "DJ30", "WS30", "DOW", "USIND30", "USA30", "WALLST30",
            "NAS100", "USTEC", "US100", "NDX", "NQ100", "NASDAQ", "USA100", "TECH100",
            "GER40", "GER30", "DAX", "DE40", "DE30", "US500", "SPX", "UK100",
        ))
        is_jpy = "JPY" in sym_up
        info = mt5.symbol_info(sym) if mt5 else None
        digits = int(info.digits) if (info and getattr(info, "digits", None) is not None) else (3 if is_silver else (2 if (is_gold or is_indices) else (3 if is_jpy else 5)))
        if is_gold:
            be_buf = gold_buf
            tol = 0.01
        elif is_silver:
            be_buf = 0.02
            tol = 0.002
        elif is_indices:
            if any(k in sym_up for k in ("US500", "SPX")):
                be_buf = 0.50
            elif any(k in sym_up for k in ("GER40", "GER30", "DAX", "DE40", "DE30")):
                be_buf = 1.50
            else:
                be_buf = 2.15
            tol = 0.05
        elif is_jpy:
            be_buf = round(max(fx_buf * 100.0, 0.015), 3)
            tol = 0.005
        else:
            be_buf = fx_buf
            tol = 0.00005

        curr_sl = float(getattr(p, "sl", 0.0) or 0.0)
        pos_profit = float(getattr(p, "profit", 0.0) or 0.0)
        pos_type = int(getattr(p, "type", 0))
        is_buy = (pos_type == getattr(mt5, "ORDER_TYPE_BUY", 0))

        # Proportional True 1.40R Breakeven Trigger (adjusts dynamically if lot rounding lowers actual USD risk)
        base_be_cap = max(be_trigger_usd, round(72.0 * acct_scale, 2)) if (is_metals or is_indices) else be_trigger_usd
        pos_risk_usd = 0.0
        if curr_sl > 0.0 and ((is_buy and curr_sl < entry_p) or ((not is_buy) and curr_sl > entry_p)):
            pos_risk_usd = float(estimate_sl_loss_usd(sym, pos_type, float(getattr(p, "volume", 0.0) or 0.0), entry_p, curr_sl, info=info) or 0.0)
        eff_be_trigger = min(base_be_cap, round(1.40 * pos_risk_usd, 2)) if pos_risk_usd > 0.0 else base_be_cap
        if eff_be_trigger <= 0.0:
            eff_be_trigger = base_be_cap

        if is_buy:
            target_sl = round(entry_p + be_buf, digits)
            already_be = (curr_sl > 0.0 and curr_sl >= entry_p - tol)
        else:
            target_sl = round(entry_p - be_buf, digits)
            already_be = (curr_sl > 0.0 and curr_sl <= entry_p + tol)

        if already_be:
            any_be_active = True
            continue

        # Never prematurely move SL while TP1 split leg is still open trying to hit TP1
        if pos_role == "TP1" or (pos_role == "TP2" and base_sym in open_tp1_syms):
            continue

        # Split-trade TP2 runner becomes risk-free immediately once TP1 has closed in profit
        tp1_banked_runner_ok = (
            is_be_enabled
            and (pos_role == "TP2")
            and (base_sym not in open_tp1_syms)
            and pos_profit >= 0.50
        )

        # Unsplit single trades move to BE only at proportional High-R ($72+ 10K / $180+ 25K)
        profit_hit = is_be_enabled and (pos_role == "SINGLE") and (
            pos_profit >= eff_be_trigger
            or floating_profit >= eff_be_trigger
            or peak_floating_profit >= eff_be_trigger
        )

        stag_hit = False
        if is_stag_enabled and stag_mins > 0:
            elapsed_min = 0.0
            pos_time = getattr(p, "time", None)
            if pos_time:
                open_utc = mt5_epoch_to_utc_naive(pos_time, sym)
                elapsed_min = max(0.0, (now_utc - open_utc).total_seconds() / 60.0)
            stag_hit = elapsed_min >= stag_mins and pos_profit >= 5.0

        if tp1_banked_runner_ok or profit_hit or stag_hit:
            if tp1_banked_runner_ok:
                reason = f"TP1 Closed & Banked | TP2 Runner Profit ${pos_profit:.2f}"
            elif profit_hit:
                reason = f"High-R Profit ${pos_profit:.2f} (Peak ${peak_floating_profit:.2f}) >= ${eff_be_trigger:.2f}"
            else:
                reason = f"Stagnation ({pos_profit:.2f})"
            if sl_modifier(p.ticket, sym, target_sl):
                any_be_active = True
                logger.info(
                    f"🛡️ [PURE BREAKEVEN LOCKED 🟢] {acct_banner} Ticket #{p.ticket} ({sym}) | {reason} | "
                    f"SL moved ONCE to {target_sl:.{digits}f} (No Trailing — TP Untouched)"
                )
                try:
                    send_discord_message(
                        f"{acct_banner}\n"
                        f"🛡️ **[ RISK-FREE BREAKEVEN LOCKED ]**\n"
                        f"📊 **ASSET:** `{sym}` | **Ticket:** `#{p.ticket}`\n"
                        f"📝 **TRIGGER:** `{reason}`\n"
                        f"🔒 **NEW SL:** `{target_sl:.{digits}f}` *(Zero-Risk Runner Active)*",
                        login_id=acct_login,
                    )
                except Exception:
                    pass

    return any_be_active


def modify_sl_for_trade(symbol, new_sl):
    """Modifies the Stop Loss of all active trade parts to the new_sl price."""
    positions = mt5.positions_get(symbol=symbol)
    if not positions:
        from data_ingestion import resolve_broker_symbol
        resolved = resolve_broker_symbol(symbol)
        if resolved != symbol:
            positions = mt5.positions_get(symbol=resolved)
    if not positions:
        all_pos = mt5.positions_get()
        if all_pos:
            base_sym = symbol.split('.')[0].upper()
            positions = [p for p in all_pos if p.symbol.split('.')[0].upper() == base_sym]
            
    if not positions:
        return
        
    for pos in positions:
        if pos.magic == MAGIC_NUMBER:
            # Check if SL change is significant
            if abs(pos.sl - new_sl) > 0.00001:
                request = {
                    "action": mt5.TRADE_ACTION_SLTP,
                    "position": pos.ticket,
                    "symbol": pos.symbol,
                    "sl": new_sl,
                    "tp": pos.tp
                }

                res = mt5.order_send(request)
                if is_retcode_success(res):
                    logger.info(f"🛡️ [BREAKEVEN APPLIED] MT5 Ticket #{pos.ticket} SL moved to Breakeven (${new_sl:.5f}) 🛡️")
                else:

                    err_msg = res.comment if res else "No response"
                    logger.error(f"Failed to modify SL for position ticket {pos.ticket}: {err_msg}")

def check_closed_trades(symbol, login_id=None):
    """
    Checks if any open trades in the database have been closed in MT5 for the active account.
    Queries MT5 history deals to log close price and profit strictly to that account.
    """
    login_val = resolve_active_login(login_id)
    _, _, _, acct_banner = get_account_branding(login_val)
    conn = None
    open_tickets = []
    try:
        conn = get_connection()
        cur = conn.cursor()
        if login_val > 0:
            cur.execute("SELECT ticket FROM trades WHERE status = 'OPEN' AND symbol = %s AND mt5_login = %s", (symbol, login_val))
        else:
            cur.execute("SELECT ticket FROM trades WHERE status = 'OPEN' AND symbol = %s", (symbol,))
        open_tickets = [row[0] for row in cur.fetchall()]
        cur.close()
    except Exception as e:
        logger.error(f"Database error checking open tickets: {e}")
    finally:
        if conn:
            conn.close()

    if not open_tickets:
        return

    # Get active positions from MT5 (without symbol filter to avoid suffix/naming mismatches)
    positions = mt5.positions_get()
    if positions is None:
        # Transient connection issues - abort sync to prevent false trade closures
        return
    active_tickets = [p.ticket for p in positions]

    for ticket in open_tickets:
        if ticket not in active_tickets:
            # Trade is closed. Let's find exit deal details in MT5 history
            logger.info(f"Detected closed trade ticket: {ticket} ({acct_banner}). Fetching details from MT5 history...")
            
            # Primary method: Get deals by position ID directly (timezone and date range independent)
            history_deals = mt5.history_deals_get(position=ticket)
            
            # Fallback method: if direct position query returns nothing, search by date range
            if not history_deals:
                from_date = utc_now_naive() - datetime.timedelta(days=30)
                to_date = utc_now_naive() + datetime.timedelta(days=2)
                history_deals = mt5.history_deals_get(from_date, to_date)
            
            close_price = 0.0
            profit = 0.0
            close_time = utc_now_naive()
            found_exit_deal = False
            
            if history_deals:
                # Exit deals have entry Out (mt5.DEAL_ENTRY_OUT = 1)
                exit_deals = [d for d in history_deals if d.position_id == ticket and d.entry == mt5.DEAL_ENTRY_OUT]
                
                if exit_deals:
                    deal = exit_deals[0]
                    close_price = float(deal.price)
                    
                    # Sum profit/commission/swaps for all deals associated with this ticket
                    all_deals_for_pos = [d for d in history_deals if d.position_id == ticket]
                    profit = sum(d.profit + d.commission + d.swap for d in all_deals_for_pos if d.entry == mt5.DEAL_ENTRY_OUT)
                    close_time = mt5_epoch_to_utc_naive(deal.time, symbol)
                    found_exit_deal = True

            if not found_exit_deal:
                # Fallback to mathematical profit calculation using current/last tick price and database record
                logger.warning(f"Could not retrieve history deals for closed ticket {ticket}. Using mathematical fallback...")
                tick = mt5.symbol_info_tick(symbol)
                if tick:
                    close_price = (tick.bid + tick.ask) / 2.0
                else:
                    close_price = 0.0
                
                if close_price > 0.0:
                    try:
                        conn_db = get_connection()
                        cur_db = conn_db.cursor()
                        if login_val > 0:
                            cur_db.execute("SELECT entry_price, lots, order_type FROM trades WHERE ticket = %s AND mt5_login = %s", (int(ticket), login_val))
                        else:
                            cur_db.execute("SELECT entry_price, lots, order_type FROM trades WHERE ticket = %s", (int(ticket),))
                        row = cur_db.fetchone()
                        cur_db.close()
                        conn_db.close()
                        if row:
                            e_price, lts, o_type = row
                            mult = 1.0 if str(o_type).upper() == "BUY" else -1.0
                            sym_info = mt5.symbol_info(symbol)
                            contract_size = sym_info.trade_contract_size if sym_info else 100000.0
                            profit = (close_price - float(e_price)) * float(lts) * mult * contract_size
                    except Exception as fe:
                        logger.error(f"Failed to calculate fallback MT5 profit: {fe}")

            log_trade_exit(ticket, close_price, profit, close_time, login_id=login_val, suppress_discord=True)
            logger.info(f"Logged closed trade ticket {ticket} ({acct_banner}) | Exit: {close_price:.5f} | Profit: ${profit:.2f}")

            # Send single unified Discord exit notification with account banner
            try:
                conn_info = get_connection()
                cur_info = conn_info.cursor()
                if login_val > 0:
                    cur_info.execute("SELECT symbol, order_type, lots, comment FROM trades WHERE ticket = %s AND mt5_login = %s", (int(ticket), login_val))
                else:
                    cur_info.execute("SELECT symbol, order_type, lots, comment FROM trades WHERE ticket = %s", (int(ticket),))
                row_info = cur_info.fetchone()
                cur_info.close()
                conn_info.close()
                if row_info:
                    sym_name, o_type, lts, cmt = row_info
                    pnl_emoji = "🟢" if profit >= 0 else "🔴"
                    pnl_word = "PROFIT" if profit >= 0 else "LOSS"
                    
                    disc_msg = (
                        f"{acct_banner}\n"
                        f"⏹ **JANE STREET POSITION CLOSED** ⏹\n\n"
                        f"🎫 **Ticket:** `{ticket}`\n"
                        f"💱 **Symbol:** `{sym_name}` ({cmt})\n"
                        f"📦 **Size:** `{lts:.2f} lots` ({o_type})\n"
                        f"💵 **Exit Price:** `{close_price:.5f}`\n"
                        f"{pnl_emoji} **P&L:** **${profit:+.2f}** ({pnl_word})\n"
                    )
                    send_discord_message(disc_msg, login_id=login_val)
            except Exception as e_disc:
                logger.error(f"Error sending Discord exit message: {e_disc}")

def get_filling_modes_for_symbol(symbol):
    """Detects broker supported filling modes for a symbol, putting native supported mode first."""
    info = mt5.symbol_info(symbol)
    modes = []
    if info:
        f_mode = getattr(info, "filling_mode", 0)
        if f_mode & 1:
            modes.append(mt5.ORDER_FILLING_FOK)
        if f_mode & 2:
            modes.append(mt5.ORDER_FILLING_IOC)
    for fallback in [mt5.ORDER_FILLING_RETURN, mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_IOC]:
        if fallback not in modes:
            modes.append(fallback)
    return modes


def close_position_by_ticket(symbol, ticket, volume_to_close, check_closed=True):
    """Closes a specific MT5 position by its ticket (fully or partially). Handles FOK/IOC/RETURN filling modes and market closed status."""
    mt5.symbol_select(symbol, True)
    positions = mt5.positions_get(ticket=int(ticket))
    if positions is None:
        return False
    if len(positions) == 0:
        sym_positions = mt5.positions_get(symbol=symbol)
        if not sym_positions:
            from data_ingestion import resolve_broker_symbol
            resolved = resolve_broker_symbol(symbol)
            if resolved != symbol:
                sym_positions = mt5.positions_get(symbol=resolved)
        if not sym_positions:
            all_pos = mt5.positions_get()
            if all_pos:
                base_sym = symbol.split('.')[0].upper()
                sym_positions = [p for p in all_pos if p.symbol.split('.')[0].upper() == base_sym]
        if sym_positions:
            pos = sym_positions[0]
            ticket = pos.ticket
            logger.info(f"[NETTING AUTO-RESOLVE] Ticket not found, using active position ticket {pos.ticket} for {symbol}.")
            positions = [pos]
        else:
            logger.warning(f"Could not find MT5 position ticket {ticket} to close. Checking DB...")
            conn = get_connection()
            cur = conn.cursor()
            cur.execute("SELECT status FROM trades WHERE ticket = %s", (int(ticket),))
            row = cur.fetchone()
            cur.close()
            conn.close()
            if row and row[0] == 'OPEN':
                logger.info(f"Ticket {ticket} open in DB but missing in MT5. Marking as CLOSED.")
                log_trade_exit(ticket, 0.0, 0.0, utc_now_naive(), suppress_discord=True)
            return False
        
    pos = positions[0]

    # ── HOLD GUARD DISABLED PER USER DIRECTIVE FOR INSTANT MANUAL/BOT CLOSES ──
    # Positions can close instantly at any time without 140s delay
    
    tick = mt5.symbol_info_tick(symbol)
    if tick is None:
        logger.error(f"Failed to fetch tick for {symbol} to close position {ticket}")
        return False
    close_order_type = mt5.ORDER_TYPE_SELL if pos.type == mt5.ORDER_TYPE_BUY else mt5.ORDER_TYPE_BUY
    price = tick.bid if pos.type == mt5.ORDER_TYPE_BUY else tick.ask
    
    from risk_safeguards import round_volume
    vol = round_volume(symbol, min(float(volume_to_close), float(pos.volume)))
            
    request = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": symbol,
        "volume": vol,
        "type": close_order_type,
        "position": int(ticket),
        "price": price,
        "deviation": 10,
        "magic": MAGIC_NUMBER,
        "comment": "JS Arbitrage Exit",
        "type_time": mt5.ORDER_TIME_GTC,
    }
    
    filling_modes = get_filling_modes_for_symbol(symbol)
    res = None
    for mode in filling_modes:
        request["type_filling"] = mode
        res = mt5.order_send(request)
        if is_retcode_success(res):
            logger.info(f"🔴 [TRADE EXIT EXECUTED] Ticket #{ticket} | Symbol: {symbol} | Volume: {vol} Lots | Execution Mode: {mode}")
            if check_closed:
                check_closed_trades(symbol)
            return True
        elif res and res.retcode in (10018, 10021): # Market is closed
            logger.warning(f"Market is closed for {symbol} (Ticket {ticket}). Deferring close until market reopens.")
            return False

            
    err_comment = res.comment if res else "No response"
    logger.error(f"Failed to close position ticket {ticket}: {err_comment}")
    return False


def check_pre_entry_direction_confirmation(signal_type, z_score, z_velocity, pair_str="", velocity_threshold=None):
    """
    Protection 3: Pre-Entry Direction Confirmation.
    COMPLETELY DISABLED per user directive to ensure pure baseline immediate entry on Z threshold cross!
    """
    return True, "Pre-entry direction filter DISABLED (Pure Baseline)"




