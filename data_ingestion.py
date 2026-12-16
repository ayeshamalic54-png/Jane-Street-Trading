import MetaTrader5 as mt5
import pandas as pd
import logging
import sys
import os
import re
import time
import threading
from contextlib import contextmanager

logger = logging.getLogger("SMC_Forex_Bot")

def load_env():
    """Loads env variables from a local .env file without clobbering explicit process overrides."""
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if os.path.exists(env_path):
        with open(env_path, "r") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split("=", 1)
                if len(parts) == 2:
                    key = parts[0].strip()
                    val = parts[1].strip()
                    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
                        val = val[1:-1]
                    if key not in os.environ or not os.environ[key]:
                        os.environ[key] = val


_REAL_MT5_INIT = getattr(mt5, "_orig_initialize", mt5.initialize)
_PINNED_MT5_CFG = {
    "path": None,
    "login": None,
    "password": None,
    "server": None,
}


def _get_raw_mt5_initialize():
    cur = mt5.initialize
    if not hasattr(cur, "assert_called") and getattr(cur, "_is_pinned_wrapper", None) is True:
        return getattr(mt5, "_orig_initialize", _REAL_MT5_INIT)
    return cur


def _is_portable_terminal_path(terminal_path: str) -> bool:
    """Dedicated per-account MT5 directories run with /portable and require portable=True in Python IPC."""
    if not terminal_path:
        return False
    env_flag = os.getenv("BOT_MT5_PORTABLE", "").strip().lower()
    if env_flag in ("1", "true", "yes"):
        return True
    if env_flag in ("0", "false", "no"):
        return False
    default_terminal = os.path.normcase(os.path.abspath(r"C:\Program Files\MetaTrader 5\terminal64.exe"))
    return os.path.normcase(os.path.abspath(terminal_path)) != default_terminal


def _call_mt5_init(raw_init, terminal_path, login=None, password=None, server=None, timeout=60000):
    """Calls MetaTrader5.initialize with portable=True automatically when using a custom MT5 directory."""
    if not terminal_path:
        return bool(raw_init())
    kwargs = {"path": terminal_path, "timeout": timeout}
    if _is_portable_terminal_path(terminal_path):
        kwargs["portable"] = True
    if login and password and server:
        kwargs["login"] = int(login)
        kwargs["password"] = password
        kwargs["server"] = server
    return bool(raw_init(**kwargs))


_MT5_IPC_LOCK = threading.RLock()
_MT5_IPC_PAUSED = threading.Event()
_MT5_PAUSE_LOCK = threading.Lock()
_MT5_PAUSE_DEPTH = 0

_MT5_IPC_METHOD_NAMES = (
    "account_info",
    "terminal_info",
    "symbol_info",
    "symbol_info_tick",
    "symbol_select",
    "symbols_get",
    "copy_rates_from_pos",
    "copy_rates_from",
    "copy_rates_range",
    "copy_ticks_from",
    "copy_ticks_range",
    "positions_get",
    "positions_total",
    "orders_get",
    "orders_total",
    "history_deals_get",
    "history_orders_get",
    "market_book_add",
    "market_book_get",
    "market_book_release",
    "order_send",
    "order_check",
    "order_calc_margin",
    "order_calc_profit",
    "login",
    "shutdown",
    "last_error",
)


def is_mt5_lifecycle_paused() -> bool:
    """True while MT5 is initializing, reconnecting, switching accounts, or shutting down."""
    return _MT5_IPC_PAUSED.is_set()


@contextmanager
def mt5_ipc_guard():
    """Serializes all C-level MetaTrader5 IPC calls across worker threads."""
    with _MT5_IPC_LOCK:
        yield


@contextmanager
def mt5_lifecycle_pause():
    """Pauses background MT5 tick polling while acquiring the IPC lock for lifecycle ops."""
    global _MT5_PAUSE_DEPTH
    with _MT5_PAUSE_LOCK:
        _MT5_PAUSE_DEPTH += 1
        _MT5_IPC_PAUSED.set()
    try:
        with _MT5_IPC_LOCK:
            yield
    finally:
        with _MT5_PAUSE_LOCK:
            _MT5_PAUSE_DEPTH = max(0, _MT5_PAUSE_DEPTH - 1)
            if _MT5_PAUSE_DEPTH == 0:
                _MT5_IPC_PAUSED.clear()


def install_mt5_thread_safety() -> None:
    """Wraps MetaTrader5 IPC methods with _MT5_IPC_LOCK (no-op on mocked unit tests)."""
    for attr_name in _MT5_IPC_METHOD_NAMES:
        fn = getattr(mt5, attr_name, None)
        if (
            fn is None
            or not callable(fn)
            or isinstance(fn, type)
            or hasattr(fn, "assert_called")
            or getattr(fn, "_is_mt5_locked_wrapper", False)
        ):
            continue

        def _make_locked_wrapper(orig):
            def _wrapped(*args, **kwargs):
                with _MT5_IPC_LOCK:
                    return orig(*args, **kwargs)

            _wrapped._is_mt5_locked_wrapper = True
            _wrapped._orig_mt5_fn = orig
            return _wrapped

        setattr(mt5, attr_name, _make_locked_wrapper(fn))


def _install_mt5_initialize_pin():
    """Ensures any bare mt5.initialize() call stays bound to this worker's pinned terminal."""
    install_mt5_thread_safety()
    cur = mt5.initialize
    if hasattr(cur, "assert_called") or getattr(cur, "_is_pinned_wrapper", None) is True:
        return
    mt5._orig_initialize = cur

    def _pinned_mt5_initialize(*args, **kwargs):
        orig_fn = getattr(mt5, "_orig_initialize", _REAL_MT5_INIT)
        if not args and not kwargs and _PINNED_MT5_CFG.get("path"):
            return ensure_mt5_connected()
        with mt5_lifecycle_pause():
            return orig_fn(*args, **kwargs)

    _pinned_mt5_initialize._is_pinned_wrapper = True
    mt5.initialize = _pinned_mt5_initialize


def ensure_mt5_connected():
    """
    Verifies the active MT5 IPC connection belongs to this worker's pinned terminal/login.
    Safe against multi-terminal Windows IPC hijacking caused by bare mt5.initialize() calls.
    """
    pinned_path = _PINNED_MT5_CFG.get("path") or os.getenv("BOT_MT5_TERMINAL_PATH")
    pinned_login_raw = _PINNED_MT5_CFG.get("login") or os.getenv("BOT_MT5_LOGIN")
    pinned_login = None
    if pinned_login_raw:
        try:
            pinned_login = int(pinned_login_raw)
        except Exception:
            pinned_login = None

    try:
        with mt5_ipc_guard():
            acc = mt5.account_info()
    except Exception:
        acc = None

    if acc is not None:
        if pinned_login is None or int(acc.login) == pinned_login:
            return True

    with mt5_lifecycle_pause():
        try:
            acc = mt5.account_info()
        except Exception:
            acc = None

        if acc is not None:
            if pinned_login is None or int(acc.login) == pinned_login:
                return True
            logger.warning(
                f"⚠️ [MT5 IPC DRIFT] Connected to #{acc.login} instead of pinned #{pinned_login}. "
                f"Resetting IPC to {pinned_path}..."
            )
            try:
                mt5.shutdown()
            except Exception:
                pass

        raw_init = _get_raw_mt5_initialize()
        pinned_password = _PINNED_MT5_CFG.get("password") or os.getenv("BOT_MT5_PASSWORD")
        pinned_server = _PINNED_MT5_CFG.get("server") or os.getenv("BOT_MT5_SERVER")

        ok = False
        try:
            ok = _call_mt5_init(
                raw_init,
                pinned_path,
                login=pinned_login if (pinned_path and pinned_login and pinned_password and pinned_server) else None,
                password=pinned_password,
                server=pinned_server,
                timeout=60000,
            )
        except Exception as e:
            logger.error(f"ensure_mt5_connected() exception: {e}")
            return False

        if not ok:
            return False

        if pinned_login is not None:
            try:
                acc_after = mt5.account_info()
                if acc_after is None or int(acc_after.login) != pinned_login:
                    actual_l = getattr(acc_after, "login", None)
                    logger.error(
                        f"🛑 [TERMINAL ISOLATION BLOCK] Expected MT5 #{pinned_login} via {pinned_path}, "
                        f"got #{actual_l}. Shutting down mismatched IPC handle."
                    )
                    try:
                        mt5.shutdown()
                    except Exception:
                        pass
                    return False
            except Exception:
                return False

        return True


def rebind_pinned_login(new_login, new_password=None, new_server=None, new_label=None):
    """Updates pinned worker login cleanly when switching accounts within the same terminal."""
    try:
        login_int = int(new_login)
    except Exception:
        return
    _PINNED_MT5_CFG["login"] = login_int
    if new_password is not None:
        _PINNED_MT5_CFG["password"] = str(new_password) if new_password else None
    if new_server is not None:
        _PINNED_MT5_CFG["server"] = str(new_server).strip() if new_server else None
    os.environ["BOT_MT5_LOGIN"] = str(login_int)
    if new_label:
        os.environ["BOT_MT5_LABEL"] = str(new_label).strip()


def initialize_mt5(login_override=None, password_override=None, server_override=None, terminal_path_override=None):
    """
    Initializes MetaTrader 5 terminal and connection for one specific worker login & terminal path.
    Priority: explicit args -> BOT_MT5_* env vars -> DB mt5_accounts credentials -> matching .env MT5_* defaults.
    """
    load_env()
    default_terminal = r"C:\Program Files\MetaTrader 5\terminal64.exe"
    terminal_path = (
        terminal_path_override
        or os.getenv("BOT_MT5_TERMINAL_PATH")
        or os.getenv("MT5_TERMINAL_PATH")
        or default_terminal
    )

    login = (
        login_override
        or os.getenv("BOT_MT5_LOGIN")
        or os.getenv("MT5_LOGIN")
    )
    env_mt5_login = (os.getenv("MT5_LOGIN") or "").strip()
    env_matches_target = (not login) or (env_mt5_login and str(login).strip() == env_mt5_login)

    password = (
        password_override
        or os.getenv("BOT_MT5_PASSWORD")
        or (os.getenv(f"MT5_PASSWORD_{login}") if login else None)
        or (os.getenv("MT5_PASSWORD") if env_matches_target else None)
    )
    server = (
        server_override
        or os.getenv("BOT_MT5_SERVER")
        or (os.getenv(f"MT5_SERVER_{login}") if login else None)
        or (os.getenv("MT5_SERVER") if env_matches_target else None)
    )

    # Fetch stored server / terminal_path / password from DB mt5_accounts when booting a secondary login worker
    if login:
        try:
            import database
            login_int_probe = int(login)
            conn = database.get_connection()
            cur = conn.cursor()
            cur.execute(
                "SELECT server, password, terminal_path FROM mt5_accounts WHERE login = %s LIMIT 1",
                (login_int_probe,),
            )
            row = cur.fetchone()
            cur.close()
            conn.close()
            if row:
                if not server and row[0]:
                    server = str(row[0]).strip()
                if (not password or os.getenv("BOT_MT5_LOGIN")) and row[1]:
                    password = str(row[1])
                if not terminal_path_override and not os.getenv("BOT_MT5_TERMINAL_PATH") and row[2]:
                    terminal_path = str(row[2]).strip()
        except Exception as e_db:
            logger.warning(f"Could not lookup DB terminal config for MT5 login {login}: {e_db}")

    if login and os.getenv(f"MT5_TERMINAL_{login}", "").strip():
        terminal_path = os.getenv(f"MT5_TERMINAL_{login}").strip()

    logger.info(f"MT5 Terminal Path Selected: {terminal_path} (Target Login: {login or 'ACTIVE'})")
    if not os.path.exists(terminal_path):
        logger.warning(f"⚠️ MT5 executable not found at {terminal_path}. Falling back to default {default_terminal} only if same account.")
        if os.path.exists(default_terminal) and not os.getenv("BOT_MT5_TERMINAL_PATH"):
            terminal_path = default_terminal

    login_int = None
    if login:
        try:
            login_int = int(login)
        except ValueError:
            logger.error("MT5_LOGIN must be an integer account number.")
            sys.exit(1)

    _PINNED_MT5_CFG["path"] = terminal_path
    _PINNED_MT5_CFG["login"] = login_int
    _PINNED_MT5_CFG["password"] = password
    _PINNED_MT5_CFG["server"] = server
    _install_mt5_initialize_pin()

    raw_init = _get_raw_mt5_initialize()
    is_portable = _is_portable_terminal_path(terminal_path)
    if login_int and password and server:
        logger.info(f"Attempting programmatic login to Server: {server} Account: {login_int} (portable={is_portable})...")
        if not _call_mt5_init(raw_init, terminal_path, login=login_int, password=password, server=server, timeout=60000):
            logger.error(f"MT5 initialization and login failed for {login_int}. Error code: {mt5.last_error()}")
            sys.exit(1)
        logger.info(f"Programmatic login successful for MT5 #{login_int}!")
    else:
        logger.info(f"Initializing MT5 using running terminal instance at {terminal_path} (portable={is_portable})")
        if not _call_mt5_init(raw_init, terminal_path, timeout=60000):
            logger.error(f"MT5 initialization failed. Error code: {mt5.last_error()}")
            sys.exit(1)

    acc_info = mt5.account_info()
    if acc_info is None:
        logger.error("Failed to retrieve account info. Ensure MT5 terminal is open and logged in.")
        sys.exit(1)

    if login_int is not None and int(acc_info.login) != login_int and not password:
        logger.info(
            f"Terminal {terminal_path} currently holds #{acc_info.login}; attempting cached-profile switch to #{login_int} ({server or 'default'})..."
        )
        switched_ok = bool(mt5.login(login=login_int, server=server)) if server else bool(mt5.login(login=login_int))
        if not switched_ok and server:
            switched_ok = bool(mt5.login(login=login_int))
        if switched_ok:
            acc_info = mt5.account_info() or acc_info

    if login_int is not None and int(acc_info.login) != login_int:
        logger.error(
            f"❌ [TERMINAL ISOLATION MISMATCH] Worker requested MT5 #{login_int}, "
            f"but terminal {terminal_path} is logged into #{acc_info.login}! "
            f"Use a separate portable MT5 folder (e.g. C:\\MT5_25K_Guardian\\terminal64.exe) for simultaneous dual accounts."
        )
        sys.exit(1)

    logger.info("Successfully connected to MetaTrader 5 Terminal!")
    logger.info(f"Login: {acc_info.login} | Server: {acc_info.server} | Balance: ${acc_info.balance:.2f} | Equity: ${acc_info.equity:.2f}")
    return acc_info

_SUBSCRIBED_SYMBOLS = set()

def check_and_subscribe_symbol(symbol, expected_symbol=None):
    """Ensures that the symbol is valid, offered by the broker, visible in Market Watch, and subscribed."""
    global _SUBSCRIBED_SYMBOLS
    canonical = (expected_symbol or symbol or "").strip()
    cache_key = (canonical.upper(), (symbol or "").strip().upper())
    if cache_key in _SUBSCRIBED_SYMBOLS:
        return True

    resolved = resolve_broker_symbol(canonical or symbol)
    target_sym = resolved
    info_r = mt5.symbol_info(target_sym)
    if info_r is None and target_sym != symbol:
        info_r = mt5.symbol_info(symbol)
        if info_r is not None:
            target_sym = symbol

    if info_r is None or not _is_valid_broker_symbol(canonical or symbol, info_r, target_sym):
        logger.info(f"Symbol {canonical or symbol} (resolved={target_sym}) is not a valid offered instrument on this broker account. Skipping scan.")
        return False

    if getattr(info_r, "trade_mode", 4) == getattr(mt5, "SYMBOL_TRADE_MODE_DISABLED", 0):
        logger.info(f"Symbol {target_sym} is trade-disabled (trade_mode=0) on this broker account. Skipping scan.")
        return False

    selected = mt5.symbol_select(target_sym, True)
    if not selected and target_sym != symbol:
        selected = mt5.symbol_select(symbol, True)
        if selected:
            target_sym = symbol

    if not selected:
        logger.info(f"Symbol {canonical or symbol} (or broker alias) is not offered by your broker account. Skipping scan for this symbol.")
        return False

    # Re-verify minimum price sanity after Market Watch selection guarantees live tick/rates access
    if not _passes_price_sanity(canonical or symbol, info_r, target_sym):
        _RESOLVED_CACHE.pop(canonical.upper(), None)
        _RESOLVED_CACHE.pop((target_sym or "").upper(), None)
        return False

    # Subscribe to L2 depth of market book
    book_sub = mt5.market_book_add(target_sym)
    _SUBSCRIBED_SYMBOLS.add(cache_key)
    _SUBSCRIBED_SYMBOLS.add((target_sym.upper(), target_sym.upper()))
    if book_sub:
        logger.info(f"Subscribed to Order Book updates for {target_sym}")
    else:
        logger.info(f"Market Watch active for {target_sym} (Level-1 Bid/Ask ticks active; L2 DOM depth not required).")

    return True



def get_rates_df(symbol, timeframe, count=200):
    """Fetches historical price candles and returns them as a pandas DataFrame."""
    resolved = resolve_broker_symbol(symbol)
    
    # Ensure symbol is selected in MT5 Market Watch
    try:
        mt5.symbol_select(resolved, True)
        if resolved != symbol:
            mt5.symbol_select(symbol, True)
    except Exception:
        pass

    rates = None
    for attempt in range(5):
        rates = mt5.copy_rates_from_pos(resolved, timeframe, 0, count)
        if rates is not None and len(rates) > 0:
            break
        if resolved != symbol:
            rates = mt5.copy_rates_from_pos(symbol, timeframe, 0, count)
            if rates is not None and len(rates) > 0:
                resolved = symbol
                break
        
        # Poke tick data to trigger MT5 history stream download from broker
        if attempt == 0:
            try:
                mt5.symbol_info_tick(resolved)
            except Exception:
                pass

        time.sleep(0.2 * (attempt + 1))

    # Fast targeted fallback without dumping full symbol database (only validated aliases)
    if rates is None or len(rates) == 0:
        try:
            sym_upper = symbol.strip().upper()
            alias_terms = SYMBOL_ALIASES.get(sym_upper, [sym_upper])
            for term in alias_terms:
                group_syms = mt5.symbols_get(group=f"*{term}*")
                if not group_syms:
                    continue
                for s_info in group_syms:
                    if getattr(s_info, "trade_mode", 4) == getattr(mt5, "SYMBOL_TRADE_MODE_DISABLED", 0):
                        continue
                    s_name = s_info.name
                    if not _is_valid_broker_symbol(sym_upper, s_info, s_name):
                        continue
                    mt5.symbol_select(s_name, True)
                    r_try = mt5.copy_rates_from_pos(s_name, timeframe, 0, count)
                    if r_try is not None and len(r_try) > 0 and _passes_price_sanity(sym_upper, s_info, s_name, rates_sample=r_try):
                        rates = r_try
                        logger.info(f"Resolved alternative tradeable symbol {s_name} for {symbol} candles.")
                        _RESOLVED_CACHE[sym_upper] = s_name
                        break
                if rates is not None and len(rates) > 0:
                    break
        except Exception:
            pass

    if rates is None or len(rates) == 0:
        err = mt5.last_error()
        logger.warning(f"Broker does not offer candles for {symbol} (resolved: {resolved}, MT5 error: {err}). Tip: Open {resolved} chart in MT5 to force history sync.")
        return None
        
    df = pd.DataFrame(rates)
    try:
        from execution_bot import _detect_mt5_broker_offset_sec
        offset_sec = int(_detect_mt5_broker_offset_sec(resolved))
    except Exception:
        offset_sec = 0
    df['time'] = pd.to_datetime(pd.to_numeric(df['time'], errors='coerce') - offset_sec, unit='s')
    return df

def get_live_ticks(symbol):
    """Fetches the latest tick (bid, ask, time) for a symbol."""
    tick = mt5.symbol_info_tick(symbol)
    if tick is None:
        logger.warning(f"Failed to get live tick for {symbol}")
        return None
    return tick

def get_market_book(symbol):
    """
    Fetches the Level-2 order book depth from MT5.
    Returns: (bids, asks) where each is a list of (price, volume) tuples.
    """
    book = mt5.market_book_get(symbol)
    if book is None:
        # If market depth is unavailable, return empty lists
        return [], []
        
    bids = []
    asks = []
    
    for level in book:
        price = level.price
        # volume_real is available in newer MT5 versions, fallback to volume
        volume = level.volume_real if hasattr(level, 'volume_real') else level.volume
        
        # level.type values:
        # mt5.BOOK_TYPE_BUY: Bid (Buy Order)
        # mt5.BOOK_TYPE_SELL: Ask (Sell Order)
        if level.type == mt5.BOOK_TYPE_BUY:
            bids.append((price, volume))
        elif level.type == mt5.BOOK_TYPE_SELL:
            asks.append((price, volume))
            
    # Sort bids descending (highest buy price first) and asks ascending (lowest sell price first)
    bids.sort(key=lambda x: x[0], reverse=True)
    asks.sort(key=lambda x: x[0])
    
    return bids, asks

def shutdown_mt5(symbol=None):
    """Cleans up subscriptions and shuts down MT5 connection."""
    with mt5_lifecycle_pause():
        if symbol:
            try:
                mt5.market_book_release(symbol)
            except Exception:
                pass
        mt5.shutdown()
    logger.info("MT5 connection closed.")

SYMBOL_ALIASES = {
    "NAS100": ["NAS100", "USTEC", "US100", "NQ100", "NDX100", "NASDAQ", "USA100", "TECH100", "NDX"],
    "US30": ["US30", "DJ30", "WS30", "USIND30", "DOW30", "USA30", "WALLST30", "DJI"],
    "US500": ["US500", "SPX500", "SP500", "USA500"],
    "GER40": ["GER40", "DAX40", "DE40", "GER30", "DAX30", "DE30", "DAX"],
    "GER30": ["GER30", "GER40", "DAX30", "DAX40", "DE30", "DE40", "DAX"],
    "UK100": ["UK100", "FTSE100", "GB100"],
    "XAUUSD": ["XAUUSD", "GOLD"],
    "XAGUSD": ["XAGUSD", "SILVER"],
}

_MIN_ASSET_PRICES = {
    "US30": 15000.0,
    "NAS100": 8000.0,
    "US500": 2500.0,
    "GER40": 8000.0,
    "GER30": 8000.0,
    "UK100": 4000.0,
    "XAUUSD": 1000.0,
    "XAGUSD": 10.0,
}

_NON_CFD_PATH_KEYWORDS = (
    "stock", "equit", "etf", "bond", "treasury", "share", "fund", "crypto", "coin"
)

_RESOLVED_CACHE = {}
COMMON_SUFFIXES = ["", ".m", ".pro", ".raw", ".cash", "+", "c", ".a", ".ecn", ".i", "m", "_i", "-", ".s"]

def _extract_canonical_tokens(cand_sym: str):
    """Extracts normalized token variants for strict boundary-safe broker alias matching."""
    raw = (cand_sym or "").strip()
    if not raw:
        return set()
    # Strip leading broker markers (#, ., $, [)
    clean_raw = re.sub(r'^[^A-Za-z0-9]+', '', raw)
    # Split on separator punctuation to isolate core symbol (e.g. "US30.cash" -> "US30", "USTEC_i" -> "USTEC")
    head_raw = re.split(r'[._\-\+\s\[\]]+', clean_raw)[0] if clean_raw else ""
    head_u = head_raw.upper()
    tokens = set()
    if head_u:
        tokens.add(head_u)
    # Allow lowercase single-letter micro/ecn broker suffixes like US30m, XAUUSDc, NAS100r
    if len(head_raw) > 3 and head_raw[-1] in ("m", "c", "r", "i", "e", "p", "f", "s"):
        tokens.add(head_raw[:-1].upper())
    # Allow explicit two/three-letter known suffixes glued without dot (e.g., US30PRO, USTECRAW)
    for glued in ("PRO", "RAW", "ECN", "CASH", "STD", "MICRO", "MINI", "CFD"):
        if head_u.endswith(glued) and len(head_u) > len(glued) + 2:
            tokens.add(head_u[:-len(glued)])
    return tokens

def _is_valid_broker_symbol(requested_sym: str, info_obj, cand_sym: str) -> bool:
    """
    Validates that a candidate MT5 symbol matches the requested canonical instrument without
    false substring/ETF/stock matches (e.g. rejects BNDX bond ETF for NAS100/NDX or $22 stock for US30).
    """
    if not cand_sym:
        return False
    sym_upper = (requested_sym or "").strip().upper()
    candidates = set(SYMBOL_ALIASES.get(sym_upper, [sym_upper]))
    cand_tokens = _extract_canonical_tokens(cand_sym)
    if not (cand_tokens & candidates):
        return False

    if info_obj is not None and sym_upper in _MIN_ASSET_PRICES:
        sym_path = (getattr(info_obj, "path", "") or "").lower()
        if sym_path and any(kw in sym_path for kw in _NON_CFD_PATH_KEYWORDS):
            logger.warning(f"🛑 [SYMBOL GUARD] Rejected non-CFD symbol {cand_sym} (path='{sym_path}') for {sym_upper}")
            return False

    return True

def _passes_price_sanity(requested_sym: str, info_obj, cand_sym: str, rates_sample=None) -> bool:
    """Rejects candidate symbols whose live tick / M5 bar price falls below index/metal sanity bounds."""
    sym_upper = (requested_sym or "").strip().upper()
    min_price = _MIN_ASSET_PRICES.get(sym_upper, 0.0)
    if min_price <= 0.0:
        return True

    price_chk = 0.0
    try:
        tick = mt5.symbol_info_tick(cand_sym)
        if tick is not None:
            price_chk = float(getattr(tick, "bid", 0.0) or getattr(tick, "last", 0.0) or getattr(tick, "ask", 0.0) or 0.0)
    except Exception:
        tick = None

    if price_chk <= 0.0 and info_obj is not None:
        try:
            price_chk = float(getattr(info_obj, "bid", 0.0) or getattr(info_obj, "last", 0.0) or 0.0)
        except Exception:
            price_chk = 0.0

    if price_chk <= 0.0 and rates_sample is not None and len(rates_sample) > 0:
        try:
            last_bar = rates_sample[-1]
            price_chk = float(last_bar["close"] if isinstance(last_bar, dict) or hasattr(last_bar, "dtype") else getattr(last_bar, "close", 0.0))
        except Exception:
            price_chk = 0.0

    if price_chk <= 0.0 and hasattr(mt5, "copy_rates_from_pos"):
        try:
            r1 = mt5.copy_rates_from_pos(cand_sym, mt5.TIMEFRAME_M5, 0, 1)
            if r1 is not None and len(r1) > 0:
                last_bar = r1[-1]
                price_chk = float(last_bar["close"] if isinstance(last_bar, dict) or hasattr(last_bar, "dtype") else getattr(last_bar, "close", 0.0))
        except Exception:
            pass

    if price_chk > 0.0 and price_chk < min_price:
        logger.warning(f"🛑 [SYMBOL SANITY REJECT] {cand_sym} price {price_chk:.2f} < min {min_price:.2f} for {sym_upper}; refusing stock/ETF mis-mapping.")
        return False

    return True

def resolve_broker_symbol(symbol):
    """Resolves broker-specific symbol names (e.g. XAUUSD -> XAUUSD.m, NAS100 -> USTEC) with strict boundary + price sanity checks."""
    global _RESOLVED_CACHE
    if not symbol:
        return symbol
    
    sym_upper = symbol.strip().upper()
    if sym_upper in _RESOLVED_CACHE:
        cached = _RESOLVED_CACHE[sym_upper]
        info_cached = mt5.symbol_info(cached)
        if info_cached is not None and _is_valid_broker_symbol(sym_upper, info_cached, cached) and _passes_price_sanity(sym_upper, info_cached, cached):
            return cached
        _RESOLVED_CACHE.pop(sym_upper, None)

    disabled_fallback = None
    try:
        def _is_tradeable(cand_sym):
            info_c = mt5.symbol_info(cand_sym)
            if info_c is None:
                return False, False
            if not _is_valid_broker_symbol(sym_upper, info_c, cand_sym):
                return False, False
            if getattr(info_c, "trade_mode", 4) == getattr(mt5, "SYMBOL_TRADE_MODE_DISABLED", 0):
                return True, False
            if sym_upper in _MIN_ASSET_PRICES and hasattr(mt5, "symbol_select"):
                try:
                    mt5.symbol_select(cand_sym, True)
                except Exception:
                    pass
            if not _passes_price_sanity(sym_upper, info_c, cand_sym):
                return False, False
            return True, True

        # 1. Direct match on exact symbol (only cache immediately if tradeable)
        exists_s, ok_s = _is_tradeable(symbol)
        if exists_s:
            if ok_s:
                _RESOLVED_CACHE[sym_upper] = symbol
                return symbol
            disabled_fallback = disabled_fallback or symbol

        # 2. Direct match on uppercase
        if sym_upper != symbol:
            exists_u, ok_u = _is_tradeable(sym_upper)
            if exists_u:
                if ok_u:
                    _RESOLVED_CACHE[sym_upper] = sym_upper
                    return sym_upper
                disabled_fallback = disabled_fallback or sym_upper

        # 3. Check aliases with common broker suffixes (takes < 0.005s total)
        candidates = SYMBOL_ALIASES.get(sym_upper, [sym_upper])
        for alias in candidates:
            for sfx in COMMON_SUFFIXES:
                cand = f"{alias}{sfx}"
                exists_c, ok_c = _is_tradeable(cand)
                if exists_c:
                    if ok_c:
                        _RESOLVED_CACHE[sym_upper] = cand
                        return cand
                    disabled_fallback = disabled_fallback or cand

        # 4. Targeted group search across explicit aliases ONLY (strict boundary match prevents BNDX / stock matches)
        for term in candidates:
            group_syms = mt5.symbols_get(group=f"*{term}*")
            if not group_syms:
                continue
            for s in group_syms:
                if getattr(s, "trade_mode", 4) != getattr(mt5, "SYMBOL_TRADE_MODE_DISABLED", 0):
                    if not _is_valid_broker_symbol(sym_upper, s, s.name):
                        continue
                    try:
                        if hasattr(mt5, "symbol_select"):
                            mt5.symbol_select(s.name, True)
                    except Exception:
                        pass
                    if not _passes_price_sanity(sym_upper, s, s.name):
                        continue
                    _RESOLVED_CACHE[sym_upper] = s.name
                    return s.name
    except Exception as e:
        logger.debug(f"Symbol resolution exception for {symbol}: {e}")

    return disabled_fallback or symbol
