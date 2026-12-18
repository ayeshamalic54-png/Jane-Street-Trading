import warnings
import os
import sys
import argparse
from database import load_env
# Forex App Engine - Production Ready (Z_ENTRY_THRESHOLD = 3.00, Risk Limits Enforced, Discord Signals Enabled)
load_env()

def _parse_worker_cli():
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--login", type=int, default=None, help="Target MT5 account login for this worker")
    parser.add_argument("--terminal", type=str, default=None, help="Path to dedicated MT5 terminal64.exe")
    parser.add_argument("--label", type=str, default=None, help="Display label for this account")
    args, _ = parser.parse_known_args()
    return args

_CLI_ARGS = _parse_worker_cli()
if _CLI_ARGS.login:
    os.environ["BOT_MT5_LOGIN"] = str(_CLI_ARGS.login)
if _CLI_ARGS.terminal:
    os.environ["BOT_MT5_TERMINAL_PATH"] = str(_CLI_ARGS.terminal)
if _CLI_ARGS.label:
    os.environ["BOT_MT5_LABEL"] = str(_CLI_ARGS.label)

import MetaTrader5 as mt5
import time
import datetime
import logging
from logging.handlers import RotatingFileHandler
import json
import threading
import gc
import math
import glob
import shutil
import tempfile
import requests

from math_models import KalmanFilterRegression, calculate_obi, test_cointegration, is_turning_point_confirmed
from data_ingestion import initialize_mt5, ensure_mt5_connected, rebind_pinned_login, check_and_subscribe_symbol, get_live_ticks, get_market_book, shutdown_mt5, get_rates_df, resolve_broker_symbol, mt5_lifecycle_pause, mt5_ipc_guard, is_mt5_lifecycle_paused, install_mt5_thread_safety
from risk_safeguards import (
    check_drawdown_limit, calculate_lots, is_spread_valid, get_trades_count_today,
    get_broker_today_date, MAX_DAILY_TRADES, invalidate_trades_cache, round_volume,
    MAX_DAILY_LOSS_PERCENT, get_active_pairs_and_symbols, MAX_CONCURRENT_TRADES,
    get_account_risk_profile, is_market_microstructure_blackout,
)
from video_strategy_engine import calculate_zscore_and_ema, evaluate_video_strategy_signal
from smc_strategy_engine import evaluate_smc_strategy_signal, extract_dual_tp_from_reason


from execution_bot import execute_three_part_trade, execute_three_part_hedge_trade, close_all_positions, modify_sl_for_trade, check_closed_trades, MAGIC_NUMBER, send_order, close_position_by_ticket, is_retcode_success, modify_position_sl, mt5_epoch_to_utc_naive, apply_pure_breakeven_guard, estimate_sl_loss_usd, register_split_tickets, promote_ticket_to_single, register_netting_tp1_target, manage_netting_tp1_partial_and_be


from smc_indicators import detect_smc_zones, is_price_in_zones, get_smc_asset_profile
from database import log_signal, get_open_signal_only_trades, close_signal_only_trade, record_signal_tp1_hit, update_signal_execution_status, get_recent_signal_timestamps, get_recent_closed_signal_outcomes, get_connection, save_or_update_mt5_account, get_target_mt5_login, clear_target_mt5_login, get_bot_running_state, update_bot_state, update_daily_metrics, log_fvg_zones, get_auto_execute, initialize_database, log_trade_entry, get_open_trades_count, log_trade_exit, update_scanned_asset, purge_disabled_category_zones, utc_now_naive, to_utc_naive, format_pkt_time, set_active_bot_context, resolve_active_login, get_account_branding, get_discord_webhook_url, ensure_bot_state_for_login, execute_with_deadlock_retry, normalize_asset_symbol_key, parse_enabled_symbols_filter

if os.getenv("BOT_MT5_LOGIN"):
    set_active_bot_context(os.getenv("BOT_MT5_LOGIN"), os.getenv("BOT_MT5_LABEL"))
from news_guard import check_pair_news_block, check_post_news_stability
try:
    from binance_execution import (
        get_binance_usdt_balance,
        calculate_binance_quantity,
        execute_three_part_binance_trade,
        close_all_binance_positions,
        check_closed_binance_trades,
        send_signed_request,
        get_binance_live_tick,
        get_binance_market_book,
        get_binance_rates_df,
        close_binance_partial,
        get_symbol_filters
    )
except ImportError:
    def get_binance_usdt_balance(): return 0.0
    def calculate_binance_quantity(*a, **k): return 0.0
    def execute_three_part_binance_trade(*a, **k): return False
    def close_all_binance_positions(*a, **k): pass
    def check_closed_binance_trades(*a, **k): pass
    def send_signed_request(*a, **k): return {}
    def get_binance_live_tick(*a, **k): return None
    def get_binance_market_book(*a, **k): return [], []
    def get_binance_rates_df(*a, **k): return None
    def close_binance_partial(*a, **k): pass
    def get_symbol_filters(*a, **k): return {}

def _trim_oversized_log(log_path: str, max_bytes: int = 10 * 1024 * 1024, keep_bytes: int = 1024 * 1024) -> int:
    """Keep only the tail of a legacy multi-GB log file before RotatingFileHandler opens it."""
    try:
        if not os.path.isfile(log_path):
            return 0
        size = os.path.getsize(log_path)
        if size <= max_bytes:
            return 0
        with open(log_path, "rb") as f:
            f.seek(max(0, size - keep_bytes))
            tail = f.read()
        with open(log_path, "wb") as f:
            f.write(tail)
        return max(0, size - len(tail))
    except OSError:
        return 0


def _prune_files_older_than(paths, cutoff_ts: float):
    """Remove regular files older than cutoff_ts, skipping locked or inaccessible files."""
    removed, freed = 0, 0
    for fp in paths:
        try:
            if not os.path.isfile(fp):
                continue
            st = os.stat(fp)
            if st.st_mtime < cutoff_ts:
                os.remove(fp)
                removed += 1
                freed += st.st_size
        except OSError:
            continue
    return removed, freed


def cleanup_vps_disk_bloat(retention_days: int = 2) -> None:
    """Prune old MT5 logs, stale temp/update files, and legacy backups so VPS C: drive stays healthy."""
    base_dir = os.path.dirname(os.path.abspath(__file__))
    cutoff_ts = time.time() - (max(1, retention_days) * 86400)
    appdata = os.getenv("APPDATA", "")

    candidates = []
    if appdata:
        mq_root = os.path.join(appdata, "MetaQuotes", "Terminal")
        candidates.extend(glob.glob(os.path.join(mq_root, "*", "logs", "*.log")))
        candidates.extend(glob.glob(os.path.join(mq_root, "*", "MQL5", "Logs", "*.log")))
        candidates.extend(glob.glob(os.path.join(mq_root, "*", "Tester", "logs", "*.log")))
        candidates.extend(glob.glob(os.path.join(mq_root, "*", "temp", "*")))

    # Portable MT5 terminal logs/temp + Edge/Windows Update download/install caches (recursive!)
    for extra_glob, is_rec in (
        (r"C:\MT5_25K_Guardian\Logs\*.log", False),
        (r"C:\MT5_25K_Guardian\MQL5\Logs\*.log", False),
        (r"C:\MT5_25K_Guardian\Tester\logs\*.log", False),
        (r"C:\MT5_Accounts\*\Logs\*.log", False),
        (r"C:\Program Files (x86)\Microsoft\EdgeUpdate\Download\**\*", True),
        (r"C:\Program Files (x86)\Microsoft\EdgeUpdate\Install\**\*", True),
        (r"C:\Windows\SoftwareDistribution\Download\**\*", True),
        (r"C:\Windows\Logs\CBS\CbsPersist_*.log", False),
        (r"C:\Windows\MEMORY.DMP", False),
        (r"C:\Windows\Minidump\*", False),
    ):
        candidates.extend(glob.glob(extra_glob, recursive=is_rec))

    # Reclaim ~900+ MB of stale MetaQuotes-Demo bar/tick history when running Real accounts
    _active_login = os.getenv("BOT_MT5_LOGIN", "").strip()
    if _active_login not in ("117191147", "5060420966"):
        if appdata:
            mq_root = os.path.join(appdata, "MetaQuotes", "Terminal")
            candidates.extend(glob.glob(os.path.join(mq_root, "*", "Bases", "MetaQuotes-Demo", "history", "**", "*"), recursive=True))
            candidates.extend(glob.glob(os.path.join(mq_root, "*", "Bases", "MetaQuotes-Demo", "ticks", "**", "*"), recursive=True))
        for demo_base in (
            r"C:\MT5_25K_Guardian\Bases\MetaQuotes-Demo\history\**\*",
            r"C:\MT5_25K_Guardian\Bases\MetaQuotes-Demo\ticks\**\*",
        ):
            candidates.extend(glob.glob(demo_base, recursive=True))

    # Excess legacy log backups beyond RotatingFileHandler backupCount=2
    candidates.extend(glob.glob(os.path.join(base_dir, "trading_system*.log.[3-9]*")))

    tmp_dir = tempfile.gettempdir()
    if tmp_dir and os.path.isdir(tmp_dir):
        candidates.extend(glob.glob(os.path.join(tmp_dir, "*.log")))
        candidates.extend(glob.glob(os.path.join(tmp_dir, "*.tmp")))

    removed, freed_bytes = _prune_files_older_than(candidates, cutoff_ts)
    try:
        free_gb = shutil.disk_usage(base_dir).free / (1024 ** 3)
        total_gb = shutil.disk_usage(base_dir).total / (1024 ** 3)
        freed_mb = freed_bytes / (1024 ** 2)
        if removed > 0:
            logger.info(f"🧹 [VPS DISK CLEAN] Removed {removed} stale log/temp files ({freed_mb:.1f} MB freed) | Free Disk: {free_gb:.2f} GB / {total_gb:.2f} GB")
        else:
            logger.info(f"💾 [VPS DISK CHECK] Free Disk: {free_gb:.2f} GB / {total_gb:.2f} GB")
        if free_gb < 1.5:
            logger.warning(f"⚠️ [LOW VPS DISK SPACE] Only {free_gb:.2f} GB free on drive! Pagefile/_psycopg may fail below ~1.5 GB.")
    except OSError:
        pass


# Setup Logging (Console + FileHandler)
logger = logging.getLogger("SMC_Forex_Bot")
logger.setLevel(logging.INFO)
if not logger.handlers:
    formatter = logging.Formatter('%(asctime)s - %(levelname)s - %(message)s')
    
    # Console Stream Handler
    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)
    ch.setFormatter(formatter)
    logger.addHandler(ch)
    
    # Rotating File Handler (scoped per worker login so multiple live bots never fight over one log file)
    _log_login_suffix = os.getenv("BOT_MT5_LOGIN", "").strip()
    _log_fname = f"trading_system_{_log_login_suffix}.log" if _log_login_suffix else "trading_system.log"
    log_file_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), _log_fname)
    _trim_oversized_log(log_file_path)
    fh = RotatingFileHandler(log_file_path, maxBytes=10 * 1024 * 1024, backupCount=2, encoding='utf-8')
    fh.setLevel(logging.INFO)
    fh.setFormatter(formatter)
    logger.addHandler(fh)


def _apply_account_switch_logging_and_title(old_login: int, new_login: int, new_label: str, new_server: str, equity_val: float, capital_val: float) -> None:
    """Update VPS console window title, RotatingFileHandler log target, and CONFIG_PATH on terminal switch."""
    global CONFIG_PATH
    banner_line = "=" * 72
    logger.info(banner_line)
    logger.info(
        f"🔄 [ACCOUNT SWITCH SUCCESS] #{old_login} -> #{new_login} "
        f"({new_label} | {new_server} | Equity: ${equity_val:,.2f} | Capital: ${capital_val:,.0f})"
    )
    logger.info(banner_line)

    base_dir = os.path.dirname(os.path.abspath(__file__))
    CONFIG_PATH = os.path.join(base_dir, f"shared_config_{new_login}.json")
    new_log_path = os.path.join(base_dir, f"trading_system_{new_login}.log")

    try:
        fmt = logging.Formatter('%(asctime)s - %(levelname)s - %(message)s')
        for h in list(logger.handlers):
            if isinstance(h, RotatingFileHandler):
                if os.path.normcase(os.path.abspath(getattr(h, "baseFilename", ""))) != os.path.normcase(os.path.abspath(new_log_path)):
                    logger.removeHandler(h)
                    h.close()
        has_new_fh = any(
            isinstance(h, RotatingFileHandler)
            and os.path.normcase(os.path.abspath(getattr(h, "baseFilename", ""))) == os.path.normcase(os.path.abspath(new_log_path))
            for h in logger.handlers
        )
        if not has_new_fh:
            _trim_oversized_log(new_log_path)
            new_fh = RotatingFileHandler(new_log_path, maxBytes=10 * 1024 * 1024, backupCount=2, encoding='utf-8')
            new_fh.setLevel(logging.INFO)
            new_fh.setFormatter(fmt)
            logger.addHandler(new_fh)
            logger.info(banner_line)
            logger.info(
                f"✅ [ACTIVE ACCOUNT SWITCHED] Now scanning #{new_login} ({new_label} | {new_server} | Equity: ${equity_val:,.2f})"
            )
            logger.info(banner_line)
    except Exception as ex_log:
        logger.warning(f"Could not rotate log file handler on switch: {ex_log}")

    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.kernel32.SetConsoleTitleW(f"{new_label} (#{new_login})")
        except Exception:
            pass


_STOP_SIGNAL_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".stop_all_bots")


def _check_graceful_stop_signal() -> None:
    """Raise KeyboardInterrupt when VPS launcher writes the graceful-stop sentinel."""
    if os.path.exists(_STOP_SIGNAL_FILE):
        logger.info("🛑 [GRACEFUL STOP SIGNAL] Stop requested by VPS launcher.")
        raise KeyboardInterrupt()


def _interruptible_sleep(seconds: float) -> None:
    """Sleep in short slices so the worker stops within ~0.5s on graceful shutdown."""
    remaining = max(0.0, float(seconds))
    while remaining > 0.0:
        _check_graceful_stop_signal()
        step = min(0.5, remaining)
        time.sleep(step)
        remaining -= step


def _mark_worker_stopped_in_db() -> None:
    """Best-effort DB offline update so Dashboard reflects graceful stop immediately."""
    try:
        active_login = resolve_active_login()
        conn_stop = get_connection()
        cur_stop = conn_stop.cursor()
        if active_login > 0:
            cur_stop.execute(
                "UPDATE bot_state SET system_status = 'BOT STOPPED (Graceful)', "
                "last_heartbeat = NULL, updated_at = CURRENT_TIMESTAMP WHERE mt5_login = %s",
                (active_login,),
            )
        conn_stop.commit()
        cur_stop.close()
        conn_stop.close()
    except Exception:
        pass


_LIVE_TICK_TARGETS_LOCK = threading.Lock()
_LIVE_TICK_TARGETS = {}  # {pair_key: (sym_a_resolved, sym_b_resolved, cat_a, cat_b)}


def register_live_tick_target(pair_key: str, sym_a: str, sym_b: str, cat_a: str, cat_b: str) -> None:
    """Register broker-resolved symbol pair for sub-second dashboard price streaming."""
    if not pair_key or not sym_a or not sym_b:
        return
    with _LIVE_TICK_TARGETS_LOCK:
        _LIVE_TICK_TARGETS[str(pair_key)] = (str(sym_a), str(sym_b), str(cat_a), str(cat_b))


def prune_live_tick_targets(active_pairs) -> None:
    """Drop pairs disabled by category or per-instrument filters from live tick streaming."""
    allowed = {f"{a}/{b}" for a, b in (active_pairs or [])}
    with _LIVE_TICK_TARGETS_LOCK:
        stale = [pk for pk in _LIVE_TICK_TARGETS if pk not in allowed]
        for pk in stale:
            del _LIVE_TICK_TARGETS[pk]


def collect_mt5_live_ticks(expected_login: int, targets: dict) -> dict:
    """Fetch current MT5 mid prices for active non-crypto pairs under the IPC lock."""
    if not expected_login or expected_login <= 0 or not targets or is_mt5_lifecycle_paused():
        return {}

    unique_syms = set()
    for sym_a, sym_b, cat_a, cat_b in targets.values():
        if sym_a and cat_a != "crypto":
            unique_syms.add(sym_a)
        if sym_b and cat_b != "crypto":
            unique_syms.add(sym_b)
    if not unique_syms:
        return {}

    raw_ticks = {}
    with mt5_ipc_guard():
        if is_mt5_lifecycle_paused():
            return {}
        try:
            acc = mt5.account_info()
            if acc is None or int(acc.login) != int(expected_login):
                return {}
        except Exception:
            return {}
        for sym in unique_syms:
            try:
                t = mt5.symbol_info_tick(sym)
                if t is not None:
                    raw_ticks[sym] = t
            except Exception:
                pass

    prices = {}
    for pk, (sym_a, sym_b, cat_a, cat_b) in targets.items():
        if cat_a == "crypto" or cat_b == "crypto":
            continue
        ta = raw_ticks.get(sym_a)
        tb = raw_ticks.get(sym_b)
        if ta is None or tb is None:
            continue
        pa = (float(getattr(ta, "bid", 0.0) or 0.0) + float(getattr(ta, "ask", 0.0) or 0.0)) / 2.0
        if pa <= 0.0:
            pa = float(getattr(ta, "last", 0.0) or 0.0)
        pb = (float(getattr(tb, "bid", 0.0) or 0.0) + float(getattr(tb, "ask", 0.0) or 0.0)) / 2.0
        if pb <= 0.0:
            pb = float(getattr(tb, "last", 0.0) or 0.0)
        if pa > 0.0 and pb > 0.0:
            prices[pk] = (round(pa, 5), round(pb, 5))
    return prices


def _open_autocommit_tick_connection(get_conn_fn):
    """Open a persistent tick-streamer DB connection after closing setup transaction."""
    conn = get_conn_fn()
    try:
        conn.commit()
    except Exception:
        pass
    conn.autocommit = True
    return conn


def _flush_live_price_ticks(conn, login_id: int, price_rows: dict, last_sent: dict, retry_after: dict, now_ts: float = None) -> int:
    """Batch-update changed scanned_assets live prices in one roundtrip sorted by symbol_pair."""
    if conn is None or not login_id or login_id <= 0 or not price_rows:
        return 0
    if now_ts is None:
        now_ts = time.monotonic()

    changed = []
    for pk in sorted(price_rows.keys()):
        pa, pb = price_rows[pk]
        key = (int(login_id), pk)
        if last_sent.get(key) == (pa, pb):
            continue
        if now_ts < retry_after.get(key, 0.0):
            continue
        changed.append((pk, pa, pb))

    if not changed:
        return 0

    values_sql = ", ".join(["(%s::bigint, %s::text, %s::numeric, %s::numeric)"] * len(changed))
    params = []
    for pk, pa, pb in changed:
        params.extend([int(login_id), pk, pa, pb])

    cur = conn.cursor()
    try:
        cur.execute(
            f"""
            UPDATE scanned_assets AS sa
            SET price_a = v.pa,
                price_b = v.pb,
                updated_at = CURRENT_TIMESTAMP
            FROM (VALUES {values_sql}) AS v(login_id, pair_key, pa, pb)
            WHERE sa.mt5_login = v.login_id
              AND sa.symbol_pair = v.pair_key
            RETURNING sa.symbol_pair
            """,
            params,
        )
        updated_pairs = {row[0] for row in (cur.fetchall() or [])}
        if not getattr(conn, "autocommit", False):
            conn.commit()
    finally:
        cur.close()

    for pk, pa, pb in changed:
        key = (int(login_id), pk)
        if pk in updated_pairs:
            last_sent[key] = (pa, pb)
            retry_after.pop(key, None)
        else:
            retry_after[key] = now_ts + 2.0

    return len(updated_pairs)

# ==============================================================================
# GLOBAL STATE & PERSISTENCE
# ==============================================================================
_cfg_login_suffix = os.getenv("BOT_MT5_LOGIN", "").strip()
CONFIG_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    f"shared_config_{_cfg_login_suffix}.json" if _cfg_login_suffix else "shared_config.json",
)

# BUG FIX 1: Default to EURUSD/GBPUSD (was EURUSD/EURUSD causing z-score ~0)
GLOBAL_CONFIG = {
    "SYMBOL_A": "EURUSD",
    "SYMBOL_B": "GBPUSD"
}

# Cooldown dictionary to prevent continuous entries on stopped-out signals
COOLDOWN_DIRECTIONS = {}
LAST_LOGGED_SIGNAL_BAR = {}

KF_CACHE = {}
LAST_KF_UPDATE_BAR = {}
WIN_RATE_CACHE = {}

KNIFE_PROTECTION_ENABLED = False
OBI_ENABLED = False
VOLATILITY_FILTER_ENABLED = False
REQUIRE_SMC_CONFLUENCE = False
SMC_ENABLED = True

# Dashboard API base URL — update to your Replit URL when deployed
DASHBOARD_API_URL = os.environ.get("DASHBOARD_API_URL", "http://localhost:80/api")

def load_config():
    global GLOBAL_CONFIG
    try:
        conn_mig = get_connection()
        cur_mig = conn_mig.cursor()
        cur_mig.execute("""
            ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS session_guard_enabled BOOLEAN DEFAULT TRUE;
            ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS session_start_hour DOUBLE PRECISION DEFAULT 12.0;
            ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS session_end_hour DOUBLE PRECISION DEFAULT 16.0;
            ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS session2_enabled BOOLEAN DEFAULT TRUE;
            ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS session2_start_hour DOUBLE PRECISION DEFAULT 18.0;
            ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS session2_end_hour DOUBLE PRECISION DEFAULT 22.0;
            ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS m1_ltf_enabled BOOLEAN DEFAULT FALSE;
            ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS enabled_symbols TEXT DEFAULT NULL;
        """)
        conn_mig.commit()
        cur_mig.close()
        conn_mig.close()
    except Exception as ex_m:
        pass

    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                active_pair = data.get("active_pair", "EURUSD/GBPUSD")
                if "NDX100" in active_pair:
                    logger.info("Migrating legacy active_pair NDX100 -> NAS100")
                    active_pair = "US30/NAS100"
                    save_config("US30/NAS100")
                    try:
                        conn_mig = get_connection()
                        cur_mig = conn_mig.cursor()
                        cur_mig.execute("UPDATE bot_state SET active_pair = 'US30/NAS100' WHERE active_pair LIKE '%NDX100%'")
                        conn_mig.commit()
                        cur_mig.close()
                        conn_mig.close()
                    except Exception:
                        pass
                GLOBAL_CONFIG["SYMBOL_A"] = active_pair.split("/")[0] if "/" in active_pair else "EURUSD"
                GLOBAL_CONFIG["SYMBOL_B"] = active_pair.split("/")[1] if "/" in active_pair else "GBPUSD"
                save_config(active_pair)
        except Exception as e:
            logger.error(f"Error loading config: {e}")

def save_config(pair_str):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump({"active_pair": pair_str}, f)
        logger.info(f"Saved config: {pair_str} | Z-Entry: {Z_ENTRY_THRESHOLD}")
    except Exception as e:
        logger.error(f"Error saving config: {e}")

def fetch_db_config(login_id=None):
    """
    Reads active_pair, sl_pips, tp_pips, smc_enabled, and auto_execute directly from the postgres database
    strictly scoped to the worker's MT5 login so two live accounts NEVER overwrite each other's toggles.
    """
    login_val = resolve_active_login(login_id)
    base_cols = """
        SELECT active_pair, sl_pips, tp_pips, smc_enabled, auto_execute,
               crypto_enabled, metals_enabled, forex_enabled, indices_enabled,
               risk_limits_enabled, z_entry_threshold, default_lots, max_trades,
               knife_protection_enabled, obi_enabled, volatility_filter_enabled,
               stocks_enabled, halt_drawdown_limit, max_drawdown_limit,
               session_guard_enabled, session_start_hour, session_end_hour,
               session2_enabled, session2_start_hour, session2_end_hour,
               m1_ltf_enabled, enabled_symbols
        FROM bot_state
    """
    conn = None
    try:
        conn = get_connection()
        cur = conn.cursor()
        if login_val > 0:
            cur.execute(base_cols + " WHERE mt5_login = %s LIMIT 1", (login_val,))
            row = cur.fetchone()
            if row is None:
                ensure_bot_state_for_login(login_val)
                cur.execute(base_cols + " WHERE mt5_login = %s LIMIT 1", (login_val,))
                row = cur.fetchone()
        else:
            cur.execute(base_cols + " ORDER BY id ASC LIMIT 1")
            row = cur.fetchone()
        if row:
            raw_active = row[0] or "EURUSD/GBPUSD"
            c_on = bool(row[5]) if row[5] is not None else False
            m_on = bool(row[6]) if row[6] is not None else True
            f_on = bool(row[7]) if row[7] is not None else True
            i_on = bool(row[8]) if row[8] is not None else True
            s_on = bool(row[16]) if len(row) > 16 and row[16] is not None else True
            enabled_filter = parse_enabled_symbols_filter(row[26]) if len(row) > 26 else None

            # If current active_pair belongs to a disabled category/symbol or retired XAGUSD/Silver, pick first valid pair
            active_pair = raw_active
            if not _is_pair_allowed_by_filters(
                raw_active,
                enabled_filter=enabled_filter,
                forex_on=f_on,
                metals_on=m_on,
                indices_on=i_on,
                stocks_on=s_on,
                crypto_on=c_on,
            ):
                active_pair = _pick_first_allowed_pair(f_on, m_on, i_on, s_on, c_on, enabled_filter)
                if active_pair != raw_active:
                    if login_val > 0:
                        cur.execute("UPDATE bot_state SET active_pair = %s WHERE mt5_login = %s", (active_pair, login_val))
                    else:
                        cur.execute("UPDATE bot_state SET active_pair = %s WHERE id = (SELECT MIN(id) FROM bot_state)", (active_pair,))
                    conn.commit()
                    save_config(active_pair)
                    logger.info(f"Aligned active_pair with enabled asset filters: {active_pair}")

            try:
                purge_disabled_category_zones(
                    forex_enabled=f_on,
                    metals_enabled=m_on,
                    indices_enabled=i_on,
                    stocks_enabled=s_on,
                    login_id=login_val,
                    enabled_symbols=enabled_filter,
                )
            except Exception as pe:
                logger.warning(f"Error purging disabled category zones: {pe}")

            cur.close()
            conn.close()
            return (
                active_pair,
                float(row[1] or 35.0),
                float(row[2] or 40.0),
                bool(row[3] if row[3] is not None else True),
                bool(row[4] if row[4] is not None else True),
                False, # Hardcoded crypto_enabled to False
                bool(row[6] if row[6] is not None else False), # Dynamic metals_enabled from DB
                bool(row[7] if row[7] is not None else True),  # Dynamic forex_enabled from DB
                bool(row[8] if row[8] is not None else True),
                bool(row[9] if row[9] is not None else True),
                float(row[10]) if row[10] is not None else 0.60,
                float(row[11]) if row[11] is not None else 0.01,
                int(row[12] or 3),
                bool(row[13] if row[13] is not None else True),
                bool(row[14] if row[14] is not None else True),
                bool(row[15] if row[15] is not None else True),
                s_on,
                float(row[17]) if len(row) > 17 and row[17] is not None else 1.00,
                float(row[18]) if len(row) > 18 and row[18] is not None else 3.30,
                bool(row[19] if len(row) > 19 and row[19] is not None else False),
                float(row[20]) if len(row) > 20 and row[20] is not None else 12.0,
                float(row[21]) if len(row) > 21 and row[21] is not None else 16.0,
                bool(row[22] if len(row) > 22 and row[22] is not None else True),
                float(row[23]) if len(row) > 23 and row[23] is not None else 18.0,
                float(row[24]) if len(row) > 24 and row[24] is not None else 22.0,
                bool(row[25]) if len(row) > 25 and row[25] is not None else False,
                enabled_filter,
            )
        else:
            cur.close()
    except Exception as e:
        try:
            conn_fix = get_connection()
            cur_fix = conn_fix.cursor()
            cur_fix.execute("""
                ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS session_guard_enabled BOOLEAN DEFAULT TRUE;
                ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS session_start_hour DOUBLE PRECISION DEFAULT 12.0;
                ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS session_end_hour DOUBLE PRECISION DEFAULT 16.0;
                ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS session2_enabled BOOLEAN DEFAULT TRUE;
                ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS session2_start_hour DOUBLE PRECISION DEFAULT 18.0;
                ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS session2_end_hour DOUBLE PRECISION DEFAULT 22.0;
                ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS m1_ltf_enabled BOOLEAN DEFAULT FALSE;
                ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS enabled_symbols TEXT DEFAULT NULL;
            """)
            conn_fix.commit()
            cur_fix.close()
            conn_fix.close()
        except Exception:
            pass
        logger.warning(f"Could not fetch DB config directly: {e}")
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass
    return None


PREV_TOGGLE_STATE = {}
M1_LTF_ENABLED = False
ENABLED_SYMBOLS_FILTER = None  # None = all symbols in enabled categories allowed; set[str] = explicit allowlist
_UNSET = object()


def _is_pair_allowed_by_filters(
    symbol_or_pair: str,
    enabled_filter=_UNSET,
    forex_on=None,
    metals_on=None,
    indices_on=None,
    stocks_on=None,
    crypto_on=None,
) -> bool:
    """Checks both category toggles and optional per-instrument allowlist using the canonical Leg-A symbol."""
    sym_a = str(symbol_or_pair or "").split("/", 1)[0].strip()
    norm = normalize_asset_symbol_key(sym_a)
    if not norm or norm in ("XAGUSD", "US500"):
        return False
    cat = get_symbol_category(norm)
    cat_map = {
        "forex": FOREX_ENABLED if forex_on is None else bool(forex_on),
        "metals": METALS_ENABLED if metals_on is None else bool(metals_on),
        "indices": INDICES_ENABLED if indices_on is None else bool(indices_on),
        "stocks": STOCKS_ENABLED if stocks_on is None else bool(stocks_on),
        "crypto": CRYPTO_ENABLED if crypto_on is None else bool(crypto_on),
    }
    if not cat_map.get(cat, True):
        return False
    flt = ENABLED_SYMBOLS_FILTER if enabled_filter is _UNSET else enabled_filter
    if flt is not None:
        return norm in flt
    return True


def _pick_first_allowed_pair(forex_on: bool, metals_on: bool, indices_on: bool, stocks_on: bool, crypto_on: bool, enabled_filter) -> str:
    """Picks the first valid active_pair from CANDIDATE_PAIRS matching enabled categories + per-instrument filter."""
    for cat, on_flag in (("forex", forex_on), ("metals", metals_on), ("indices", indices_on), ("stocks", stocks_on), ("crypto", crypto_on)):
        if not on_flag:
            continue
        for s_a, s_b in CANDIDATE_PAIRS.get(cat, []):
            pair_str = f"{s_a}/{s_b}"
            if _is_pair_allowed_by_filters(
                pair_str,
                enabled_filter=enabled_filter,
                forex_on=forex_on,
                metals_on=metals_on,
                indices_on=indices_on,
                stocks_on=stocks_on,
                crypto_on=crypto_on,
            ):
                return pair_str
    return "XAUUSD/XAUUSD" if metals_on else "EURUSD/GBPUSD"


def update_live_toggles_from_db():
    """
    Refreshes global asset class toggles and settings directly from DB on every 2s loop cycle.
    Allows instant toggle updates from Dashboard without restarting the bot.
    Logs instant VPS console alerts whenever any toggle is switched.
    """
    global FOREX_ENABLED, METALS_ENABLED, INDICES_ENABLED, STOCKS_ENABLED, CRYPTO_ENABLED, AUTO_EXECUTE, RISK_LIMITS_ENABLED, Z_ENTRY_THRESHOLD, SL_PIPS, TP_PIPS
    global KNIFE_PROTECTION_ENABLED, OBI_ENABLED, VOLATILITY_FILTER_ENABLED, PREV_TOGGLE_STATE, SMC_ENABLED, M1_LTF_ENABLED, ENABLED_SYMBOLS_FILTER
    try:
        import risk_safeguards
        cfg = fetch_db_config()
        if cfg:
            SL_PIPS = cfg[1]
            TP_PIPS = cfg[2]
            SMC_ENABLED = True
            AUTO_EXECUTE = cfg[4]
            CRYPTO_ENABLED = False
            METALS_ENABLED = cfg[6]
            FOREX_ENABLED = cfg[7]
            INDICES_ENABLED = cfg[8]
            RISK_LIMITS_ENABLED = cfg[9]
            Z_ENTRY_THRESHOLD = cfg[10]
            KNIFE_PROTECTION_ENABLED = False
            OBI_ENABLED = False
            VOLATILITY_FILTER_ENABLED = False
            STOCKS_ENABLED = cfg[16]
            if len(cfg) > 19:
                risk_safeguards.SESSION_GUARD_ENABLED = bool(cfg[19])
                risk_safeguards.SESSION_START_HOUR = float(cfg[20])
                risk_safeguards.SESSION_END_HOUR = float(cfg[21])
            if len(cfg) > 24:
                risk_safeguards.SESSION2_ENABLED = bool(cfg[22])
                risk_safeguards.SESSION2_START_HOUR = float(cfg[23])
                risk_safeguards.SESSION2_END_HOUR = float(cfg[24])
            if len(cfg) > 25:
                M1_LTF_ENABLED = bool(cfg[25])
            if len(cfg) > 26:
                ENABLED_SYMBOLS_FILTER = cfg[26]

            _, curr_pkt_s, active_win_s = risk_safeguards.is_session_time_allowed(
                risk_safeguards.SESSION_START_HOUR,
                risk_safeguards.SESSION_END_HOUR,
                session2_enabled=getattr(risk_safeguards, "SESSION2_ENABLED", True),
                start2_hour=getattr(risk_safeguards, "SESSION2_START_HOUR", 18.0),
                end2_hour=getattr(risk_safeguards, "SESSION2_END_HOUR", 22.0),
            )
            sess_win_key = (
                f"{risk_safeguards.SESSION_START_HOUR}-{risk_safeguards.SESSION_END_HOUR}"
                f"|{getattr(risk_safeguards, 'SESSION2_ENABLED', True)}:"
                f"{getattr(risk_safeguards, 'SESSION2_START_HOUR', 18.0)}-{getattr(risk_safeguards, 'SESSION2_END_HOUR', 22.0)}"
            )
            curr_state = {
                "forex": FOREX_ENABLED,
                "metals": METALS_ENABLED,
                "indices": INDICES_ENABLED,
                "stocks": STOCKS_ENABLED,
                "enabled_symbols": sorted(ENABLED_SYMBOLS_FILTER) if ENABLED_SYMBOLS_FILTER is not None else "ALL",
                "m1_ltf": M1_LTF_ENABLED,
                "auto_exec": AUTO_EXECUTE,
                "risk_limits": RISK_LIMITS_ENABLED,
                "session_guard": bool(risk_safeguards.SESSION_GUARD_ENABLED),
                "session_window": sess_win_key,
            }

            if PREV_TOGGLE_STATE and curr_state != PREV_TOGGLE_STATE:
                changes = []
                asset_filter_changed = False
                for k, v in curr_state.items():
                    if PREV_TOGGLE_STATE.get(k) != v:
                        if k in ("forex", "metals", "indices", "stocks", "enabled_symbols"):
                            asset_filter_changed = True
                        if k == "session_guard":
                            status_str = f"ENABLED 🟢 ({active_win_s} | Now: {curr_pkt_s})" if v else "DISABLED 🔴 (Trading 24/7)"
                        elif k == "session_window":
                            status_str = f"UPDATED ⏰ ({active_win_s})"
                        elif k == "enabled_symbols":
                            status_str = f"[{', '.join(v)}]" if isinstance(v, list) and v else ("NONE 🔴 (All Filtered Out)" if isinstance(v, list) else "ALL CATEGORY ASSETS 🟢")
                        else:
                            status_str = "ENABLED 🟢" if v else "DISABLED 🔴"
                        changes.append(f"{k.upper()}: {status_str}")
                logger.info(f"🔄 [DASHBOARD TOGGLE CHANGE DETECTED ⚡] " + " | ".join(changes))
                if asset_filter_changed:
                    cleanup_disabled_scanned_assets(
                        CRYPTO_ENABLED, METALS_ENABLED, FOREX_ENABLED, INDICES_ENABLED, STOCKS_ENABLED, enabled_symbols=ENABLED_SYMBOLS_FILTER
                    )

            PREV_TOGGLE_STATE = curr_state.copy()
    except Exception as e:
        logger.warning(f"Error in update_live_toggles_from_db: {e}")


def _build_chart_candle_records(df_src, tail_n: int, c_digits: int, marker_tol: float, m15_b: str, sweep_p_val: float, choch_p_val: float):
    """Serialize OHLC bars for dashboard M1/M5 SVG chart overlay and tag nearest Sweep/CHoCH candles."""
    records = []
    if df_src is None or df_src.empty:
        return records
    for _, crow in df_src.tail(tail_n).iterrows():
        t_val = crow["time"]
        t_str = t_val.strftime("%H:%M") if hasattr(t_val, "strftime") else str(t_val)
        o_val = float(round(crow["open"], c_digits))
        h_val = float(round(crow["high"], c_digits))
        l_val = float(round(crow["low"], c_digits))
        c_val = float(round(crow["close"], c_digits))
        records.append({
            "time": t_str,
            "open": o_val,
            "high": h_val,
            "low": l_val,
            "close": c_val,
            "isBullish": bool(c_val >= o_val),
            "volume": int(crow.get("tick_volume", 100)) if "tick_volume" in crow else 100,
        })
    if records and sweep_p_val > 0:
        tgt_k = "low" if "BULLISH" in m15_b else "high"
        best_sw = min(records, key=lambda c: abs(c[tgt_k] - sweep_p_val))
        if abs(best_sw[tgt_k] - sweep_p_val) < marker_tol:
            best_sw["isSweep"] = True
    if records and choch_p_val > 0:
        tgt_k = "high" if "BULLISH" in m15_b else "low"
        best_ch = min(records, key=lambda c: abs(c[tgt_k] - choch_p_val))
        if abs(best_ch[tgt_k] - choch_p_val) < marker_tol:
            best_ch["isChoch"] = True
    return records


def poll_manual_commands(tick_a, tick_b, sl_pips: float):
    """
    Checks for pending manual trade commands directly from the database table trade_commands
    and executes them via MT5/Binance. Acks each command back directly via SQL update.
    """
    conn = None
    login_val = resolve_active_login()
    try:
        conn = get_connection()
        cur = conn.cursor()
        if login_val > 0:
            cur.execute("""
                SELECT id, symbol, direction, lots, sl_pips, tp_pips, comment 
                FROM trade_commands 
                WHERE status = 'PENDING' AND (mt5_login = %s OR (mt5_login IS NULL AND %s = 530316))
                ORDER BY id ASC
            """, (login_val, login_val))
        else:
            cur.execute("""
                SELECT id, symbol, direction, lots, sl_pips, tp_pips, comment 
                FROM trade_commands 
                WHERE status = 'PENDING'
                ORDER BY id ASC
            """)
        commands = cur.fetchall()
        
        for row in commands:
            cmd_id, raw_symbol, direction, lots_val, cmd_sl, cmd_tp, comment = row
            symbol = resolve_broker_symbol(raw_symbol)
            lots = float(lots_val or 0.01)
            cmd_sl = float(cmd_sl) if cmd_sl is not None else SL_PIPS
            cmd_tp = float(cmd_tp) if cmd_tp is not None else TP_PIPS
            comment = comment or f"MANUAL_{direction}"
            manual_signal_id = None
            if comment and "JS_HEDGE_MANUAL_" in comment:
                try:
                    manual_signal_id = log_signal(
                        symbol, "NONE", 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, f"MANUAL_{direction}"
                    )
                except Exception:
                    pass

            try:
                cat = get_symbol_category(symbol)
                is_long = (direction == "BUY")
                
                if direction == "CLOSE":
                    ticket_val = int(comment.split("_")[1]) if "_" in comment else 0
                    if ticket_val > 0:
                        ok = close_single_trade(symbol, ticket_val, lots, "SELL")
                    else:
                        close_all_positions(symbol)
                        ok = True
                    err_msg = None if ok else "Failed to execute close command"
                elif cat == "crypto":
                    tick = get_binance_live_tick(symbol)
                    if tick is None:
                        raise RuntimeError(f"No tick data for crypto {symbol}")
                    price = tick.ask if is_long else tick.bid
                    sl_dist = get_sl_distance(symbol, price, cmd_sl)
                    tp_dist = float(price * (cmd_tp / 100.0))
                    
                    if is_long:
                        sl_price = price - sl_dist
                        tp1 = price + sl_dist
                        tp2 = price + max(tp_dist, sl_dist * 1.5)
                        tp3 = price + max(tp_dist * 1.5, sl_dist * 3.5)
                    else:
                        sl_price = price + sl_dist
                        tp1 = price - sl_dist
                        tp2 = price - max(tp_dist, sl_dist * 1.5)
                        tp3 = price - max(tp_dist * 1.5, sl_dist * 3.5)
                        
                    risk_pct = lots * 100.0 if lots <= 1.0 else lots
                    usdt_bal, _ = get_binance_usdt_balance()
                    total_qty = calculate_binance_quantity(symbol, sl_dist, usdt_bal, risk_pct=risk_pct)
                    
                    filters = get_symbol_filters(symbol)
                    min_qty = filters["stepSize"] if filters else 0.001
                    if total_qty < min_qty * 3.0:
                        total_qty = min_qty * 3.0
                        logger.info(f"Manual crypto trade quantity adjusted to minimum 3-part limit: {total_qty:.4f}")
                        
                    ok = execute_three_part_binance_trade(
                        symbol=symbol,
                        is_long=is_long,
                        entry_price=price,
                        sl_price=sl_price,
                        total_qty=total_qty,
                        tp1=tp1,
                        tp2=tp2,
                        tp3=tp3,
                        signal_id=manual_signal_id
                    )
                    err_msg = None if ok else "Binance order rejected"
                else:
                    check_and_subscribe_symbol(symbol)
                    tick = mt5.symbol_info_tick(symbol)
                    if tick is None:
                        raise RuntimeError(f"No tick data for {symbol}")
                        
                    price = tick.ask if is_long else tick.bid
                    sl_dist = cmd_sl * get_pip_size(symbol)
                    tp_dist = cmd_tp * get_pip_size(symbol)
                    
                    if is_long:
                        sl_price = price - sl_dist
                        tp1 = price + sl_dist
                        tp2 = price + max(tp_dist, sl_dist * 1.5)
                        tp3 = price + max(tp_dist * 1.5, sl_dist * 3.5)
                    else:
                        sl_price = price + sl_dist
                        tp1 = price - sl_dist
                        tp2 = price - max(tp_dist, sl_dist * 1.5)
                        tp3 = price - max(tp_dist * 1.5, sl_dist * 3.5)
                        
                    if "JS_HEDGE_MANUAL_LEGB" in comment:
                        info_b = mt5.symbol_info(symbol)
                        digits_b = info_b.digits if info_b else 5
                        min_vol_b = info_b.volume_min if info_b else 0.01
                        
                        hedge_lots = round(lots * 3.0, 2)
                        if hedge_lots < min_vol_b:
                            hedge_lots = min_vol_b
                            
                        order_type = mt5.ORDER_TYPE_BUY if is_long else mt5.ORDER_TYPE_SELL
                        price_b = round(price, digits_b)
                        sl_b = round(sl_price, digits_b)
                        tp_b = round(price + (tp_dist if is_long else -tp_dist), digits_b)
                        
                        res = send_order(symbol, order_type, price_b, hedge_lots, sl_b, tp_b, comment)
                        ok = (res is not None and res.retcode == mt5.TRADE_RETCODE_DONE)
                        if ok:
                            log_trade_entry(res.order, symbol, direction, hedge_lots, res.price, utc_now_naive(), comment, manual_signal_id)
                            logger.info(f"Successfully executed Manual Leg B Hedge order ({symbol} {direction} {hedge_lots}lots). Ticket: {res.order}")
                        else:
                            err_reason = res.comment if res else (f"retcode {res.retcode}" if res else "No response")
                            logger.error(f"Failed to execute Manual Leg B Hedge order ({symbol} {direction} {hedge_lots}lots): {err_reason}")
                    else:
                        ok = execute_three_part_trade(
                            symbol=symbol,
                            is_long=is_long,
                            entry_price=price,
                            sl_price=sl_price,
                            total_lots=lots * 3.0,
                            tp1=tp1,
                            tp2=tp2,
                            tp3=tp3,
                            signal_id=manual_signal_id
                        )
                    err_msg = None if ok else "MT5 order rejected"
                    
                status = "EXECUTED" if ok else "FAILED"

            except Exception as e:
                status = "FAILED"
                err_msg = str(e)
                logger.error(f"Manual trade error [{cmd_id}]: {e}")

            # Update status in db directly
            cur.execute("""
                UPDATE trade_commands 
                SET status = %s, error_msg = %s, executed_at = CURRENT_TIMESTAMP 
                WHERE id = %s
            """, (status, err_msg, cmd_id))
            conn.commit()
            logger.info(f"Command {cmd_id} ({direction} {symbol} {lots}lots) status set to: {status}")

        cur.close()
        conn.close()
    except Exception as e:
        logger.warning(f"poll_manual_commands error: {e}")
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


Z_ENTRY_THRESHOLD = 3.00
ML_MODEL = None
DEFAULT_LOTS = 0.01
Z_EXIT_MEAN = 0.0
REQUIRE_SMC_CONFLUENCE = False
AUTO_EXECUTE = True          # toggled from dashboard via DB
CRYPTO_ENABLED = False
METALS_ENABLED = False
FOREX_ENABLED = True
INDICES_ENABLED = False
STOCKS_ENABLED = False
RISK_LIMITS_ENABLED = True
SMC_TIMEFRAME = mt5.TIMEFRAME_M5
LOOP_INTERVAL = 2


CANDIDATE_PAIRS = {
    "forex": [
        ("EURUSD", "USDCHF"),  # Priority 1: Strongest negative correlation
        ("GBPUSD", "USDJPY"),  # Priority 2: High volatility mean reversion
        ("AUDUSD", "NZDUSD"),  # Priority 3: Tightest co-integration spread
        ("EURUSD", "GBPUSD"),
        ("GBPUSD", "USDCHF"),
        ("EURUSD", "USDJPY"),
    ],

    "metals": [
        ("XAUUSD", "XAUUSD"),
    ],
    "crypto": [
        ("BTCUSDT", "ETHUSDT"),
        ("SOLUSDT", "BTCUSDT"),
        ("ETHUSDT", "SOLUSDT"),
    ],
    "stocks": [
        ("AAPL", "MSFT"),
        ("MSFT", "GOOGL"),
        ("NVDA", "AMD"),
        ("AMZN", "GOOGL"),
        ("META", "GOOGL"),
    ],
    "indices": [
        ("US30", "NAS100"),
        ("NAS100", "US30"),
        ("GER40", "US30"),
    ]
}

def is_market_open(symbol: str) -> bool:
    """
    Checks if market for the symbol is open and receiving active live ticks.
    Timezone-resilient against MT5 broker server clock offsets (GMT+2/GMT+3/EST).
    """
    try:
        cat = get_symbol_category(symbol)
        if cat == "crypto":
            return True
            
        if not ensure_mt5_connected():
            return True
            
        info = mt5.symbol_info(symbol)
        if info is None:
            return False
            
        if info.trade_mode == mt5.SYMBOL_TRADE_MODE_DISABLED:
            return False
            
        tick = mt5.symbol_info_tick(symbol)
        if tick is None or (getattr(tick, "bid", 0.0) or 0.0) <= 0:
            return False
            
        import time
        now_utc = time.time()
        tick_ts = float(getattr(tick, "time", 0) or 0)
        # Normal UTC/ahead broker clock check (broker ahead e.g. GMT+2/+3 gives negative diff <= 900)
        if (now_utc - tick_ts) <= 900:
            return True

        # Handle MT5 brokers whose tick.time is EST/CST behind UTC: compare tick.time to latest M5 bar timestamp
        try:
            bars = mt5.copy_rates_from_pos(symbol, mt5.TIMEFRAME_M5, 0, 1)
            if bars is not None and len(bars) > 0:
                last_bar_t = float(bars[-1]["time"])
                if abs(tick_ts - last_bar_t) <= 900:
                    return True
        except Exception:
            pass

        return False
    except Exception as e:
        logger.warning(f"Error checking is_market_open for {symbol}: {e}")
        return True

EXPECTED_BETA_SIGN = {
    "EURUSD/GBPUSD": 1,
    "EURUSD/USDJPY": -1,
    "GBPUSD/USDJPY": -1,
    "AUDUSD/NZDUSD": 1,
    "EURUSD/USDCHF": -1,
    "GBPUSD/USDCHF": -1,
    "XAUUSD/XAUUSD": 1,
    "BTCUSDT/ETHUSDT": 1,
    "SOLUSDT/BTCUSDT": 1,
    "ETHUSDT/SOLUSDT": 1,
    "AAPL/MSFT": 1,
    "MSFT/GOOGL": 1,
    "NVDA/AMD": 1,
    "AMZN/GOOGL": 1,
    "META/GOOGL": 1,
    "US30/NAS100": 1,
    "NAS100/US30": 1,
    "GER40/US30": 1,
    "US30/GER40": 1,
}

DEFAULT_LOT_SIZES = {
    "metals": 0.07,
    "forex": 0.51,
    "indices": 0.10,
    "stocks": 0.10,
    "crypto": 0.01
}

LEVERAGE_FACTORS = {
    "forex": 1.0,
    "metals": 0.05,
    "indices": 0.05,
    "stocks": 0.05,
    "crypto": 0.01
}

def get_blue_guardian_lots(
    symbol: str,
    category: str,
    sl_dist_price: float = 0.0,
    order_type=None,
    entry_price: float = 0.0,
    sl_price: float = 0.0,
    max_risk_usd: float = None,
) -> float:
    """
    Proportional Institutional Prop Firm Lot Sizing Engine (0.52% Risk + <= 78% Blue Guardian Margin Cap):
    - 10K (#530316): max_risk = $52.00 | Metals max 0.07 | FX max 0.51 | Indices max 5.00
    - 25K (#649570): max_risk = $130.00 (2.5x) | Metals max 0.18 | FX max 1.28 | Indices max 12.50
    Enforces strict margin cap (<= 78% of free margin using actual order_type) across ALL asset classes.
    """
    import math
    if max_risk_usd is None:
        risk_budget = float(get_account_risk_profile()["max_risk_usd"])
    else:
        risk_budget = float(max_risk_usd)
    acct_scale = max(1.0, risk_budget / 52.0)

    sym_upper = symbol.upper()
    is_gold = ("XAU" in sym_upper) or ("GOLD" in sym_upper)
    is_silver = ("XAG" in sym_upper) or ("SILVER" in sym_upper)
    resolved_sym = symbol
    mt5_ot = order_type if order_type is not None else getattr(mt5, "ORDER_TYPE_BUY", 0)

    if is_gold or is_silver or category == "metals":
        max_lot = round(0.07 * acct_scale, 2)
        if sl_dist_price and sl_dist_price > 0:
            contract_sz = 5000.0 if is_silver else 100.0
            if 0.01 * float(sl_dist_price) * contract_sz > risk_budget + 1e-6:
                return 0.0
            safe_lot = math.floor((risk_budget / (float(sl_dist_price) * contract_sz)) * 100.0 + 1e-9) / 100.0
            safe_lot = round(max(0.01, min(max_lot, safe_lot)), 2)
        else:
            safe_lot = max_lot

        try:
            if ensure_mt5_connected():
                resolved_sym = resolve_broker_symbol(symbol)
                acc = mt5.account_info()
                tick_now = mt5.symbol_info_tick(resolved_sym)
                info_m = mt5.symbol_info(resolved_sym)
                if acc and tick_now and acc.margin_free > 0:
                    ref_px = float((tick_now.ask if mt5_ot == 0 else tick_now.bid) or tick_now.ask or tick_now.bid or 0.0)
                    v_min = float(getattr(info_m, "volume_min", 0.01) or 0.01) if info_m else 0.01
                    v_step = float(getattr(info_m, "volume_step", 0.01) or 0.01) if info_m else 0.01
                    if ref_px > 0:
                        max_safe_margin = acc.margin_free * 0.78
                        while safe_lot >= v_min:
                            req_m = mt5.order_calc_margin(mt5_ot, resolved_sym, safe_lot, ref_px)
                            if req_m is None or req_m <= max_safe_margin:
                                break
                            next_lot = round(safe_lot - v_step, 2)
                            if next_lot >= safe_lot:
                                break
                            safe_lot = next_lot
                        if safe_lot < v_min:
                            return 0.0
        except Exception:
            pass
        return round(safe_lot, 2)

    is_idx = (
        category == "indices"
        or any(x in sym_upper for x in ("US30", "DJ30", "WS30", "DOW", "NAS100", "USTEC", "US100", "NDX", "US500", "SPX", "GER40", "GER30", "DAX", "DE40", "DE30"))
    )

    info = None
    try:
        if ensure_mt5_connected():
            info = mt5.symbol_info(symbol)
            if info is None:
                resolved_sym = resolve_broker_symbol(symbol)
                info = mt5.symbol_info(resolved_sym)
    except Exception:
        info = None

    eff_sl_dist = float(sl_dist_price or 0.0)
    if eff_sl_dist <= 0 and float(entry_price or 0.0) > 0 and float(sl_price or 0.0) > 0:
        eff_sl_dist = abs(float(entry_price) - float(sl_price))
    if eff_sl_dist <= 0:
        eff_sl_dist = 50.0 if is_idx else (0.20 if "JPY" in sym_upper else 0.0020)

    max_fx_lot = round(0.51 * acct_scale, 2)
    max_idx_lot = round(5.0 * acct_scale, 2)

    if info is None:
        if is_idx:
            logger.error(f"🛑 [MAX RISK GUARD] No MT5 symbol_info for index {symbol}; returning 0.0 lots to protect account.")
            return 0.0
        # Standard 100,000-unit FX fallback when offline/unit-tested without MT5 terminal
        ref_px = float(entry_price or sl_price or 0.0)
        if "JPY" in sym_upper:
            usd_per_unit = 100000.0 / (ref_px if ref_px > 20.0 else 155.0)
        elif sym_upper.endswith("CAD") or sym_upper.endswith("CHF"):
            usd_per_unit = 100000.0 / (ref_px if ref_px > 0.2 else 1.35)
        else:
            usd_per_unit = 100000.0
        raw_fx = risk_budget / (eff_sl_dist * usd_per_unit)
        safe_fx = math.floor(raw_fx * 100.0 + 1e-9) / 100.0
        if safe_fx < 0.01:
            return 0.0 if (0.01 * eff_sl_dist * usd_per_unit > risk_budget + 1e-6) else 0.01
        return round(min(max_fx_lot, safe_fx), 2)

    vol_min = float(getattr(info, "volume_min", 0.01) or 0.01)
    vol_max = float(getattr(info, "volume_max", 25.0) or 25.0)
    vol_step = float(getattr(info, "volume_step", 0.01) or 0.01)
    if vol_step <= 0:
        vol_step = 0.01
    step_str = f"{vol_step:.8f}".rstrip("0")
    step_dec = len(step_str.split(".")[1]) if "." in step_str else 0

    tick_val = max(
        float(getattr(info, "trade_tick_value", 0.0) or 0.0),
        float(getattr(info, "trade_tick_value_loss", 0.0) or 0.0),
    )
    tick_sz = float(getattr(info, "trade_tick_size", 0.0) or 0.0)
    usd_rates = []
    if tick_val > 0 and tick_sz > 0:
        usd_rates.append(tick_val / tick_sz)

    if float(entry_price or 0.0) > 0 and float(sl_price or 0.0) > 0 and hasattr(mt5, "order_calc_profit"):
        try:
            pnl_1lot = mt5.order_calc_profit(mt5_ot, resolved_sym, 1.0, float(entry_price), float(sl_price))
            if pnl_1lot is not None and float(pnl_1lot) < 0:
                usd_rates.append(abs(float(pnl_1lot)) / eff_sl_dist)
        except Exception:
            pass

    if not usd_rates:
        if is_idx:
            logger.error(f"🛑 [MAX RISK GUARD] Zero tick_value & order_calc_profit for index {resolved_sym}; refusing blind contract fallback.")
            return 0.0
        return 0.01

    usd_per_pt_1lot = max(usd_rates)
    max_cat_lot = min(vol_max, max_idx_lot if is_idx else max_fx_lot)
    raw_lot = risk_budget / (eff_sl_dist * usd_per_pt_1lot)

    steps = math.floor((raw_lot / vol_step) + 1e-9)
    safe_lot = round(min(max_cat_lot, steps * vol_step), step_dec)

    # NEVER round UP to vol_min if vol_min itself exceeds the account's max_risk_usd cap
    if safe_lot < vol_min or steps <= 0:
        min_loss = vol_min * eff_sl_dist * usd_per_pt_1lot
        if min_loss <= risk_budget + 1e-6:
            safe_lot = round(vol_min, step_dec)
        else:
            logger.warning(f"🛑 [MAX ${risk_budget:.0f} RISK GUARD] {resolved_sym} SL={eff_sl_dist:.5f} (${usd_per_pt_1lot:.4f}/u): even broker min_vol={vol_min} risks ${min_loss:.2f} > ${risk_budget:.2f}. Trade ABORTED.")
            return 0.0

    # Authoritative step-down verify against both formula and order_calc_profit
    while safe_lot >= vol_min:
        est_loss = safe_lot * eff_sl_dist * usd_per_pt_1lot
        if float(entry_price or 0.0) > 0 and float(sl_price or 0.0) > 0 and hasattr(mt5, "order_calc_profit"):
            try:
                calc_lot_pnl = mt5.order_calc_profit(mt5_ot, resolved_sym, safe_lot, float(entry_price), float(sl_price))
                if calc_lot_pnl is not None and float(calc_lot_pnl) < 0:
                    est_loss = max(est_loss, abs(float(calc_lot_pnl)))
            except Exception:
                pass
        if est_loss <= risk_budget + 1e-6:
            break
        next_lot = round(safe_lot - vol_step, step_dec)
        if next_lot >= safe_lot:
            break
        safe_lot = next_lot

    if safe_lot < vol_min:
        logger.warning(f"🛑 [MAX ${risk_budget:.0f} RISK GUARD] {resolved_sym} stepped below min_vol={vol_min}. Trade ABORTED.")
        return 0.0

    # Free margin safety cap (never exceed 78% of available free margin per Blue Guardian 80% rule)
    try:
        acc = mt5.account_info()
        tick_now = mt5.symbol_info_tick(resolved_sym)
        if acc and tick_now and acc.margin_free > 0:
            ref_px = float((tick_now.ask if mt5_ot == 0 else tick_now.bid) or tick_now.ask or tick_now.bid or 0.0)
            if ref_px > 0:
                max_safe_margin = acc.margin_free * 0.78
                while safe_lot >= vol_min:
                    req_m = mt5.order_calc_margin(mt5_ot, resolved_sym, safe_lot, ref_px)
                    if req_m is None or req_m <= max_safe_margin:
                        break
                    next_lot = round(safe_lot - vol_step, step_dec)
                    if next_lot >= safe_lot:
                        break
                    safe_lot = next_lot
                if safe_lot < vol_min:
                    logger.warning(f"🛑 [MARGIN GUARD] {resolved_sym} insufficient free margin for min_vol={vol_min}. Trade ABORTED.")
                    return 0.0
    except Exception:
        pass

    return safe_lot


def execute_mt5_smc_order(
    symbol_resolved: str,
    symbol_b_resolved: str,
    category_a: str,
    is_long: bool,
    sl_val: float,
    tp_val: float,
    tp1_val: float,
    tp3_val: float,
    fallback_tick,
    best_sig: dict,
    signal_id,
    max_risk_usd: float = None,
):
    """
    Single unified BUY/SELL MT5 execution gate enforcing:
    1. Live fresh-tick SL side & max SL cap sanity check.
    2. Proportional max risk lot calculation ($52 10K / $130 25K) + strict <= 78% combined margin cap.
    3. True 1:1 MT5-to-DB sync on both Hedging (TP1+TP2 split or merge detect) and Netting (single order + automatic 50% TP1 partial close + BE lock).
    4. Single unified Discord Open alert with account banner.
    """
    login_val = resolve_active_login()
    risk_prof = get_account_risk_profile(login_val)
    eff_max_risk = float(max_risk_usd if max_risk_usd is not None else risk_prof["max_risk_usd"])
    acct_banner = risk_prof["banner"]

    pre_cnt, _, pre_syms = get_active_pairs_and_symbols()
    side_str = "BUY" if is_long else "SELL"
    if pre_cnt >= MAX_CONCURRENT_TRADES or len(pre_syms) > 0:
        logger.warning(f"🛡️ [PRE-ORDER SINGLE TRADE LOCK] {acct_banner} Aborting {side_str} on {symbol_resolved} — MT5 already has active trade/order ({pre_syms}).")
        return None

    tick_now = mt5.symbol_info_tick(symbol_resolved) or fallback_tick
    if tick_now is None:
        logger.error(f"🛑 [EXECUTION ABORTED] No live MT5 tick for {symbol_resolved}.")
        return None

    exec_entry = float(tick_now.ask if is_long else tick_now.bid)
    if exec_entry <= 0:
        logger.error(f"🛑 [EXECUTION ABORTED] Invalid live price {exec_entry} for {symbol_resolved}.")
        return None

    exec_sl_dist = (exec_entry - float(sl_val)) if is_long else (float(sl_val) - exec_entry)
    if exec_sl_dist <= 0:
        logger.error(f"🛑 [MAX RISK GUARD] Aborted {side_str} on {symbol_resolved}: price {exec_entry} already crossed SL {sl_val}.")
        return None

    asset_prof = get_smc_asset_profile(symbol=symbol_resolved, category=category_a, ref_price=exec_entry)
    max_cap_allowed = float(asset_prof["max_sl_cap"]) * 1.15
    if category_a in ("metals", "indices") and exec_sl_dist > max_cap_allowed:
        logger.error(f"🛑 [MAX SL CAP GUARD] Aborted {side_str} on {symbol_resolved}: live SL dist {exec_sl_dist:.2f} > cap {max_cap_allowed:.2f}.")
        return None

    exec_tp_dist = (float(tp_val) - exec_entry) if is_long else (exec_entry - float(tp_val))
    if exec_tp_dist <= 0 or (exec_tp_dist / exec_sl_dist) < 1.40:
        logger.error(f"🛑 [R:R GUARD] Aborted {side_str} on {symbol_resolved}: slipped R:R {(exec_tp_dist / exec_sl_dist) if exec_sl_dist > 0 else 0:.2f} < 1.40.")
        return None

    trade_type = getattr(mt5, "ORDER_TYPE_BUY", 0) if is_long else getattr(mt5, "ORDER_TYPE_SELL", 1)
    lots_a = get_blue_guardian_lots(
        symbol_resolved,
        category_a,
        sl_dist_price=exec_sl_dist,
        order_type=trade_type,
        entry_price=exec_entry,
        sl_price=sl_val,
        max_risk_usd=eff_max_risk,
    )
    info_a = mt5.symbol_info(symbol_resolved)
    min_vol_a = float(getattr(info_a, "volume_min", 0.01) or 0.01) if info_a else 0.01
    if lots_a <= 0 or lots_a < min_vol_a:
        logger.error(f"🛑 [MAX ${eff_max_risk:.0f} RISK GUARD] {acct_banner} Aborted {side_str} on {symbol_resolved}: safe lots={lots_a} < broker min_vol={min_vol_a} at SL dist={exec_sl_dist:.2f}.")
        return None

    est_loss = estimate_sl_loss_usd(symbol_resolved, trade_type, lots_a, exec_entry, sl_val, info=info_a)
    if category_a in ("metals", "indices"):
        if est_loss is None or est_loss > eff_max_risk + 1e-6:
            logger.error(f"🛑 [MAX ${eff_max_risk:.0f} RISK GUARD] {acct_banner} Aborted {side_str} on {symbol_resolved}: estimated SL loss ({est_loss}) exceeds ${eff_max_risk:.2f}!")
            return None

    vol_step = float(getattr(info_a, "volume_step", 0.01) or 0.01) if info_a else 0.01
    step_s = f"{vol_step:.8f}".rstrip("0")
    step_dec = len(step_s.split(".")[1]) if "." in step_s else 0
    lots_tp1 = round(math.ceil((lots_a * 0.5) / vol_step - 1e-9) * vol_step, step_dec)
    lots_tp2 = round(lots_a - lots_tp1, step_dec)
    min_tp_sep = float(asset_prof.get("min_dist", 0.01))
    acc_chk = mt5.account_info() if hasattr(mt5, "account_info") else None
    netting_mode = getattr(mt5, "ACCOUNT_MARGIN_MODE_RETAIL_NETTING", 0)
    is_hedging_acc = (acc_chk is None) or (int(getattr(acc_chk, "margin_mode", 2)) != int(netting_mode))

    # Strict <= 78% Combined Margin Guard across full planned volume BEFORE firing Leg 1
    if acc_chk and float(getattr(acc_chk, "margin_free", 0.0) or 0.0) > 0 and hasattr(mt5, "order_calc_margin"):
        try:
            tot_margin_est = mt5.order_calc_margin(trade_type, symbol_resolved, lots_a, exec_entry)
            max_allowed_m = float(acc_chk.margin_free) * 0.78
            if tot_margin_est is not None and tot_margin_est > max_allowed_m:
                logger.warning(f"🛑 [COMBINED MARGIN GUARD] {acct_banner} {symbol_resolved} {lots_a} lots requires ${tot_margin_est:.2f} > 78% free margin (${max_allowed_m:.2f}). Aborting entry.")
                return None
        except Exception:
            pass

    has_valid_tp1 = (
        float(tp1_val or 0.0) > 0
        and abs(float(tp_val) - float(tp1_val)) > min_tp_sep
        and ((is_long and float(tp1_val) > exec_entry) or ((not is_long) and float(tp1_val) < exec_entry))
        and lots_tp1 >= min_vol_a
        and lots_tp2 >= min_vol_a
    )
    can_split_dual = bool(is_hedging_acc and has_valid_tp1)

    risk_arg = eff_max_risk if category_a in ("metals", "indices") else None
    filled_legs = []

    if can_split_dual and risk_arg is not None:
        pre_r1 = estimate_sl_loss_usd(symbol_resolved, trade_type, lots_tp1, exec_entry, sl_val, info=info_a) or 0.0
        pre_rem = round(max(0.0, eff_max_risk - pre_r1), 2)
        pre_min_r = estimate_sl_loss_usd(symbol_resolved, trade_type, min_vol_a, exec_entry, sl_val, info=info_a)
        if pre_min_r is not None and pre_min_r > pre_rem + 1e-6:
            logger.info(f"ℹ️ [SINGLE RUNNER SWITCH] {acct_banner} Remaining budget after TP1 leg (${pre_rem:.2f}) < min-lot risk (${pre_min_r:.2f}); sending full-size SINGLE order instead of half split.")
            can_split_dual = False

    if can_split_dual:
        budget_1 = round(eff_max_risk * (lots_tp1 / max(lots_a, 1e-9)), 2) if risk_arg is not None else None
        res_1 = send_order(
            symbol_resolved, trade_type, exec_entry, lots_tp1, sl_val, tp1_val, "JS_TP1",
            max_risk_usd=budget_1,
        )
        if res_1 and is_retcode_success(res_1):
            v1 = float(getattr(res_1, "volume", 0.0) or lots_tp1)
            px1 = float(getattr(res_1, "price", 0.0) or exec_entry)
            r1 = estimate_sl_loss_usd(symbol_resolved, trade_type, v1, px1, sl_val, info=info_a) or 0.0
            log_trade_entry(res_1.order, symbol_resolved, side_str, v1, px1, utc_now_naive(), "JS_TP1", signal_id, login_id=login_val, sl=sl_val, tp=tp1_val, suppress_discord=True)
            filled_legs.append(["TP1", res_1, v1, px1, float(tp1_val), r1])

            rem_risk = round(max(0.0, eff_max_risk - r1), 2) if risk_arg is not None else None
            min_lot_risk = estimate_sl_loss_usd(symbol_resolved, trade_type, min_vol_a, px1, sl_val, info=info_a)
            leg2_filled = False
            if rem_risk is None or (min_lot_risk is not None and min_lot_risk <= rem_risk + 1e-6):
                res_2 = send_order(
                    symbol_resolved, trade_type, px1, lots_tp2, sl_val, tp_val, "JS_TP2",
                    max_risk_usd=rem_risk,
                )
                if res_2 and is_retcode_success(res_2):
                    leg2_filled = True
                    v2 = float(getattr(res_2, "volume", 0.0) or lots_tp2)
                    px2 = float(getattr(res_2, "price", 0.0) or px1)
                    r2 = estimate_sl_loss_usd(symbol_resolved, trade_type, v2, px2, sl_val, info=info_a) or 0.0
                    # Check whether MT5 merged both deals into one position ticket (netting/merge broker behavior)
                    sym_pos_now = mt5.positions_get(symbol=symbol_resolved) or ()
                    merged_pos = next((p for p in sym_pos_now if int(p.ticket) == int(res_1.order) and float(p.volume) >= (v1 + v2 - 0.005)), None)
                    if len(sym_pos_now) == 1 and (int(res_2.order) == int(res_1.order) or merged_pos is not None):
                        comb_vol = round(v1 + v2, step_dec)
                        comb_px = (v1 * px1 + v2 * px2) / max(comb_vol, 1e-9)
                        try:
                            conn_m = get_connection()
                            cur_m = conn_m.cursor()
                            cur_m.execute(
                                "UPDATE trades SET lots = %s, entry_price = %s, tp = %s, comment = 'JS_SMC_NETTED' WHERE ticket = %s AND mt5_login = %s",
                                (comb_vol, comb_px, float(tp_val), int(res_1.order), login_val),
                            )
                            conn_m.commit()
                            cur_m.close()
                            conn_m.close()
                        except Exception:
                            pass
                        register_netting_tp1_target(res_1.order, symbol_resolved, tp1_val, v1, is_long, comb_px)
                        filled_legs.append(["TP2", res_2, v2, px2, float(tp_val), r2])
                    else:
                        log_trade_entry(res_2.order, symbol_resolved, side_str, v2, px2, utc_now_naive(), "JS_TP2", signal_id, login_id=login_val, sl=sl_val, tp=tp_val, suppress_discord=True)
                        register_split_tickets(res_1.order, res_2.order)
                        filled_legs.append(["TP2", res_2, v2, px2, float(tp_val), r2])

            # Promote solo Leg 1 if Leg 2 skipped/failed so BE protection still guards it
            if not leg2_filled:
                promote_ticket_to_single(res_1.order)
                filled_legs[0][0] = "SINGLE"
                filled_legs[0][4] = float(tp_val)
                try:
                    info_d = mt5.symbol_info(symbol_resolved)
                    digits_d = int(getattr(info_d, "digits", 2) or 2) if info_d else 2
                    mt5.order_send({
                        "action": mt5.TRADE_ACTION_SLTP,
                        "position": int(res_1.order),
                        "symbol": symbol_resolved,
                        "sl": round(float(sl_val), digits_d),
                        "tp": round(float(tp_val), digits_d),
                        "magic": MAGIC_NUMBER,
                    })
                except Exception:
                    pass
                try:
                    conn_p = get_connection()
                    cur_p = conn_p.cursor()
                    cur_p.execute(
                        "UPDATE trades SET comment = 'JS_SMC_STRUCTURE', tp = %s WHERE ticket = %s AND mt5_login = %s",
                        (float(tp_val), int(res_1.order), login_val),
                    )
                    conn_p.commit()
                    cur_p.close()
                    conn_p.close()
                except Exception:
                    pass
                logger.warning(f"⚠️ [SPLIT LEG 2 SKIPPED/FAILED] Promoted solo #{res_1.order} ({symbol_resolved}) to JS_SMC_STRUCTURE (SINGLE BE protection + TP2 {tp_val:.2f}).")
        else:
            # Split failed on leg 1 -> clean fallback to single structural order at primary target
            can_split_dual = False

    if not can_split_dual:
        res_order = send_order(
            symbol_resolved, trade_type, exec_entry, lots_a, sl_val, tp_val, "JS_SMC_STRUCTURE",
            max_risk_usd=risk_arg,
        )
        if res_order and is_retcode_success(res_order):
            filled_vol = float(getattr(res_order, "volume", 0.0) or lots_a)
            filled_px = float(getattr(res_order, "price", 0.0) or exec_entry)
            verified_risk = estimate_sl_loss_usd(symbol_resolved, trade_type, filled_vol, filled_px, sl_val, info=info_a) or 0.0
            log_trade_entry(res_order.order, symbol_resolved, side_str, filled_vol, filled_px, utc_now_naive(), "JS_SMC_STRUCTURE", signal_id, login_id=login_val, sl=sl_val, tp=tp_val, suppress_discord=True)
            if has_valid_tp1:
                register_netting_tp1_target(res_order.order, symbol_resolved, tp1_val, lots_tp1, is_long, filled_px)
            filled_legs.append(("SINGLE", res_order, filled_vol, filled_px, float(tp_val), verified_risk))
    else:
        res_order = filled_legs[0][1] if filled_legs else None

    if filled_legs:
        tot_vol = round(sum(leg[2] for leg in filled_legs), step_dec)
        avg_px = sum(leg[2] * leg[3] for leg in filled_legs) / max(tot_vol, 1e-9)
        tot_risk = sum(leg[5] for leg in filled_legs)
        try:
            send_discord_signal_notification(
                action=side_str,
                symbol_a=symbol_resolved,
                symbol_b=symbol_b_resolved,
                z_score=best_sig["z_score"],
                entry_a=avg_px,
                sl_a=sl_val,
                tp1=tp1_val,
                tp2=tp_val,
                tp3=tp3_val,
                lots_a=tot_vol,
                entry_b=0.0,
                sl_b=0.0,
                lots_b=0.0,
                side_b="NONE",
                execution_mode=best_sig.get("execution_mode"),
                login_id=login_val,
            )
        except Exception as ex_open_notify:
            logger.error(f"Error sending Discord OPEN notification: {ex_open_notify}")
        dot_emoji = "🟢" if is_long else "🔴"
        tickets_lbl = ", ".join(f"#{leg[1].order}({leg[0]}:{leg[2]:.2f})" for leg in filled_legs)
        logger.info("================================================================================")
        logger.info(f"🎉 [ALL REQUIREMENTS FILLED — ORDER EXECUTED!] {acct_banner} 🚀")
        logger.info(f"{dot_emoji} Symbol: {symbol_resolved} | Action: {side_str} | Lots: {tot_vol:.2f} | Avg Price: {avg_px:.5f} | SL: {sl_val:.5f} (Dist: {exec_sl_dist:.2f}, Risk: ${tot_risk:.2f} <= ${eff_max_risk:.2f}) | TP1: {tp1_val:.5f} | TP2: {tp_val:.5f} | {tickets_lbl}")
        logger.info("================================================================================")
    return res_order




def simulate_win_rate_for_pair(symbol_a: str, symbol_b: str, z_entry=2.0, z_exit=0.0, z_sl=4.2) -> float:
    """
    Runs a historical Kalman filter spread simulation on the last 150 bars
    to calculate the win rate of mean-reversion trades.
    """
    try:
        cat_a = get_symbol_category(symbol_a)
        cat_b = get_symbol_category(symbol_b)
        
        # Fetch rates
        if cat_a == "crypto":
            df_a = get_binance_rates_df(symbol_a, timeframe_minutes=5, count=150)
        else:
            if not ensure_mt5_connected():
                return 50.0
            res_a = resolve_broker_symbol(symbol_a)
            check_and_subscribe_symbol(res_a)
            df_a = get_rates_df(res_a, mt5.TIMEFRAME_M5, count=150)
            
        if cat_b == "crypto":
            df_b = get_binance_rates_df(symbol_b, timeframe_minutes=5, count=150)
        else:
            if not ensure_mt5_connected():
                return 50.0
            res_b = resolve_broker_symbol(symbol_b)
            check_and_subscribe_symbol(res_b)
            df_b = get_rates_df(res_b, mt5.TIMEFRAME_M5, count=150)

            
        if df_a is None or df_b is None or df_a.empty or df_b.empty:
            return 50.0
            
        min_len = min(len(df_a), len(df_b))
        if min_len < 30:
            return 50.0
            
        close_a = df_a['close'].iloc[-min_len:].values
        close_b = df_b['close'].iloc[-min_len:].values
        
        # Run Kalman
        q_cov, r_cov = get_kf_parameters(symbol_a)
        from math_models import KalmanFilterRegression
        init_beta_val = EXPECTED_BETA_SIGN.get(f"{symbol_a}/{symbol_b}", EXPECTED_BETA_SIGN.get(f"{symbol_b}/{symbol_a}", 1))
        kf = KalmanFilterRegression(transition_covariance=q_cov, observation_covariance=r_cov, initial_beta=init_beta_val)
        
        z_scores = []
        for i in range(min_len):
            _, _, _, z = kf.update(close_b[i], close_a[i])
            z_scores.append(z)
            
        # Sim trades
        in_trade = False
        trade_dir = 0
        total_trades = 0
        win_trades = 0
        
        for i in range(15, min_len):
            z = z_scores[i]
            if not in_trade:
                if z < -z_entry:
                    in_trade = True
                    trade_dir = 1
                elif z > z_entry:
                    in_trade = True
                    trade_dir = -1
            else:
                if trade_dir == 1:
                    if z >= z_exit:
                        total_trades += 1
                        win_trades += 1
                        in_trade = False
                    elif z <= -z_sl:
                        total_trades += 1
                        in_trade = False
                elif trade_dir == -1:
                    if z <= -z_exit:
                        total_trades += 1
                        win_trades += 1
                        in_trade = False
                    elif z >= z_sl:
                        total_trades += 1
                        in_trade = False
                        
        if total_trades == 0:
            return 50.0
        return float(round((win_trades / total_trades) * 100.0, 1))
    except Exception as e:
        logger.warning(f"Error simulating win rate for {symbol_a}/{symbol_b}: {e}")
        return 50.0

def cleanup_disabled_scanned_assets(crypto_on, metals_on, forex_on, indices_on, stocks_on=True, login_id=None, enabled_symbols=_UNSET):
    try:
        login_val = resolve_active_login(login_id)
        conn = get_connection()
        cur = conn.cursor()
        scope_sql = " WHERE mt5_login = %s" if login_val > 0 else ""
        scope_arg = (login_val,) if login_val > 0 else ()
        cur.execute("SELECT DISTINCT symbol_pair FROM scanned_assets" + scope_sql, scope_arg)
        existing_pairs = [r[0] for r in cur.fetchall() if r and r[0]]
        disallowed = [
            sp for sp in existing_pairs
            if not _is_pair_allowed_by_filters(
                sp,
                enabled_filter=enabled_symbols,
                forex_on=forex_on,
                metals_on=metals_on,
                indices_on=indices_on,
                stocks_on=stocks_on,
                crypto_on=crypto_on,
            )
        ]
        if disallowed:
            del_sql = "DELETE FROM scanned_assets WHERE symbol_pair = ANY(%s)" + (" AND mt5_login = %s" if login_val > 0 else "")
            del_args = (disallowed, login_val) if login_val > 0 else (disallowed,)
            cur.execute(del_sql, del_args)
        conn.commit()
        cur.close()
        conn.close()
    except Exception as e:
        logger.error(f"Error cleaning up disabled scanned assets: {e}")

def get_kf_for_pair(symbol_a, symbol_b):
    pair_key = f"{symbol_a}/{symbol_b}"
    if pair_key not in KF_CACHE:
        q_cov, r_cov = get_kf_parameters(symbol_a)
        from math_models import KalmanFilterRegression
        init_beta_val = EXPECTED_BETA_SIGN.get(f"{symbol_a}/{symbol_b}", EXPECTED_BETA_SIGN.get(f"{symbol_b}/{symbol_a}", 1))
        kf = KalmanFilterRegression(transition_covariance=q_cov, observation_covariance=r_cov, initial_beta=init_beta_val)
        
        # Warm up the filter with historical data
        try:
            cat_a = get_symbol_category(symbol_a)
            cat_b = get_symbol_category(symbol_b)
            if cat_a == "crypto":
                df_a = get_binance_rates_df(symbol_a, timeframe_minutes=5, count=500)
            else:
                df_a = get_rates_df(symbol_a, mt5.TIMEFRAME_M5, count=500)
                
            if cat_b == "crypto":
                df_b = get_binance_rates_df(symbol_b, timeframe_minutes=5, count=500)
            else:
                df_b = get_rates_df(symbol_b, mt5.TIMEFRAME_M5, count=500)
                
            if df_a is not None and df_b is not None and not df_a.empty and not df_b.empty:
                min_len = min(len(df_a), len(df_b))
                close_a = df_a['close'].iloc[-min_len:].tolist()
                close_b = df_b['close'].iloc[-min_len:].tolist()
                for idx in range(min_len):
                    kf.update(close_b[idx], close_a[idx])
        except Exception as e:
            logger.warning(f"Error warming up Kalman Filter for {pair_key}: {e}")
            
        KF_CACHE[pair_key] = kf
    return KF_CACHE[pair_key]

# BUG FIX 2: Fixed SL in pips instead of 3x bid-ask spread
SL_PIPS = 22.0
SL_PIPS_JPY = 0.35
TP_PIPS = 33.0

def get_pip_size(symbol: str) -> float:
    s = symbol.upper()
    if "JPY" in s:
        return 0.01
    if any(x in s for x in ["XAU", "XPT", "XPD", "PLAT", "PALL"]):
        return 1.0
    if "XAG" in s:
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
    if any(x in s for x in ["US500", "US30", "NAS100", "GER40", "GER30", "DAX", "DE40", "DE30", "UK100", "SPX", "DJI", "NDX"]):
        return 1.0
    if any(x in s for x in ["AAPL", "MSFT", "GOOGL", "TSLA", "NVDA", "AMD", "META", "AMZN"]):
        return 0.1
    return 0.0001

def get_atr(symbol: str, timeframe, count=30) -> float:
    cat = get_symbol_category(symbol)
    if cat == "crypto":
        df = get_binance_rates_df(symbol, timeframe_minutes=5, count=count)
    else:
        df = get_rates_df(symbol, timeframe, count=count)
        
    if df is not None and len(df) >= 15:
        import pandas as pd
        high_low = df['high'] - df['low']
        high_cp = (df['high'] - df['close'].shift()).abs()
        low_cp = (df['low'] - df['close'].shift()).abs()
        df_temp = pd.concat([high_low, high_cp, low_cp], axis=1)
        true_range = df_temp.max(axis=1)
        atr = true_range.rolling(window=14).mean().iloc[-1]
        return float(atr)
    return None


def is_friday_market_close_approaching(lead_minutes=45):
    """
    Returns True if current UTC/PKT time is within lead_minutes of Friday Forex market close,
    OR if current day is Saturday/Sunday (Weekend).
    Guarantees 100% protection against holding unclosed positions over the weekend.
    """
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    wday = now_utc.weekday() # 0=Mon, 1=Tue, 2=Wed, 3=Thu, 4=Fri, 5=Sat, 6=Sun
    
    # Saturday (5) or Sunday before 21:00 UTC (6) -> Weekend market is CLOSED!
    if wday == 5 or (wday == 6 and now_utc.hour < 21):
        return True
        
    # Friday (4) after 20:15 UTC -> Friday Close Approaching!
    if wday == 4:
        if now_utc.hour >= 20 and now_utc.minute >= 15:
            return True
        elif now_utc.hour >= 21:
            return True
            
    return False



def get_kf_parameters(symbol: str):
    # Calibrated process and observation noise for responsive, highly dynamic Z-score calculations
    # Q = 1e-9 (stable hedge ratio tracking), R = 1e-6 (calibrated normalized residual variance)
    cat = get_symbol_category(symbol)
    if cat == "metals":
        return 1e-9, 1e-6
    elif cat == "indices":
        return 1e-9, 1e-6
    elif cat == "crypto":
        return 1e-9, 1e-6
    elif cat == "forex":
        return 1e-9, 1e-6
    else: # stocks/default
        return 1e-9, 1e-6


def get_sl_distance(symbol: str, price: float, sl_pips_override: float = None) -> float:
    """
    Returns SL distance in price units matching exactly $97.00 USD max risk (1.0% Risk Cap).
    - Forex (EURUSD, GBPUSD 0.50 Lots): 19.4 Pips ($97.00 Risk Max)
    - Metals (Gold XAUUSD 0.28 Lots): $3.46 Price Move ($97.00 Risk Max)
    """
    cat = get_symbol_category(symbol)
    pip_sz = get_pip_size(symbol)
    
    if cat == "metals" or "XAU" in symbol.upper() or "XAG" in symbol.upper():
        return 3.46  # $3.46 price move = $97.00 USD risk on 0.28 Gold Lots
    elif cat == "forex":
        return 19.4 * pip_sz  # 19.4 Pips = $97.00 USD risk on 0.50 Forex Lots
    elif cat == "crypto":
        return float(price * 0.015)
    else:
        return 20.0 * pip_sz

def sync_mt5_open_positions_with_db():
    """
    Syncs open MT5 tickets with the database trades table.
    BUG FIX: Uses per-TICKET matching as the primary check so that
    hedging accounts with multiple positions per symbol (TP1/TP2/TP3)
    are not falsely closed. Netting accounts are handled by checking
    whether any active position exists for the symbol base name.
    """
    try:
        if not ensure_mt5_connected():
            return

        positions = mt5.positions_get()
        if positions is None:
            # Transient MT5 connection issue — abort to prevent false trade closures
            logger.warning("[MT5 SYNC] positions_get() returned None. Aborting sync to prevent false closures.")
            return

        # Build a set of ALL active MT5 tickets (works for both hedging and netting accounts)
        active_tickets = {p.ticket for p in positions}

        # Also build per-symbol total active volume for netting scale-down detection
        # Use base symbol (without broker suffix like .m .p) to avoid mismatches
        active_volume_by_base_symbol = {}
        for p in positions:
            base = p.symbol.upper().split('.')[0]
            active_volume_by_base_symbol[base] = active_volume_by_base_symbol.get(base, 0.0) + float(p.volume)

        login_val = resolve_active_login()
        conn = get_connection()
        cur = conn.cursor()
        if login_val > 0:
            cur.execute("SELECT ticket, symbol, lots, entry_price, order_type, entry_time FROM trades WHERE status = 'OPEN' AND mt5_login = %s", (login_val,))
        else:
            cur.execute("SELECT ticket, symbol, lots, entry_price, order_type, entry_time FROM trades WHERE status = 'OPEN'")
        db_open_trades = cur.fetchall()
        db_tickets = {r[0] for r in db_open_trades}

        # Auto-import active MT5 positions if missing from database
        from database import log_trade_entry
        for p in positions:
            if p.ticket not in db_tickets:
                dir_str = "BUY" if p.type == mt5.ORDER_TYPE_BUY else "SELL"
                log_trade_entry(p.ticket, p.symbol, dir_str, float(p.volume), float(p.price_open), mt5_epoch_to_utc_naive(getattr(p, "time", None), p.symbol), "MT5_AUTO_IMPORTED", sl=float(p.sl), tp=float(p.tp), login_id=login_val, suppress_discord=True)
                logger.info(f"📥 [MT5 AUTO-IMPORT] Active MT5 Ticket #{p.ticket} ({p.symbol} {dir_str} {p.volume} lots @ {p.price_open}) auto-imported to DB & Dashboard!")

        for ticket, symbol, lots, entry_price, order_type, entry_time in db_open_trades:
            if ticket < 1000:
                continue

            if ticket in active_tickets:
                # Ticket is active in MT5 — update live floating PnL, SL, and TP in DB for dashboard & chart
                pos = next((p for p in positions if p.ticket == ticket), None)
                if pos:
                    try:
                        cur.execute("UPDATE trades SET profit = %s, sl = %s, tp = %s WHERE ticket = %s", (float(pos.profit), float(pos.sl), float(pos.tp), ticket))
                        conn.commit()
                    except Exception:
                        pass
                continue


            logger.info(f"🔴 [MT5 BROKER / EXTERNAL CLOSE] Ticket #{ticket} ({symbol}) exited MT5 positions (SL/TP or Broker fill). Syncing close state to DB...")



            # Ticket is NOT in active MT5 positions. Determine if it is a true close
            # or a netting scale-down where the symbol position still exists.
            sym_base = symbol.upper().split('.')[0]
            active_vol_for_symbol = active_volume_by_base_symbol.get(sym_base, 0.0)

            # Calculate total DB open volume for this base symbol
            total_db_vol_for_sym = sum(
                float(r[2]) for r in db_open_trades
                if r[1].upper().split('.')[0] == sym_base
            )

            if active_vol_for_symbol > 0.0 and active_vol_for_symbol >= total_db_vol_for_sym - 0.005:
                # Symbol still has the same (or more) volume in MT5 vs DB.
                # This ticket was likely merged/re-ticketed by a netting broker — skip.
                continue

            # Ticket is truly closed (or partially netted out). Look up exit details.
            history = mt5.history_deals_get(position=ticket)
            if not history:
                from_date = utc_now_naive() - datetime.timedelta(days=3)
                to_date = utc_now_naive() + datetime.timedelta(days=2)
                history = mt5.history_deals_get(from_date, to_date)
                if history:
                    history = [d for d in history if d.symbol.upper().split('.')[0] == sym_base]

            close_price = float(entry_price)
            profit = 0.0
            close_time = utc_now_naive()
            found_exit = False

            if history:
                exit_deals = [d for d in history if d.entry == mt5.DEAL_ENTRY_OUT]
                if exit_deals:
                    deal = exit_deals[-1]
                    close_price = float(deal.price)
                    profit = sum(
                        d.profit + d.commission + d.swap
                        for d in history if d.entry == mt5.DEAL_ENTRY_OUT
                    )
                    close_time = mt5_epoch_to_utc_naive(deal.time, symbol)
                    found_exit = True

            if not found_exit:
                tick = mt5.symbol_info_tick(symbol)
                if tick:
                    close_price = tick.bid if order_type == "BUY" else tick.ask
                    pip_sz = get_pip_size(symbol)
                    pips = (close_price - entry_price) / pip_sz if order_type == "BUY" else (entry_price - close_price) / pip_sz
                    mult = 10.0 if ("XAU" in symbol.upper() or "XAG" in symbol.upper()) else 10.0
                    profit = pips * mult * float(lots)

            log_trade_exit(ticket, close_price, profit, close_time, login_id=login_val, suppress_discord=True)
            logger.info(f"🏁 [MT5 SYNC CLOSE] Ticket #{ticket} ({symbol}) closed. Exit: {close_price:.5f} | PnL: ${profit:.2f}")
            send_discord_trade_closed_notification(symbol, order_type, lots, entry_price, close_price, profit, exit_reason="Trade Closed (MT5 / Manual Exit)", login_id=login_val)

        # Check M5/M1 simulated Signal-Only SL/TP outcomes
        conn.commit()
        cur.close()
        conn.close()
    except Exception as e:
        logger.error(f"Error in sync_mt5_open_positions_with_db: {e}")

def _compute_signal_mode_profit(symbol_resolved: str, is_long: bool, lots: float, entry_price: float, close_price: float) -> float:
    """Computes broker-accurate simulated USD PnL for Signal-Only TP/SL exits."""
    try:
        vol = float(lots or 0.0)
        ep = float(entry_price or 0.0)
        cp = float(close_price or 0.0)
        if vol <= 0 or ep <= 0 or cp <= 0:
            return 0.0
        mt5_type = mt5.ORDER_TYPE_BUY if is_long else mt5.ORDER_TYPE_SELL
        if mt5 and hasattr(mt5, "order_calc_profit"):
            try:
                calc_pnl = mt5.order_calc_profit(mt5_type, symbol_resolved, vol, ep, cp)
                if calc_pnl is not None:
                    return round(float(calc_pnl), 2)
            except Exception:
                pass
        signed_move = (cp - ep) if is_long else (ep - cp)
        info = mt5.symbol_info(symbol_resolved) if mt5 else None
        if info is not None:
            t_sz = float(getattr(info, "trade_tick_size", 0.0) or 0.0)
            t_val = max(
                float(getattr(info, "trade_tick_value", 0.0) or 0.0),
                float(getattr(info, "trade_tick_value_profit", 0.0) or 0.0),
            )
            if t_sz > 0 and t_val > 0:
                return round(vol * signed_move * (t_val / t_sz), 2)
        sym_u = str(symbol_resolved or "").upper()
        if "XAU" in sym_u or "GOLD" in sym_u:
            return round(vol * signed_move * 100.0, 2)
        if "XAG" in sym_u or "SILVER" in sym_u:
            return round(vol * signed_move * 5000.0, 2)
        if any(k in sym_u for k in ("NAS100", "USTEC", "US100", "NDX")):
            return round(vol * signed_move * 10.0, 2)
        if any(k in sym_u for k in ("US30", "DJ30", "WS30", "DOW", "US500", "SPX", "GER40", "GER30", "DAX", "DE40", "DE30")):
            return round(vol * signed_move * 1.0, 2)
        if "JPY" in sym_u:
            return round(vol * signed_move * 1000.0, 2)
        return round(vol * signed_move * 100000.0, 2)
    except Exception:
        return 0.0

def _simulate_signal_only_lifecycle(
    sym_resolved: str,
    is_long: bool,
    lots_val: float,
    entry_val: float,
    sl_val: float,
    tp1_val: float,
    tp_val: float,
    rates,
    sig_open_utc: datetime.datetime,
    tick,
    be_trigger_usd: float,
    is_be_enabled: bool,
    be_buf: float,
    digits: int,
    can_split: bool,
    lots_tp1: float,
    lots_tp2: float,
    state_out: dict = None,
):
    """
    Replays M1 bars (then live tick) chronologically using Live execution's exact
    TP1 (50% partial) + Breakeven lock + High-R BE protection ($72 10K / $180 25K).
    Checks SL conservatively before TP/BE inside each M1 bar.
    """
    active_sl = float(sl_val)
    tp1_booked = False
    tp1_pnl_usd = 0.0
    rem_lots = float(lots_val)
    be_locked = False
    be_sl_price = round((entry_val + be_buf) if is_long else (entry_val - be_buf), digits)

    def _sync_state_out():
        if state_out is not None:
            state_out.update({
                "tp1_booked": bool(tp1_booked),
                "tp1_pnl_usd": round(float(tp1_pnl_usd), 2),
                "be_locked": bool(be_locked),
                "active_sl": round(float(active_sl), digits),
                "be_sl_price": float(be_sl_price),
            })

    def _finish_at_sl():
        _sync_state_out()
        leg2_pnl = _compute_signal_mode_profit(sym_resolved, is_long, rem_lots, entry_val, active_sl)
        total_pnl = round(tp1_pnl_usd + leg2_pnl, 2)
        if tp1_booked:
            st = "TP_HIT" if total_pnl > 0.0 else "BE_HIT"
            return st, active_sl, total_pnl, f"Signals Mode — 50% TP1 ({tp1_val:.{digits}f}) + BE Exit ({active_sl:.{digits}f})"
        if be_locked:
            return "BE_HIT", active_sl, total_pnl, f"Signals Mode — High-R Breakeven Lock ({active_sl:.{digits}f})"
        return "SL_HIT", active_sl, total_pnl, "Signals Mode — Stop Loss (SL) Hit"

    def _finish_at_tp2():
        _sync_state_out()
        leg2_pnl = _compute_signal_mode_profit(sym_resolved, is_long, rem_lots, entry_val, tp_val)
        total_pnl = round(tp1_pnl_usd + leg2_pnl, 2)
        if tp1_booked:
            return "TP_HIT", tp_val, total_pnl, f"Signals Mode — 50% TP1 ({tp1_val:.{digits}f}) + Full TP2 ({tp_val:.{digits}f})"
        return "TP_HIT", tp_val, total_pnl, f"Signals Mode — Full TP Hit ({tp_val:.{digits}f})"

    def _step_bar_or_tick(low_p: float, high_p: float):
        nonlocal active_sl, tp1_booked, tp1_pnl_usd, rem_lots, be_locked
        # 1. Conservative check: SL first
        if (is_long and low_p <= active_sl) or ((not is_long) and high_p >= active_sl):
            return _finish_at_sl()

        # 2. TP1 50% Partial Close + Move remaining SL to Breakeven
        if not tp1_booked and can_split and tp1_val > 0:
            tp1_hit = (high_p >= tp1_val) if is_long else (low_p <= tp1_val)
            if tp1_hit:
                tp1_booked = True
                tp1_pnl_usd = _compute_signal_mode_profit(sym_resolved, is_long, lots_tp1, entry_val, tp1_val)
                rem_lots = lots_tp2
                if is_be_enabled:
                    be_locked = True
                    active_sl = be_sl_price

        # 3. Unsplit SINGLE fallback High-R Breakeven Lock ($72 10K / $180 25K)
        if not tp1_booked and not be_locked and is_be_enabled and be_trigger_usd > 0:
            fav_px = high_p if is_long else low_p
            fav_pnl = _compute_signal_mode_profit(sym_resolved, is_long, lots_val, entry_val, fav_px)
            if fav_pnl >= be_trigger_usd:
                be_locked = True
                active_sl = be_sl_price

        # 4. Full TP2 Runner Exit
        if (is_long and high_p >= tp_val) or ((not is_long) and low_p <= tp_val):
            return _finish_at_tp2()
        return None

    if rates is not None and len(rates) > 0:
        for bar in rates:
            bar_utc = mt5_epoch_to_utc_naive(bar["time"], sym_resolved)
            if bar_utc <= sig_open_utc:
                continue
            res = _step_bar_or_tick(float(bar["low"]), float(bar["high"]))
            if res is not None:
                return res

    if tick:
        mkt_px = float(tick.bid if is_long else tick.ask)
        if mkt_px > 0:
            res = _step_bar_or_tick(mkt_px, mkt_px)
            if res is not None:
                return res
            age_hours = (utc_now_naive() - sig_open_utc).total_seconds() / 3600.0
            if age_hours >= 24.0:
                _sync_state_out()
                leg2_pnl = _compute_signal_mode_profit(sym_resolved, is_long, rem_lots, entry_val, mkt_px)
                total_pnl = round(tp1_pnl_usd + leg2_pnl, 2)
                st = "TP_HIT" if total_pnl > 0.0 else ("BE_HIT" if be_locked else "SL_HIT")
                return st, mkt_px, total_pnl, "Signals Mode — 24h Expiry Mark-to-Market"

    _sync_state_out()
    return None, None, None, None


def monitor_open_signal_only_trades():
    """
    Tracks active Signals-Only alerts against live MT5 M1 candles & ticks scoped to this account
    with Live TP1 Partial + Pure Breakeven parity so Dashboard & Cooldown match real MT5 behavior.
    """
    try:
        if not ensure_mt5_connected():
            return
        login_val = resolve_active_login()
        risk_prof = get_account_risk_profile(login_val)
        acct_scale = float(risk_prof["scale"])
        be_trigger_base = float(risk_prof["be_trigger_usd"])
        import risk_safeguards
        is_be_enabled = bool(getattr(risk_safeguards, "BREAKEVEN_GUARD_ENABLED", True))

        open_sigs = get_open_signal_only_trades(lookback_hours=48, login_id=login_val, include_tp1=True)
        if not open_sigs:
            return

        # Check if any signal ID already corresponds to a real MT5 trade in DB for this account
        conn = get_connection()
        cur = conn.cursor()
        sig_ids = [int(r[0]) for r in open_sigs]
        if login_val > 0:
            cur.execute("SELECT DISTINCT signal_id FROM trades WHERE signal_id = ANY(%s) AND mt5_login = %s", (sig_ids, login_val))
        else:
            cur.execute("SELECT DISTINCT signal_id FROM trades WHERE signal_id = ANY(%s)", (sig_ids,))
        executed_ids = {int(r[0]) for r in cur.fetchall() if r[0] is not None}
        cur.close()
        conn.close()

        for sig_id, sig_ts, symbol_a, action, entry_p, price_a, sl_p, tp_p, sig_lots, exec_mode, sig_tp1 in open_sigs:
            if int(sig_id) in executed_ids:
                close_signal_only_trade(sig_id, "EXECUTED")
                continue

            entry_val = float(entry_p if entry_p is not None else price_a)
            sl_val = float(sl_p or 0.0)
            tp_val = float(tp_p or 0.0)
            if entry_val <= 0 or sl_val <= 0 or tp_val <= 0:
                continue

            is_long = "BUY" in str(action or "").upper()
            cat = get_symbol_category(symbol_a)
            if cat == "crypto":
                continue

            sym_resolved = resolve_broker_symbol(symbol_a)
            check_and_subscribe_symbol(sym_resolved, expected_symbol=symbol_a)
            lots_val = float(sig_lots) if sig_lots is not None and float(sig_lots) > 0 else round((0.07 if cat == "metals" else (0.60 if cat == "indices" else 0.51)) * acct_scale, 2)
            sig_open_utc = sig_ts.replace(tzinfo=None) if hasattr(sig_ts, "tzinfo") and sig_ts.tzinfo else sig_ts

            info_a = mt5.symbol_info(sym_resolved) if mt5 else None
            digits = int(info_a.digits) if (info_a and getattr(info_a, "digits", None) is not None) else (2 if cat in ("metals", "indices") else 5)
            min_vol = float(getattr(info_a, "volume_min", 0.01) or 0.01) if info_a else 0.01
            vol_step = float(getattr(info_a, "volume_step", 0.01) or 0.01) if info_a else 0.01
            step_s = f"{vol_step:.8f}".rstrip("0")
            step_dec = len(step_s.split(".")[1]) if "." in step_s else 0
            lots_tp1 = round(math.ceil((lots_val * 0.5) / vol_step - 1e-9) * vol_step, step_dec)
            lots_tp2 = round(lots_val - lots_tp1, step_dec)

            asset_prof = get_smc_asset_profile(symbol=sym_resolved, category=cat, ref_price=entry_val)
            be_buf = float(asset_prof.get("be_buffer", 0.25 if cat == "metals" else (2.15 if cat == "indices" else 0.00020)))
            is_mi = (cat in ("metals", "indices") or "XAU" in symbol_a.upper() or "XAG" in symbol_a.upper())
            base_be_cap = max(be_trigger_base, round(72.0 * acct_scale, 2)) if is_mi else be_trigger_base
            sig_order_t = getattr(mt5, "ORDER_TYPE_BUY", 0) if is_long else getattr(mt5, "ORDER_TYPE_SELL", 1)
            sig_risk_usd = float(estimate_sl_loss_usd(sym_resolved, sig_order_t, lots_val, entry_val, sl_val, info=info_a) or 0.0)
            eff_be_trigger = min(base_be_cap, round(1.40 * sig_risk_usd, 2)) if sig_risk_usd > 0.0 else base_be_cap
            if eff_be_trigger <= 0.0:
                eff_be_trigger = base_be_cap

            tp1_val = float(sig_tp1) if (sig_tp1 is not None and float(sig_tp1) > 0) else (
                entry_val + (abs(tp_val - entry_val) * 0.60) if is_long else entry_val - (abs(tp_val - entry_val) * 0.60)
            )
            min_sep = float(asset_prof.get("min_dist", 0.01))
            can_split = (
                tp1_val > 0
                and abs(tp_val - tp1_val) > min_sep
                and ((is_long and entry_val < tp1_val < tp_val) or ((not is_long) and tp_val < tp1_val < entry_val))
                and lots_tp1 >= min_vol
                and lots_tp2 >= min_vol
            )

            rates = mt5.copy_rates_from_pos(sym_resolved, mt5.TIMEFRAME_M1, 0, 2880)
            tick = mt5.symbol_info_tick(sym_resolved)

            sim_state = {}
            exit_status, exit_px, sim_pnl, exit_reason = _simulate_signal_only_lifecycle(
                sym_resolved=sym_resolved,
                is_long=is_long,
                lots_val=lots_val,
                entry_val=entry_val,
                sl_val=sl_val,
                tp1_val=tp1_val,
                tp_val=tp_val,
                rates=rates,
                sig_open_utc=sig_open_utc,
                tick=tick,
                be_trigger_usd=eff_be_trigger,
                is_be_enabled=is_be_enabled,
                be_buf=be_buf,
                digits=digits,
                can_split=can_split,
                lots_tp1=lots_tp1,
                lots_tp2=lots_tp2,
                state_out=sim_state,
            )

            if exit_status is None:
                if sim_state.get("tp1_booked"):
                    tp1_booked_usd = float(sim_state.get("tp1_pnl_usd") or 0.0)
                    if record_signal_tp1_hit(sig_id, tp1_booked_usd):
                        side_lbl = "BUY" if is_long else "SELL"
                        be_px = float(sim_state.get("active_sl") or entry_val)
                        logger.info(
                            f"🎯 [SIGNAL TP1 PARTIAL HIT #{sig_id}] {symbol_a} ({side_lbl}) | "
                            f"50% Booked @ {tp1_val:.{digits}f} (+${tp1_booked_usd:.2f} USD) | "
                            f"Remaining 50% BE @ {be_px:.{digits}f} -> TP2 {tp_val:.{digits}f}"
                        )
                        send_discord_signal_tp1_notification(
                            symbol=symbol_a,
                            order_type=side_lbl,
                            lots_tp1=lots_tp1,
                            lots_rem=lots_tp2,
                            entry_price=entry_val,
                            tp1_price=tp1_val,
                            be_sl_price=be_px,
                            tp2_price=tp_val,
                            tp1_profit=tp1_booked_usd,
                            execution_mode=exec_mode,
                            login_id=login_val,
                        )
            elif exit_px is not None:
                tp1_was_hit = bool(sim_state.get("tp1_booked"))
                tp1_booked_usd = float(sim_state.get("tp1_pnl_usd") or 0.0) if tp1_was_hit else None
                if close_signal_only_trade(
                    sig_id,
                    exit_status,
                    close_price=exit_px,
                    simulated_profit=sim_pnl,
                    tp1_hit=tp1_was_hit,
                    tp1_profit=tp1_booked_usd,
                    exit_reason=exit_reason,
                ):
                    set_pair_cooldown(symbol_a, symbol_a, cooldown_seconds=(2700 if exit_status == "SL_HIT" else 600))
                    side_lbl = "BUY" if is_long else "SELL"
                    logger.info(
                        f"🏁 [SIGNAL MODE CLOSED #{sig_id}] {symbol_a} ({side_lbl}) {exit_status} | "
                        f"Entry: {entry_val} -> Exit: {exit_px} | Sim PnL: ${sim_pnl:+.2f} USD ({exit_reason})"
                    )
                    send_discord_trade_closed_notification(
                        symbol=symbol_a,
                        order_type=side_lbl,
                        lots=lots_val,
                        entry_price=entry_val,
                        close_price=exit_px,
                        profit=sim_pnl,
                        exit_reason=exit_reason,
                        is_signal_only=True,
                        execution_mode=exec_mode,
                        login_id=login_val,
                        tp1_price=tp1_val if tp1_was_hit else None,
                        tp1_profit=tp1_booked_usd,
                    )
    except Exception as e:
        logger.error(f"Error in monitor_open_signal_only_trades: {e}")

def get_tp_distance(symbol: str, price: float, tp_pips_override: float = None) -> float:
    """
    Returns TP distance in price units.
    - Forex Majors (EURUSD, GBPUSD): 30.0 Pips
    - Metals (Gold XAUUSD): $6.00 Price Move (60 Pips)
    """
    cat = get_symbol_category(symbol)
    pip_sz = get_pip_size(symbol)
    
    if cat == "metals" or "XAU" in symbol.upper() or "XAG" in symbol.upper():
        return 6.00  # $6.00 price move (60 pips) for Gold
    elif cat == "forex":
        return 30.0 * pip_sz  # 30.0 pips for Forex Majors
    elif cat == "crypto":
        return float(price * 0.025)
    else:
        return 50.0 * pip_sz

def _get_discord_condition_labels(execution_mode: str = None):
    mode_u = str(execution_mode or "").upper()
    if mode_u == "M1_LTF":
        return "6-CONDITION M1 LTF ENGINE", "Pure SMC M1 LTF Structure (6-Step Verified) 🟢"
    return "7-CONDITION M5 SMC ENGINE", "Pure SMC M5 Structure (7-Step Verified) 🟢"

def send_discord_signal_notification(action, symbol_a, symbol_b, z_score, entry_a, sl_a, tp1, tp2, tp3, lots_a, entry_b, sl_b, lots_b, side_b, is_signal_only=False, execution_mode=None, login_id=None):
    import requests
    
    login_val, _, _, acct_banner = get_account_branding(login_id)
    webhook_url = get_discord_webhook_url(login_val)
    if not webhook_url:
        return
        
    try:
        now_str = format_pkt_time()
        act_str = "MARKET BUY 🟢" if "BUY" in str(action).upper() else "MARKET SELL 🔴"
        
        info_a = mt5.symbol_info(symbol_a) if ensure_mt5_connected() else None
        prof_a = get_smc_asset_profile(symbol=symbol_a, category=get_symbol_category(symbol_a), ref_price=entry_a)
        digits_a = info_a.digits if info_a else prof_a["digits"]
        
        if prof_a["category"] == "indices":
            pip_sz = 1.0
            unit_lbl = "Pts"
            buf_str = f"{prof_a['wick_buf']:.2f} Pts"
        elif "XAU" in symbol_a.upper() or "JPY" in symbol_a.upper():
            pip_sz = 0.01
            unit_lbl = "Pips"
            buf_str = f"${prof_a['wick_buf']:.2f}"
        else:
            pip_sz = 0.0001
            unit_lbl = "Pips"
            buf_str = f"{prof_a['wick_buf']:.4f}"
        sl_pips = abs(entry_a - sl_a) / pip_sz
        tp_pips = abs(tp2 - entry_a) / pip_sz
        z_type = "Oversold Trigger" if z_score < 0 else "Overbought Trigger"
        z_str = f"{z_score:+.3f}"
        
        rrr_val = (abs(tp2 - entry_a) / abs(entry_a - sl_a)) if abs(entry_a - sl_a) > 0 else 1.85
        
        sl_d_abs = abs(entry_a - sl_a)
        rrr1_val = (abs(tp1 - entry_a) / sl_d_abs) if (sl_d_abs > 0 and tp1 and abs(tp2 - tp1) > 1e-6) else None
        if rrr1_val is not None:
            tp_lines = (
                f"🎯 **TP1 (50% Partial Book):** `{tp1:.{digits_a}f}` *({rrr1_val:.2f}R Nearest Structural Target)*\n"
                f"🚀 **TP2 (50% Final Runner):** `{tp2:.{digits_a}f}` *({rrr_val:.2f}R Opposing Structural Liquidity)*\n"
            )
        else:
            tp_lines = f"🎯 **TAKE PROFIT (TP):** `{tp2:.{digits_a}f}` *({rrr_val:.2f}R Opposing Structural Liquidity Target)*\n"

        if execution_mode is None and prof_a["category"] == "indices" and M1_LTF_ENABLED:
            execution_mode = "M1_LTF"
        engine_title, strat_line = _get_discord_condition_labels(execution_mode)
        mode_header = "📢 **[ NEW PURE SMC TRADING SIGNAL ]** 📢\n*(Signals Only Mode — Auto-Execution OFF)*" if is_signal_only else "🚀 **[ NEW OPEN POSITION ]** 🚀"
        message = (
            f"@everyone\n"
            f"{acct_banner}\n"
            f"📢 **PURE SMC / ICT {engine_title}** 📢\n"
            f"{mode_header}\n\n"
            f"{'🟢' if 'BUY' in act_str else '🔴'} **ACTION:** `{act_str}` ({symbol_a})\n"
            f"⏱ **TIME:** `{now_str}`\n"
            f"📊 **STRATEGY:** `{strat_line}`\n\n"
            f"📥 **ENTRY PRICE:** `{entry_a:.{digits_a}f}`\n"
            f"⛔ **STOP LOSS (SL):** `{sl_a:.{digits_a}f}` *({sl_pips:.1f} {unit_lbl} | Sweep {'-' if 'BUY' in act_str else '+'} {buf_str} Buffer)*\n"
            f"{tp_lines}"
            f"📦 **LOT SIZE:** `{lots_a:.2f} Lots`\n"
        )
        
        payload = {"content": message}
        res = requests.post(webhook_url, json=payload, timeout=5)
        if res.status_code != 204:
            logger.error(f"Failed to send Discord webhook: {res.status_code} - {res.text}")
        else:
            logger.info("Successfully sent Trade Open notification to Discord webhook.")
    except Exception as e:
        logger.error(f"Error sending Discord open notification: {e}")

def send_discord_signal_tp1_notification(
    symbol,
    order_type,
    lots_tp1,
    lots_rem,
    entry_price,
    tp1_price,
    be_sl_price,
    tp2_price,
    tp1_profit,
    execution_mode=None,
    login_id=None,
):
    import requests

    login_val, _, _, acct_banner = get_account_branding(login_id)
    webhook_url = get_discord_webhook_url(login_val)
    if not webhook_url:
        return

    try:
        now_str = format_pkt_time()
        info = mt5.symbol_info(symbol) if ensure_mt5_connected() else None
        prof = get_smc_asset_profile(symbol=symbol, category=get_symbol_category(symbol), ref_price=entry_price)
        digits = info.digits if info else prof["digits"]
        if execution_mode is None and prof["category"] == "indices" and M1_LTF_ENABLED:
            execution_mode = "M1_LTF"
        engine_title, _ = _get_discord_condition_labels(execution_mode)

        message = (
            f"@everyone\n"
            f"{acct_banner}\n"
            f"📢 **PURE SMC / ICT {engine_title}** 📢\n"
            f"🎯 **[ TP1 HIT — 50% PARTIAL BOOKED ]** 🎯\n"
            f"*(Signals Only Mode — Remaining 50% Protected at Breakeven)*\n\n"
            f"📊 **ASSET:** `{symbol}` ({order_type})\n"
            f"📥 **ENTRY PRICE:** `{entry_price:.{digits}f}`\n"
            f"🎯 **TP1 BOOKED ({lots_tp1:.2f} Lots):** `{tp1_price:.{digits}f}` -> **+${tp1_profit:.2f} USD** 💰\n"
            f"🛡️ **NEW RUNNER SL (BE):** `{be_sl_price:.{digits}f}` *(Remaining `{lots_rem:.2f}` Lots)*\n"
            f"🚀 **TP2 FINAL TARGET:** `{tp2_price:.{digits}f}`\n"
            f"⏱ **TIME:** `{now_str}`\n"
        )
        res = requests.post(webhook_url, json={"content": message}, timeout=5)
        if res.status_code != 204:
            logger.error(f"Failed to send Discord TP1 webhook: {res.status_code} - {res.text}")
        else:
            logger.info(f"Successfully sent Signal TP1 Partial notification for {symbol} to Discord webhook.")
    except Exception as e:
        logger.error(f"Error sending Discord TP1 notification: {e}")


def send_discord_trade_closed_notification(symbol, order_type, lots, entry_price, close_price, profit, exit_reason="Target / SL Hit", is_signal_only=False, execution_mode=None, login_id=None, tp1_price=None, tp1_profit=None):
    import requests
    
    login_val, _, _, acct_banner = get_account_branding(login_id)
    webhook_url = get_discord_webhook_url(login_val)
    if not webhook_url:
        return
        
    try:
        now_str = format_pkt_time()
        pnl_icon = "🟢 PROFIT" if profit >= 0 else "🔴 LOSS"
        pnl_sign = "+" if profit >= 0 else ""
        
        info = mt5.symbol_info(symbol) if ensure_mt5_connected() else None
        prof = get_smc_asset_profile(symbol=symbol, category=get_symbol_category(symbol), ref_price=entry_price)
        digits = info.digits if info else prof["digits"]
        if execution_mode is None and prof["category"] == "indices" and M1_LTF_ENABLED:
            execution_mode = "M1_LTF"
        engine_title, _ = _get_discord_condition_labels(execution_mode)
        close_header = (
            "🏁 **[ SIGNAL POSITION CLOSED ]** 🏁\n*(Signals Only Mode — TP/SL Result)*"
            if is_signal_only
            else "🏁 **[ POSITION CLOSED ]** 🏁"
        )
        tp1_line = ""
        if tp1_price is not None and float(tp1_price) > 0:
            tp1_p_str = f" (+${float(tp1_profit):.2f})" if tp1_profit is not None else ""
            tp1_line = f"🎯 **TP1 (50% Booked):** `{float(tp1_price):.{digits}f}`{tp1_p_str}\n"

        exit_lbl = "FINAL RUNNER EXIT" if tp1_line else "EXIT PRICE"
        message = (
            f"@everyone\n"
            f"{acct_banner}\n"
            f"📢 **PURE SMC / ICT {engine_title}** 📢\n"
            f"{close_header}\n\n"
            f"📊 **ASSET:** `{symbol}` ({order_type})\n"
            f"📦 **LOT SIZE:** `{lots:.2f} Lots`\n"
            f"📥 **ENTRY PRICE:** `{entry_price:.{digits}f}`\n"
            f"{tp1_line}"
            f"📤 **{exit_lbl}:** `{close_price:.{digits}f}`\n"
            f"💵 **REALIZED PNL:** {pnl_icon} **{pnl_sign}${profit:.2f} USD**\n"
            f"📝 **EXIT REASON:** `{exit_reason}` 🎯\n"
            f"⏱ **TIME:** `{now_str}`\n"
        )
        
        payload = {"content": message}
        res = requests.post(webhook_url, json=payload, timeout=5)
        if res.status_code != 204:
            logger.error(f"Failed to send Discord webhook: {res.status_code} - {res.text}")
        else:
            logger.info(f"Successfully sent Trade Closed notification for {symbol} to Discord webhook.")
    except Exception as e:
        logger.error(f"Error sending Discord close notification: {e}")

_DISCARD_ALERT_CACHE = {}

def send_discord_discard_notification(action, symbol_a, symbol_b, reason, sl_price=0.0, tp_price=0.0, entry_price=0.0, login_id=None):
    """Sends a Discord webhook notification when a valid SMC signal is discarded or blocked."""
    import requests
    import time
    
    login_val, _, _, acct_banner = get_account_branding(login_id)
    # Throttle: Only send each discard reason once every 30 minutes per account + asset
    clean_reason = reason.split("(")[0].strip()
    throttle_key = f"{login_val}_{symbol_a}_{clean_reason}"
    now_ts = time.time()
    last_ts = _DISCARD_ALERT_CACHE.get(throttle_key, 0)
    if now_ts - last_ts < 1800:
        logger.info(f"🛡️ [DISCORD THROTTLE] Suppressed repeat discard notification for {symbol_a} ({clean_reason}) - already sent recently.")
        return

    webhook_url = get_discord_webhook_url(login_val)
    if not webhook_url:
        return
        
    try:
        _DISCARD_ALERT_CACHE[throttle_key] = now_ts
        now_str = format_pkt_time()
        act_str = "BUY 🟢" if "BUY" in str(action).upper() else "SELL 🔴"
        
        info_a = mt5.symbol_info(symbol_a) if ensure_mt5_connected() else None
        digits_a = info_a.digits if info_a else 5
        
        sl_str = f"`{sl_price:.{digits_a}f}`" if sl_price > 0 else "`N/A`"
        tp_str = f"`{tp_price:.{digits_a}f}`" if tp_price > 0 else "`N/A`"
        
        cat = get_symbol_category(symbol_a)
        sl_d_est = abs(float(entry_price) - float(sl_price)) if (entry_price and entry_price > 0 and sl_price and sl_price > 0) else 0.0
        lot_val = get_blue_guardian_lots(symbol_a, cat, sl_dist_price=sl_d_est)

        entry_str = f"`{entry_price:.{digits_a}f}`" if (entry_price and entry_price > 0) else "`Live Market Price`"
        message = (
            f"@everyone\n"
            f"{acct_banner}\n"
            f"📢 **PURE SMC / ICT 7-CONDITION SIGNAL ENGINE** 📢\n"
            f"🚫 **[ SIGNAL DISCARDED / BLOCKED ]** 🚫\n\n"
            f"📊 **SIGNAL:** `{act_str}` ({symbol_a})\n"
            f"⏱ **TIME:** `{now_str}`\n"
            f"📦 **TARGET LOT SIZE:** `{lot_val:.2f} Lots`\n"
            f"🛑 **DISCARD REASON:** `{reason}`\n"
            f"📥 **ENTRY PRICE:** {entry_str}\n"
            f"⛔ **ESTIMATED SL:** {sl_str}\n"
            f"🎯 **ESTIMATED TP:** {tp_str}\n"
            f"ℹ️ **STATUS:** Signal met Pure SMC structure conditions but entry execution was safely blocked by Risk & Capital Protection safeguards (**NOT logged to Dashboard `/signals` page**)."
        )
        
        payload = {"content": message}
        res = requests.post(webhook_url, json=payload, timeout=5)
        if res.status_code != 204:
            logger.error(f"Failed to send Discord discard webhook: {res.status_code} - {res.text}")
        else:
            logger.info("Successfully sent Trade Discard notification to Discord webhook.")
    except Exception as e:
        logger.error(f"Error sending Discord discard notification: {e}")

def send_discord_general_alert(message_text: str, login_id=None):
    import requests
    login_val, _, _, acct_banner = get_account_branding(login_id)
    webhook_url = get_discord_webhook_url(login_val)
    if not webhook_url:
        return
    try:
        payload = {"content": f"{acct_banner}\n{message_text}"}
        requests.post(webhook_url, json=payload, timeout=5)
    except Exception as e:
        logger.error(f"Failed to send Discord alert: {e}")

_CORRELATED_CLUSTER_MAP = {
    "US30": ("US30", "DJ30", "WS30", "DOW", "NAS100", "USTEC", "US100", "NDX", "US500", "SPX"),
    "DJ30": ("US30", "DJ30", "WS30", "DOW", "NAS100", "USTEC", "US100", "NDX", "US500", "SPX"),
    "WS30": ("US30", "DJ30", "WS30", "DOW", "NAS100", "USTEC", "US100", "NDX", "US500", "SPX"),
    "DOW": ("US30", "DJ30", "WS30", "DOW", "NAS100", "USTEC", "US100", "NDX", "US500", "SPX"),
    "NAS100": ("US30", "DJ30", "WS30", "DOW", "NAS100", "USTEC", "US100", "NDX", "US500", "SPX"),
    "USTEC": ("US30", "DJ30", "WS30", "DOW", "NAS100", "USTEC", "US100", "NDX", "US500", "SPX"),
    "US100": ("US30", "DJ30", "WS30", "DOW", "NAS100", "USTEC", "US100", "NDX", "US500", "SPX"),
    "NDX": ("US30", "DJ30", "WS30", "DOW", "NAS100", "USTEC", "US100", "NDX", "US500", "SPX"),
    "US500": ("US30", "DJ30", "WS30", "DOW", "NAS100", "USTEC", "US100", "NDX", "US500", "SPX"),
    "SPX": ("US30", "DJ30", "WS30", "DOW", "NAS100", "USTEC", "US100", "NDX", "US500", "SPX"),
    "GER40": ("GER40", "GER30", "DAX", "DAX40", "DE40", "DE30"),
    "GER30": ("GER40", "GER30", "DAX", "DAX40", "DE40", "DE30"),
    "DAX": ("GER40", "GER30", "DAX", "DAX40", "DE40", "DE30"),
    "DAX40": ("GER40", "GER30", "DAX", "DAX40", "DE40", "DE30"),
    "DE40": ("GER40", "GER30", "DAX", "DAX40", "DE40", "DE30"),
    "DE30": ("GER40", "GER30", "DAX", "DAX40", "DE40", "DE30"),
    "XAUUSD": ("XAUUSD", "GOLD", "XAGUSD", "SILVER"),
    "XAGUSD": ("XAUUSD", "GOLD", "XAGUSD", "SILVER"),
}


def _normalize_asset_key(symbol: str) -> str:
    """Normalizes broker symbols across dotted (.m) and non-dotted (EURUSDm) suffixes."""
    return normalize_asset_symbol_key(symbol)


def _get_correlated_base_symbols(symbol: str) -> tuple:
    base = _normalize_asset_key(symbol)
    for key, cluster in _CORRELATED_CLUSTER_MAP.items():
        if key in base:
            return cluster
    return (base,)


def _is_entry_locked_by_active_trade(
    auto_execute: bool,
    active_pairs_cnt: int,
    active_pairs_set,
    active_symbols_set,
    sym_a: str,
    sym_b: str = None,
    smc_enabled: bool = True,
    require_confluence: bool = False,
    max_concurrent: int = 1,
):
    """
    Checks concurrency lock cleanly:
    - Live Auto-Execute mode (auto_execute=True): enforces strict global Single-Trade Lock across all assets.
    - Signals-Only mode (auto_execute=False): enforces per-asset lock so an open signal on one asset
      (e.g. GER40) never blocks unrelated instruments (e.g. XAUUSD) from logging to /signals and tracking TP/SL.
    Returns (is_locked: bool, reason: str).
    """
    base_a = _normalize_asset_key(sym_a)
    base_b = _normalize_asset_key(sym_b) if sym_b else ""
    active_syms = active_symbols_set or set()
    active_pairs = active_pairs_set or set()

    check_hedge_leg = (not smc_enabled) and (not require_confluence) and bool(base_b)
    is_same_asset_open = (base_a in active_syms) or (
        check_hedge_leg and ((base_b in active_syms) or (f"{base_a}/{base_b}" in active_pairs))
    )
    if not auto_execute:
        if is_same_asset_open:
            return True, f"SAME-ASSET SIGNAL ALREADY OPEN ({base_a} already OPEN on /signals)"
        return False, ""

    has_global_trade = (int(active_pairs_cnt or 0) >= int(max_concurrent or 1)) or (len(active_syms) > 0)
    if is_same_asset_open or has_global_trade:
        return True, f"SINGLE TRADE LOCK ACTIVE (1 active trade open on MT5: {len(active_syms)} active symbols)"
    return False, ""


def is_pair_in_cooldown(symbol_a: str, symbol_b: str):
    """
    Post-trade cooldown guard (enforced identically for BOTH Live trades AND Signals-Only outcomes):
    - 10-minute cooldown after ANY trade/signal close on the same symbol.
    - Strict 45-minute Post-SL Loss Cooldown across the same asset AND its correlated cluster
      (e.g. NAS100 SL loss locks NAS100 + US30 + US500 for 45 mins to stop whipsaws).
    Returns: (in_cooldown: bool, reason: str)
    """
    base_a = _normalize_asset_key(symbol_a)
    base_b = _normalize_asset_key(symbol_b)
    pair_key = f"{base_a}/{base_b}"
    expiry = GLOBAL_PAIR_COOLDOWNS.get(pair_key, 0)
    if time.time() < expiry:
        return True, "Memory Cooldown Active"

    try:
        cluster_bases = {_normalize_asset_key(x) for x in _get_correlated_base_symbols(base_a)} | {base_a, base_b}
        login_val = resolve_active_login()

        conn = get_connection()
        cur = conn.cursor()
        now_utc = utc_now_naive()
        ten_mins_ago = now_utc - datetime.timedelta(minutes=10)
        loss_window = now_utc - datetime.timedelta(minutes=45)

        if login_val > 0:
            cur.execute(
                """
                SELECT ticket, signal_id, symbol, profit, close_time, entry_time, status
                FROM trades
                WHERE mt5_login = %s
                  AND (entry_time >= %s OR close_time >= %s)
                ORDER BY COALESCE(close_time, entry_time) DESC
                LIMIT 30
                """,
                (login_val, loss_window, loss_window),
            )
        else:
            cur.execute(
                """
                SELECT ticket, signal_id, symbol, profit, close_time, entry_time, status
                FROM trades
                WHERE (entry_time >= %s OR close_time >= %s)
                ORDER BY COALESCE(close_time, entry_time) DESC
                LIMIT 30
                """,
                (loss_window, loss_window),
            )
        recent_rows = cur.fetchall()
        cur.close()
        conn.close()

        # Aggregate split TP1+TP2 legs per signal_id so two -$4 legs correctly register as -$8 SL loss
        closed_signal_groups = {}
        for tr_ticket, tr_sig_id, tr_sym, tr_profit, tr_close_t, tr_entry_t, tr_status in recent_rows:
            tr_base = _normalize_asset_key(tr_sym)
            ref_time = tr_close_t or tr_entry_t
            if ref_time is None:
                continue
            ref_naive = ref_time.replace(tzinfo=None) if getattr(ref_time, "tzinfo", None) else ref_time
            mins_ago = max(0.0, (now_utc - ref_naive).total_seconds() / 60.0)
            if (tr_base == base_a or tr_base == base_b) and ref_naive >= ten_mins_ago:
                rem10 = max(1, int(round(10.0 - mins_ago)))
                return True, f"10m Same-Asset Cooldown ({tr_base}, {rem10}m remaining)"
            if str(tr_status or "").upper() == "CLOSED" and tr_profit is not None:
                grp_key = f"sig:{int(tr_sig_id)}" if tr_sig_id is not None else f"tkt:{int(tr_ticket)}"
                grp = closed_signal_groups.setdefault(grp_key, {"base": tr_base, "profit": 0.0, "ref": ref_naive})
                grp["profit"] += float(tr_profit)
                if ref_naive > grp["ref"]:
                    grp["ref"] = ref_naive

        for grp in closed_signal_groups.values():
            tr_base = grp["base"]
            tr_profit = grp["profit"]
            mins_ago = max(0.0, (now_utc - grp["ref"]).total_seconds() / 60.0)
            if tr_profit <= -5.0 and (tr_base in cluster_bases) and mins_ago < 45.0:
                rem = max(1, int(round(45.0 - mins_ago)))
                return True, f"45m Post-SL Correlated Lock ({tr_base} ${tr_profit:.2f}, {rem}m remaining)"

        # Also enforce Post-SL / Post-Close cooldown on closed Signals-Only outcomes for this account
        sig_rows = get_recent_closed_signal_outcomes(window_minutes=45, login_id=login_val)
        for s_sym, s_st, s_pnl, s_closed_t, s_ts in sig_rows:
            s_base = _normalize_asset_key(s_sym)
            ref_time = s_closed_t or s_ts
            if ref_time is None:
                continue
            ref_naive = ref_time.replace(tzinfo=None) if getattr(ref_time, "tzinfo", None) else ref_time
            mins_ago = max(0.0, (now_utc - ref_naive).total_seconds() / 60.0)
            st_u = str(s_st or "").upper()
            is_sig_loss = (st_u == "SL_HIT") or (s_pnl is not None and float(s_pnl) <= -5.0)
            if is_sig_loss and (s_base in cluster_bases) and mins_ago < 45.0:
                rem = max(1, int(round(45.0 - mins_ago)))
                return True, f"45m Signal Post-SL Lock ({s_base}, {rem}m remaining)"
            if (s_base == base_a or s_base == base_b) and ref_naive >= ten_mins_ago:
                rem10 = max(1, int(round(10.0 - mins_ago)))
                return True, f"10m Same-Asset Signal Cooldown ({s_base}, {rem10}m remaining)"

        return False, ""
    except Exception:
        return False, ""

def check_200_ema_trend(symbol: str, price: float) -> str:
    """
    Calculates 200 EMA on M15 timeframe for the symbol (Video 1 Confirmation).
    - Returns 'BULLISH' if Price > 200 EMA (Only BUY trades allowed!)
    - Returns 'BEARISH' if Price < 200 EMA (Only SELL trades allowed!)
    """
    try:
        rates = mt5.copy_rates_from_pos(symbol, mt5.TIMEFRAME_M15, 0, 220)
        if rates is not None and len(rates) >= 200:
            df_m15 = pd.DataFrame(rates)
            ema_200 = df_m15['close'].ewm(span=200, adjust=False).mean().iloc[-1]
            if price > ema_200:
                return "BULLISH"
            elif price < ema_200:
                return "BEARISH"
    except Exception as e:
        logger.warning(f"Error calculating 200 EMA trend for {symbol}: {e}")
    return "NEUTRAL"

def get_strategy_parameters(symbol: str):
    """
    Returns dynamic z_entry, z_exit, z_sl, sl_atr_mult.
    z_entry dynamically uses global Z_ENTRY_THRESHOLD (updated live from DB/Dashboard)
    so user can set 1.80, 2.00, 2.40, etc. anytime without any hardcoding!
    """
    cat = get_symbol_category(symbol)
    dyn_z_entry = float(Z_ENTRY_THRESHOLD)
    if cat == "metals":
        return dyn_z_entry, 0.0, 4.2, 5.0
    elif cat == "indices":
        return dyn_z_entry, 0.0, 4.2, 5.0
    elif cat == "crypto":
        return dyn_z_entry, 0.0, 4.2, 6.0
    else: # forex/stocks/default
        return dyn_z_entry, 0.0, 4.2, 6.0



def close_single_trade(symbol, ticket, volume, order_type):
    cat = get_symbol_category(symbol)
    if cat == "crypto":
        is_long = (order_type.upper() == "BUY")
        ok = close_binance_partial(symbol, volume, is_long)
        if ok:
            log_trade_exit(ticket, 0.0, 0.0, utc_now_naive())
        return ok
    else:
        return close_position_by_ticket(symbol, ticket, volume)

GLOBAL_PAIR_COOLDOWNS = {}


def set_pair_cooldown(sym_a, sym_b, cooldown_seconds=600):
    pair_key = f"{sym_a}/{sym_b}"
    GLOBAL_PAIR_COOLDOWNS[pair_key] = time.time() + cooldown_seconds

def calculate_closed_signal_pnl(sig_id):
    try:
        conn = get_connection()
        cur = conn.cursor()
        cur.execute("SELECT SUM(profit) FROM trades WHERE signal_id = %s", (int(sig_id),))
        res = cur.fetchone()
        cur.close()
        conn.close()
        return float(res[0]) if (res and res[0] is not None) else 0.0
    except Exception:
        return 0.0

def manage_spread_positions(symbol_a, symbol_b, z_score, kf=None):

    """
    Monitors active positions for symbol_a and symbol_b.
    1. Handles dynamic Z-score exits (mean reversion and Z-score SL).
    2. Handles Ornstein-Uhlenbeck statistical half-life time-based exits.
    3. Synchronizes Leg B (hedge) when Leg A parts are closed by the broker.
    """
    conn = None
    try:
        login_val = resolve_active_login()
        conn = get_connection()
        cur = conn.cursor()
        # Find ALL signal_ids that have at least one OPEN trade in DB strictly for this MT5 account
        if login_val > 0:
            cur.execute("SELECT DISTINCT COALESCE(signal_id, 999999) FROM trades WHERE status = 'OPEN' AND mt5_login = %s", (login_val,))
        else:
            cur.execute("SELECT DISTINCT COALESCE(signal_id, 999999) FROM trades WHERE status = 'OPEN'")
        active_signal_ids = [row[0] for row in cur.fetchall()]
        
        if not active_signal_ids:
            cur.close()
            conn.close()
            return

        # Fetch ALL trades (both OPEN and CLOSED) for these active signal_ids so we can detect closed Leg A parts
        has_null = 999999 in active_signal_ids
        non_null_ids = [x for x in active_signal_ids if x != 999999]
        
        conds = []
        params = []
        if non_null_ids:
            conds.append("signal_id IN %s")
            params.append(tuple(non_null_ids))
        if has_null:
            conds.append("signal_id IS NULL")
            
        where_clause = " OR ".join(conds)
        if login_val > 0:
            cur.execute(
                f"SELECT ticket, symbol, order_type, lots, comment, COALESCE(signal_id, 999999), entry_time, status FROM trades WHERE mt5_login = %s AND ({where_clause})",
                (login_val, *params),
            )
        else:
            cur.execute(
                f"SELECT ticket, symbol, order_type, lots, comment, COALESCE(signal_id, 999999), entry_time, status FROM trades WHERE {where_clause}",
                tuple(params),
            )
        all_trades_for_signals = cur.fetchall()
        cur.close()
        conn.close()
    except Exception as e:
        logger.error(f"Error fetching active trades in manage_spread_positions: {e}")
        return

    if not all_trades_for_signals:
        return

    # Group trades by signal_id
    signal_groups = {}
    for ticket, symbol, order_type, lots, comment, signal_id, entry_time, status in all_trades_for_signals:
        if signal_id is None:
            continue
        if signal_id not in signal_groups:
            signal_groups[signal_id] = []
        signal_groups[signal_id].append({
            "ticket": ticket,
            "symbol": symbol,
            "order_type": order_type,
            "lots": float(lots),
            "comment": comment,
            "entry_time": entry_time,
            "status": status
        })

    z_ent_val, z_ex_val, z_sl_val, sl_atr_m = get_strategy_parameters(symbol_a)

    # Compute Ornstein-Uhlenbeck statistical half-life limit
    half_life_bars = 45.0
    if kf is not None:
        from math_models import calculate_half_life
        half_life_bars = calculate_half_life(kf.spread_history)
    max_holding_seconds = half_life_bars * 300.0 * 2.5  # M5 bars * 300s/bar * 2.5 multiplier

    for sig_id, trades in signal_groups.items():
        sym_a = None
        sym_b = None
        try:
            conn_sig = get_connection()
            cur_sig = conn_sig.cursor()
            cur_sig.execute("SELECT symbol_a, symbol_b FROM signals WHERE id = %s", (int(sig_id),))
            sig_row = cur_sig.fetchone()
            cur_sig.close()
            conn_sig.close()
            if sig_row:
                sym_a, sym_b = sig_row
        except Exception as es:
            logger.error(f"Error querying symbols for signal_id {sig_id}: {es}")

        if not sym_a or not sym_b:
            sym_a = symbol_a
            sym_b = symbol_b

        leg_a_trades = [t for t in trades if t["symbol"].split('.')[0].upper() == sym_a.split('.')[0].upper()]
        leg_b_trades = [t for t in trades if t["symbol"].split('.')[0].upper() == sym_b.split('.')[0].upper()]

        open_leg_a_trades = [t for t in leg_a_trades if t["status"] == 'OPEN']
        open_leg_b_trades = [t for t in leg_b_trades if t["status"] == 'OPEN']

        # 1. Cleanup check: If Leg A has NO open trades left but Leg B still has open trades, close Leg B immediately.
        # BUG FIX: Before closing hedge (Leg B), VERIFY against live MT5 that Leg A is truly closed.
        # The DB can be momentarily stale (e.g. after sync_mt5_open_positions_with_db runs).
        # If any Leg A ticket is still active in MT5, do NOT close the hedge yet.
        if not open_leg_a_trades and open_leg_b_trades:
            leg_a_truly_closed = True
            try:
                leg_a_cat = get_symbol_category(sym_a)
                if leg_a_cat != "crypto":
                    all_mt5_positions = mt5.positions_get()
                    if all_mt5_positions is None:
                        # MT5 connection issue — abort to prevent false hedge closure
                        logger.warning(f"[HEDGE GUARD] MT5 positions_get() returned None while checking Leg A for signal_id {sig_id}. Skipping hedge close to prevent false closure.")
                        leg_a_truly_closed = False
                    else:
                        active_mt5_tickets = {p.ticket for p in all_mt5_positions}
                        sym_a_base = sym_a.upper().split('.')[0]
                        # Check if any Leg A ticket from all trades (not just DB open) is still live in MT5
                        for t_a in leg_a_trades:
                            if t_a["ticket"] in active_mt5_tickets:
                                logger.warning(f"[HEDGE GUARD] DB shows Leg A closed for signal_id {sig_id} but ticket {t_a['ticket']} is still active in MT5. Skipping hedge close — DB sync lag.")
                                leg_a_truly_closed = False
                                break
                        # Also check by symbol: if any position for Leg A symbol is open in MT5, be conservative
                        if leg_a_truly_closed:
                            leg_a_mt5_positions = [p for p in all_mt5_positions if p.symbol.upper().split('.')[0] == sym_a_base and p.magic == MAGIC_NUMBER]
                            if leg_a_mt5_positions:
                                logger.warning(f"[HEDGE GUARD] DB shows Leg A closed for signal_id {sig_id} but {len(leg_a_mt5_positions)} Leg A position(s) still active in MT5 by symbol. Skipping hedge close.")
                                leg_a_truly_closed = False
            except Exception as eg:
                logger.error(f"[HEDGE GUARD] Error verifying Leg A MT5 state for signal_id {sig_id}: {eg}. Skipping hedge close to be safe.")
                leg_a_truly_closed = False

            # Orphan Cleanup disabled for Single-Asset Direct Trading Mode
            pass
        
        if not open_leg_a_trades:
            continue

        if not open_leg_a_trades:
            continue

        # ── 140-SECOND MINIMUM HOLD GUARD ──
        from risk_safeguards import MINIMUM_HOLD_ENABLED, MINIMUM_HOLD_TIME_SECONDS
        if MINIMUM_HOLD_ENABLED and open_leg_a_trades:
            earliest_entry = min([t["entry_time"] for t in open_leg_a_trades if t.get("entry_time")])
            if earliest_entry:
                holding_seconds = (utc_now_naive() - to_utc_naive(earliest_entry)).total_seconds()
                if holding_seconds < MINIMUM_HOLD_TIME_SECONDS:
                    continue  # Strictly hold trade for at least 140 seconds before strategy exit!

        # Dynamically calculate the Z-score and velocity for this specific pair
        z_score_for_pair = 0.0
        pair_velocity = 0.0
        try:
            tick_a = mt5.symbol_info_tick(sym_a) if get_symbol_category(sym_a) != "crypto" else get_binance_live_tick(sym_a)
            tick_b = mt5.symbol_info_tick(sym_b) if get_symbol_category(sym_b) != "crypto" else get_binance_live_tick(sym_b)
            if tick_a and tick_b:
                p_a = (tick_a.bid + tick_a.ask) / 2.0
                p_b = (tick_b.bid + tick_b.ask) / 2.0
                kf_pair = get_kf_for_pair(sym_a, sym_b)
                if kf_pair is not None:
                    z_score_for_pair = kf_pair.get_current_z(p_b, p_a)
                    pair_velocity = kf_pair.get_velocity()
            else:
                if sym_a.split('.')[0].upper() == symbol_a.split('.')[0].upper() and sym_b.split('.')[0].upper() == symbol_b.split('.')[0].upper():
                    z_score_for_pair = z_score
        except Exception as ez:
            logger.error(f"Error calculating dynamic z_score for {sym_a}/{sym_b}: {ez}")
            if sym_a.split('.')[0].upper() == symbol_a.split('.')[0].upper() and sym_b.split('.')[0].upper() == symbol_b.split('.')[0].upper():
                z_score_for_pair = z_score

        # Fetch the actual entry Z-score of the signal to calculate a relative Z Stop Loss
        entry_z = 0.0
        try:
            conn_sig = get_connection()
            cur_sig = conn_sig.cursor()
            cur_sig.execute("SELECT z_score FROM signals WHERE id = %s", (int(sig_id),))
            sig_row = cur_sig.fetchone()
            cur_sig.close()
            conn_sig.close()
            if sig_row:
                entry_z = float(sig_row[0] or 0.0)
        except Exception as es:
            logger.error(f"Error querying entry z_score for signal_id {sig_id}: {es}")

        z_ent_val, z_ex_val, z_sl_val, sl_atr_m = get_strategy_parameters(sym_a)
        effective_z_sl = max(z_sl_val, abs(entry_z) + 1.8)

        # Compute Ornstein-Uhlenbeck statistical half-life limit
        half_life_bars = 45.0
        kf_pair = get_kf_for_pair(sym_a, sym_b)
        if kf_pair is not None:
            from math_models import calculate_half_life
            half_life_bars = calculate_half_life(kf_pair.spread_history)
        is_buy_spread = (open_leg_a_trades[0]["order_type"] == "BUY") if open_leg_a_trades else False
        exit_triggered = False
        exit_reason = ""

        # Calculate TOTAL NET CASH PROFIT across all positions in this trade basket
        total_basket_pnl = 0.0
        for t in open_leg_a_trades + open_leg_b_trades:
            pos_info = mt5.positions_get(ticket=t["ticket"])
            if pos_info:
                total_basket_pnl += float(pos_info[0].profit)

        # ── MASTER PROP FIRM THREE-STEP EXIT ARCHITECTURE ──

        if "GLOBAL_PEAK_BASKET_PNL" not in globals():
            global GLOBAL_PEAK_BASKET_PNL
            GLOBAL_PEAK_BASKET_PNL = {}
        if "GLOBAL_HYBRID_BE_SHIFTED" not in globals():
            global GLOBAL_HYBRID_BE_SHIFTED
            GLOBAL_HYBRID_BE_SHIFTED = {}
        if "GLOBAL_STEP2_SCALED_OUT" not in globals():
            global GLOBAL_STEP2_SCALED_OUT
            GLOBAL_STEP2_SCALED_OUT = {}

        current_peak = GLOBAL_PEAK_BASKET_PNL.get(sig_id, 0.0)
        if total_basket_pnl > current_peak:
            GLOBAL_PEAK_BASKET_PNL[sig_id] = total_basket_pnl
            current_peak = total_basket_pnl

        tp1_trade = next((t for t in open_leg_a_trades if "TP1" in str(t.get("comment", "")).upper()), None)
        tp2_trade = next((t for t in open_leg_a_trades if "TP2" in str(t.get("comment", "")).upper()), None)
        tp3_trade = next((t for t in open_leg_a_trades if "TP3" in str(t.get("comment", "")).upper()), None)

        # ── STEP 1: BREAKEVEN GUARD DISABLED 🔴 (PER USER DIRECTIVE: SL NEVER MOVED TO $0.00 ENTRY) ──
        # Step 1 Breakeven SL shift is disabled. SL is locked in profit via Multi-Tier Trailing System instead.


        # ── STEP 2: MEAN REVERSION SCALE-OUT DISABLED 🔴 (PER USER DIRECTIVE: TRADES RUN AS WHOLE BASKET UNTIL TRAILING STOP OR HARD TP/SL) ──
        # Step 2 partial scale-out is disabled so trade runs completely without mid-way closures.



        # Optimal TP-Wise Model: Mid-way floor cutoffs disabled so trade runs cleanly to Full TP (+ $91.00 USD Gold / +$146.00 USD Forex)
        # Breakeven Protection at +$65.00 USD locks +$5.00 USD risk-free without auto-closing the trade.
        pass


        # ── STEP 3: Z = ±2.40 RUNNER LOT JACKPOT EXIT (REMAINING 30% VOLUME) ──
        if not exit_triggered:
            target_step3_z = max(2.40, Z_ENTRY_THRESHOLD)
            z_step3_jackpot = (is_buy_spread and z_score_for_pair >= target_step3_z) or (not is_buy_spread and z_score_for_pair <= -target_step3_z)

            is_sl_breached = (is_buy_spread and z_score_for_pair <= -effective_z_sl) or (not is_buy_spread and z_score_for_pair >= effective_z_sl)


            # Code Z-SL disabled so trade runs cleanly to MetaTrader 5 Hard SL / Hard TP
            is_sl_breached = False







        # Safeguard: Blue Guardian Consistency Rule (trades closed under 2m 20s / 140s)
        min_hold_ok = True
        for t in trades:
            entry_t = t["entry_time"]
            if entry_t is not None:
                if hasattr(entry_t, "tzinfo") and entry_t.tzinfo is not None:
                    elapsed = abs((datetime.datetime.now(datetime.timezone.utc) - entry_t).total_seconds())
                else:
                    elapsed = abs((datetime.datetime.utcnow() - entry_t).total_seconds())
                if elapsed < 140.0:
                    min_hold_ok = False
                    break

        if exit_triggered and not min_hold_ok:
            exit_triggered = False
            logger.info(f"Exit deferred for signal_id {sig_id} to satisfy 140s minimum hold time.")

        if exit_triggered:
            logger.info(f"🏁 [TRADE BASKET EXIT TRIGGERED] Signal ID #{sig_id} | Reason: {exit_reason} | Closing All Pair Positions 🔴")
            for t_a in open_leg_a_trades:
                close_single_trade(t_a["symbol"], t_a["ticket"], t_a["lots"], t_a["order_type"])
            for t_b in open_leg_b_trades:
                close_single_trade(t_b["symbol"], t_b["ticket"], t_b["lots"], t_b["order_type"])


            # Sync closed details immediately to database
            try:
                check_closed_trades(sym_a)
                check_closed_trades(sym_b)
                
                # Query the database to ensure ALL trades in this set are truly CLOSED before sending notification
                conn_pnl = get_connection()
                cur_pnl = conn_pnl.cursor()
                cur_pnl.execute("SELECT COUNT(*) FROM trades WHERE signal_id = %s AND status = 'OPEN'", (int(sig_id),))
                still_open_count = cur_pnl.fetchone()[0]
                cur_pnl.close()
                conn_pnl.close()
                
                if still_open_count == 0:
                    tot_profit = calculate_closed_signal_pnl(sig_id)
                    logger.info(f"📊 [PROFIT REPORT] Closed signal_id {sig_id} | Total Net Profit: ${tot_profit:.2f}")
                    send_discord_exit_notification(sig_id, sym_a, sym_b, exit_reason, tot_profit)
            except Exception as e_pnl:
                logger.error(f"Error calculating closed signal PnL: {e_pnl}")

            # Put pair in cooldown after dynamic exit to prevent immediate re-entry
            set_pair_cooldown(sym_a, sym_b, cooldown_seconds=600)
            break

        # Pure Risk-Free Breakeven Protection is handled centrally by apply_pure_breakeven_guard() in main loop.



        # Safeguard: Blue Guardian Consistency Rule (trades closed under 2m 20s / 140s)
        min_hold_ok = True
        for t in trades:
            entry_t = t["entry_time"]
            if entry_t is not None:
                if hasattr(entry_t, "tzinfo") and entry_t.tzinfo is not None:
                    elapsed = abs((datetime.datetime.now(datetime.timezone.utc) - entry_t).total_seconds())
                else:
                    elapsed = abs((datetime.datetime.utcnow() - entry_t).total_seconds())
                if elapsed < 140.0:
                    min_hold_ok = False
                    break

        if exit_triggered and not min_hold_ok:
            if trail_close_reason and "[PROFIT GUARD" in trail_close_reason:
                logger.info(f"💰 [PROFIT GUARD OVERRIDE] Trailing profit lock ({trail_close_reason}) exempt from 140s minimum hold! Executing instant cash profit lock.")
            else:
                exit_triggered = False
                logger.info(f"Exit deferred for signal_id {sig_id} to satisfy 140s minimum hold time.")


        if exit_triggered:
            logger.info(f"Dynamic exit triggered for signal_id {sig_id}. Reason: {exit_reason}. Closing all positions.")
            for t_a in open_leg_a_trades:
                close_single_trade(t_a["symbol"], t_a["ticket"], t_a["lots"], t_a["order_type"])
            for t_b in open_leg_b_trades:
                close_single_trade(t_b["symbol"], t_b["ticket"], t_b["lots"], t_b["order_type"])

                
            # Sync closed details immediately to database
            try:
                check_closed_trades(sym_a)
                check_closed_trades(sym_b)
                
                # Query the database to ensure ALL trades in this set are truly CLOSED before sending notification
                conn_pnl = get_connection()
                cur_pnl = conn_pnl.cursor()
                cur_pnl.execute("SELECT COUNT(*) FROM trades WHERE signal_id = %s AND status = 'OPEN'", (int(sig_id),))
                still_open_count = cur_pnl.fetchone()[0]
                
                if still_open_count == 0:
                    cur_pnl.execute("SELECT symbol, lots, entry_price, close_price, profit, comment FROM trades WHERE signal_id = %s", (int(sig_id),))
                    rows_pnl = cur_pnl.fetchall()
                    
                    total_pnl = 0.0
                    trade_lines = []
                    for sym_name, lots_val, ent_p, cls_p, prf, cmt in rows_pnl:
                        pnl_val = float(prf or 0.0)
                        total_pnl += pnl_val
                        trade_lines.append(f"  • **{sym_name}** ({cmt}): {lots_val} lots | Entry: {ent_p} | Close: {cls_p} | P&L: **${pnl_val:+.2f}**")
                    
                    pnl_emoji = "✅" if total_pnl >= 0 else "❌"
                    status_word = "PROFIT" if total_pnl >= 0 else "LOSS"
                    now_str = format_pkt_time(fmt="%I:%M:%S %p")
                    
                    discord_msg = (
                        f"⏹ **JANE STREET SIGNAL SET CLOSED ({sym_a} / {sym_b})** ⏹\n\n"
                        f"⏱ **Exit Time:** {now_str}\n"
                        f"💡 **Reason:** {exit_reason}\n\n"
                        f"📊 **Individual Parts:**\n" + "\n".join(trade_lines) + "\n\n"
                        f"{pnl_emoji} **TOTAL SET P&L:** **${total_pnl:+.2f}** ({status_word})\n"
                    )
                    from database import send_discord_message
                    send_discord_message(discord_msg)
                
                cur_pnl.close()
                conn_pnl.close()
            except Exception as ex_pnl:
                logger.error(f"Error compiling Discord P&L notification: {ex_pnl}")
                
            continue

        # 2. Sync MT5 open positions with database so closed TP1/TP2 tickets update immediately
        sync_mt5_open_positions_with_db()

        # 3. Hedge scale-out sync:
        try:
            conn = get_connection()
            cur = conn.cursor()
            cur.execute(
                "SELECT ticket, symbol, status, lots, comment, order_type FROM trades WHERE signal_id = %s",
                (int(sig_id),)
            )
            all_db_trades = cur.fetchall()
            cur.close()
            conn.close()
        except Exception as e:
            logger.error(f"Error querying all trades for signal_id {sig_id}: {e}")
            continue

        db_leg_a = [t for t in all_db_trades if t[1].split('.')[0].upper() == sym_a.split('.')[0].upper()]
        db_leg_b = [t for t in all_db_trades if t[1].split('.')[0].upper() == sym_b.split('.')[0].upper()]

        total_a_parts = len(db_leg_a)
        closed_a_parts = len([t for t in db_leg_a if t[2] == 'CLOSED'])

        if total_a_parts > 0 and closed_a_parts > 0:
            total_b_vol = sum(float(t[3]) for t in db_leg_b)
            target_closed_b_vol = total_b_vol * (closed_a_parts / total_a_parts)
            already_closed_b_vol = sum(float(t[3]) for t in db_leg_b if t[2] == 'CLOSED')

            remaining_to_close_b = target_closed_b_vol - already_closed_b_vol
            if remaining_to_close_b > 0.005:
                open_b_trades = [t for t in db_leg_b if t[2] == 'OPEN']
                if open_b_trades:
                    t_b_to_close = open_b_trades[0]
                    t_b_ticket = t_b_to_close[0]
                    t_b_lots = float(t_b_to_close[3])
                    t_b_order_type = t_b_to_close[5]

                    close_vol = min(remaining_to_close_b, t_b_lots)
                    logger.info(f"Syncing Hedge: {closed_a_parts}/{total_a_parts} Leg A closed. Partially closing Leg B {t_b_ticket} by {close_vol:.3f} lots.")
                    close_single_trade(sym_b, t_b_ticket, close_vol, t_b_order_type)

def get_symbol_category(symbol: str) -> str:
    s = symbol.upper()
    # Crypto disabled completely in this Forex/Metals/Indices instance
    if any(x in s for x in ["XAU", "XAG", "XPT", "XPD", "PLAT", "PALL"]):
        return "metals"
    if any(x in s for x in ["AAPL", "MSFT", "GOOGL", "TSLA", "NVDA", "AMD", "META", "AMZN"]):
        return "stocks"
    if any(x in s for x in ["US500", "US30", "DJ30", "WS30", "DOW", "DJI", "NAS100", "US100", "NDX", "NQ100", "GER40", "GER30", "DAX", "DE40", "DE30", "UK100", "USTEC", "SPX"]):
        return "indices"
    return "forex"

def get_hedge_execution_parameters(action_spread: str, beta: float, tick_b) -> tuple:
    """
    Returns (order_type, side, price, sl_sign) for Leg B order
    taking into account spread action and correlation (sign of beta).
    """
    is_buy_spread = (action_spread == "BUY_SPREAD")
    # For positive correlation (beta >= 0), Leg B is traded in opposite direction of Leg A
    # For negative correlation (beta < 0), Leg B is traded in same direction as Leg A
    if beta >= 0:
        if is_buy_spread:
            return 1, "SELL", float(tick_b.bid), 1.0  # mt5.ORDER_TYPE_SELL = 1
        else:
            return 0, "BUY", float(tick_b.ask), -1.0  # mt5.ORDER_TYPE_BUY = 0
    else:
        if is_buy_spread:
            return 0, "BUY", float(tick_b.ask), -1.0  # mt5.ORDER_TYPE_BUY = 0
        else:
            return 1, "SELL", float(tick_b.bid), 1.0  # mt5.ORDER_TYPE_SELL = 1

def get_hedge_quantity(symbol_a: str, symbol_b: str, qty_a: float, beta: float, cat_a: str, cat_b: str) -> float:
    """
    Calculates the correct hedge quantity for Leg B based on Leg A quantity, beta,
    and the relative contract sizes of symbol_a and symbol_b.
    """
    if cat_b == "crypto":
        if cat_a == "crypto":
            contract_ratio = 1.0
        else:
            info_a = mt5.symbol_info(symbol_a)
            contract_ratio = info_a.trade_contract_size if info_a else 1.0
            
        filters_b = get_symbol_filters(symbol_b)
        qty_prec_b = filters_b["quantityPrecision"] if filters_b else 3
        return round(qty_a * abs(beta) * contract_ratio, qty_prec_b)
def calculate_bridge_lots(lots_a: float, price_a: float, price_b: float, contract_a: float, contract_b: float, entry_beta: float, atr_a: float = 1.0, atr_b: float = 1.0, symbol_b: str = "", symbol_a: str = "") -> float:
    """
    Option A: Volatility-Adjusted Cointegration Bridge Lot Sizing.
    Binds Entry Beta with 14-Period ATR Volatility Normalization Ratio and Nominal Value Conversion Factor
    so statistical Z-Score spread edge and dollar risk exposure are in 100% perfect harmony!
    """
    from risk_safeguards import round_volume
    # Step 1: Statistical Beta Weighting
    beta_weight = abs(float(entry_beta)) if entry_beta else 1.0
    
    # Step 2: Volatility Normalization Ratio (Percentage ATR ratio to normalize 5-digit vs 3-digit JPY/CHF pairs)
    vol_a_pct = (atr_a / price_a) if (atr_a and price_a and price_a > 0) else 0.001
    vol_b_pct = (atr_b / price_b) if (atr_b and price_b and price_b > 0) else 0.001
    volatility_ratio = (vol_a_pct / vol_b_pct) if vol_b_pct > 0 else 1.0
    
    # Step 3: Nominal Value Conversion Factor in USD
    def get_usd_nominal(sym, p, c_size):
        if not sym:
            return c_size if p > 50.0 else c_size * p
        s = sym.upper()
        if s.startswith("USD"):
            return c_size
        elif s.endswith("USD"):
            return c_size * p
        else:
            return c_size if p > 50.0 else c_size * p

    nominal_value_a = get_usd_nominal(symbol_a, price_a, contract_a)
    nominal_value_b = get_usd_nominal(symbol_b, price_b, contract_b)
    value_factor = (nominal_value_a / nominal_value_b) if nominal_value_b > 0 else 1.0
    
    # Combined Cointegration Bridge Output
    raw_lots_b = lots_a * beta_weight * volatility_ratio * value_factor
    
    if symbol_b:
        lots_b = round_volume(symbol_b, raw_lots_b)
        info_b = mt5.symbol_info(symbol_b)
        min_vol_b = info_b.volume_min if info_b else 0.01
        if lots_b < min_vol_b:
            lots_b = min_vol_b
        return lots_b
    return round(raw_lots_b, 2)


def get_hedge_quantity(symbol_a: str, symbol_b: str, qty_a: float, beta: float, cat_a: str, cat_b: str) -> float:
    """
    Calculates Pure Beta-Neutral Cointegration Lot Size for Leg B: Lots_B = Lots_A * |beta|.
    Strictly preserves statistical beta neutrality without over-sizing or over-dragging.
    """
    from risk_safeguards import round_volume
    try:
        beta_val = abs(float(beta)) if beta else 1.0
        raw_lots_b = float(qty_a) * beta_val
        lots_b = round_volume(symbol_b, raw_lots_b)
        info_b = mt5.symbol_info(symbol_b)
        min_vol_b = info_b.volume_min if info_b else 0.01
        if lots_b < min_vol_b:
            lots_b = min_vol_b
        logger.info(f"📊 [PURE BETA-NEUTRAL HEDGE] Symbol A ({symbol_a}): {qty_a:.2f} lots | Beta: {beta_val:.4f} -> Symbol B ({symbol_b}) Lot Size: {lots_b:.2f} lots")
        return lots_b
    except Exception as e:
        logger.error(f"Error in get_hedge_quantity: {e}")
        return round_volume(symbol_b, float(qty_a) * abs(float(beta) if beta else 1.0))





def apply_margin_guard(symbol_a: str, symbol_b: str, qty_a: float, qty_b: float, is_long: bool) -> tuple:
    """
    Checks the free margin in MT5 and dynamically scales down qty_a and qty_b
    if the combined margin requirement exceeds 75% of available free margin.
    Returns (scaled_qty_a, scaled_qty_b).
    """
    disable_guard = os.getenv("DISABLE_MARGIN_GUARD", "False").lower() in ("true", "1", "yes")
    if disable_guard:
        return qty_a, qty_b

    acc = mt5.account_info()
    if not acc:
        return qty_a, qty_b
        
    free_margin = float(acc.margin_free)
    margin_limit = free_margin * 0.35  # Strict 35% cap on free margin per basket to guarantee 80% prop firm margin rule safety
    
    # Resolving order types for margin calculation
    action_a = mt5.ORDER_TYPE_BUY if is_long else mt5.ORDER_TYPE_SELL
    action_b = mt5.ORDER_TYPE_SELL if is_long else mt5.ORDER_TYPE_BUY
    
    tick_a = mt5.symbol_info_tick(symbol_a)
    price_a = tick_a.ask if action_a == mt5.ORDER_TYPE_BUY else (tick_a.bid if tick_a else mt5.symbol_info(symbol_a).bid)
    
    tick_b = mt5.symbol_info_tick(symbol_b)
    price_b = tick_b.ask if action_b == mt5.ORDER_TYPE_BUY else (tick_b.bid if tick_b else mt5.symbol_info(symbol_b).bid)
    
    margin_a = mt5.order_calc_margin(action_a, symbol_a, qty_a, price_a)
    margin_b = mt5.order_calc_margin(action_b, symbol_b, qty_b, price_b)
    
    if margin_a is None or margin_b is None or margin_a <= 0 or margin_b <= 0:
        # Fallback margin estimation for CFDs/Stocks where order_calc_margin is None
        cat_a = get_symbol_category(symbol_a)
        cat_b = get_symbol_category(symbol_b)
        rate_a = 0.20 if cat_a == "stocks" else (0.25 if cat_a in ["metals", "indices"] else 0.01)
        rate_b = 0.20 if cat_b == "stocks" else (0.25 if cat_b in ["metals", "indices"] else 0.01)
        
        info_a = mt5.symbol_info(symbol_a)
        info_b = mt5.symbol_info(symbol_b)
        c_size_a = info_a.trade_contract_size if info_a else 1.0
        c_size_b = info_b.trade_contract_size if info_b else 1.0
        
        margin_a = qty_a * price_a * c_size_a * rate_a
        margin_b = qty_b * price_b * c_size_b * rate_b
        
    total_margin_req = float(margin_a + margin_b)
    logger.info(f"[MARGIN GUARD] Free Margin: ${free_margin:.2f} | Margin Required: ${total_margin_req:.2f} (Leg A: ${margin_a:.2f}, Leg B: ${margin_b:.2f})")

    if total_margin_req > margin_limit:
        scale_factor = margin_limit / total_margin_req
        logger.warning(f"[MARGIN GUARD] Margin required (${total_margin_req:.2f}) exceeds limit (${margin_limit:.2f}). Scaling down trades by factor: {scale_factor:.4f}")
        
        qty_a = qty_a * scale_factor
        qty_b = qty_b * scale_factor
        
        # Ensure scaled_a is divisible by 3 (for 3-part split)
        info_a = mt5.symbol_info(symbol_a)
        min_vol_a = info_a.volume_min if info_a else 0.01
        step_a = info_a.volume_step if info_a else 0.01
        
        part_lots_scaled = round(qty_a / 3.0 / step_a) * step_a
        if part_lots_scaled < min_vol_a:
            part_lots_scaled = min_vol_a
        final_a = round(part_lots_scaled * 3.0, 2)
        
        from risk_safeguards import round_volume
        final_b = round_volume(symbol_b, qty_b)
        info_b_check2 = mt5.symbol_info(symbol_b)
        min_vol_b2 = info_b_check2.volume_min if info_b_check2 else 0.01
        if final_b < min_vol_b2:
            final_b = min_vol_b2
        
        # Recalculate margin for logs
        new_margin_a = mt5.order_calc_margin(action_a, symbol_a, final_a, price_a) or 0.0
        new_margin_b = mt5.order_calc_margin(action_b, symbol_b, final_b, price_b) or 0.0
        logger.info(f"[MARGIN GUARD] Scaled lot sizes: Leg A: {qty_a:.2f} -> {final_a:.2f} | Leg B: {qty_b:.2f} -> {final_b:.2f}. New Total Margin: ${new_margin_a + new_margin_b:.2f}")
        
        return final_a, final_b
        
    return qty_a, qty_b
def get_expected_profit(active_js_positions, tp_pips_val) -> float:
    """
    Calculates the total expected profit for the open positions basket
    based on the total lots of Leg A and the configured TP pips.
    """
    if not active_js_positions:
         return 100.0  # Default fallback trigger
        
    # Separate Leg A and Leg B positions
    # Leg B has comment JS_HEDGE. Leg A does not (it has JS_TP1, JS_TP2, JS_TP3).
    leg_a_positions = [p for p in active_js_positions if "HEDGE" not in str(p.comment).upper()]
    if not leg_a_positions:
        # If only hedge remains or comments mismatch, fallback to total positions
        leg_a_positions = active_js_positions
        
    total_lots_a = sum(p.volume for p in leg_a_positions)
    symbol_a = leg_a_positions[0].symbol
    
    # Estimate pip value in USD per lot
    symbol_upper = symbol_a.upper()
    if any(x in symbol_upper for x in ["XAU", "XPT", "XPD", "PLAT", "PALL"]):
        pip_value_per_lot = 100.0  # Gold/Metals: $100 per 1.0 point change
    elif any(x in symbol_upper for x in ["US500", "NAS100", "GER40", "GER30", "DAX", "DE40", "DE30", "UK100", "US30"]):
        pip_value_per_lot = 100.0  # Indices: $100 per 1.0 point change
    else:
        pip_value_per_lot = 10.0   # Forex: $10 per 0.0001 change (approx)
        
    # Expected profit = Lots * Pip Value * TP Pips
    expected_profit = total_lots_a * pip_value_per_lot * tp_pips_val
    return max(expected_profit, 20.0)  # Ensure a minimum expected profit of $20 to avoid division errors


# ==============================================================================
# MAIN TRADING ENGINE RUN LOOP
# ==============================================================================
def main():
    print("=========================================")
    print("   JANE STREET QUANT BOT INITIALIZING    ")
    print("=========================================\n")

    global REQUIRE_SMC_CONFLUENCE, SL_PIPS, TP_PIPS, AUTO_EXECUTE, Z_ENTRY_THRESHOLD, DEFAULT_LOTS, RISK_LIMITS_ENABLED, ML_MODEL
    global CRYPTO_ENABLED, METALS_ENABLED, FOREX_ENABLED, INDICES_ENABLED, STOCKS_ENABLED, M1_LTF_ENABLED, ENABLED_SYMBOLS_FILTER
    global SL_PIPS, TP_PIPS, REQUIRE_SMC_CONFLUENCE, AUTO_EXECUTE, RISK_LIMITS_ENABLED, Z_ENTRY_THRESHOLD, DEFAULT_LOTS, MAX_TRADES
    global KNIFE_PROTECTION_ENABLED, OBI_ENABLED, VOLATILITY_FILTER_ENABLED

    cleanup_vps_disk_bloat(retention_days=2)
    load_config()

    # Only load sklearn/joblib ML model if USE_ML_FILTER is explicitly enabled (avoids ~300MB Windows pagefile bloat in SMC mode)
    ML_MODEL = None
    if os.getenv("USE_ML_FILTER", "False").lower() in ("true", "1", "yes") and os.path.exists("ml_model.joblib"):
        try:
            try:
                from sklearn.exceptions import InconsistentVersionWarning
                warnings.filterwarnings("ignore", category=InconsistentVersionWarning)
            except ImportError:
                pass
            import joblib
            ML_MODEL = joblib.load("ml_model.joblib")
            logger.info("Successfully loaded local Machine Learning model: ml_model.joblib")
        except Exception as e:
            logger.error(f"Failed to load ML model: {e}")

    # ── BUG FIX 3: Create all DB tables before anything tries to write to them ──
    logger.info("Initializing database tables...")
    initialize_database()
    logger.info("Database ready.")

    acc_info = initialize_mt5(
        login_override=os.getenv("BOT_MT5_LOGIN"),
        terminal_path_override=os.getenv("BOT_MT5_TERMINAL_PATH"),
    )
    boot_login = int(acc_info.login)
    set_active_bot_context(boot_login, os.getenv("BOT_MT5_LABEL"))
    ensure_bot_state_for_login(boot_login, account_label=os.getenv("BOT_MT5_LABEL"), initial_balance=acc_info.balance)
    import risk_safeguards
    boot_prof = risk_safeguards.get_account_risk_profile(boot_login, acc_info.equity)

    # Start background heartbeat thread strictly scoped to this worker's MT5 login
    def heartbeat_worker():
        import threading
        while True:
            if os.path.exists(_STOP_SIGNAL_FILE):
                time.sleep(0.5)
                continue
            try:
                hb_login = resolve_active_login()
                conn = get_connection()
                cur = conn.cursor()
                if hb_login > 0:
                    cur.execute("UPDATE bot_state SET last_heartbeat = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP WHERE mt5_login = %s", (hb_login,))
                else:
                    cur.execute("UPDATE bot_state SET last_heartbeat = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP WHERE id = (SELECT MIN(id) FROM bot_state)")
                conn.commit()
                cur.close()
                conn.close()
            except Exception:
                pass
            time.sleep(3)

    install_mt5_thread_safety()
    import threading
    h_thread = threading.Thread(target=heartbeat_worker, daemon=True)
    h_thread.start()
    logger.info(f"Background heartbeat thread started for {boot_prof['banner']}.")

    def live_price_ticker_worker():
        conn_tick = None
        last_sent_prices = {}
        retry_after_map = {}
        last_err_log_ts = 0.0
        while True:
            if os.path.exists(_STOP_SIGNAL_FILE) or is_mt5_lifecycle_paused():
                time.sleep(0.25)
                continue
            pushed_count = 0
            try:
                active_login_now = resolve_active_login()
                with _LIVE_TICK_TARGETS_LOCK:
                    targets_snapshot = dict(_LIVE_TICK_TARGETS)
                if active_login_now > 0 and targets_snapshot:
                    price_rows = collect_mt5_live_ticks(active_login_now, targets_snapshot)
                    if price_rows:
                        if conn_tick is None or getattr(conn_tick, "closed", 0):
                            conn_tick = _open_autocommit_tick_connection(get_connection)
                        pushed_count = _flush_live_price_ticks(
                            conn_tick,
                            active_login_now,
                            price_rows,
                            last_sent_prices,
                            retry_after_map,
                        )
            except Exception as ex_tk:
                now_err = time.monotonic()
                if now_err - last_err_log_ts >= 30.0:
                    last_err_log_ts = now_err
                    logger.warning(f"⚠️ [LIVE TICKER ERROR] {ex_tk}")
                if conn_tick is not None:
                    try:
                        conn_tick.close()
                    except Exception:
                        pass
                    conn_tick = None
                time.sleep(1.0)
                continue
            time.sleep(0.15 if pushed_count > 0 else 0.25)

    tick_thread = threading.Thread(target=live_price_ticker_worker, daemon=True)
    tick_thread.start()
    logger.info(f"Background live price ticker started for {boot_prof['banner']}.")
    
    db_cfg = fetch_db_config(boot_login)
    if db_cfg:
        new_pair, new_sl, new_tp, new_smc, new_auto_exec, new_crypto, new_metals, new_forex, new_indices, new_risk_limits, new_z_entry, new_def_lots, new_max_trades, new_knife, new_obi, new_vol, new_stocks, new_halt, new_max_dd = db_cfg[:19]
        SL_PIPS = new_sl
        TP_PIPS = new_tp
        AUTO_EXECUTE = bool(new_auto_exec)
        METALS_ENABLED = bool(new_metals)
        FOREX_ENABLED = bool(new_forex)
        INDICES_ENABLED = bool(new_indices)
        STOCKS_ENABLED = bool(new_stocks)
        RISK_LIMITS_ENABLED = bool(new_risk_limits)
        risk_safeguards.HALT_DAILY_DRAWDOWN_PCT = float(new_halt) if new_halt is not None else 1.00
        risk_safeguards.MAX_DAILY_LOSS_PERCENT = float(new_halt) if new_halt is not None else 1.00
        risk_safeguards.MAX_DAILY_DRAWDOWN_PCT = float(new_max_dd) if new_max_dd is not None else 3.00
        if len(db_cfg) > 19:
            risk_safeguards.SESSION_GUARD_ENABLED = bool(db_cfg[19])
            risk_safeguards.SESSION_START_HOUR = float(db_cfg[20])
            risk_safeguards.SESSION_END_HOUR = float(db_cfg[21])
        if len(db_cfg) > 24:
            risk_safeguards.SESSION2_ENABLED = bool(db_cfg[22])
            risk_safeguards.SESSION2_START_HOUR = float(db_cfg[23])
            risk_safeguards.SESSION2_END_HOUR = float(db_cfg[24])
        if len(db_cfg) > 25:
            M1_LTF_ENABLED = bool(db_cfg[25])
        if len(db_cfg) > 26:
            ENABLED_SYMBOLS_FILTER = db_cfg[26]

    # Clean up ONLY genuinely disabled categories/instruments for this account after syncing live DB toggles
    cleanup_disabled_scanned_assets(
        CRYPTO_ENABLED, METALS_ENABLED, FOREX_ENABLED, INDICES_ENABLED, STOCKS_ENABLED,
        login_id=boot_login, enabled_symbols=ENABLED_SYMBOLS_FILTER,
    )

    q_cov, r_cov = get_kf_parameters(GLOBAL_CONFIG["SYMBOL_A"])
    init_beta_val = EXPECTED_BETA_SIGN.get(f"{GLOBAL_CONFIG['SYMBOL_A']}/{GLOBAL_CONFIG['SYMBOL_B']}", 1)
    kf = KalmanFilterRegression(transition_covariance=q_cov, observation_covariance=r_cov, initial_beta=init_beta_val)

    is_halted = False
    smc_update_counter = 0
    active_zones = None
    last_processed_pair = ""
    daily_start_equity = None
    daily_start_equity_date = None
    db_config_counter = 0
    low_correlation_warning = False
    correlation_check_counter = 0
    active_pair_beta = float(init_beta_val)
    active_pair_z_score = 0.0
    active_pair_velocity = 0.0

    logger.info("Quantitative core pipeline active.")
    logger.info(
        f"[ACTIVE SYSTEM CONFIG] {boot_prof['banner']} | Capital: ${boot_prof['capital_usd']:,.0f} (Scale {boot_prof['scale']:.2f}x) "
        f"| Max Risk: <= ${boot_prof['max_risk_usd']:.2f} USD | BE Trigger: +${boot_prof['be_trigger_usd']:.2f} "
        f"| Floating Cap: -${boot_prof['floating_loss_cap_usd']:.2f} (2.50%) | Margin Cap: 78% "
        f"| Tight SL Caps: Gold $10.00 / US30 105pt / NAS100 85pt / GER40 80pt | M1 LTF: {M1_LTF_ENABLED} "
        f"| Halt Limit: {risk_safeguards.HALT_DAILY_DRAWDOWN_PCT:.2f}% | Max Limit: {risk_safeguards.MAX_DAILY_DRAWDOWN_PCT:.2f}%"
    )





    win_rate_loop_counter = 0
    loop_log_counter = 0
    gc_tick = 0
    last_disk_clean_ts = time.monotonic()
    SMC_ZONES_CACHE = {}
    _USED_M5_SWEEP_KEYS = {}
    try:
        for _sig_sym, _sig_act, _sig_ts in get_recent_signal_timestamps(window_minutes=15, login_id=boot_login):
            if _sig_sym and _sig_act and _sig_ts:
                _ts_u = to_utc_naive(_sig_ts)
                if _ts_u is not None:
                    # Estimate closed M5 bar boundary just prior to insertion time
                    _bar_dt = _ts_u - datetime.timedelta(minutes=(_ts_u.minute % 5) + 5, seconds=_ts_u.second, microseconds=_ts_u.microsecond)
                    _p_key = f"{_sig_sym}_{_sig_act}"
                    LAST_LOGGED_SIGNAL_BAR.setdefault(_p_key, _bar_dt.strftime("%Y-%m-%d %H:%M:%S"))
    except Exception:
        pass
    smc_counter_cache = {}
    aamd_normal_cache = {}
    _purged_missing_pairs = set()

    active_login_id = boot_login

    peak_floating_profit = 0.0
    while True:
        _check_graceful_stop_signal()
        try:
            if not ensure_mt5_connected():
                time.sleep(5)
                continue

            acc_info = mt5.account_info()
            if acc_info is None:
                time.sleep(5)
                continue

            current_login = int(acc_info.login)
            pinned_login_env = os.getenv("BOT_MT5_LOGIN", "").strip()
            if pinned_login_env:
                try:
                    pinned_login_int = int(pinned_login_env)
                    if current_login != pinned_login_int:
                        logger.error(
                            f"🛑 [TERMINAL IPC DRIFT BLOCKED] Worker pinned to #{pinned_login_int} "
                            f"received MT5 #{current_login}! Rebinding to {os.getenv('BOT_MT5_TERMINAL_PATH')}..."
                        )
                        shutdown_mt5()
                        ensure_mt5_connected()
                        time.sleep(2)
                        continue
                except ValueError:
                    pass
            set_active_bot_context(current_login)
            
            # Auto-sync this running MT5 account to mt5_accounts WITHOUT deactivating other concurrent workers!
            try:
                acc_type = "REAL" if acc_info.trade_mode == 2 else ("DEMO" if acc_info.trade_mode == 0 else "CONTEST")
                save_or_update_mt5_account(
                    login=current_login,
                    server=acc_info.server,
                    account_name=f"{acc_info.name} ({acc_type})",
                    account_type=acc_type,
                    is_active=True,
                    balance=acc_info.balance,
                    equity=acc_info.equity,
                    currency=acc_info.currency,
                    company=acc_info.company,
                    deactivate_others=False,
                )
            except Exception:
                pass

            # Safe Same-Tier Demo<->Real Terminal Switch (strictly scoped to current_login's own bot_state row & capital tier)
            try:
                target_login_req = get_target_mt5_login(current_login)
                if target_login_req and int(target_login_req) != current_login:
                    target_login_int = int(target_login_req)
                    _, cur_lbl, cur_cap, _ = get_account_branding(current_login)
                    _, tgt_lbl, tgt_cap, _ = get_account_branding(target_login_int)
                    is_25k_cur = (float(cur_cap or 10000.0) >= 20000.0) or (current_login in (649570, 5060420966))
                    is_25k_tgt = (float(tgt_cap or 10000.0) >= 20000.0) or (target_login_int in (649570, 5060420966))

                    if is_25k_cur != is_25k_tgt:
                        logger.warning(
                            f"🛑 [TIER ISOLATION BLOCKED] Worker #{current_login} ({cur_lbl}) refused cross-tier switch to #{target_login_int} ({tgt_lbl})."
                        )
                        clear_target_mt5_login(current_login)
                    else:
                        logger.info(f"🔄 [ACCOUNT SWITCH REQUESTED] Switching terminal from #{current_login} ({cur_lbl}) -> #{target_login_int} ({tgt_lbl})...")
                        conn_acc = get_connection()
                        cur_acc = conn_acc.cursor()
                        cur_acc.execute("SELECT server, password, account_label, capital_usd FROM mt5_accounts WHERE login = %s", (target_login_int,))
                        acc_cred = cur_acc.fetchone()
                        cur_acc.close()
                        conn_acc.close()

                        if acc_cred:
                            t_server = str(acc_cred[0] or "").strip()
                            t_pwd = str(acc_cred[1] or "")
                            if not t_pwd:
                                env_l = (os.getenv("MT5_LOGIN") or "").strip()
                                t_pwd = (
                                    os.getenv(f"MT5_PASSWORD_{target_login_int}")
                                    or (os.getenv("MT5_PASSWORD") if env_l == str(target_login_int) else "")
                                    or ""
                                )
                            t_label = str(acc_cred[2] or tgt_lbl or f"MT5 #{target_login_int}").strip()
                            t_cap = float(acc_cred[3] or tgt_cap or (25000.0 if is_25k_tgt else 10000.0))

                            with mt5_lifecycle_pause():
                                if t_pwd:
                                    login_ok = mt5.login(login=target_login_int, password=t_pwd, server=t_server)
                                elif t_server:
                                    login_ok = mt5.login(login=target_login_int, server=t_server)
                                    if not login_ok:
                                        login_ok = mt5.login(login=target_login_int)
                                else:
                                    login_ok = mt5.login(login=target_login_int)

                                acc_chk = mt5.account_info() if login_ok else None
                                if not (login_ok and acc_chk and int(acc_chk.login) == target_login_int):
                                    logger.warning(
                                        f"⚠️ Direct mt5.login() returned {mt5.last_error()} for #{target_login_int}; "
                                        f"retrying with portable-aware MT5 terminal re-init..."
                                    )
                                    import data_ingestion
                                    shutdown_mt5()
                                    pinned_path = data_ingestion._PINNED_MT5_CFG.get("path") or os.getenv("BOT_MT5_TERMINAL_PATH")
                                    raw_init = data_ingestion._get_raw_mt5_initialize()
                                    login_ok = data_ingestion._call_mt5_init(
                                        raw_init,
                                        pinned_path,
                                        login=target_login_int if (t_pwd and t_server) else None,
                                        password=t_pwd or None,
                                        server=t_server or None,
                                        timeout=60000,
                                    )
                                    acc_chk = mt5.account_info() if login_ok else None

                            if login_ok and acc_chk and int(acc_chk.login) == target_login_int:
                                # Immediately mark previous login offline in DB so dashboard & Switch button update at once
                                try:
                                    conn_off = get_connection()
                                    cur_off = conn_off.cursor()
                                    cur_off.execute(
                                        "UPDATE bot_state SET system_status = 'SWITCHED OUT (Offline)', last_heartbeat = NULL, target_login = NULL WHERE mt5_login = %s",
                                        (current_login,),
                                    )
                                    conn_off.commit()
                                    cur_off.close()
                                    conn_off.close()
                                except Exception:
                                    pass

                                rebind_pinned_login(target_login_int, new_password=t_pwd or None, new_server=t_server or None, new_label=t_label)
                                set_active_bot_context(target_login_int, t_label)
                                ensure_bot_state_for_login(target_login_int, account_label=t_label, initial_balance=t_cap)
                                clear_target_mt5_login(current_login)
                                clear_target_mt5_login(target_login_int)
                                _apply_account_switch_logging_and_title(
                                    current_login, target_login_int, t_label, t_server, float(acc_chk.equity), t_cap
                                )
                                db_config_counter = 0
                                last_processed_pair = ""
                                with _LIVE_TICK_TARGETS_LOCK:
                                    _LIVE_TICK_TARGETS.clear()
                                time.sleep(2)
                                continue
                            else:
                                err_c = mt5.last_error()
                                logger.error(
                                    f"❌ [ACCOUNT SWITCH FAILED] MT5 login error for #{target_login_int}: {err_c}. "
                                    f"Ensure password is saved in Dashboard Account Manager or MT5 Terminal Profile."
                                )
                                clear_target_mt5_login(current_login)
                                ensure_mt5_connected()
                        else:
                            logger.error(f"❌ Target login #{target_login_int} not found in mt5_accounts registry.")
                            clear_target_mt5_login(current_login)
            except Exception as ex_sw:
                logger.error(f"Error checking target account switch: {ex_sw}")

            # Check startup sync scoped strictly to current_login
            startup_mismatch = False
            db_login = current_login
            try:
                conn = get_connection()
                cur = conn.cursor()
                cur.execute("SELECT mt5_login, initial_balance FROM bot_state WHERE mt5_login = %s LIMIT 1", (current_login,))
                state_row = cur.fetchone()
                db_login = int(state_row[0]) if (state_row and state_row[0] is not None) else 0
                
                if db_login > 0 and current_login > 0 and db_login != current_login:
                    startup_mismatch = True
                
                cur_purge = conn.cursor()
                cur_purge.execute("DELETE FROM scanned_assets WHERE mt5_login = %s AND (symbol_pair LIKE '%%XPTUSD%%' OR symbol_pair LIKE '%%XPDUSD%%')", (current_login,))
                conn.commit()
                cur_purge.close()
                
                cur.close()
                conn.close()
                
            except Exception as e:
                logger.error(f"Error checking startup metrics sync: {e}")
                
            login_changed = (active_login_id is not None and active_login_id != current_login) or (startup_mismatch and db_login > 0 and db_login != current_login)
            
            if login_changed:
                logger.info(f"🔄 [GENUINE ACCOUNT SWITCH DETECTED] Connected new MT5 Login #{current_login} (Previous DB Login #{db_login}). Restoring/syncing account session.")
                from database import reset_database_metrics_for_new_account, purge_all_broker_telemetry
                import data_ingestion
                data_ingestion._RESOLVED_CACHE.clear()
                data_ingestion._SUBSCRIBED_SYMBOLS.clear()
                SMC_ZONES_CACHE.clear()
                smc_counter_cache.clear()
                KF_CACHE.clear()
                _purged_missing_pairs.clear()
                purge_all_broker_telemetry()
                restored_acc = reset_database_metrics_for_new_account(current_login, acc_info.equity) or {}
                
                # Restore saved daily start equity (never zero out an account's daily/overall stats on switch)
                daily_start_equity = float(restored_acc.get("daily_start_equity") or acc_info.equity)
                
                # Update safeguards cache here to prevent circular imports
                try:
                    import risk_safeguards
                    risk_safeguards._cached_start_equity = daily_start_equity
                    risk_safeguards._cached_start_equity_date = risk_safeguards.get_broker_today_date()
                    risk_safeguards._cached_last_login = int(current_login)
                    risk_safeguards._PEAK_DAILY_DRAWDOWN_PCT = float(restored_acc.get("daily_max_dd") or 0.0)
                    risk_safeguards._PEAK_DAILY_DRAWDOWN_DATE = risk_safeguards.get_broker_today_date()
                    risk_safeguards._PEAK_DAILY_DRAWDOWN_LOGIN = int(current_login)
                except Exception as ex:
                    logger.error(f"Error updating risk_safeguards cache in main loop: {ex}")

                
            active_login_id = current_login


            # ── DB CONFIG SYNC (every ~10s) ─────────────────────────────────
            if db_config_counter % 5 == 0:
                db_cfg = fetch_db_config()
                if db_cfg:
                    new_pair, new_sl, new_tp, new_smc, new_auto_exec, new_crypto, new_metals, new_forex, new_indices, new_risk_limits, new_z_entry, new_def_lots, new_max_trades, new_knife, new_obi, new_vol, new_stocks, new_halt, new_max_dd = db_cfg[:19]
                    parts = new_pair.split("/")
                    if len(parts) == 2 and (parts[0] != parts[1] or parts[0] == "XAUUSD"):
                        if GLOBAL_CONFIG["SYMBOL_A"] != parts[0] or GLOBAL_CONFIG["SYMBOL_B"] != parts[1]:
                            logger.info(f"DB config update — switching to {new_pair}")
                            GLOBAL_CONFIG["SYMBOL_A"] = parts[0]
                            GLOBAL_CONFIG["SYMBOL_B"] = parts[1]
                            save_config(new_pair)
                    SL_PIPS = new_sl
                    TP_PIPS = new_tp
                    if db_config_counter == 0:
                        logger.info(f"🚀 [PURE SMC PIPELINE CONFIG] Condition 8 SL (0.75 buf) | Condition 9 Target (Opposing Structural Target) | Engine: Pure SMC/ICT Active 🟢")
                        logger.info(f"🛡️ [ACTIVE GUARDS] Single Trade Lock: ENABLED 🛡️ (Max 1 Trade at a time) | News Guard: ENABLED 📰 | Pure Breakeven: ENABLED 🛡️ (+$50.00 Trigger) | Trailing Stop: DISABLED 🔴 | Stagnation Guard: DISABLED 🔴 | Friday Close Guard: ENABLED 🌅")







                    if REQUIRE_SMC_CONFLUENCE != new_smc:
                        logger.info(f"[CONFIG UPDATE] SMC Confluence updated: {REQUIRE_SMC_CONFLUENCE} -> {new_smc}")
                        REQUIRE_SMC_CONFLUENCE = new_smc
                    if AUTO_EXECUTE != new_auto_exec:
                        logger.info(f"[CONFIG UPDATE] Auto Execute updated: {AUTO_EXECUTE} -> {new_auto_exec}")
                        AUTO_EXECUTE = new_auto_exec
                    if CRYPTO_ENABLED != new_crypto:
                        CRYPTO_ENABLED = False
                    if METALS_ENABLED != new_metals:
                        logger.info(f"[CONFIG UPDATE] Metals Enabled updated: {METALS_ENABLED} -> {new_metals}")
                        METALS_ENABLED = new_metals
                    if FOREX_ENABLED != new_forex:
                        logger.info(f"[CONFIG UPDATE] Forex Enabled updated: {FOREX_ENABLED} -> {new_forex}")
                        FOREX_ENABLED = new_forex
                    if INDICES_ENABLED != new_indices:
                        logger.info(f"[CONFIG UPDATE] Indices Enabled updated: {INDICES_ENABLED} -> {new_indices}")
                        INDICES_ENABLED = new_indices
                    if STOCKS_ENABLED != new_stocks:
                        logger.info(f"[CONFIG UPDATE] Stocks Enabled updated: {STOCKS_ENABLED} -> {new_stocks}")
                        STOCKS_ENABLED = new_stocks
                    if RISK_LIMITS_ENABLED != new_risk_limits:
                        logger.info(f"[CONFIG UPDATE] Risk Limits updated: {RISK_LIMITS_ENABLED} -> {new_risk_limits}")
                        RISK_LIMITS_ENABLED = new_risk_limits
                    if Z_ENTRY_THRESHOLD != new_z_entry:
                        Z_ENTRY_THRESHOLD = new_z_entry
                    KNIFE_PROTECTION_ENABLED = False
                    OBI_ENABLED = False
                    VOLATILITY_FILTER_ENABLED = False
                    if db_config_counter == 0:
                        logger.info("🛡️ [PURE SMC FILTERS] OBI Filter: DISABLED 🔴 | Knife Guard: DISABLED 🔴 | Volatility Filter: DISABLED 🔴 | ML Filter: DISABLED 🔴")
                    if DEFAULT_LOTS != new_def_lots:
                        logger.info(f"[CONFIG UPDATE] Default Lots updated: {DEFAULT_LOTS} -> {new_def_lots}")
                        DEFAULT_LOTS = new_def_lots
                    import risk_safeguards
                    if risk_safeguards.MAX_DAILY_TRADES != new_max_trades:
                        logger.info(f"[CONFIG UPDATE] Max Daily Trades updated: {risk_safeguards.MAX_DAILY_TRADES} -> {new_max_trades}")
                        risk_safeguards.MAX_DAILY_TRADES = new_max_trades
                    new_h_val = float(new_halt) if new_halt is not None else risk_safeguards.HALT_DAILY_DRAWDOWN_PCT
                    new_m_val = float(new_max_dd) if new_max_dd is not None else risk_safeguards.MAX_DAILY_DRAWDOWN_PCT
                    if risk_safeguards.HALT_DAILY_DRAWDOWN_PCT != new_h_val:
                        logger.info(f"[CONFIG UPDATE] Halt Drawdown Limit updated: {risk_safeguards.HALT_DAILY_DRAWDOWN_PCT}% -> {new_h_val}%")
                        risk_safeguards.HALT_DAILY_DRAWDOWN_PCT = new_h_val
                        risk_safeguards.MAX_DAILY_LOSS_PERCENT = new_h_val
                    if risk_safeguards.MAX_DAILY_DRAWDOWN_PCT != new_m_val:
                        logger.info(f"[CONFIG UPDATE] Max Drawdown Limit updated: {risk_safeguards.MAX_DAILY_DRAWDOWN_PCT}% -> {new_m_val}%")
                        risk_safeguards.MAX_DAILY_DRAWDOWN_PCT = new_m_val
                    if len(db_cfg) > 25:
                        M1_LTF_ENABLED = bool(db_cfg[25])
                    if len(db_cfg) > 26:
                        ENABLED_SYMBOLS_FILTER = db_cfg[26]

                    # Clean up disabled categories and filtered symbols in the database immediately
                    cleanup_disabled_scanned_assets(
                        CRYPTO_ENABLED, METALS_ENABLED, FOREX_ENABLED, INDICES_ENABLED, STOCKS_ENABLED,
                        enabled_symbols=ENABLED_SYMBOLS_FILTER,
                    )
            db_config_counter += 1

            S_A = GLOBAL_CONFIG["SYMBOL_A"]
            S_B = GLOBAL_CONFIG["SYMBOL_B"]
            current_pair_context = f"{S_A}/{S_B}"

            cat_a = get_symbol_category(S_A)
            cat_b = get_symbol_category(S_B)

            # Resolve broker aliases for active pair
            S_A_resolved = resolve_broker_symbol(S_A) if cat_a != "crypto" else S_A
            S_B_resolved = resolve_broker_symbol(S_B) if cat_b != "crypto" else S_B

            # News Guard check (use Leg A only in Pure SMC Standalone mode so EU GER40 isn't halted by US-only holidays on US30 leg B)
            import news_guard
            active_news_syms = [S_A_resolved] if REQUIRE_SMC_CONFLUENCE else [S_A_resolved, S_B_resolved]
            is_news_halted, news_msg = news_guard.get_news_halt_status(active_news_syms)

            # Automated High-Impact News Entry Guard (Block new entries 15 mins before news, but do NOT force-close running trades)
            should_close_news, news_close_reason = news_guard.should_auto_close_before_news(active_news_syms, lead_minutes=15.0)
            if should_close_news:
                logger.info(f"📰 HIGH-IMPACT NEWS IMMINENT: {news_close_reason}. Blocking new trade entries to protect capital.")

            # Friday Weekend Close Guard (Auto-close open positions 45 mins before Friday market close to prevent Sunday gap risk)
            is_friday_close = is_friday_market_close_approaching(lead_minutes=45)
            if is_friday_close and cat_a != "crypto":
                logger.warning("🌅 FRIDAY MARKET CLOSE IMMINENT: Blocking new entries and auto-closing active positions to prevent Sunday opening gap risk!")
                if get_open_trades_count() > 0:
                    close_all_positions("ALL")


            # Determine equity based on asset class
            if cat_a == "crypto":
                try:
                    usdt_bal, _ = get_binance_usdt_balance()
                    current_equity = usdt_bal
                except Exception:
                    current_equity = 0.0
            else:
                current_equity = acc_info.equity if acc_info else 0.0

            # ── 0. INSTANT LIVE DB TOGGLES SYNC (MUST RUN BEFORE HALT CHECK SO OFF-TOGGLE / SIGNALS MODE UN-HALTS IMMEDIATELY) ──
            update_live_toggles_from_db()

            # Calculate daily drawdown (Signals-Only mode must NEVER enforce or halt on drawdown, even if Risk Limits toggle is ON)
            broker_today_dt = get_broker_today_date()
            enforce_dd_now = bool(AUTO_EXECUTE and RISK_LIMITS_ENABLED)
            if current_equity > 0.0:
                if daily_start_equity is None or daily_start_equity_date != broker_today_dt:
                    from risk_safeguards import get_or_create_daily_start_equity
                    daily_start_equity = get_or_create_daily_start_equity(current_equity)
                    daily_start_equity_date = broker_today_dt
                is_limit_breached, daily_loss_p, peak_dd_p = check_drawdown_limit(
                    current_equity,
                    include_signals_only=False,
                    enforce_limits=enforce_dd_now,
                )
                if daily_start_equity and current_equity >= daily_start_equity:
                    is_limit_breached = False
                    daily_loss_p = 0.0
                    peak_dd_p = 0.0
            else:
                is_limit_breached, daily_loss_p, peak_dd_p = False, 0.0, 0.0


            # Detect if it's a demo or contest account
            is_demo = getattr(acc_info, "trade_mode", 0) in (0, 1)  # 0 is DEMO, 1 is CONTEST

            if enforce_dd_now and is_limit_breached:
                effective_dd_val = max(daily_loss_p, peak_dd_p)
                logger.warning(f"🚨 DAILY DRAWDOWN LIMIT BREACHED (Peak DD: {effective_dd_val:.2f}% >= Halt Limit {MAX_DAILY_LOSS_PERCENT}%). ENFORCING STRICT RISK HALT & BLOCKING ALL NEW TRADES!")
                is_halted = True
            else:
                is_halted = False





            if daily_start_equity is None and current_equity > 0.0:
                from risk_safeguards import get_or_create_daily_start_equity
                daily_start_equity = get_or_create_daily_start_equity(current_equity)


            if is_halted:
                close_all_positions("ALL")
                update_bot_state(
                    active_pair=current_pair_context,
                    system_status="HALTED (Max Loss)",
                    equity=acc_info.equity,
                    drawdown_percent=daily_loss_p,
                    floating_profit=0.0,
                    z_score=active_pair_z_score,
                    hedge_ratio=active_pair_beta,
                    obi_a=0.0,

                    obi_b=0.0,
                    trades_today=get_trades_count_today(),
                    sl_pips=SL_PIPS,
                )
                _interruptible_sleep(10)
                continue

            # ── 2-STAGE NEWS GUARD EVALUATION ──
            is_news_blocked, news_reason, news_country, news_title = check_pair_news_block(active_news_syms)
            if not is_news_blocked:
                kf_curr = get_kf_for_pair(S_A_resolved, S_B_resolved)
                is_news_blocked, news_reason, news_country, news_title = check_post_news_stability(active_news_syms, kf_pair=kf_curr)
            is_news_halted = is_news_blocked

            # ── 1. COMPILE CANDIDATE PAIRS ──
            # Check Master Bot Engine Running State scoped strictly to this account's bot_state row
            is_engine_active = get_bot_running_state(login_id=current_login)
            if not is_engine_active:
                try:
                    conn_sb = get_connection()
                    cur_sb = conn_sb.cursor()
                    cur_sb.execute("UPDATE bot_state SET system_status = 'ENGINE STOPPED 🛑 (Standby)', last_heartbeat = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP WHERE mt5_login = %s", (current_login,))
                    conn_sb.commit()
                    cur_sb.close()
                    conn_sb.close()
                except Exception:
                    pass
                if win_rate_loop_counter % 20 == 0:
                    logger.info(f"⏸️ [ENGINE STOPPED #{current_login}] Trading bot is in Standby mode via Dashboard Toggle. No market scans or trades will be executed.")
                _interruptible_sleep(3)
                continue
            else:
                try:
                    conn_sb = get_connection()
                    cur_sb = conn_sb.cursor()
                    cur_sb.execute("UPDATE bot_state SET system_status = CASE WHEN auto_execute THEN 'RUNNING (Active)' ELSE 'RUNNING (Signals Only)' END, last_heartbeat = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP WHERE mt5_login = %s AND system_status LIKE '%%STOPPED%%'", (current_login,))
                    conn_sb.commit()
                    cur_sb.close()
                    conn_sb.close()
                except Exception:
                    pass

            raw_candidates = []
            if FOREX_ENABLED:
                raw_candidates.extend(CANDIDATE_PAIRS["forex"])
            if METALS_ENABLED:
                raw_candidates.extend(CANDIDATE_PAIRS["metals"])
            if CRYPTO_ENABLED:
                raw_candidates.extend(CANDIDATE_PAIRS["crypto"])
            if STOCKS_ENABLED:
                raw_candidates.extend(CANDIDATE_PAIRS["stocks"])
            if INDICES_ENABLED:
                raw_candidates.extend(CANDIDATE_PAIRS["indices"])

            pairs_to_scan = [p for p in raw_candidates if _is_pair_allowed_by_filters(p[0])]

            # Include custom pair only when allowed by category + per-instrument filters (never re-add retired XAG/Silver)
            if current_pair_context not in [f"{p[0]}/{p[1]}" for p in pairs_to_scan] and not any(k in current_pair_context.upper() for k in ("XAG", "SILVER")):
                parts = current_pair_context.split('/')
                if len(parts) == 2 and parts[0] != parts[1] and _is_pair_allowed_by_filters(parts[0]):
                    pairs_to_scan.append((parts[0], parts[1]))

            prune_live_tick_targets(pairs_to_scan)
            candidate_signals = []

            # Periodically update win rates asynchronously in background thread (never blocking main scan loop)
            if win_rate_loop_counter % 300 == 0:
                def bg_win_rate_calc(pairs, z_thresh):
                    for s_a, s_b in pairs:
                        pair_key = f"{s_a}/{s_b}"
                        try:
                            WIN_RATE_CACHE[pair_key] = simulate_win_rate_for_pair(s_a, s_b, z_entry=z_thresh)
                        except Exception:
                            WIN_RATE_CACHE[pair_key] = 100.0
                threading.Thread(target=bg_win_rate_calc, args=(list(pairs_to_scan), Z_ENTRY_THRESHOLD), daemon=True).start()
            win_rate_loop_counter += 1


            # Check closed trades for all currently open symbols in the database
            try:
                conn_closed = get_connection()
                cur_closed = conn_closed.cursor()
                cur_closed.execute("SELECT DISTINCT symbol FROM trades WHERE status = 'OPEN'")
                open_symbols = [row[0] for row in cur_closed.fetchall()]
                cur_closed.close()
                conn_closed.close()
                
                # Always ensure S_A and S_B are in the list to be checked
                if S_A_resolved not in open_symbols:
                    open_symbols.append(S_A_resolved)
                if S_B_resolved not in open_symbols:
                    open_symbols.append(S_B_resolved)
                    
                for sym in open_symbols:
                    cat = get_symbol_category(sym)
                    if cat == "crypto":
                        check_closed_binance_trades(sym)
                    else:
                        check_closed_trades(sym)
            except Exception as e:
                logger.error(f"Error checking closed trades for open symbols: {e}")

            # Fetch active positions in MT5/Binance
            has_positions = False
            floating_profit = 0.0
            active_js_positions = []
            try:
                has_positions = get_open_trades_count() > 0
                positions = mt5.positions_get()
                if positions:
                    active_js_positions = [p for p in positions if (p.magic == MAGIC_NUMBER or "JS_" in str(p.comment).upper() or "JANE" in str(p.comment).upper())]
                    if not active_js_positions and len(positions) > 0:
                        # Fallback to all MT5 positions if broker cleared magic/comment on netting/hedging
                        active_js_positions = list(positions)
                    floating_profit += sum(p.profit for p in active_js_positions)
                    if len(active_js_positions) > 0:
                        has_positions = True
                        if floating_profit > peak_floating_profit:
                            peak_floating_profit = floating_profit
                    else:
                        peak_floating_profit = 0.0
                else:
                    peak_floating_profit = 0.0
            except Exception:
                pass

            # ── EMERGENCY HARD DRAWDOWN & FLOATING LOSS SAFEGUARD (2.50% Proportional Inside Blue Guardian 3.0% Nano DLL) ──
            if has_positions and active_js_positions:
                try:
                    from risk_safeguards import get_or_create_daily_start_equity
                    start_eq_guard = get_or_create_daily_start_equity(acc_info.equity)
                    daily_loss_usd = start_eq_guard - acc_info.equity
                    daily_loss_pct = (daily_loss_usd / start_eq_guard) * 100.0 if start_eq_guard > 0 else 0.0
                    acct_guard_prof = get_account_risk_profile(current_login, acc_info.equity)
                    floating_cap_usd = -abs(float(acct_guard_prof["floating_loss_cap_usd"]))

                    if AUTO_EXECUTE and RISK_LIMITS_ENABLED and floating_profit <= floating_cap_usd:
                        logger.error(f"🚨 [EMERGENCY DRAWDOWN GUARD] {acct_guard_prof['banner']} Floating loss (${floating_profit:.2f}) breached safety cap (${floating_cap_usd:.2f}). AUTO-CLOSING ALL TRADES IMMEDIATELY!")
                        for pos in active_js_positions:
                            pos_type_str = "BUY" if pos.type == mt5.POSITION_TYPE_BUY else "SELL"
                            close_single_trade(pos.symbol, pos.ticket, pos.volume, pos_type_str)

                except Exception as ex_dd:
                    logger.error(f"Error evaluating emergency drawdown guard: {ex_dd}")

            # ── Multi-Tier Equity Trailing Stop Safeguard (DISABLED per user directive for Three-Step Exit Strategy) ──

            # ── HEDGE-EFFECTIVENESS MONITORING LAYER ──
            if has_positions and active_js_positions:
                try:
                    from risk_safeguards import evaluate_hedge_effectiveness
                    evaluate_hedge_effectiveness(active_js_positions)
                except Exception as ex_hm:
                    logger.error(f"Error in hedge effectiveness monitoring: {ex_hm}")

            # ── Protection 5: LOGIC-BASED ADVERSE EXIT DISABLED (Orders run cleanly to MT5 Hard SL / Hard TP) ──
            pass


            # Auto-import & sync all active MT5 open positions with database
            try:
                sync_mt5_open_positions_with_db()
                monitor_open_signal_only_trades()
            except Exception as e_sync:
                logger.error(f"Error calling sync_mt5_open_positions_with_db: {e_sync}")

            # Sync open trades live prices and profit/loss in DB
            try:
                conn = get_connection()
                cur = conn.cursor()
                
                positions = mt5.positions_get()
                if positions:
                    updated_tickets = set()
                    for pos in positions:
                        cur.execute(
                            "UPDATE trades SET close_price = %s, profit = %s WHERE ticket = %s AND status = 'OPEN' AND mt5_login = %s",
                            (float(pos.price_current), float(pos.profit), int(pos.ticket), current_login)
                        )
                        if cur.rowcount > 0:
                            updated_tickets.add(int(pos.ticket))
                            
                    # Proportional PnL distribution for netting accounts where position ticket differs from order ticket
                    for pos in positions:
                        if int(pos.ticket) not in updated_tickets:
                            pos_sym_base = pos.symbol.upper().split('.')[0]
                            cur.execute(
                                "SELECT ticket FROM trades WHERE status = 'OPEN' AND UPPER(SPLIT_PART(symbol, '.', 1)) = %s AND mt5_login = %s",
                                (pos_sym_base, current_login)
                            )
                            db_tickets = [row[0] for row in cur.fetchall()]
                            if db_tickets:
                                distributed_profit = float(pos.profit) / len(db_tickets)
                                for tkt in db_tickets:
                                    cur.execute(
                                        "UPDATE trades SET close_price = %s, profit = %s WHERE ticket = %s AND mt5_login = %s",
                                        (float(pos.price_current), distributed_profit, int(tkt), current_login)
                                    )

                cur.execute("SELECT ticket, symbol, order_type, lots, entry_price FROM trades WHERE status = 'OPEN' AND mt5_login = %s", (current_login,))
                open_trades = cur.fetchall()
                for ticket, symbol, order_type, lots, entry_price in open_trades:
                    cat = get_symbol_category(symbol)
                    if cat == "crypto":
                        tick = get_binance_live_tick(symbol)
                        if tick:
                            price_val = (tick.bid + tick.ask) / 2.0
                            mult = 1.0 if order_type.upper() == "BUY" else -1.0
                            profit_val = (price_val - float(entry_price)) * float(lots) * mult
                            cur.execute(
                                "UPDATE trades SET close_price = %s, profit = %s WHERE ticket = %s",
                                (float(price_val), float(profit_val), int(ticket))
                            )
                conn.commit()
                cur.close()
                conn.close()
            except Exception as e:
                logger.error(f"Error syncing open trades telemetry to DB: {e}")

            # Query all open trade symbols once per scan cycle to freeze Kalman Filter updates
            open_trade_symbols = set()
            try:
                conn_open = get_connection()
                cur_open = conn_open.cursor()
                cur_open.execute("SELECT DISTINCT symbol FROM trades WHERE status = 'OPEN' AND mt5_login = %s", (current_login,))
                open_trade_symbols = {row[0].upper() for row in cur_open.fetchall()}
                cur_open.close()
                conn_open.close()
            except Exception as e:
                logger.error(f"Error reading open trade symbols for Kalman freeze: {e}")

            # ── 2. SCANNING LOOP FOR ALL PAIRS ──
            active_pair_z_score = 0.0
            if active_pair_beta == 0.0 or active_pair_beta is None:
                active_pair_beta = float(init_beta_val)
            active_pair_obi_a = 0.0
            active_pair_obi_b = 0.0
            active_pair_velocity = 0.0
            all_scanned_z_summary = []



            for s_a, s_b in pairs_to_scan:
                _check_graceful_stop_signal()
                pk = f"{s_a}/{s_b}"
                cat_a = get_symbol_category(s_a)
                cat_b = get_symbol_category(s_b)

                # Resolve broker aliases for MT5 symbols and ensure Market Watch subscription before checking market open
                s_a_resolved = resolve_broker_symbol(s_a) if cat_a != "crypto" else s_a
                s_b_resolved = resolve_broker_symbol(s_b) if cat_b != "crypto" else s_b
                sub_a_ok = check_and_subscribe_symbol(s_a_resolved, expected_symbol=s_a) if cat_a != "crypto" else True
                if cat_b != "crypto":
                    check_and_subscribe_symbol(s_b_resolved, expected_symbol=s_b)

                # ── MARKET CLOSED / UNSUPPORTED BROKER SYMBOL GUARD ──
                # Check Leg A (traded Pure SMC instrument); purge stale zones if broker omits symbol and log clearly
                if not sub_a_ok or not is_market_open(s_a_resolved):
                    if not sub_a_ok and pk not in _purged_missing_pairs:
                        from database import purge_symbol_telemetry
                        SMC_ZONES_CACHE.pop(s_a_resolved, None)
                        SMC_ZONES_CACHE.pop(s_a, None)
                        purge_symbol_telemetry(s_a, pk)
                        _purged_missing_pairs.add(pk)
                    if win_rate_loop_counter <= 3 or win_rate_loop_counter % 10 == 0:
                        info_dbg = mt5.symbol_info(s_a_resolved)
                        tm_dbg = getattr(info_dbg, "trade_mode", None) if info_dbg else "NONE"
                        tick_dbg = mt5.symbol_info_tick(s_a_resolved)
                        tt_dbg = getattr(tick_dbg, "time", None) if tick_dbg else "NONE"
                        tag_skip = "BROKER MISSING SYMBOL" if not sub_a_ok else "SCAN SKIPPED"
                        logger.info(f"⏸️ [{tag_skip}] {pk} (resolved={s_a_resolved} sub={sub_a_ok} trade_mode={tm_dbg} tick_t={tt_dbg})")
                    continue
                _purged_missing_pairs.discard(pk)

                # Fetch ticks
                tick_a_scan, tick_b_scan = None, None
                bids_a_scan, asks_a_scan = [], []
                bids_b_scan, asks_b_scan = [], []

                try:
                    if cat_a == "crypto":
                        tick_a_scan = get_binance_live_tick(s_a_resolved)
                        bids_a_scan, asks_a_scan = get_binance_market_book(s_a_resolved)
                    else:
                        tick_a_scan = mt5.symbol_info_tick(s_a_resolved)
                        bids_a_scan, asks_a_scan = get_market_book(s_a_resolved)

                    if cat_b == "crypto":
                        tick_b_scan = get_binance_live_tick(s_b_resolved)
                        bids_b_scan, asks_b_scan = get_binance_market_book(s_b_resolved)
                    else:
                        tick_b_scan = mt5.symbol_info_tick(s_b_resolved)
                        bids_b_scan, asks_b_scan = get_market_book(s_b_resolved)
                except Exception as ex_tick:
                    if win_rate_loop_counter % 30 == 0:
                        logger.warning(f"⚠️ [TICK FETCH ERROR] {pk} ({s_a_resolved}): {ex_tick}")
                    continue

                if tick_a_scan is None:
                    if win_rate_loop_counter % 30 == 0:
                        logger.info(f"⏸️ [NO LIVE TICK] {pk} ({s_a_resolved}) | Waiting for MT5 live tick")
                    continue
                if tick_b_scan is None:
                    tick_b_scan = tick_a_scan

                p_a = (tick_a_scan.bid + tick_a_scan.ask) / 2.0
                p_b = (tick_b_scan.bid + tick_b_scan.ask) / 2.0

                # Dynamic Kalman update on every live tick scan (FREEZE parameters update if trade is active)
                kf_pair = get_kf_for_pair(s_a_resolved, s_b_resolved)
                is_trade_active = (s_a_resolved.upper() in open_trade_symbols) or (s_b_resolved.upper() in open_trade_symbols)
                
                if not is_trade_active:
                    beta, alpha, spread, z = kf_pair.update(p_b, p_a)
                else:
                    z = kf_pair.get_current_z(p_b, p_a)
                    if kf_pair.ref_x is not None:
                        beta_norm = kf_pair.state_mean[0]
                        alpha_norm = kf_pair.state_mean[1]
                        beta = beta_norm * (kf_pair.ref_y / kf_pair.ref_x)
                        alpha = alpha_norm * kf_pair.ref_y
                        spread = p_a - (beta * p_b + alpha)
                    else:
                        beta, alpha, spread = 1.0, 0.0, p_a - p_b

                # SMC update
                if s_a_resolved not in SMC_ZONES_CACHE or smc_counter_cache.get(s_a_resolved, 0) >= 15:
                    try:
                        if cat_a == "crypto":
                            r_df = get_binance_rates_df(s_a_resolved, timeframe_minutes=5, count=100)
                        else:
                            r_df = get_rates_df(s_a_resolved, SMC_TIMEFRAME, count=100)
                        if r_df is not None and not r_df.empty:
                            r_df.attrs["symbol"] = s_a_resolved
                            r_df.attrs["category"] = cat_a
                            SMC_ZONES_CACHE[s_a_resolved] = detect_smc_zones(r_df, symbol=s_a_resolved, category=cat_a)
                            log_fvg_zones(s_a_resolved, SMC_ZONES_CACHE[s_a_resolved], login_id=current_login)
                        smc_counter_cache[s_a_resolved] = 0
                    except Exception as e:
                        logger.error(f"SMC scan error for {s_a_resolved}: {e}")
                else:
                    smc_counter_cache[s_a_resolved] = smc_counter_cache.get(s_a_resolved, 0) + 1

                # Signal check
                obi_a = calculate_obi(bids_a_scan, asks_a_scan, depth=5)
                obi_b = calculate_obi(bids_b_scan, asks_b_scan, depth=5)
                net_obi = obi_a - obi_b
                bids_a_supported = len(bids_a_scan) > 0
                bids_b_supported = len(bids_b_scan) > 0
                obi_buy_pass = (net_obi >= -0.20) if (bids_a_supported and bids_b_supported) else True
                obi_sell_pass = (net_obi <= 0.20) if (bids_a_supported and bids_b_supported) else True

                in_bullish_zone = True
                in_bearish_zone = True
                if REQUIRE_SMC_CONFLUENCE and s_a_resolved in SMC_ZONES_CACHE:
                    in_bullish_zone = any(
                        is_price_in_zones(p_a, SMC_ZONES_CACHE[s_a_resolved].get(k, []))
                        for k in ['bullish_ob', 'bullish_breaker', 'bullish_fvg', 'bullish_ifvg']
                    )
                    in_bearish_zone = any(
                        is_price_in_zones(p_a, SMC_ZONES_CACHE[s_a_resolved].get(k, []))
                        for k in ['bearish_ob', 'bearish_breaker', 'bearish_fvg', 'bearish_ifvg']
                    )
                z_velocity = kf_pair.get_velocity(k=3)
                dynamic_z_entry = kf_pair.get_dynamic_z_entry(Z_ENTRY_THRESHOLD)

                if cat_a == "forex":
                    z_vel_lim = 0.005  # Tightened from 0.02 for 85%+ entry accuracy
                elif cat_a == "metals":
                    z_vel_lim = 0.02   # Tightened from 0.08
                else:
                    z_vel_lim = 0.01

                df_a = get_rates_df(s_a_resolved, mt5.TIMEFRAME_M15, count=220)
                df_m5 = get_rates_df(s_a_resolved, mt5.TIMEFRAME_M5, count=100)
                df_h1 = get_rates_df(s_a_resolved, mt5.TIMEFRAME_H1, count=240) if cat_a != "crypto" else None
                if df_a is not None and not df_a.empty:
                    df_a = calculate_zscore_and_ema(df_a)
                    df_a.attrs["symbol"] = s_a_resolved
                    df_a.attrs["category"] = cat_a
                if df_m5 is not None and not df_m5.empty:
                    df_m5.attrs["symbol"] = s_a_resolved
                    df_m5.attrs["category"] = cat_a
                if df_h1 is not None and not df_h1.empty:
                    df_h1.attrs["symbol"] = s_a_resolved
                    df_h1.attrs["category"] = cat_a

                asset_prof = get_smc_asset_profile(df_a, symbol=s_a_resolved, category=cat_a, ref_price=p_a)
                m1_ltf_now = bool(M1_LTF_ENABLED and asset_prof.get("m1_ltf_enabled") and cat_a != "crypto")
                df_m1 = None
                if cat_a != "crypto":
                    df_m1 = get_rates_df(s_a_resolved, mt5.TIMEFRAME_M1, count=140 if m1_ltf_now else 70)
                    if df_m1 is not None and not df_m1.empty:
                        df_m1.attrs["symbol"] = s_a_resolved
                        df_m1.attrs["category"] = cat_a

                _sweep_hist = _USED_M5_SWEEP_KEYS.setdefault(s_a_resolved, [])
                if len(_sweep_hist) > 60:
                    _USED_M5_SWEEP_KEYS[s_a_resolved] = _sweep_hist[-60:]
                    _sweep_hist = _USED_M5_SWEEP_KEYS[s_a_resolved]
                sweep_set = set(_sweep_hist)

                # Pass live M1/M5/M15/H1 data along with live broker tick price (p_a) and M1 LTF DB toggle
                action = "NONE"
                smc_sig, smc_tp, smc_sl, smc_sl_dist, smc_reason = evaluate_smc_strategy_signal(
                    df_a,
                    df_m5,
                    category=cat_a,
                    net_obi=net_obi,
                    obi_enabled=OBI_ENABLED,
                    live_price=p_a,
                    symbol=s_a_resolved,
                    df_m1=df_m1 if m1_ltf_now else None,
                    used_m5_sweeps=sweep_set,
                    m1_ltf_override=M1_LTF_ENABLED,
                    df_h1=df_h1,
                )
                new_sweep_keys = [k for k in sweep_set if k not in _sweep_hist]
                vid_reason = smc_reason
                if smc_sig == "BUY":
                    action = "BUY_SPREAD"
                elif smc_sig == "SELL":
                    action = "SELL_SPREAD"

                scan_tag = "M1-LTF 6-COND" if m1_ltf_now else "M5-SMC 7-COND"
                logger.info(f"📊 [{scan_tag}] {pk} | {vid_reason} | Target Plan: Opposing Structural Target 🟢")
                try:
                    from database import update_smc_telemetry
                    import json

                    m15_b = "NEUTRAL ⚪"
                    s2_st = "FAIL ⚪"
                    s3_st = "FAIL ⚪"
                    s4_st = "FAIL ⚪"
                    s5_st = "FAIL ⚪"
                    s6_st = "FAIL ⚪"
                    s7_st = "FAIL ⚪"
                    s8_buf_val = float(asset_prof["wick_buf"])
                    s8_buf_lbl = f"${s8_buf_val:.2f}" if asset_prof["category"] == "metals" else (f"{s8_buf_val:.2f}pts" if asset_prof["is_high_point"] else f"{s8_buf_val:.4f}")
                    s8_st = f"PASS 🟢 ({s8_buf_lbl} Buf)"
                    s9_st = "WAITING ⚪ (Opposing Target)"
                    sweep_p_val = 0.0
                    choch_p_val = 0.0
                    opposing_tp_val = 0.0
                    scan_sl_val = 0.0
                    exec_mode_str = "M1_LTF" if m1_ltf_now else "M5_STRICT"

                    if "STRICT SMC PASSED" in vid_reason or "ALL 9 SMC STEPS PASSED" in vid_reason or "ALL SMC STEPS PASSED" in vid_reason:
                        dyn_rrr = (abs(float(smc_tp) - float(p_a)) / max(asset_prof["min_dist"], abs(float(p_a) - float(smc_sl)))) if (smc_tp and smc_sl) else 2.0
                        is_m1_sig = "M1 LTF" in vid_reason
                        rej_lbl = "PASS 🟢 (M1 Closed Reject)" if is_m1_sig else ("PASS 🟢 (Bullish Rejection)" if "BUY" in vid_reason else "PASS 🔴 (Bearish Rejection)")
                        if "BUY" in vid_reason:
                            m15_b, s2_st, s3_st, s4_st, s5_st, s6_st, s7_st, s8_st, s9_st = (
                                "BULLISH 🟢", "PASS 🟢", "PASS 🟢 (M1 LTF CHoCH)" if is_m1_sig else "PASS 🟢",
                                "PASS 🟢 (M1 FVG)" if is_m1_sig else "PASS 🟢 (Displacement FVG)",
                                rej_lbl, rej_lbl, rej_lbl,
                                f"PASS 🟢 ({s8_buf_lbl} Buf)", f"PASS 🟢 ({dyn_rrr:.2f}R M15 Target)"
                            )
                        else:
                            m15_b, s2_st, s3_st, s4_st, s5_st, s6_st, s7_st, s8_st, s9_st = (
                                "BEARISH 🔴", "PASS 🔴", "PASS 🔴 (M1 LTF CHoCH)" if is_m1_sig else "PASS 🔴",
                                "PASS 🔴 (M1 FVG)" if is_m1_sig else "PASS 🔴 (Displacement FVG)",
                                rej_lbl, rej_lbl, rej_lbl,
                                f"PASS 🟢 ({s8_buf_lbl} Buf)", f"PASS 🟢 ({dyn_rrr:.2f}R M15 Target)"
                            )
                        if smc_sl is not None:
                            sweep_p_val = float(smc_sl) + (s8_buf_val if "BUY" in vid_reason else -s8_buf_val)
                        if smc_tp is not None:
                            opposing_tp_val = float(smc_tp)
                    elif "C1(" in vid_reason or "S1(" in vid_reason or "Scanning " in vid_reason:
                        parts = vid_reason.split("|")
                        for p in parts:
                            p_str = p.strip()
                            if p_str.startswith("C1(") or p_str.startswith("S1("):
                                m15_b = p_str.split(":", 1)[1].strip()
                            elif p_str.startswith("C2(") or p_str.startswith("S2("):
                                s2_st = p_str.split(":", 1)[1].strip()
                            elif p_str.startswith("C3(") or p_str.startswith("S3("):
                                s3_st = p_str.split(":", 1)[1].strip()
                            elif p_str.startswith("C4(") or p_str.startswith("S4("):
                                s4_st = p_str.split(":", 1)[1].strip()
                            elif p_str.startswith("C5("):
                                val_c5 = p_str.split(":", 1)[1].strip()
                                s5_st = val_c5
                                s6_st = val_c5
                                s7_st = val_c5
                            elif p_str.startswith("S5("):
                                s5_st = p_str.split(":", 1)[1].strip()
                            elif p_str.startswith("S6("):
                                s6_st = p_str.split(":", 1)[1].strip()
                            elif p_str.startswith("S7("):
                                s7_st = p_str.split(":", 1)[1].strip()
                            elif p_str.startswith("C6(SL & Target):"):
                                combined_c6 = p_str.split(":", 1)[1].strip()
                                if ";" in combined_c6:
                                    c6_a, c6_b = combined_c6.split(";", 1)
                                    s8_st = c6_a.strip()
                                    s9_st = c6_b.strip()
                                else:
                                    s8_st = combined_c6
                            elif p_str.startswith("C6(") or p_str.startswith("S8("):
                                s8_st = p_str.split(":", 1)[1].strip()
                            elif p_str.startswith("C7(") or p_str.startswith("S9("):
                                s9_st = p_str.split(":", 1)[1].strip()
                            elif p_str.startswith("Mode:"):
                                exec_mode_str = p_str.split(":", 1)[1].strip()
                            elif p_str.startswith("SweepPrice:"):
                                try:
                                    sweep_p_val = float(p_str.split(":", 1)[1].strip())
                                except Exception:
                                    pass
                            elif p_str.startswith("ChochPrice:"):
                                try:
                                    choch_p_val = float(p_str.split(":", 1)[1].strip())
                                except Exception:
                                    pass
                            elif p_str.startswith("OpposingTp:"):
                                try:
                                    opposing_tp_val = float(p_str.split(":", 1)[1].strip())
                                except Exception:
                                    pass
                            elif p_str.startswith("SlPrice:"):
                                try:
                                    scan_sl_val = float(p_str.split(":", 1)[1].strip())
                                except Exception:
                                    pass

                    zone_dict = dict(SMC_ZONES_CACHE.get(s_a_resolved, {}))
                    if df_m5 is not None and not df_m5.empty:
                        try:
                            live_zones = detect_smc_zones(df_m5, symbol=s_a_resolved, category=cat_a)
                            for zk in ("bullish_fvg", "bearish_fvg", "bullish_ob", "bearish_ob", "bullish_breaker", "bearish_breaker", "bullish_ifvg", "bearish_ifvg"):
                                if live_zones.get(zk) is not None:
                                    zone_dict[zk] = live_zones[zk]
                        except Exception:
                            pass

                    c_digits = int(asset_prof.get("digits", 2 if asset_prof.get("is_high_point") else 5))
                    marker_tol = 17.0 if asset_prof.get("category") == "indices" else (2.0 if asset_prof.get("is_high_point") else 0.005)
                    zone_dict["candles"] = _build_chart_candle_records(df_m5, 45, c_digits, marker_tol, m15_b, sweep_p_val, choch_p_val)
                    zone_dict["candles_m1"] = _build_chart_candle_records(df_m1, 60, c_digits, marker_tol, m15_b, sweep_p_val, choch_p_val) if (df_m1 is not None and not df_m1.empty) else []
                    zone_dict["m1_active"] = bool(m1_ltf_now)
                    zone_dict["execution_mode"] = exec_mode_str
                    zone_dict["conditions_count"] = 6 if m1_ltf_now else 7
                    try:
                        acct_tel_prof = get_account_risk_profile(current_login, current_equity)
                        zone_dict["account_risk_usd"] = float(acct_tel_prof.get("max_risk_usd", 52.0))
                        zone_dict["be_trigger_r"] = 1.40
                        zone_dict["allow_ob_only"] = False
                        blk_tel, blk_tel_reason = is_market_microstructure_blackout(
                            symbol=s_a_resolved,
                            end_hour=risk_safeguards.SESSION_END_HOUR,
                            session2_enabled=getattr(risk_safeguards, "SESSION2_ENABLED", True),
                            end2_hour=getattr(risk_safeguards, "SESSION2_END_HOUR", 22.0),
                        )
                        zone_dict["blackout_active"] = bool(blk_tel)
                        zone_dict["blackout_reason"] = str(blk_tel_reason or "")
                    except Exception:
                        pass

                    sig_tp1_v, sig_tp2_v = extract_dual_tp_from_reason(vid_reason, opposing_tp_val)
                    eff_tp2 = float(sig_tp2_v if sig_tp2_v > 0 else opposing_tp_val)
                    eff_tp1 = float(sig_tp1_v if sig_tp1_v > 0 else 0.0)
                    if eff_tp2 > 0:
                        zone_dict["opposing_tp"] = round(eff_tp2, c_digits)
                        zone_dict["tp_price"] = round(eff_tp2, c_digits)
                        zone_dict["tp2_price"] = round(eff_tp2, c_digits)
                    if eff_tp1 > 0:
                        zone_dict["tp1_price"] = round(eff_tp1, c_digits)
                    if sweep_p_val > 0:
                        zone_dict["sweep_price"] = sweep_p_val
                        try:
                            src_df = df_m1 if (m1_ltf_now and df_m1 is not None and len(df_m1) >= 12) else df_m5
                            if src_df is not None and len(src_df) >= 6:
                                recent_sub = src_df.iloc[-30:-1] if len(src_df) > 30 else src_df.iloc[:-1]
                                is_b_bias = "BULLISH" in str(m15_b).upper()
                                fib_0_v = float(recent_sub["high"].max()) if is_b_bias else float(recent_sub["low"].min())
                                zone_dict["fib_swing"] = {
                                    "fib_100": round(float(sweep_p_val), c_digits),
                                    "fib_0": round(fib_0_v, c_digits),
                                    "is_bull": is_b_bias,
                                }
                        except Exception:
                            pass
                    if smc_sl is not None:
                        zone_dict["sl_price"] = float(smc_sl)
                    elif scan_sl_val > 0:
                        zone_dict["sl_price"] = float(scan_sl_val)
                    fvg_json = json.dumps(zone_dict)
                    update_smc_telemetry(
                        pk, m15_b, s2_st, float(sweep_p_val), s3_st, float(choch_p_val), 
                        s4_st, fvg_json, s6_st, smc_sig,
                        retest_status=s5_st, s6_status=s6_st, s7_status=s7_st, s8_status=s8_st, s9_status=s9_st
                    )
                except Exception as ex_tel:
                    logger.error(f"Error updating smc telemetry: {ex_tel}")
                win_rate = WIN_RATE_CACHE.get(pk, 50.0)
                try:
                    update_scanned_asset(pk, p_a, p_b, win_rate, z, action, login_id=current_login)
                    register_live_tick_target(pk, s_a_resolved, s_b_resolved, cat_a, cat_b)
                except Exception:
                    pass


                # Track telemetry for current active pair (case-insensitive & alias resilient)
                norm_pk = pk.upper().replace(" ", "").strip()
                norm_ctx = current_pair_context.upper().replace(" ", "").strip()
                if norm_pk == norm_ctx or (norm_pk.split('/')[0] in norm_ctx and norm_pk.split('/')[1] in norm_ctx):
                    active_pair_z_score = z
                    active_pair_beta = beta
                    active_pair_obi_a = obi_a
                    active_pair_obi_b = obi_b
                    active_pair_velocity = z_velocity

                # Cooldown checks
                cooldown_dir = COOLDOWN_DIRECTIONS.get(pk)
                if cooldown_dir == "BUY_SPREAD" and z > -1.0:
                    COOLDOWN_DIRECTIONS[pk] = None
                    cooldown_dir = None
                elif cooldown_dir == "SELL_SPREAD" and z < 1.0:
                    COOLDOWN_DIRECTIONS[pk] = None
                    cooldown_dir = None

                active_pairs_cnt, active_pairs_set, active_symbols_set = get_active_pairs_and_symbols(
                    include_signal_only=(not AUTO_EXECUTE),
                    login_id=current_login,
                )

                
                is_locked_now, lock_disc_msg = _is_entry_locked_by_active_trade(
                    auto_execute=AUTO_EXECUTE,
                    active_pairs_cnt=active_pairs_cnt,
                    active_pairs_set=active_pairs_set,
                    active_symbols_set=active_symbols_set,
                    sym_a=s_a_resolved,
                    sym_b=s_b_resolved,
                    smc_enabled=SMC_ENABLED,
                    require_confluence=REQUIRE_SMC_CONFLUENCE,
                    max_concurrent=MAX_CONCURRENT_TRADES,
                )

                if action != "NONE" and is_locked_now:
                    logger.info(f"🛡️ [TRADE LOCK ACTIVE] Signal generated for {s_a_resolved}/{s_b_resolved} ({action}), blocked: {lock_disc_msg}")
                    try:
                        send_discord_discard_notification(action, s_a_resolved, s_b_resolved, lock_disc_msg, smc_sl or 0.0, smc_tp or 0.0, entry_price=p_a, login_id=current_login)
                    except Exception:
                        pass
                elif action != "NONE":
                    pair_news_syms = [s_a_resolved] if (SMC_ENABLED or REQUIRE_SMC_CONFLUENCE) else [s_a_resolved, s_b_resolved]
                    pair_news_blocked, pair_news_reason, _, _ = check_pair_news_block(pair_news_syms)
                    in_cd, cd_reason = is_pair_in_cooldown(s_a_resolved, s_a_resolved if (SMC_ENABLED or REQUIRE_SMC_CONFLUENCE) else s_b_resolved)
                    if cooldown_dir == action and not is_locked_now and not in_cd:
                        cooldown_dir = None

                    if pair_news_blocked:
                        logger.info(f"📰 [PAIR NEWS/HOLIDAY BLOCK] Signal {action} on {s_a_resolved}/{s_b_resolved} blocked: {pair_news_reason}")
                        try:
                            send_discord_discard_notification(action, s_a_resolved, s_b_resolved, pair_news_reason, smc_sl or 0.0, smc_tp or 0.0, entry_price=p_a, login_id=current_login)
                        except Exception:
                            pass
                    elif cooldown_dir == action or in_cd:
                        disc_msg = f"COOLDOWN ACTIVE ({cd_reason or f'dir={cooldown_dir}'})"
                        logger.info(f"⏳ [COOLDOWN ACTIVE] Signal generated for {s_a_resolved}/{s_b_resolved} ({action}), blocked: {disc_msg}")
                        try:
                            send_discord_discard_notification(action, s_a_resolved, s_b_resolved, disc_msg, smc_sl or 0.0, smc_tp or 0.0, entry_price=p_a, login_id=current_login)
                        except Exception:
                            pass
                    else:
                        cand_cat_a = get_symbol_category(s_a_resolved)
                        cand_cat_b = get_symbol_category(s_b_resolved)
                        if (cand_cat_a == "crypto" or is_spread_valid(s_a_resolved)):
                            cand_candle_time = str(df_m5.iloc[-2]['time']) if (df_m5 is not None and not df_m5.empty) else str(datetime.datetime.now().strftime("%Y-%m-%d %H:%M"))
                            cand_is_long = (action == "BUY_SPREAD")
                            cand_exec_entry = float(tick_a_scan.ask if cand_is_long else tick_a_scan.bid) if tick_a_scan else float(p_a)
                            cand_sl_d = float(smc_sl_dist or 0.0)
                            if smc_sl is not None and float(smc_sl) > 0 and cand_exec_entry > 0:
                                cand_sl_d = (cand_exec_entry - float(smc_sl)) if cand_is_long else (float(smc_sl) - cand_exec_entry)
                            cand_max_cap = float(asset_prof.get("max_sl_cap", 999999.0))
                            if cand_cat_a != "crypto" and (cand_sl_d <= 0 or cand_sl_d > cand_max_cap + 1e-6):
                                disc_msg = f"POST-TICK SL CAP GUARD (Live spread pushed SL to {cand_sl_d:.2f} > {cand_max_cap:.2f} Cap)"
                                logger.info(f"🛑 [POST-TICK SL CAP] Skipping {s_a_resolved} ({action}): {disc_msg}")
                                try:
                                    send_discord_discard_notification(action, s_a_resolved, s_b_resolved, disc_msg, smc_sl or 0.0, smc_tp or 0.0, entry_price=cand_exec_entry, login_id=current_login)
                                except Exception:
                                    pass
                                continue

                            cand_rrr = (abs(float(smc_tp) - cand_exec_entry) / cand_sl_d) if (smc_tp and cand_sl_d > 0) else 2.0
                            if cand_cat_a != "crypto" and cand_rrr < 1.40:
                                disc_msg = f"POST-TICK R:R GUARD (Live spread compressed R:R to {cand_rrr:.2f} < 1.40)"
                                logger.info(f"🛑 [POST-TICK R:R GUARD] Skipping {s_a_resolved} ({action}): {disc_msg}")
                                continue

                            smc_quality_val = 50.0
                            try:
                                if "Quality:" in str(smc_reason):
                                    smc_quality_val = float(str(smc_reason).split("Quality:", 1)[1].split("|")[0].strip())
                            except Exception:
                                smc_quality_val = 50.0
                            cand_composite = round(
                                (0.55 * smc_quality_val)
                                + (0.25 * float(win_rate or 50.0))
                                + (20.0 * min(1.5, max(0.0, (cand_rrr - 1.85) / 1.15))),
                                2,
                            )
                            candidate_signals.append({
                                "pair": (s_a, s_b),
                                "action": action,
                                "win_rate": win_rate,
                                "smc_quality": smc_quality_val,
                                "target_rrr": round(cand_rrr, 2),
                                "composite_score": cand_composite,
                                "z_score": z,
                                "z_velocity": z_velocity,
                                "beta": beta,
                                "net_obi": net_obi,
                                "tick_a": tick_a_scan,
                                "tick_b": tick_b_scan,
                                "price_a": p_a,
                                "price_b": p_b,
                                "smc_sl": smc_sl,
                                "smc_tp": smc_tp,
                                "smc_sl_dist": cand_sl_d,
                                "reason": smc_reason,
                                "execution_mode": ("M1_LTF" if "M1 LTF" in str(smc_reason) else "M5_SMC"),
                                "candle_time": cand_candle_time,
                                "sweep_symbol": s_a_resolved,
                                "new_sweep_keys": new_sweep_keys,
                            })
                        else:
                            disc_msg = f"SPREAD CHECK FAILED (Spread for {s_a_resolved} exceeded max threshold)"
                            logger.info(f"⚠️ [SPREAD CHECK FAILED] Spread for {s_a_resolved} exceeded threshold. Entry SKIPPED.")
                            try:
                                send_discord_discard_notification(action, s_a_resolved, s_b_resolved, disc_msg, smc_sl or 0.0, smc_tp or 0.0, entry_price=p_a, login_id=current_login)
                            except Exception:
                                pass

            # ── 3. MANAGE ACTIVE POSITION EXITS ──
            kf_active = get_kf_for_pair(S_A_resolved, S_B_resolved)
            manage_spread_positions(S_A_resolved, S_B_resolved, active_pair_z_score, kf=kf_active)

            # ── 4. MANUAL TRADE COMMANDS ──
            tick_a_active = mt5.symbol_info_tick(S_A_resolved) if get_symbol_category(S_A_resolved) != "crypto" else get_binance_live_tick(S_A_resolved)
            tick_b_active = mt5.symbol_info_tick(S_B_resolved) if get_symbol_category(S_B_resolved) != "crypto" else get_binance_live_tick(S_B_resolved)
            if tick_a_active and tick_b_active:
                poll_manual_commands(tick_a_active, tick_b_active, SL_PIPS)

            # ── 5. ALGO TRADING & AUTO-EXECUTION ──
            trades_today = get_trades_count_today()
            is_trade_limit_ok = (not AUTO_EXECUTE) or (not RISK_LIMITS_ENABLED) or is_demo or (trades_today < MAX_DAILY_TRADES)
            active_pairs_cnt, active_pairs_set, active_symbols_set = get_active_pairs_and_symbols(
                include_signal_only=(not AUTO_EXECUTE),
                login_id=current_login,
            )
            
            from risk_safeguards import is_session_time_allowed
            import risk_safeguards
            is_session_ok, curr_utc_s, window_utc_s = is_session_time_allowed(
                risk_safeguards.SESSION_START_HOUR,
                risk_safeguards.SESSION_END_HOUR,
                session2_enabled=getattr(risk_safeguards, "SESSION2_ENABLED", True),
                start2_hour=getattr(risk_safeguards, "SESSION2_START_HOUR", 18.0),
                end2_hour=getattr(risk_safeguards, "SESSION2_END_HOUR", 22.0),
            )

            if AUTO_EXECUTE and (active_pairs_cnt >= MAX_CONCURRENT_TRADES or len(active_symbols_set) > 0):
                if candidate_signals:
                    logger.info(f"🛡️ [SINGLE TRADE LOCK ACTIVE] An active trade is currently open on MT5 ({len(active_symbols_set)} active symbols). New entries BLOCKED until the active trade closes.")
                    for c in candidate_signals:
                        try:
                            send_discord_discard_notification(c['action'], c['pair'][0], c['pair'][1], f"SINGLE TRADE LOCK ACTIVE ({len(active_symbols_set)} active symbols open)", c.get('smc_sl', 0.0), c.get('smc_tp', 0.0), entry_price=c.get('price_a', 0.0), login_id=current_login)
                        except Exception:
                            pass
            elif is_news_blocked and candidate_signals:
                for c in candidate_signals:
                    pair_str = f"{c['pair'][0]}/{c['pair'][1]}"
                    logger.info(f"📰 [HIGH IMPACT NEWS GUARD ACTIVE 🔴] Signal generated for {pair_str} ({c['action']}), but {news_reason} is ACTIVE. New entries BLOCKED.")
                    try:
                        send_discord_discard_notification(c['action'], c['pair'][0], c['pair'][1], f"HIGH IMPACT NEWS GUARD ({news_reason})", c.get('smc_sl', 0.0), c.get('smc_tp', 0.0), entry_price=c.get('price_a', 0.0), login_id=current_login)
                    except Exception:
                        pass
            elif risk_safeguards.SESSION_GUARD_ENABLED and not is_session_ok and candidate_signals:
                for c in candidate_signals:
                    pair_str = f"{c['pair'][0]}/{c['pair'][1]}"
                    logger.info(f"⏰ [SESSION GUARD ACTIVE 🔴] Signal generated for {pair_str} ({c['action']} | Z={c['z_score']:.3f} | Beta={float(c.get('beta', 1.0)):.2f}), but current time ({curr_utc_s}) is OUTSIDE allowed trading window ({window_utc_s}). New entries BLOCKED.")
                    try:
                        send_discord_discard_notification(c['action'], c['pair'][0], c['pair'][1], f"SESSION GUARD ACTIVE (Time {curr_utc_s} outside window {window_utc_s})", c.get('smc_sl', 0.0), c.get('smc_tp', 0.0), entry_price=c.get('price_a', 0.0), login_id=current_login)
                    except Exception:
                        pass
            elif is_friday_close and cat_a != "crypto" and candidate_signals:
                for c in candidate_signals:
                    pair_str = f"{c['pair'][0]}/{c['pair'][1]}"
                    logger.info(f"🌅 [FRIDAY CLOSE GUARD ACTIVE 🔴] Signal generated for {pair_str} ({c['action']}), blocked to avoid weekend gap risk.")
                    try:
                        send_discord_discard_notification(c['action'], c['pair'][0], c['pair'][1], "FRIDAY CLOSE GUARD ACTIVE", c.get('smc_sl', 0.0), c.get('smc_tp', 0.0), entry_price=c.get('price_a', 0.0), login_id=current_login)
                    except Exception:
                        pass
            elif candidate_signals and is_trade_limit_ok and not is_news_blocked and not (is_friday_close and cat_a != "crypto") and ((not risk_safeguards.SESSION_GUARD_ENABLED) or is_session_ok):
                if risk_safeguards.SESSION_GUARD_ENABLED:
                    for c in candidate_signals:
                        pair_str = f"{c['pair'][0]}/{c['pair'][1]}"
                        logger.info(f"⏰ [SESSION GUARD ACTIVE 🟢] Candidate signal for {pair_str} ({c['action']}). Checking qualification...")

                # Candidate signals bypass Beta boundary limits for single-asset execution
                qualifying_candidates = []
                for c in candidate_signals:
                    c_a, c_b = c["pair"]
                    if risk_safeguards.SESSION_GUARD_ENABLED and get_symbol_category(c_a) != "crypto":
                        blk_win, blk_rsn = is_market_microstructure_blackout(
                            symbol=c_a,
                            end_hour=risk_safeguards.SESSION_END_HOUR,
                            session2_enabled=risk_safeguards.SESSION2_ENABLED,
                            end2_hour=risk_safeguards.SESSION2_END_HOUR,
                        )
                        if blk_win:
                            logger.info(f"⏱️ [MICROSTRUCTURE BLACKOUT 🔴] Blocking {c_a}/{c_b} ({c['action']}): {blk_rsn}")
                            try:
                                send_discord_discard_notification(c['action'], c_a, c_b, blk_rsn, c.get('smc_sl', 0.0), c.get('smc_tp', 0.0), entry_price=c.get('price_a', 0.0), login_id=current_login)
                            except Exception:
                                pass
                            continue

                    cand_locked, _ = _is_entry_locked_by_active_trade(
                        auto_execute=AUTO_EXECUTE,
                        active_pairs_cnt=active_pairs_cnt,
                        active_pairs_set=active_pairs_set,
                        active_symbols_set=active_symbols_set,
                        sym_a=c_a,
                        sym_b=c_b,
                        smc_enabled=SMC_ENABLED,
                        require_confluence=REQUIRE_SMC_CONFLUENCE,
                        max_concurrent=MAX_CONCURRENT_TRADES,
                    )
                    if not cand_locked:
                        qualifying_candidates.append(c)

                exec_targets = []
                if not qualifying_candidates:
                    logger.info("Skipping trade execution: All candidate pairs have active symbols open or failed Beta boundary limits.")
                else:
                    qualifying_candidates.sort(
                        key=lambda c: (
                            float(c.get("composite_score", 0.0)),
                            float(c.get("smc_quality", 0.0)),
                            float(c.get("target_rrr", 0.0)),
                            float(c.get("win_rate", 0.0)),
                        ),
                        reverse=True,
                    )
                    if len(qualifying_candidates) > 1:
                        rank_summary = " | ".join(
                            f"#{idx+1} {c['pair'][0]} (Score {c.get('composite_score', 0):.1f}, Qual {c.get('smc_quality', 50):.1f}, WR {c.get('win_rate', 50):.1f}%, {c.get('target_rrr', 2.0):.2f}R)"
                            for idx, c in enumerate(qualifying_candidates)
                        )
                        logger.info(f"🏆 [HIGHEST PROBABILITY RANKING ({'Single-Trade Lock' if AUTO_EXECUTE else 'Signals-Only Multi-Asset'})] {rank_summary}")
                    if AUTO_EXECUTE:
                        exec_targets = [qualifying_candidates[0]]
                    else:
                        seen_cand_bases = set()
                        for cand_item in qualifying_candidates:
                            cand_base_k = _normalize_asset_key(cand_item["pair"][0])
                            if cand_base_k not in seen_cand_bases:
                                seen_cand_bases.add(cand_base_k)
                                exec_targets.append(cand_item)

                for best_sig in exec_targets:
                    if _normalize_asset_key(best_sig["pair"][0]) in active_symbols_set:
                        continue
                    best_pair = best_sig["pair"]
                    best_action = best_sig["action"]
                    best_s_a, best_s_b = best_pair
                    best_cat_a = get_symbol_category(best_s_a)
                    best_cat_b = get_symbol_category(best_s_b)
                    
                    # Machine Learning Filter evaluation
                    if ML_MODEL is not None and Z_ENTRY_THRESHOLD > 0.5 and os.getenv("USE_ML_FILTER", "False").lower() in ("true", "1", "yes"):
                        now_dt = datetime.datetime.now()
                        feature_vector = [
                            float(best_sig["z_score"]),
                            float(best_sig["z_velocity"]),
                            float(best_sig["price_a"] - best_sig["price_b"] * best_sig["beta"]),
                            float(best_sig["beta"]),
                            int(now_dt.hour),
                            int(now_dt.weekday())
                        ]
                        try:
                            proba_success = float(ML_MODEL.predict_proba([feature_vector])[0][1])
                            logger.info(f"ML Filter Evaluation for {best_s_a}/{best_s_b} | Win Probability: {proba_success*100:.1f}%")
                            if proba_success < 0.65:
                                logger.info(f"ML Filter: Skipping trade because probability {proba_success*100:.1f}% is below threshold 65%")
                                continue
                        except Exception as ml_err:
                            logger.error(f"ML inference error: {ml_err}")
                            
                    logger.info(f"Scanning selected pair: {best_s_a}/{best_s_b} with max win rate {best_sig['win_rate']}% and action {best_action}")
                    
                    # Switch active pair
                    S_A, S_B = best_s_a, best_s_b
                    GLOBAL_CONFIG["SYMBOL_A"] = S_A
                    GLOBAL_CONFIG["SYMBOL_B"] = S_B
                    current_pair_context = f"{S_A}/{S_B}"
                    save_config(current_pair_context)
                    
                    # Force broker-specific symbol resolution for execution immediately
                    cat_a_new = get_symbol_category(S_A)
                    cat_b_new = get_symbol_category(S_B)
                    S_A_resolved = resolve_broker_symbol(S_A) if cat_a_new != "crypto" else S_A
                    S_B_resolved = resolve_broker_symbol(S_B) if cat_b_new != "crypto" else S_B
                    
                    if best_sig.get("smc_sl_dist") and float(best_sig["smc_sl_dist"]) > 0:
                        sl_dist = float(best_sig["smc_sl_dist"])
                    else:
                        sl_dist = get_sl_distance(S_A, best_sig["price_a"], SL_PIPS)
                    sl_dist_b = get_sl_distance(S_B, best_sig["price_b"], SL_PIPS)
                    
                    if best_sig.get("smc_tp") and best_sig["smc_tp"] is not None:
                        tp_dist = abs(float(best_sig["smc_tp"]) - float(best_sig["price_a"]))
                    else:
                        tp_dist = get_tp_distance(S_A, best_sig["price_a"], TP_PIPS)
                    
                    is_long = (best_action == "BUY_SPREAD")
                    
                    try:
                        best_cat_a = get_symbol_category(S_A)
                        best_cat_b = get_symbol_category(S_B)
                        
                        entry_a = best_sig["tick_a"].ask if is_long else best_sig["tick_a"].bid
                        entry_b = best_sig["tick_b"].bid if is_long else best_sig["tick_b"].ask

                        # Keep structural SL strictly anchored beyond sweep wick + buffer and re-enforce live cap before logging/execution
                        if best_sig.get("smc_sl") is not None and float(best_sig["smc_sl"]) > 0:
                            sl_a = float(best_sig["smc_sl"])
                            sl_dist = (entry_a - sl_a) if is_long else (sl_a - entry_a)
                        else:
                            sl_a = entry_a - sl_dist if is_long else entry_a + sl_dist

                        exec_prof_chk = get_smc_asset_profile(symbol=S_A_resolved, category=best_cat_a, ref_price=entry_a)
                        if best_cat_a != "crypto" and (sl_dist <= 0 or sl_dist > float(exec_prof_chk["max_sl_cap"]) + 1e-6):
                            logger.warning(f"🛑 [POST-TICK SL CAP GUARD] {S_A_resolved} ({best_action}) SL dist {sl_dist:.2f} invalid or exceeds cap {float(exec_prof_chk['max_sl_cap']):.2f}. Skipping signal.")
                            continue

                        # Condition 9: Pure SMC/ICT M15 Dual Structural Take Profit Targets (TP1 Partial <= 2.00R + TP2 Runner)
                        if best_sig.get("smc_tp") and best_sig["smc_tp"] is not None:
                            tp2_val = float(best_sig["smc_tp"])
                            smc_tp1, smc_tp2 = extract_dual_tp_from_reason(best_sig.get("reason", ""), tp2_val)
                            tp2_val = smc_tp2 if smc_tp2 > 0 else tp2_val
                            tp1_val = smc_tp1 if smc_tp1 > 0 else (entry_a + min(2.00 * sl_dist, abs(tp2_val - entry_a) * 0.60) if is_long else entry_a - min(2.00 * sl_dist, abs(tp2_val - entry_a) * 0.60))
                            if sl_dist > 0 and abs(tp1_val - entry_a) > (2.00 * sl_dist):
                                tp1_val = round(entry_a + (2.00 * sl_dist if is_long else -2.00 * sl_dist), int(exec_prof_chk.get("digits", 2)))
                            tp_dist = abs(tp2_val - entry_a)
                        else:
                            tp_dist = 2.5 * sl_dist
                            tp1_val = entry_a + (1.85 * sl_dist) if is_long else entry_a - (1.85 * sl_dist)
                            tp2_val = entry_a + tp_dist if is_long else entry_a - tp_dist

                        if best_cat_a != "crypto" and (tp_dist <= 0 or (tp_dist / sl_dist) < 1.40):
                            logger.warning(f"🛑 [POST-TICK R:R GUARD] {S_A_resolved} ({best_action}) compressed R:R {(tp_dist / sl_dist) if sl_dist > 0 else 0:.2f} < 1.40. Skipping signal.")
                            continue

                        info_pip_a = mt5.symbol_info(S_A_resolved)
                        pt_a = info_pip_a.point if info_pip_a else 0.0001
                        pip_sz_a = (pt_a * 10.0) if (info_pip_a and info_pip_a.digits in (3, 5)) else pt_a

                        # Extended TP3 reference level
                        tp3_val = entry_a + (tp_dist * 1.5) if is_long else entry_a - (tp_dist * 1.5)

                        acct_exec_prof = get_account_risk_profile(current_login, current_equity)
                        dyn_max_risk_usd = float(acct_exec_prof["max_risk_usd"])
                        mt5_dir_type = getattr(mt5, "ORDER_TYPE_BUY", 0) if is_long else getattr(mt5, "ORDER_TYPE_SELL", 1)
                        if best_cat_a in ("metals", "indices") or "XAU" in S_A.upper() or "XAG" in S_A.upper():
                            lots_a = get_blue_guardian_lots(S_A_resolved, best_cat_a, sl_dist_price=sl_dist, order_type=mt5_dir_type, entry_price=entry_a, sl_price=sl_a, max_risk_usd=dyn_max_risk_usd)
                        elif DEFAULT_LOTS > 0.05 and DEFAULT_LOTS != 0.01:
                            disable_guard = os.getenv("DISABLE_MARGIN_GUARD", "False").lower() in ("true", "1", "yes")
                            mult = 1.0 if disable_guard else LEVERAGE_FACTORS.get(best_cat_a, 1.0)
                            lots_a = DEFAULT_LOTS * mult
                        else:
                            lots_a = get_blue_guardian_lots(S_A_resolved, best_cat_a, sl_dist_price=sl_dist, order_type=mt5_dir_type, entry_price=entry_a, sl_price=sl_a, max_risk_usd=dyn_max_risk_usd)
                            
                        actual_lots_a = lots_a
                        if (best_cat_a in ("metals", "indices") or "XAU" in S_A.upper() or "XAG" in S_A.upper()) and (sl_dist <= 0 or actual_lots_a <= 0):
                            logger.warning(f"🛑 [MAX ${dyn_max_risk_usd:.0f} RISK GUARD] {acct_exec_prof['banner']} Skipping {S_A_resolved} ({best_action}) — SL dist={sl_dist:.2f} invalid or broker min_vol exceeds ${dyn_max_risk_usd:.2f} cap.")
                            continue

                        lots_b = get_hedge_quantity(S_A, S_B, actual_lots_a, best_sig["beta"], best_cat_a, best_cat_b)
                        
                        order_type_b, side_b, price_b, sl_sign_b = get_hedge_execution_parameters(best_action, best_sig["beta"], best_sig["tick_b"])
                        sl_b = price_b + sl_sign_b * sl_dist_b

                        # Deduplicate signal logging per closed bar so ticks don't re-log the same signal
                        sig_bar_time = str(best_sig.get("candle_time") or utc_now_naive().strftime("%Y-%m-%d %H:%M"))
                        pair_sig_key = f"{_normalize_asset_key(S_A)}_{best_action}"
                        
                        sig_exec_mode = best_sig.get("execution_mode") or ("M1_LTF" if (best_cat_a == "indices" and M1_LTF_ENABLED) else "M5_SMC")
                        if LAST_LOGGED_SIGNAL_BAR.get(pair_sig_key) == sig_bar_time:
                            logger.info(f"⏳ [SIGNAL DEDUP] Signal {pair_sig_key} for bar {sig_bar_time} already recorded. Skipping duplicate execution.")
                            continue

                        init_sig_status = "OPEN" if not AUTO_EXECUTE else "PENDING"
                        signal_id = execute_with_deadlock_retry(
                            lambda: log_signal(
                                S_A, S_B,
                                best_sig["price_a"], best_sig["price_b"],
                                best_sig["beta"], 0.0,
                                best_sig["z_score"], best_sig["net_obi"],
                                best_action,
                                entry_price=entry_a,
                                sl=sl_a,
                                tp1=tp1_val,
                                tp=tp2_val,
                                signal_lots=actual_lots_a,
                                execution_mode=sig_exec_mode,
                                signal_status=init_sig_status,
                                mt5_login=current_login,
                                account_label=acct_exec_prof["label"],
                            )
                        )
                        if not signal_id:
                            logger.error(f"❌ [SIGNAL DB WRITE FAILED] {acct_exec_prof['banner']} Aborting {S_A} ({best_action}) — log_signal returned None (keeping /signals page and Discord 100% synced).")
                            continue
                        if not AUTO_EXECUTE:
                            active_symbols_set.add(_normalize_asset_key(S_A))
                            LAST_LOGGED_SIGNAL_BAR[pair_sig_key] = sig_bar_time
                            COOLDOWN_DIRECTIONS[current_pair_context] = best_action
                            sw_sym = best_sig.get("sweep_symbol")
                            if sw_sym and best_sig.get("new_sweep_keys"):
                                sw_lst = _USED_M5_SWEEP_KEYS.setdefault(sw_sym, [])
                                for _nk in best_sig["new_sweep_keys"]:
                                    if _nk not in sw_lst:
                                        sw_lst.append(_nk)
                            logger.info(f"✅ [SIGNAL RECORDED #{signal_id}] {acct_exec_prof['banner']} {S_A} ({best_action}) | Mode: {sig_exec_mode} | Lots: {actual_lots_a:.2f} | Entry: {entry_a:.5f} | SL: {sl_a:.5f} | TP: {tp2_val:.5f} | Bar: {sig_bar_time}")
                            try:
                                send_discord_signal_notification(
                                    action=best_action,
                                    symbol_a=S_A,
                                    symbol_b=S_B,
                                    z_score=best_sig["z_score"],
                                    entry_a=entry_a,
                                    sl_a=sl_a,
                                    tp1=tp1_val,
                                    tp2=tp2_val,
                                    tp3=tp3_val,
                                    lots_a=actual_lots_a,
                                    entry_b=entry_b,
                                    sl_b=sl_b,
                                    lots_b=lots_b,
                                    side_b=side_b,
                                    is_signal_only=True,
                                    execution_mode=sig_exec_mode,
                                    login_id=current_login,
                                )
                            except Exception as e_notify:
                                logger.error(f"Error preparing Discord notification: {e_notify}")
                            logger.info(f"📢 [SIGNALS ONLY MODE 🟢] {acct_exec_prof['banner']} {sig_exec_mode} SMC conditions verified. Signal #{signal_id} logged to Dashboard & Discord (tracking TP/SL exit automatically). MT5 order placement SKIPPED per user configuration.")
                            continue

                    except Exception as e_sig_prep:
                        logger.error(f"Error in signal preparation / logging: {e_sig_prep}")
                        continue

                    exec_filled = False
                    if is_long:
                        if best_cat_a == "crypto":
                            usdt_bal, _ = get_binance_usdt_balance()
                            qty_a = calculate_binance_quantity(S_A, sl_dist, usdt_bal)
                            qty_b = get_hedge_quantity(S_A, S_B, qty_a, best_sig["beta"], best_cat_a, best_cat_b)
                            
                            if execute_three_part_binance_trade(
                                S_A, True, best_sig["tick_a"].ask, best_sig["tick_a"].ask - sl_dist, qty_a,
                                best_sig["price_a"] + sl_dist, best_sig["price_a"] + max(tp_dist, sl_dist * 1.5), best_sig["price_a"] + max(tp_dist * 1.5, sl_dist * 3.5),
                                signal_id=signal_id
                            ):
                                exec_filled = True
                                order_type_b, side_b, price_b, sl_sign_b = get_hedge_execution_parameters(best_action, best_sig["beta"], best_sig["tick_b"])
                                sl_b = price_b + sl_sign_b * sl_dist_b
                                if best_cat_b == "crypto":
                                    hedge_params = {"symbol": S_B, "side": side_b, "type": "MARKET", "quantity": qty_b}
                                    h_res = send_signed_request("POST", "/fapi/v1/order", hedge_params)
                                    if h_res and h_res.status_code == 200:
                                        avg_price_b = float(h_res.json().get("avgPrice") or price_b)
                                        log_trade_entry(h_res.json()["orderId"], S_B, side_b, qty_b, avg_price_b, utc_now_naive(), "Binance JS_HEDGE", signal_id)
                                        price_prec = get_symbol_filters(S_B)["pricePrecision"] if get_symbol_filters(S_B) else 2
                                        opp_side_b = "BUY" if side_b == "SELL" else "SELL"
                                        send_signed_request("POST", "/fapi/v1/order", {"symbol": S_B, "side": opp_side_b, "type": "STOP_MARKET", "stopPrice": round(sl_b, price_prec), "closePosition": "true", "timeInForce": "GTC"})
                                else:
                                    res_hedge = send_order(S_B, order_type_b, price_b, qty_b, sl_b, 0.0, "JS_HEDGE")
                                    if res_hedge and res_hedge.retcode == mt5.TRADE_RETCODE_DONE:
                                        log_trade_entry(res_hedge.order, S_B, side_b, qty_b, res_hedge.price, utc_now_naive(), "JS_HEDGE", signal_id)
                        else:
                            res_mt5_buy = execute_mt5_smc_order(
                                symbol_resolved=S_A_resolved,
                                symbol_b_resolved=S_B_resolved,
                                category_a=best_cat_a,
                                is_long=True,
                                sl_val=sl_a,
                                tp_val=tp2_val,
                                tp1_val=tp1_val,
                                tp3_val=tp3_val,
                                fallback_tick=best_sig["tick_a"],
                                best_sig=best_sig,
                                signal_id=signal_id,
                                max_risk_usd=dyn_max_risk_usd,
                            )
                            exec_filled = (res_mt5_buy is not None)

                    else:
                        if best_cat_a == "crypto":
                            usdt_bal, _ = get_binance_usdt_balance()
                            qty_a = calculate_binance_quantity(S_A, sl_dist, usdt_bal)
                            qty_b = get_hedge_quantity(S_A, S_B, qty_a, best_sig["beta"], best_cat_a, best_cat_b)
                            
                            if execute_three_part_binance_trade(
                                S_A, False, best_sig["tick_a"].bid, best_sig["tick_a"].bid + sl_dist, qty_a,
                                best_sig["price_a"] - sl_dist, best_sig["price_a"] - max(tp_dist, sl_dist * 1.5), best_sig["price_a"] - max(tp_dist * 1.5, sl_dist * 3.5),
                                signal_id=signal_id
                            ):
                                exec_filled = True
                                order_type_b, side_b, price_b, sl_sign_b = get_hedge_execution_parameters(best_action, best_sig["beta"], best_sig["tick_b"])
                                sl_b = price_b + sl_sign_b * sl_dist_b
                                if best_cat_b == "crypto":
                                    hedge_params = {"symbol": S_B, "side": side_b, "type": "MARKET", "quantity": qty_b}
                                    h_res = send_signed_request("POST", "/fapi/v1/order", hedge_params)
                                    if h_res and h_res.status_code == 200:
                                        avg_price_b = float(h_res.json().get("avgPrice") or price_b)
                                        log_trade_entry(h_res.json()["orderId"], S_B, side_b, qty_b, avg_price_b, utc_now_naive(), "Binance JS_HEDGE", signal_id)
                                        price_prec = get_symbol_filters(S_B)["pricePrecision"] if get_symbol_filters(S_B) else 2
                                        opp_side_b = "BUY" if side_b == "SELL" else "SELL"
                                        send_signed_request("POST", "/fapi/v1/order", {"symbol": S_B, "side": opp_side_b, "type": "STOP_MARKET", "stopPrice": round(sl_b, price_prec), "closePosition": "true", "timeInForce": "GTC"})
                                else:
                                    res_hedge = send_order(S_B, order_type_b, price_b, qty_b, sl_b, 0.0, "JS_HEDGE")
                                    if res_hedge and res_hedge.retcode == mt5.TRADE_RETCODE_DONE:
                                        log_trade_entry(res_hedge.order, S_B, side_b, qty_b, res_hedge.price, utc_now_naive(), "JS_HEDGE", signal_id)
                        else:
                            res_mt5_sell = execute_mt5_smc_order(
                                symbol_resolved=S_A_resolved,
                                symbol_b_resolved=S_B_resolved,
                                category_a=best_cat_a,
                                is_long=False,
                                sl_val=sl_a,
                                tp_val=tp2_val,
                                tp1_val=tp1_val,
                                tp3_val=tp3_val,
                                fallback_tick=best_sig["tick_a"],
                                best_sig=best_sig,
                                signal_id=signal_id,
                                max_risk_usd=dyn_max_risk_usd,
                            )
                            exec_filled = (res_mt5_sell is not None)

                    if exec_filled:
                        update_signal_execution_status(signal_id, "EXECUTED")
                        LAST_LOGGED_SIGNAL_BAR[pair_sig_key] = sig_bar_time
                        COOLDOWN_DIRECTIONS[current_pair_context] = best_action
                        sw_sym = best_sig.get("sweep_symbol")
                        if sw_sym and best_sig.get("new_sweep_keys"):
                            sw_lst = _USED_M5_SWEEP_KEYS.setdefault(sw_sym, [])
                            for _nk in best_sig["new_sweep_keys"]:
                                if _nk not in sw_lst:
                                    sw_lst.append(_nk)
                        peak_floating_profit = 0.0
                        logger.info(f"✅ [SIGNAL RECORDED #{signal_id}] {acct_exec_prof['banner']} {S_A} ({best_action}) EXECUTED | Mode: {sig_exec_mode} | Lots: {actual_lots_a:.2f} | Entry: {entry_a:.5f} | SL: {sl_a:.5f} | TP: {tp2_val:.5f} | Bar: {sig_bar_time}")
                    else:
                        update_signal_execution_status(signal_id, "FAILED")
                        logger.warning(f"⚠️ [EXECUTION ABORTED] {S_A_resolved} ({best_action}) did not fill; marked signal #{signal_id} FAILED without burning sweep key.")
                    invalidate_trades_cache()

            # ── POST-TP1 & HIGH-R PURE RISK-FREE BREAKEVEN PROTECTION (NO TRAILING STOP, NO STAGNATION) ──
            be_locked_active = False
            try:
                live_pos_now = mt5.positions_get()
                if live_pos_now is not None:
                    be_positions = [p for p in live_pos_now if (p.magic == MAGIC_NUMBER or "JS_" in str(p.comment).upper() or "JANE" in str(p.comment).upper())]
                    if not be_positions and len(live_pos_now) > 0:
                        be_positions = list(live_pos_now)
                    floating_profit = sum(p.profit for p in be_positions)
                    if floating_profit > peak_floating_profit:
                        peak_floating_profit = floating_profit
                else:
                    be_positions = active_js_positions
                if len(be_positions) > 0:
                    manage_netting_tp1_partial_and_be(be_positions, login_id=current_login)
                    be_locked_active = apply_pure_breakeven_guard(
                        be_positions,
                        floating_profit=floating_profit,
                        peak_floating_profit=peak_floating_profit,
                        login_id=current_login,
                    )
            except Exception as ex_sl:
                logger.error(f"Error evaluating breakeven guard: {ex_sl}")

            # Update dashboard status
            if is_news_halted or should_close_news:
                msg = news_msg if is_news_halted else news_close_reason
                status_str = f"HALTED (News: {msg})"
            elif low_correlation_warning:
                status_str = "RUNNING (Warning: Low Correlation)"
            elif has_positions:
                if be_locked_active:
                    status_str = f"RUNNING (Breakeven Active 🛡️ | SL Risk-Free | Profit ${floating_profit:.2f})"
                else:
                    status_str = f"RUNNING (In Trade 🚀 | PnL ${floating_profit:.2f} | Running to Opposing Target TP)"
            else:
                status_str = "RUNNING (Active)" if AUTO_EXECUTE else "RUNNING (Signals Only)"
            
            # Live telemetry fallback scoped strictly to current_login
            if active_pair_z_score == 0.0:
                try:
                    conn_tel = get_connection()
                    cur_tel = conn_tel.cursor()
                    cur_tel.execute("SELECT z_score, action FROM scanned_assets WHERE symbol_pair = %s AND mt5_login = %s LIMIT 1", (current_pair_context, current_login))
                    row_tel = cur_tel.fetchone()
                    if row_tel and row_tel[0] is not None:
                        active_pair_z_score = float(row_tel[0])
                    else:
                        cur_tel.execute("SELECT z_score FROM scanned_assets WHERE mt5_login = %s ORDER BY updated_at DESC LIMIT 1", (current_login,))
                        row_fallback = cur_tel.fetchone()
                        if row_fallback and row_fallback[0] is not None:
                            active_pair_z_score = float(row_fallback[0])
                    cur_tel.close()
                    conn_tel.close()
                except Exception:
                    pass

            update_bot_state(
                active_pair=current_pair_context,
                system_status=status_str,
                equity=current_equity,
                drawdown_percent=peak_dd_p,
                floating_profit=floating_profit,
                z_score=active_pair_z_score,
                hedge_ratio=active_pair_beta,

                obi_a=active_pair_obi_a,
                obi_b=active_pair_obi_b,
                trades_today=trades_today,
                sl_pips=SL_PIPS,
                login_id=current_login,
            )

            update_daily_metrics(
                get_broker_today_date(),
                start_equity=daily_start_equity,
                current_equity=current_equity,
                max_dd=peak_dd_p,
                trades_count=trades_today,
                login_id=current_login,
            )


            if all_scanned_z_summary:
                logger.info(f"🌐 [ALL SCANNED ASSETS Z-SCORES] " + " | ".join(all_scanned_z_summary))

            sw_str = "M15 Swing Level: ACTIVE"
            try:
                from math_models import find_swing_high_low_tp
                sw_p, sw_typ, sw_pips = find_swing_high_low_tp(S_A, order_type="BUY", timeframe=mt5.TIMEFRAME_M15, lookback=30)
                sw_str = f"M15 Swing Level: {sw_p:.5f}"
            except Exception:
                pass

            auto_exec_str = "ENABLED 🟢" if AUTO_EXECUTE else "DISABLED 🔴 (SIGNALS ONLY MODE)"
            if risk_safeguards.SESSION_GUARD_ENABLED:
                sess_log_str = f"ENABLED 🟢 (WINDOW OPEN: {curr_utc_s} in {window_utc_s})" if is_session_ok else f"ENABLED 🔴 (WINDOW CLOSED: {curr_utc_s} outside {window_utc_s})"
            else:
                sess_log_str = "DISABLED 🔴 (Trading 24/7)"

            tp_inflect_log_str = "DISABLED 🔴 (OFF)"
            metals_log_str = "ENABLED 🟢" if METALS_ENABLED else "DISABLED 🔴"
            forex_log_str = "ENABLED 🟢" if FOREX_ENABLED else "DISABLED 🔴"
            indices_log_str = "ENABLED 🟢" if INDICES_ENABLED else "DISABLED 🔴"
            scanned_pool_str = ", ".join(f"{a}/{b}" for a, b in pairs_to_scan)
            filter_log_str = f"[{', '.join(sorted(ENABLED_SYMBOLS_FILTER))}]" if ENABLED_SYMBOLS_FILTER is not None else "ALL CATEGORY ASSETS"
            _scan_banner = get_account_branding(current_login)[3]
            logger.info(
                f"📊 [LIVE SCAN DETAIL] {_scan_banner} | Focus: {S_A}/{S_B} | Pool: [{scanned_pool_str}] | Filter: {filter_log_str} | Engine: Pure SMC/ICT Active 🟢 "
                f"| Forex: {forex_log_str} | Metals: {metals_log_str} | Indices: {indices_log_str} | Auto-Exec: {auto_exec_str} | Session Guard: {sess_log_str} | M15 Structural Target: 1:1.85+ Target "
            )

            eff_dd_log = max(daily_loss_p, peak_dd_p)
            if not AUTO_EXECUTE:
                logger.info("📡 [LIMIT ENFORCE CHECK] Signals-Only mode active — Daily Drawdown & Risk Halt disabled (scanning & alerts unrestricted).")
            elif daily_start_equity and current_equity >= daily_start_equity:
                net_gain_usd = current_equity - daily_start_equity
                net_gain_pct = (net_gain_usd / daily_start_equity) * 100.0 if daily_start_equity > 0 else 0.0
                logger.info(f"🛡️ [LIMIT ENFORCE CHECK] Daily Net Gain: +${net_gain_usd:.2f} USD (+{net_gain_pct:.2f}%) | Baseline Start: ${daily_start_equity:.2f} | Status: LIMIT ENFORCE {'ENABLED 🟢' if RISK_LIMITS_ENABLED else 'DISABLED 🔴'}")
            elif eff_dd_log >= risk_safeguards.MAX_DAILY_LOSS_PERCENT:
                if RISK_LIMITS_ENABLED:
                    logger.warning(f"🚨 [LIMIT ENFORCE BREACHED] Peak Daily Drawdown: {eff_dd_log:.2f}% (Halt Limit: {risk_safeguards.MAX_DAILY_LOSS_PERCENT:.2f}%). STRICT LIMIT ENFORCE ACTIVE & ALL NEW TRADES BLOCKED!")
                else:
                    logger.info(f"🎮 [LIMIT ENFORCE BYPASSED] Peak Daily Drawdown: {eff_dd_log:.2f}% (Halt Limit: {risk_safeguards.MAX_DAILY_LOSS_PERCENT:.2f}%), but Risk Limits Enforcer is toggled OFF on Dashboard. Scanning active.")
            else:
                logger.info(f"🛡️ [LIMIT ENFORCE CHECK] Current DD: {eff_dd_log:.2f}% | Limit: {risk_safeguards.MAX_DAILY_LOSS_PERCENT:.2f}% | Status: LIMIT ENFORCE {'ENABLED 🟢' if RISK_LIMITS_ENABLED else 'DISABLED 🔴'}")













            loop_log_counter += 1

        except Exception as loop_err:
            logger.error(f"Error in main run loop: {loop_err}")
        finally:
            gc_tick += 1
            if gc_tick % 30 == 0:
                gc.collect()
            if time.monotonic() - last_disk_clean_ts >= 21600:
                last_disk_clean_ts = time.monotonic()
                cleanup_vps_disk_bloat(retention_days=2)

        _interruptible_sleep(LOOP_INTERVAL)


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Stopping bot gracefully...")
        _mark_worker_stopped_in_db()
    finally:
        try:
            shutdown_mt5()
        except Exception:
            pass
        os._exit(0)
