import MetaTrader5 as mt5
import datetime
import logging
import time
from database import update_daily_metrics, get_connection, resolve_active_login, get_account_branding, get_active_signal_only_symbols

logger = logging.getLogger("SMC_Forex_Bot")

# Maximum daily drawdown allowed before halting trading (Dynamic Halt Limit / Blue Guardian Nano 3.0% DLL Guard)
HALT_DAILY_DRAWDOWN_PCT = 1.00
MAX_DAILY_DRAWDOWN_PCT = 3.00
MAX_DAILY_LOSS_PERCENT = 1.00

MAX_FLOATING_LOSS_USD = 250.0        # Base 10K 2.50% floating cap (25K dynamically scales to $625.00 via get_account_risk_profile)
# Maximum number of trades allowed per day
MAX_DAILY_TRADES = 30
# Risk percentage per trade (e.g. 1.0% of account equity = $100 USD on $10k)
RISK_PERCENT = 1.0

# Maximum spread allowed in pips
MAX_SPREAD_PIPS = 2.0

# Beta ratio boundaries allowed to guarantee hedge ratio equilibrium
MIN_BETA_CAP = 0.50
MAX_BETA_CAP = 1.65

SESSION_GUARD_ENABLED = True
SESSION_START_HOUR = 12.0   # 12:00 PM PKT (London Killzone Open)
SESSION_END_HOUR = 16.0     # 04:00 PM PKT (London Killzone Close)
SESSION2_ENABLED = True
SESSION2_START_HOUR = 18.0  # 06:00 PM PKT (NY Overlap Open)
SESSION2_END_HOUR = 22.0    # 10:00 PM PKT (NY Overlap Close)

# Smart Risk-Capped Lot Sizing & Post-TP1 / 1.4R+ Pure Risk-Free Breakeven Protection (NO Trailing Stop, NO Stagnation)
MAX_METALS_RISK_USD = 52.0           # Base 10K max USD risk per trade (25K dynamically scales 2.5x = $130.00)
BREAKEVEN_GUARD_ENABLED = True
BREAKEVEN_TRIGGER_PROFIT_USD = 72.0  # Base 10K ~1.40R+ fallback BE trigger (25K dynamically scales 2.5x = $180.00)
BREAKEVEN_GOLD_BUFFER = 0.25         # $0.25 Gold buffer past Entry (covers spread/commission)
BREAKEVEN_FX_BUFFER = 0.00020        # 2.0 pips Forex buffer past Entry

# Stagnation Guard (COMPLETELY DISABLED — time never cuts trade or shifts SL to Breakeven)
STAGNATION_GUARD_ENABLED = False
STAGNATION_BE_MINUTES = 0
STAGNATION_FORCE_CLOSE_ENABLED = False
MAX_SCALP_HOLDING_MINUTES = 0


def get_account_risk_profile(login_id=None, fallback_equity=None):
    """
    Computes strictly proportional Blue Guardian Nano Step-2 risk parameters per account:
    - 10K (#530316): scale=1.00x | max_risk=$52.00 (0.52%) | be_trigger=$72.00 | floating_cap=-$250.00 (2.5%) | max_margin=78%
    - 25K (#649570): scale=2.50x | max_risk=$130.00 (0.52%) | be_trigger=$180.00 | floating_cap=-$625.00 (2.5%) | max_margin=78%
    """
    resolved_login, label, capital_usd, banner = get_account_branding(login_id)
    cap = float(capital_usd or 0.0)
    if cap <= 0.0 and fallback_equity:
        cap = 25000.0 if float(fallback_equity) >= 20000.0 else 10000.0
    if cap <= 0.0:
        cap = 10000.0

    scale = round(cap / 10000.0, 4)
    return {
        "login": resolved_login,
        "label": label,
        "banner": banner,
        "capital_usd": cap,
        "scale": scale,
        "max_risk_usd": round(float(MAX_METALS_RISK_USD) * scale, 2),
        "be_trigger_usd": round(float(BREAKEVEN_TRIGGER_PROFIT_USD) * scale, 2),
        "floating_loss_cap_usd": round(cap * 0.025, 2),
        "max_daily_dd_pct": 3.00,
        "max_margin_frac": 0.78,
        "max_fx_metals_lot": round(0.51 * scale, 2),
        "max_indices_lot": round(5.00 * scale, 2),
    }

def is_session_time_allowed(
    start_hour=12.0,
    end_hour=16.0,
    current_dt=None,
    session2_enabled=False,
    start2_hour=18.0,
    end2_hour=22.0,
):
    """
    Checks if current Pakistani Time (PKT = UTC+5) falls within allowed trading session window(s).
    Supports overnight wrapping (e.g. 17:00 to 02:00 PKT) and optional second killzone window
    (e.g. Window 1: 12:00 PM - 04:00 PM PKT & Window 2: 06:00 PM - 10:00 PM PKT).
    Returns (is_allowed: bool, curr_pkt_str: str, allowed_window_str: str).
    """
    if current_dt is None:
        current_dt = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=5)

    curr_val = current_dt.hour + (current_dt.minute / 60.0)

    def _in_window(val, s_h, e_h):
        if abs(s_h - e_h) < 1e-6:
            return True
        if s_h < e_h:
            return s_h <= val < e_h
        return val >= s_h or val < e_h

    def _format_time_str(h_val):
        h_mod = float(h_val) % 24.0
        h_int = int(h_mod)
        m_int = int(round((h_mod - h_int) * 60))
        if m_int >= 60:
            h_int = (h_int + 1) % 24
            m_int = 0
        ampm = "AM" if h_int < 12 else "PM"
        display_h = h_int if (1 <= h_int <= 12) else (h_int - 12 if h_int > 12 else 12)
        return f"{display_h:02d}:{m_int:02d} {ampm}"

    in_w1 = _in_window(curr_val, float(start_hour), float(end_hour))
    w1_str = f"{_format_time_str(start_hour)} - {_format_time_str(end_hour)} PKT"

    if session2_enabled:
        in_w2 = _in_window(curr_val, float(start2_hour), float(end2_hour))
        is_allowed = in_w1 or in_w2
        w2_str = f"{_format_time_str(start2_hour)} - {_format_time_str(end2_hour)} PKT"
        window_str = f"{w1_str} & {w2_str}"
    else:
        is_allowed = in_w1
        window_str = w1_str

    curr_str = current_dt.strftime("%I:%M %p PKT")
    return is_allowed, curr_str, window_str


def _is_eu_index_symbol(symbol):
    s = str(symbol or "").upper().split(".")[0]
    return any(k in s for k in ("GER30", "GER40", "DE30", "DE40", "DAX", "UK100", "FTSE"))


def _canon_symbol_base(symbol):
    s = str(symbol or "").upper().split(".")[0]
    for canon, aliases in (
        ("US30", ("US30", "DJ30", "WS30", "DOW", "USIND30", "USA30", "WALLST30", "DJI")),
        ("NAS100", ("NAS100", "USTEC", "US100", "NDX", "NQ100", "NASDAQ", "USA100", "TECH100")),
        ("US500", ("US500", "SPX", "SP500")),
        ("GER40", ("GER40", "GER30", "DAX", "DE40", "DE30", "DAX40", "DAX30")),
    ):
        if s == canon or any(k in s for k in aliases):
            return canon
    if "XAU" in s or "GOLD" in s:
        return "XAUUSD"
    return s


def is_market_microstructure_blackout(
    symbol=None,
    utc_now=None,
    end_hour=16.0,
    session2_enabled=True,
    end2_hour=22.0,
):
    """
    Blocks empirically verified institutional whipsaw / low-follow-through windows (UTC):
    - 08:00-08:30 UTC: EU/London winter cash-open stop-hunt drive
    - 14:15-14:45 UTC (non-EU assets): NYSE cash-open ATR expansion / fix reversal
    - Final 15m before Session 1 or Session 2 close (10:45-11:00 UTC & 16:45-17:00 UTC default)
    Returns (is_blocked: bool, reason: str).
    """
    if utc_now is None:
        now_u = datetime.datetime.now(datetime.timezone.utc)
    elif utc_now.tzinfo is None:
        now_u = utc_now.replace(tzinfo=datetime.timezone.utc)
    else:
        now_u = utc_now.astimezone(datetime.timezone.utc)

    hm = now_u.hour * 60 + now_u.minute
    if 8 * 60 <= hm < 8 * 60 + 30:
        return True, "EU/London Open Drive Blackout (08:00-08:30 UTC)"

    if not _is_eu_index_symbol(symbol):
        # DST-aware NYSE cash open (09:15-09:44 AM America/New_York = 13:15-13:44 UTC EDT / 14:15-14:44 UTC EST)
        ny_hm = None
        try:
            from zoneinfo import ZoneInfo
            ny_dt = (now_u.replace(tzinfo=datetime.timezone.utc) if now_u.tzinfo is None else now_u).astimezone(ZoneInfo("America/New_York"))
            ny_hm = ny_dt.hour * 60 + ny_dt.minute
        except Exception:
            ny_hm = None
        if ny_hm is not None:
            if 9 * 60 + 15 <= ny_hm < 9 * 60 + 45:
                return True, "NYSE Cash Open Volatility Blackout (09:15-09:45 ET)"
        elif 14 * 60 + 15 <= hm < 14 * 60 + 45:
            return True, "NYSE Cash Open Volatility Blackout (14:15-14:45 UTC)"

    end_hours_pkt = [float(end_hour)]
    if session2_enabled:
        end_hours_pkt.append(float(end2_hour))
    for end_pkt in end_hours_pkt:
        end_utc_mins = int(round(((end_pkt - 5.0) % 24.0) * 60)) % 1440
        start_pre_mins = (end_utc_mins - 15) % 1440
        in_pre = (start_pre_mins <= hm < end_utc_mins) if start_pre_mins < end_utc_mins else (hm >= start_pre_mins or hm < end_utc_mins)
        if in_pre:
            return True, f"Pre-Session Close Guard (final 15m before {end_utc_mins // 60:02d}:{end_utc_mins % 60:02d} UTC)"

    return False, ""

_cached_start_equity = None
_cached_start_equity_date = None

_cached_trades_count = None
_cached_trades_count_date = None
_cached_trades_count_login = None
_cached_last_login = None

_last_metrics_update_time = 0
_peak_drawdown_today = 0.0
_peak_drawdown_date = None

def invalidate_trades_cache():
    global _cached_trades_count
    _cached_trades_count = None

def increment_trades_count():
    global _cached_trades_count
    if _cached_trades_count is not None:
        _cached_trades_count += 1

def get_broker_today_date():
    """
    Returns today's date adjusted to the broker's MT5 server time (decoded in UTC).
    MT5 tick.time stores broker server time as a pseudo-UTC epoch, so decoding
    with datetime.timezone.utc prevents local OS timezone (+5h PKT) day shifts.
    """
    try:
        tick = None
        for probe in ("XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "US30", "BTCUSD"):
            tk = mt5.symbol_info_tick(probe)
            if tk and getattr(tk, "time", 0) and float(tk.time) > 1_000_000_000:
                tick = tk
                break
        if tick is None and hasattr(mt5, "symbols_get"):
            for sym_info in (mt5.symbols_get() or [])[:25]:
                nm = getattr(sym_info, "name", None)
                if not nm:
                    continue
                tk = mt5.symbol_info_tick(nm)
                if tk and getattr(tk, "time", 0) and float(tk.time) > 1_000_000_000:
                    tick = tk
                    break
        if tick:
            broker_time = datetime.datetime.fromtimestamp(float(tick.time), datetime.timezone.utc)
            return broker_time.date()
    except Exception:
        pass
    return datetime.datetime.now(datetime.timezone.utc).date()

def get_or_create_daily_start_equity(current_equity):
    """
    Retrieves the starting equity for the current day from the database.
    If it doesn't exist, date/account ID mismatches, initializes it with the current equity.
    """
    global _cached_start_equity, _cached_start_equity_date, _cached_last_login
    today = get_broker_today_date()
    
    current_login = resolve_active_login()

    if _cached_last_login != current_login:
        _cached_last_login = current_login
        _cached_start_equity = None
        _cached_start_equity_date = None
        
    conn = None
    start_equity = current_equity
    
    try:
        conn = get_connection()
        cur = conn.cursor()
        
        # Check if database has initial_balance for current login
        if current_login > 0:
            cur.execute("SELECT initial_balance FROM bot_state WHERE mt5_login = %s LIMIT 1", (current_login,))
        else:
            cur.execute("SELECT initial_balance FROM bot_state ORDER BY id ASC LIMIT 1")
        state_row = cur.fetchone()
        db_initial_balance = None
        if state_row and state_row[0] is not None and float(state_row[0]) > 0:
            db_initial_balance = float(state_row[0])

        # Check if we already have a record for today and this specific login
        cur.execute("SELECT start_equity, max_drawdown_percent FROM daily_metrics WHERE trading_date = %s AND mt5_login = %s", (today, current_login))
        row = cur.fetchone()

        if row:
            start_equity = float(row[0])
            existing_dd = float(row[1]) if (len(row) > 1 and row[1] is not None) else 0.0

            cur.execute(
                "UPDATE daily_metrics SET current_equity = %s WHERE trading_date = %s AND mt5_login = %s",
                (current_equity, today, current_login)
            )
            if current_login > 0:
                cur.execute(
                    """
                    UPDATE bot_state SET 
                        equity = %s, 
                        drawdown_percent = GREATEST(COALESCE(drawdown_percent, 0), %s)
                    WHERE mt5_login = %s
                    """,
                    (current_equity, existing_dd, current_login)
                )
            else:
                cur.execute(
                    """
                    UPDATE bot_state SET 
                        mt5_login = %s, 
                        equity = %s, 
                        drawdown_percent = GREATEST(COALESCE(drawdown_percent, 0), %s)
                    WHERE id = (SELECT MIN(id) FROM bot_state)
                    """,
                    (current_login, current_equity, existing_dd)
                )
            conn.commit()

        else:
            # Create a fresh daily record for today using active MT5 equity at day start
            start_equity = current_equity

            cur.execute(
                """
                INSERT INTO daily_metrics (trading_date, mt5_login, start_equity, current_equity, max_drawdown_percent, trades_today)
                VALUES (%s, %s, %s, %s, 0.0, 0)
                ON CONFLICT (trading_date, mt5_login) DO UPDATE
                SET start_equity = EXCLUDED.start_equity,
                    current_equity = EXCLUDED.current_equity
                """,
                (today, current_login, start_equity, current_equity)
            )
            if current_login > 0:
                cur.execute(
                    """
                    UPDATE bot_state SET 
                        initial_balance = COALESCE(NULLIF(initial_balance, 0), %s), 
                        equity = %s,
                        max_equity_peak = GREATEST(COALESCE(max_equity_peak, 0), %s)
                    WHERE mt5_login = %s
                    """,
                    (start_equity, current_equity, start_equity, current_login)
                )
            else:
                cur.execute(
                    """
                    UPDATE bot_state SET 
                        initial_balance = COALESCE(NULLIF(initial_balance, 0), %s), 
                        mt5_login = %s, 
                        equity = %s,
                        max_equity_peak = GREATEST(COALESCE(max_equity_peak, 0), %s)
                    WHERE id = (SELECT MIN(id) FROM bot_state)
                    """,
                    (start_equity, current_login, current_equity, start_equity)
                )
            conn.commit()
            logger.info(f"Initialized session for account {current_login}. Starting equity: ${start_equity:.2f}")


        cur.close()
    except Exception as e:
        logger.error(f"Error in get_or_create_daily_start_equity: {e}")
    finally:
        if conn:
            conn.close()
            
    return start_equity


_PEAK_DAILY_DRAWDOWN_PCT = 0.0
_PEAK_DAILY_DRAWDOWN_DATE = None
_PEAK_DAILY_DRAWDOWN_LOGIN = None

def get_signals_only_daily_realized_pnl(login_id=None, broker_today=None):
    """Sums closed Signals-Only simulated PnL since today's UTC/broker date boundary for drawdown parity."""
    conn = None
    try:
        login_val = resolve_active_login(login_id)
        today_date = broker_today or get_broker_today_date()
        start_utc = datetime.datetime.combine(today_date, datetime.time.min)
        conn = get_connection()
        cur = conn.cursor()
        if login_val > 0:
            cur.execute(
                """
                SELECT COALESCE(SUM(simulated_profit), 0.0)
                FROM signals
                WHERE COALESCE(mt5_login, %s) = %s
                  AND COALESCE(UPPER(signal_status), '') IN ('SL_HIT', 'TP_HIT', 'BE_HIT')
                  AND COALESCE(closed_at, timestamp) >= %s
                """,
                (login_val, login_val, start_utc),
            )
        else:
            cur.execute(
                """
                SELECT COALESCE(SUM(simulated_profit), 0.0)
                FROM signals
                WHERE COALESCE(UPPER(signal_status), '') IN ('SL_HIT', 'TP_HIT', 'BE_HIT')
                  AND COALESCE(closed_at, timestamp) >= %s
                """,
                (start_utc,),
            )
        row = cur.fetchone()
        cur.close()
        return float(row[0] or 0.0) if row else 0.0
    except Exception as e:
        logger.debug(f"Signals-only daily PnL lookup skipped: {e}")
        return 0.0
    finally:
        if conn:
            conn.close()


def check_drawdown_limit(current_equity, include_signals_only=False, enforce_limits=True):
    """
    Checks if the daily drawdown limit has been breached.
    Tracks and preserves peak daily drawdown hit today even after positions close.
    Automatically resets for NEW MT5 accounts and NEW trading days.
    When enforce_limits=False (e.g. Signals-Only mode or Risk Limits disabled), tracks metrics
    without triggering a halt flag or logging 'Trading HALTED'.
    Returns: (is_breached, daily_loss_percent, peak_daily_drawdown_percent)
    """
    global _last_metrics_update_time, _cached_last_login, _PEAK_DAILY_DRAWDOWN_PCT, _PEAK_DAILY_DRAWDOWN_DATE, _PEAK_DAILY_DRAWDOWN_LOGIN
    start_equity = get_or_create_daily_start_equity(current_equity)
    
    current_login = resolve_active_login()

    today = get_broker_today_date()
    effective_equity = float(current_equity)
    if include_signals_only:
        effective_equity += get_signals_only_daily_realized_pnl(login_id=current_login, broker_today=today)

    if _PEAK_DAILY_DRAWDOWN_DATE != today or _PEAK_DAILY_DRAWDOWN_LOGIN != current_login:
        _PEAK_DAILY_DRAWDOWN_DATE = today
        _PEAK_DAILY_DRAWDOWN_LOGIN = current_login
        _PEAK_DAILY_DRAWDOWN_PCT = 0.0

        # Query DB to preserve peak daily drawdown hit today for this account!
        try:
            conn_dd = get_connection()
            cur_dd = conn_dd.cursor()
            cur_dd.execute(
                "SELECT max_drawdown_percent FROM daily_metrics WHERE trading_date = %s AND mt5_login = %s",
                (today, current_login)
            )
            dd_row = cur_dd.fetchone()
            if dd_row and dd_row[0] is not None:
                _PEAK_DAILY_DRAWDOWN_PCT = float(dd_row[0])
            cur_dd.close()
            conn_dd.close()
        except Exception as ex_dd:
            logger.error(f"Error loading existing peak drawdown for login {current_login}: {ex_dd}")


        
    # Calculate daily loss/drawdown strictly relative to Start of Day Equity
    if effective_equity < start_equity:
        daily_loss = start_equity - effective_equity
        daily_loss_percent = (daily_loss / start_equity) * 100.0 if start_equity > 0 else 0.0
    else:
        daily_loss = 0.0
        daily_loss_percent = 0.0

    # Track worst peak drawdown hit today BELOW start of day equity
    if effective_equity >= start_equity:
        _PEAK_DAILY_DRAWDOWN_PCT = 0.0
    elif daily_loss_percent > _PEAK_DAILY_DRAWDOWN_PCT:
        _PEAK_DAILY_DRAWDOWN_PCT = daily_loss_percent

    _cached_last_login = current_login
    trades_today = get_trades_count_today()
    
    # Real-time metrics database writes (1.0 second high-frequency sync)
    now = time.time()
    if now - _last_metrics_update_time >= 1.0:
        try:
            update_daily_metrics(today, start_equity, effective_equity, _PEAK_DAILY_DRAWDOWN_PCT, trades_today, login_id=current_login)
            _last_metrics_update_time = now
        except Exception as e:
            logger.error(f"Error updating daily metrics: {e}")
    
    effective_drawdown = max(daily_loss_percent, _PEAK_DAILY_DRAWDOWN_PCT)
    if not enforce_limits:
        return False, daily_loss_percent, _PEAK_DAILY_DRAWDOWN_PCT

    if effective_drawdown >= MAX_DAILY_LOSS_PERCENT:
        halt_usd = (start_equity * MAX_DAILY_LOSS_PERCENT / 100.0) if start_equity > 0 else 0.0
        max_usd = (start_equity * MAX_DAILY_DRAWDOWN_PCT / 100.0) if start_equity > 0 else 0.0
        logger.info(f"🛡️ [DAILY DRAWDOWN LIMIT REACHED 🔴] Peak Drawdown Hit: {effective_drawdown:.2f}% (-${daily_loss:.2f} USD) | Halt Drawdown Limit: {MAX_DAILY_LOSS_PERCENT:.2f}% (-${halt_usd:.2f} USD) | Max Drawdown Cap: {MAX_DAILY_DRAWDOWN_PCT:.2f}% (-${max_usd:.2f} USD). Trading HALTED.")
        return True, daily_loss_percent, _PEAK_DAILY_DRAWDOWN_PCT
        
    return False, daily_loss_percent, _PEAK_DAILY_DRAWDOWN_PCT



def get_trades_count_today(login_id=None):
    """Returns the number of trades taken today with per-login caching."""
    global _cached_trades_count, _cached_trades_count_date, _cached_trades_count_login
    today = get_broker_today_date()
    login_val = resolve_active_login(login_id)
    
    if _cached_trades_count is not None and _cached_trades_count_date == today and _cached_trades_count_login == login_val:
        return _cached_trades_count
        
    conn = None
    count = 0
    try:
        conn = get_connection()
        cur = conn.cursor()
        # Count distinct spread signals executed today scoped strictly to this MT5 login
        if login_val > 0:
            cur.execute("""
                SELECT COUNT(DISTINCT COALESCE(CAST(signal_id AS TEXT), CAST(ticket AS TEXT)))
                FROM trades 
                WHERE mt5_login = %s
                  AND (entry_time >= (CURRENT_DATE - INTERVAL '12 hours')
                   OR CAST(entry_time AS DATE) = CURRENT_DATE)
            """, (login_val,))
        else:
            cur.execute("""
                SELECT COUNT(DISTINCT COALESCE(CAST(signal_id AS TEXT), CAST(ticket AS TEXT)))
                FROM trades 
                WHERE entry_time >= (CURRENT_DATE - INTERVAL '12 hours')
                   OR CAST(entry_time AS DATE) = CURRENT_DATE
            """)
        row = cur.fetchone()
        count = row[0] if row else 0
        cur.close()
        
        _cached_trades_count = count
        _cached_trades_count_date = today
        _cached_trades_count_login = login_val
    except Exception as e:
        logger.error(f"Error fetching trades count: {e}")
    finally:
        if conn:
            conn.close()
    return count

def round_volume(symbol, volume):
    """Rounds trade volume to broker volume step and limits to min/max sizes."""
    info = mt5.symbol_info(symbol)
    if info is None:
        return round(volume, 2)
    step = info.volume_step
    min_vol = info.volume_min
    max_vol = info.volume_max
    
    # Round to volume step
    rounded = round(round(volume / step) * step, 8)
    if rounded < min_vol:
        rounded = min_vol
    elif rounded > max_vol:
        rounded = max_vol
    return round(rounded, 2)

def calculate_lots(symbol, sl_distance_price, acc_info):
    """
    Calculates lot size based on a fixed risk percentage of account equity.
    sl_distance_price: Absolute price difference between entry and stop loss
    """
    info = mt5.symbol_info(symbol)
    if info is None or sl_distance_price <= 0:
        return 0.01
        
    tick_size = info.trade_tick_size
    tick_value = info.trade_tick_value  # Value of 1 tick in account currency (e.g. USD)
    equity = acc_info.equity
    
    risk_amount = equity * (RISK_PERCENT / 100.0)
    
    # Formula: Lots = Risk Amount / (SL distance * (Tick Value / Tick Size))
    lots = risk_amount / (sl_distance_price * (tick_value / tick_size))
    
    return round_volume(symbol, lots)

def get_pip_size(symbol: str) -> float:
    s = symbol.upper()
    if "JPY" in s:
        return 0.01
    if any(x in s for x in ["XAU", "GOLD", "XPT", "XPD", "PLAT", "PALL"]):
        return 1.0
    if any(x in s for x in ["XAG", "SILVER"]):
        return 0.1
    if "BTC" in s:
        return 1.0
    if "ETH" in s:
        return 0.1
    if any(x in s for x in ["SOL", "BNB", "AVAX"]):
        return 0.01
    if any(x in s for x in ["XRP", "ADA", "DOGE", "MATIC"]):
        return 0.0001
    # Handle Indices & Stocks
    if any(x in s for x in [
        "US500", "SPX", "US30", "DJ30", "WS30", "DOW", "DJI", "USIND30", "USA30", "WALLST30",
        "NAS100", "USTEC", "US100", "NDX", "NQ100", "NASDAQ", "USA100", "TECH100",
        "GER40", "GER30", "DAX", "DE40", "DE30", "UK100",
    ]):
        return 1.0
    if any(x in s for x in ["AAPL", "MSFT", "GOOGL", "TSLA", "NVDA", "AMD", "META", "AMZN"]):
        return 0.1
    return 0.0001

def is_spread_valid(symbol):
    """Returns True if the current market spread is below the threshold and market is open."""
    info = mt5.symbol_info(symbol)
    if info is None:
        logger.warning(f"Market info unavailable for {symbol}; blocking entry as spread/market status cannot be verified.")
        return False
    if info.trade_mode != mt5.SYMBOL_TRADE_MODE_FULL:
        logger.warning(f"Market for {symbol} is currently closed (Broker Trade Mode: {info.trade_mode}). US stock market opens at 9:30 AM EST / 6:30 PM PKT.")
        return False

    tick = mt5.symbol_info_tick(symbol)
    if tick is None or tick.bid <= 0 or tick.ask <= 0:
        return False

    spread = tick.ask - tick.bid
    if spread < 0:
        logger.warning(f"Corrupt/crossed quote for {symbol}: bid={tick.bid}, ask={tick.ask}")
        return False

    # Calculate spread in pips
    pip_size = get_pip_size(symbol)
    spread_pips = spread / pip_size
    
    # Dynamic spread threshold based on asset class
    max_spread = MAX_SPREAD_PIPS
    s = symbol.upper()
    if any(x in s for x in ["BTC", "ETH", "SOL", "BNB", "AVAX", "XRP", "ADA", "DOGE", "MATIC"]):
        # For crypto, use 0.1% of current price as the threshold in pips
        price = (tick.bid + tick.ask) / 2.0
        max_spread = (price * 0.001) / pip_size
    elif any(x in s for x in ["XAU", "GOLD", "XPT", "XPD", "PLAT", "PALL"]):
        max_spread = 1.20  # Prop firm spread threshold for Gold ($1.20 max vs $60 typo at pip_size=1.0)
    elif any(x in s for x in ["XAG", "SILVER"]):
        max_spread = 1.20  # $0.12 max Silver spread at pip_size=0.1 (was $8.00 typo)
    elif any(x in s for x in ["AAPL", "MSFT", "GOOGL", "TSLA", "NVDA", "AMD", "META", "AMZN"]):
        max_spread = 30.0
    elif any(x in s for x in ["US30", "DJ30", "WS30", "DOW", "DJI", "USIND30", "USA30", "WALLST30"]):
        max_spread = 10.0  # Institutional US30 spread guard (10 pts max)
    elif any(x in s for x in ["NAS100", "USTEC", "US100", "NDX", "NQ100", "NASDAQ", "USA100", "TECH100", "NQ"]):
        max_spread = 8.0   # Institutional NAS100 spread guard (8 pts max)
    elif any(x in s for x in ["US500", "GER40", "GER30", "DAX", "DE40", "DE30", "UK100", "SPX"]):
        max_spread = 8.0
        
    if spread_pips > max_spread:
        logger.warning(f"Spread for {symbol} is too wide: {spread_pips:.1f} pips (Max: {max_spread:.1f} pips)")
        return False
        
    return True


MINIMUM_HOLD_ENABLED = True
MINIMUM_HOLD_TIME_SECONDS = 140
ADVERSE_REGIME_EXIT_ENABLED = False
MAX_CONCURRENT_TRADES = 1



def get_active_pairs_and_symbols(include_signal_only=False, login_id=None):
    """
    Returns (active_pairs_count, active_pairs_set, active_symbols_set).
    Strictly enforces single trade concurrency limit across all MT5 open positions & pending orders,
    and (when include_signal_only=True in Signals-Only mode) active simulated OPEN signals.
    """
    active_pairs = set()
    active_symbols = set()
    raw_positions_count = 0
    
    try:
        import MetaTrader5 as mt5
        positions = mt5.positions_get()
        if positions:
            raw_positions_count += len(positions)
            for pos in positions:
                pos_sym = _canon_symbol_base(pos.symbol)
                active_symbols.add(pos_sym)
                comm_str = str(getattr(pos, 'comment', '')).upper()
                if comm_str:
                    parts = comm_str.split('_')
                    if len(parts) >= 4:
                        p1, p2 = parts[-2], parts[-1]
                        if len(p1) >= 5 and len(p2) >= 5:
                            active_pairs.add(f"{p1}/{p2}")

        orders = mt5.orders_get()
        if orders:
            raw_positions_count += len(orders)
            for ord_obj in orders:
                ord_sym = _canon_symbol_base(getattr(ord_obj, 'symbol', ''))
                if ord_sym:
                    active_symbols.add(ord_sym)

        if include_signal_only:
            sig_syms = get_active_signal_only_symbols(lookback_hours=24, login_id=login_id)
            if sig_syms:
                raw_positions_count += len(sig_syms)
                active_symbols.update(_canon_symbol_base(s) for s in sig_syms if s)

        # If MT5 (or Signals-Only tracker when enabled) has ANY active trade/signal, count MUST be at least 1!
        pairs_count = len(active_pairs) if active_pairs else (1 if raw_positions_count > 0 else 0)
    except Exception as e:
        logger.error(f"Error fetching active pairs and symbols: {e}")
        pairs_count = 0

    return pairs_count, active_pairs, active_symbols




def check_minimum_hold(entry_time_val):
    """
    Protection 4: 140-Second Minimum Hold.
    Blocks normal strategy-based early closure before 140s while keeping SL/TP 100% active.
    Returns (is_blocked, trade_age_seconds, reason)
    """
    if not MINIMUM_HOLD_ENABLED or entry_time_val is None:
        return False, 0, ""

    if isinstance(entry_time_val, (int, float)):
        trade_age = time.time() - entry_time_val
    elif isinstance(entry_time_val, datetime.datetime):
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        if entry_time_val.tzinfo is None:
            entry_time_val = entry_time_val.replace(tzinfo=datetime.timezone.utc)
        trade_age = (now_utc - entry_time_val).total_seconds()
    else:
        return False, 0, ""

    if trade_age < MINIMUM_HOLD_TIME_SECONDS:
        msg = f"MIN_HOLD BLOCK | Trade age: {int(trade_age)}s / {MINIMUM_HOLD_TIME_SECONDS}s | Reason: normal early-close"
        logger.info(msg)
        return True, int(trade_age), msg

    return False, int(trade_age), ""

_ADVERSE_CONFIRMATION_COUNTERS = {}
REQUIRED_CONSECUTIVE_OBSERVATIONS = 3

def check_adverse_regime_exit(pair_str, direction, z_score, z_velocity, trade_age_seconds, required_obs=REQUIRED_CONSECUTIVE_OBSERVATIONS):
    """
    Protection 5: LOGIC-BASED AUTOMATIC ADVERSE-REGIME EXIT.
    Evaluated ONLY after 140s minimum hold.
    Uses asset-tailored dynamic velocity thresholds (Forex: 0.015, Metals: 0.035, Indices: 0.025).
    Requires sustained adverse Z-score + Z-velocity over multiple consecutive scan observations (default: 3)
    to prevent 1-tick / 1-cycle false exit spikes.
    Returns (should_close, reason)
    """
    global _ADVERSE_CONFIRMATION_COUNTERS

    if not ADVERSE_REGIME_EXIT_ENABLED or trade_age_seconds < 140:
        _ADVERSE_CONFIRMATION_COUNTERS[pair_str] = 0
        return False, ""

    z_val = float(z_score or 0.0)
    v_val = float(z_velocity or 0.0)

    p_upper = str(pair_str).upper()
    if any(m in p_upper for m in ["XAU", "XAG", "GOLD", "SILVER"]):
        v_limit = 0.035
    elif any(idx in p_upper for idx in ["US30", "NAS100", "US500", "GER40", "GER30", "DAX", "DE40", "DE30", "UK100", "USTEC"]):
        v_limit = 0.025
    else:
        v_limit = 0.015

    is_adverse_now = False

    # SELL_SPREAD: Invalidated if Z remains strongly positive (>2.2) and velocity expanding upward (>v_limit)
    if direction in ["SELL_SPREAD", "SELL", "BEARISH"]:
        if z_val > 2.2 and v_val > v_limit:
            is_adverse_now = True

    # BUY_SPREAD: Invalidated if Z remains strongly negative (<-2.2) and velocity expanding downward (<-v_limit)
    if direction in ["BUY_SPREAD", "BUY", "BULLISH"]:
        if z_val < -2.2 and v_val < -v_limit:
            is_adverse_now = True

    if is_adverse_now:
        current_count = _ADVERSE_CONFIRMATION_COUNTERS.get(pair_str, 0) + 1
        _ADVERSE_CONFIRMATION_COUNTERS[pair_str] = current_count

        if current_count >= required_obs:
            reason = f"ADVERSE REGIME EXIT CONFIRMED | Pair: {pair_str} | Direction: {direction} | Z-Score: {z_val:.2f} | Z-Velocity: {v_val:+.4f} > limit {v_limit:.4f} | Sustained Observations: {current_count}/{required_obs} | Reason: Mean-Reversion Thesis Invalidated"
            logger.info(reason)
            return True, reason
        else:
            logger.info(f"ADVERSE REGIME DETECTED (Observation {current_count}/{required_obs}) for {pair_str} | Deferring exit until sustained confirmation.")
            return False, ""
    else:
        _ADVERSE_CONFIRMATION_COUNTERS[pair_str] = 0
        return False, ""


_HEDGE_DIVERGENCE_COUNTERS = {}

def evaluate_hedge_effectiveness(active_js_positions, beta_val=None):
    """
    Hedge-Effectiveness Monitoring Layer (Detect + Log + Alert ONLY).
    Continuously tracks Part-3 Main Leg entry/current price vs Hedge Leg entry/current price.
    Evaluates beta-adjusted normalized price returns: (curr_p3 - entry_p3)/entry_p3 vs (curr_h - entry_h)/entry_h.
    Determines if hedge price movement is offsetting Part-3 risk or creating additional adverse divergence.
    Does NOT auto-close or alter baseline entry, Z-score, TP, SL, or lot sizing.
    """
    global _HEDGE_DIVERGENCE_COUNTERS

    if not active_js_positions:
        return

    main_positions = [p for p in active_js_positions if "HEDGE" not in str(p.comment).upper()]
    hedge_positions = [p for p in active_js_positions if "HEDGE" in str(p.comment).upper()]

    if not main_positions or not hedge_positions:
        return

    # Identify Part 3 position (comment containing TP3 or fallback to last main position)
    part3_positions = [p for p in main_positions if "TP3" in str(p.comment).upper()]
    part3_pos = part3_positions[0] if part3_positions else main_positions[-1]
    hedge_pos = hedge_positions[0]

    main_sym = main_positions[0].symbol.upper().split('.')[0]
    hedge_sym = hedge_pos.symbol.upper().split('.')[0]
    pair_key = f"{main_sym}/{hedge_sym}"

    # Price tracking: Part 3 Entry/Current Price vs Hedge Entry/Current Price
    entry_p3 = float(part3_pos.price_open) if hasattr(part3_pos, 'price_open') and part3_pos.price_open else 1.0
    curr_p3 = float(part3_pos.price_current) if hasattr(part3_pos, 'price_current') and part3_pos.price_current else entry_p3
    ret_p3 = ((curr_p3 - entry_p3) / entry_p3) if entry_p3 > 0 else 0.0

    entry_h = float(hedge_pos.price_open) if hasattr(hedge_pos, 'price_open') and hedge_pos.price_open else 1.0
    curr_h = float(hedge_pos.price_current) if hasattr(hedge_pos, 'price_current') and hedge_pos.price_current else entry_h
    ret_h = ((curr_h - entry_h) / entry_h) if entry_h > 0 else 0.0

    # PnL accounting: 3 Main Orders Sum vs 1 Hedge Order
    main_pnl = sum(float(p.profit) for p in main_positions)
    hedge_pnl = sum(float(p.profit) for p in hedge_positions)
    net_pnl = main_pnl + hedge_pnl

    is_ineffective = False
    status_str = "HEDGE EFFECTIVE (Normal Risk Offset)"

    # Price-based & PnL-based divergence evaluation
    # Condition 1: Both Part-3 and Hedge prices move in adverse directions simultaneously
    is_part3_adverse = (part3_pos.type == 0 and curr_p3 < entry_p3) or (part3_pos.type == 1 and curr_p3 > entry_p3)
    is_hedge_adverse = (hedge_pos.type == 0 and curr_h < entry_h) or (hedge_pos.type == 1 and curr_h > entry_h)

    if is_part3_adverse and is_hedge_adverse:
        is_ineffective = True
        status_str = f"HEDGE DIVERGENCE | Part-3 P ({entry_p3:.5f}->{curr_p3:.5f}) & Hedge P ({entry_h:.5f}->{curr_h:.5f}) both adverse!"

    # Condition 2: Double-sided PnL loss
    elif main_pnl < -2.0 and hedge_pnl < -2.0:
        is_ineffective = True
        status_str = "HEDGE DIVERGENCE (Double-Sided Loss)"

    # Condition 3: Hedge loss severely over-drags main leg profit
    elif net_pnl < -5.0 and hedge_pnl < 0 and abs(hedge_pnl) > (1.3 * max(0.1, main_pnl)):
        is_ineffective = True
        status_str = "HEDGE INEFFECTIVE (Hedge Over-Dragging Main Profit)"

    log_msg = (
        f"HEDGE MONITOR | Main: {main_sym} | Hedge: {hedge_sym} | "
        f"Part3 P: {entry_p3:.5f}->{curr_p3:.5f} ({ret_p3*100:+.2f}%) | "
        f"Hedge P: {entry_h:.5f}->{curr_h:.5f} ({ret_h*100:+.2f}%) | "
        f"Main PnL: {main_pnl:+.2f} | Hedge PnL: {hedge_pnl:+.2f} | Net PnL: {net_pnl:+.2f} | "
        f"Status: {status_str}"
    )

    if is_ineffective:
        _HEDGE_DIVERGENCE_COUNTERS[pair_key] = _HEDGE_DIVERGENCE_COUNTERS.get(pair_key, 0) + 1
        logger.warning(log_msg)
    else:
        _HEDGE_DIVERGENCE_COUNTERS[pair_key] = 0
        logger.info(log_msg)





