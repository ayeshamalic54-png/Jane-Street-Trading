import psycopg2
from psycopg2 import extras
import datetime
import json
import logging
import os

logger = logging.getLogger("SMC_Forex_Bot")

PKT_TZ = datetime.timezone(datetime.timedelta(hours=5), name="PKT")


def normalize_asset_symbol_key(symbol: str) -> str:
    """Normalizes broker symbols/pairs across suffixes and aliases to a canonical Leg-A instrument key."""
    raw = str(symbol or "").strip().upper()
    if "/" in raw:
        raw = raw.split("/", 1)[0].strip()
    s = raw.split(".")[0].rstrip("+")
    for canon, aliases in (
        ("US30", ("US30", "DJ30", "WS30", "DOW", "USIND30", "USA30", "WALLST30", "DJI")),
        ("NAS100", ("NAS100", "USTEC", "US100", "NDX", "NQ100", "NASDAQ", "USA100", "TECH100")),
        ("US500", ("US500", "SPX", "SP500")),
        ("GER40", ("GER40", "GER30", "DAX", "DAX40", "DE40", "DE30")),
        ("XAUUSD", ("XAUUSD", "GOLD")),
        ("XAGUSD", ("XAGUSD", "SILVER")),
    ):
        if any(a in s for a in aliases):
            return canon
    if len(s) > 6 and s[:6].isalpha() and s[6:].isalpha():
        return s[:6]
    return s


def parse_enabled_symbols_filter(raw_val):
    """
    Parses bot_state.enabled_symbols (TEXT JSON array or CSV) into a normalized set[str],
    or returns None when unset/empty-string so all symbols in enabled categories run by default.
    """
    if raw_val is None:
        return None
    if isinstance(raw_val, (list, tuple, set)):
        items = list(raw_val)
    else:
        txt = str(raw_val).strip()
        if not txt:
            return None
        try:
            loaded = json.loads(txt)
            if loaded is None:
                return None
            if isinstance(loaded, (list, tuple, set)):
                items = list(loaded)
            else:
                items = [str(loaded)]
        except Exception:
            items = [part.strip() for part in txt.split(",") if part.strip()]
    out = set()
    for item in items:
        norm = normalize_asset_symbol_key(item)
        if norm and norm not in ("XAGUSD", "US500"):
            out.add(norm)
    return out

_ACTIVE_BOT_LOGIN = None
_ACTIVE_ACCOUNT_LABEL = None
_ACCOUNT_BRAND_CACHE = {}


def set_active_bot_context(login_id, label=None):
    """Binds current worker process strictly to one MT5 login so all DB operations isolate cleanly."""
    global _ACTIVE_BOT_LOGIN, _ACTIVE_ACCOUNT_LABEL
    pinned_env = os.getenv("BOT_MT5_LOGIN", "").strip()
    if pinned_env:
        try:
            pinned_int = int(pinned_env)
            req_int = int(login_id) if login_id else None
            if req_int is not None and req_int != pinned_int:
                logger.error(
                    f"🛑 [WORKER CONTEXT DRIFT BLOCKED] Pinned worker #{pinned_int} "
                    f"refused context switch to #{req_int}!"
                )
                _ACTIVE_BOT_LOGIN = pinned_int
                return
        except Exception:
            pass
    try:
        _ACTIVE_BOT_LOGIN = int(login_id) if login_id else None
    except Exception:
        _ACTIVE_BOT_LOGIN = None
    if label:
        _ACTIVE_ACCOUNT_LABEL = str(label).strip()


def resolve_active_login(login_id=None):
    """Resolves MT5 login in priority: explicit arg -> worker context -> ENV -> live MT5 -> 0."""
    if login_id is not None:
        try:
            v = int(login_id)
            if v > 0:
                return v
        except Exception:
            pass
    if _ACTIVE_BOT_LOGIN:
        return int(_ACTIVE_BOT_LOGIN)
    env_login = os.getenv("BOT_MT5_LOGIN", "").strip()
    if env_login:
        try:
            return int(env_login)
        except Exception:
            pass
    try:
        import MetaTrader5 as mt5
        acc = mt5.account_info()
        if acc and getattr(acc, "login", 0):
            return int(acc.login)
    except Exception:
        pass
    return 0


def get_account_branding(login_id=None):
    """Returns (login_val, short_label, capital_usd, discord_banner) without exposing secrets."""
    import time as _t
    login_val = resolve_active_login(login_id)
    now_m = _t.monotonic()
    cached = _ACCOUNT_BRAND_CACHE.get(login_val)
    if cached and (now_m - cached["ts"]) < 30.0:
        return cached["val"]

    label = _ACTIVE_ACCOUNT_LABEL or ""
    capital = 0.0
    if login_val > 0:
        conn = None
        try:
            conn = get_connection()
            cur = conn.cursor()
            cur.execute(
                """
                SELECT COALESCE(NULLIF(ma.account_label, ''), NULLIF(bs.account_label, ''), NULLIF(ma.account_name, '')),
                       COALESCE(NULLIF(ma.capital_usd, 0), NULLIF(bs.initial_balance, 0), NULLIF(ma.balance, 0), 10000.0)
                FROM mt5_accounts ma
                FULL OUTER JOIN bot_state bs ON bs.mt5_login = ma.login
                WHERE ma.login = %s OR bs.mt5_login = %s
                LIMIT 1
                """,
                (login_val, login_val),
            )
            row = cur.fetchone()
            cur.close()
            if row:
                if row[0]:
                    label = str(row[0]).strip()
                if row[1]:
                    capital = float(row[1])
        except Exception:
            pass
        finally:
            if conn:
                conn.close()

    if not label:
        if login_val == 530316:
            label = "BG-10K CORE"
        elif login_val == 649570:
            label = "BG-25K TITAN"
        elif login_val == 5059973150:
            label = "DEMO-25K TITAN"
        elif login_val == 5055596269:
            label = "DEMO-10K CORE"
        elif login_val == 5056986261:
            label = "DEMO-10K ALT"
        elif login_val > 0:
            label = f"MT5 #{login_val}"
        else:
            label = "SMC QUANT"

    if capital <= 0:
        capital = 25000.0 if ("25K" in label.upper() or login_val in (649570, 5059973150)) else 10000.0

    cap_k = f"${capital/1000.0:.0f}K" if capital >= 1000 and abs(capital % 1000) < 1 else f"${capital:,.0f}"
    icon = "💎" if capital >= 20000 else "🔷"
    banner = f"{icon} **[ {label} | #{login_val} | {cap_k} ]**" if login_val > 0 else f"{icon} **[ {label} ]**"
    val = (login_val, label, capital, banner)
    _ACCOUNT_BRAND_CACHE[login_val] = {"ts": now_m, "val": val}
    return val


def get_discord_webhook_url(login_id=None):
    """Supports optional per-login webhook DISCORD_WEBHOOK_URL_<login>, defaulting to DISCORD_WEBHOOK_URL."""
    login_val = resolve_active_login(login_id)
    if login_val > 0:
        per_acct = os.getenv(f"DISCORD_WEBHOOK_URL_{login_val}", "").strip()
        if per_acct:
            return per_acct
    return os.getenv("DISCORD_WEBHOOK_URL", "").strip()

def utc_now_naive():
    """Returns current UTC time as a naive datetime (matching Postgres CURRENT_TIMESTAMP)."""
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)

def to_utc_naive(dt):
    """Normalizes a datetime (naive assumed UTC, or tz-aware converted to UTC) into naive UTC."""
    if not isinstance(dt, datetime.datetime):
        return utc_now_naive()
    if dt.tzinfo is not None:
        return dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return dt

def format_pkt_time(dt=None, fmt="%A, %d/%m/%Y, %I:%M:%S %p"):
    """Formats a UTC datetime (or current UTC time if None) in Pakistani Standard Time (UTC+5)."""
    if dt is None:
        dt = utc_now_naive()
    if not isinstance(dt, datetime.datetime):
        return str(dt)
    dt_utc = dt.replace(tzinfo=datetime.timezone.utc) if dt.tzinfo is None else dt.astimezone(datetime.timezone.utc)
    return f"{dt_utc.astimezone(PKT_TZ).strftime(fmt)} PKT"

def load_env():
    paths_to_check = [
        os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"),
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"),
        os.path.join(os.getcwd(), ".env"),
        r"C:\Jane-Street-Trading\.env"
    ]
    for env_path in paths_to_check:
        if os.path.exists(env_path):
            try:
                with open(env_path, "r", encoding="utf-8", errors="ignore") as f:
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
            except Exception:
                pass

load_env()
DB_URL = os.getenv("DATABASE_URL", "")
if not DB_URL:
    DB_URL = "postgresql://neondb_owner:npg_fh3GJr2iTRCW@ep-bitter-mode-aoi5d1e5-pooler.c-2.ap-southeast-1.aws.neon.tech/neondb?sslmode=require&channel_binding=require"
    os.environ["DATABASE_URL"] = DB_URL

def get_connection():
    """Returns a new connection to the Neon database with retries to handle transient errors."""
    import time
    last_err = None
    for attempt in range(5):
        try:
            conn = psycopg2.connect(DB_URL, connect_timeout=10)
            # Set statement timeout of 30 seconds to prevent hanging queries while accommodating concurrent writes
            with conn.cursor() as cur:
                cur.execute("SET statement_timeout = 30000;")
            return conn
        except Exception as e:
            last_err = e
            print(f"Database connection attempt {attempt+1} failed: {e}. Retrying in 2 seconds...")
            time.sleep(2)
    raise last_err

def execute_with_deadlock_retry(fn, max_attempts=3, backoff_sec=0.5):
    """Executes a function that writes to DB with automatic retries on PostgreSQL deadlock or lock timeout."""
    import time
    for attempt in range(max_attempts):
        try:
            return fn()
        except Exception as e:
            err_msg = str(e).lower()
            if any(k in err_msg for k in ["deadlock", "canceling statement", "lock timeout", "statement timeout"]):
                if attempt < max_attempts - 1:
                    time.sleep(backoff_sec * (attempt + 1))
                    continue
            raise e

def initialize_database():
    """Creates all tables if they do not exist."""
    commands = [
        """
        CREATE TABLE IF NOT EXISTS daily_metrics (
            trading_date DATE NOT NULL,
            mt5_login BIGINT DEFAULT 0,
            start_equity NUMERIC(15, 2) NOT NULL,
            current_equity NUMERIC(15, 2) NOT NULL,
            max_drawdown_percent NUMERIC(5, 2) DEFAULT 0.00,
            trades_today INTEGER DEFAULT 0,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT daily_metrics_unique_date_login UNIQUE (trading_date, mt5_login)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS trades (
            ticket BIGINT PRIMARY KEY,
            symbol VARCHAR(50) NOT NULL,
            order_type VARCHAR(10) NOT NULL,
            lots NUMERIC(10, 2) NOT NULL,
            entry_price NUMERIC(15, 5) NOT NULL,
            close_price NUMERIC(15, 5),
            profit NUMERIC(15, 2),
            entry_time TIMESTAMP NOT NULL,
            close_time TIMESTAMP,
            status VARCHAR(20) DEFAULT 'OPEN',
            comment VARCHAR(100),
            signal_id INTEGER REFERENCES signals(id)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS signals (
            id SERIAL PRIMARY KEY,
            timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            symbol_a VARCHAR(50) NOT NULL,
            symbol_b VARCHAR(50) NOT NULL,
            price_a NUMERIC(15, 5) NOT NULL,
            price_b NUMERIC(15, 5) NOT NULL,
            beta NUMERIC(15, 5) NOT NULL,
            alpha NUMERIC(15, 5) NOT NULL,
            z_score NUMERIC(10, 4) NOT NULL,
            obi NUMERIC(10, 4) NOT NULL,
            action VARCHAR(20) NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS bot_state (
            id SERIAL PRIMARY KEY,
            active_pair VARCHAR(50) NOT NULL DEFAULT 'EURUSD/GBPUSD',
            system_status VARCHAR(150) NOT NULL DEFAULT 'BOT OFFLINE',
            equity NUMERIC(15, 2) DEFAULT 0,
            drawdown_percent NUMERIC(5, 2) DEFAULT 0,
            floating_profit NUMERIC(15, 2) DEFAULT 0,
            z_score NUMERIC(10, 4) DEFAULT 0,
            hedge_ratio NUMERIC(10, 4) DEFAULT 0,
            obi_a NUMERIC(10, 4) DEFAULT 0,
            obi_b NUMERIC(10, 4) DEFAULT 0,
            trades_today INTEGER DEFAULT 0,
            sl_pips NUMERIC(6, 1) DEFAULT 10,
            smc_enabled BOOLEAN DEFAULT TRUE,
            auto_execute BOOLEAN DEFAULT TRUE,
            crypto_enabled BOOLEAN DEFAULT TRUE,
            metals_enabled BOOLEAN DEFAULT TRUE,
            forex_enabled BOOLEAN DEFAULT TRUE,
            indices_enabled BOOLEAN DEFAULT TRUE,
            stocks_enabled BOOLEAN DEFAULT TRUE,
            risk_limits_enabled BOOLEAN DEFAULT TRUE,
            halt_drawdown_limit NUMERIC(5, 2) DEFAULT 0.83,
            max_drawdown_limit NUMERIC(5, 2) DEFAULT 3.30,
            last_heartbeat TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS halt_drawdown_limit NUMERIC(5, 2) DEFAULT 0.83;

        """,
        """
        ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS max_drawdown_limit NUMERIC(5, 2) DEFAULT 3.30;
        """,
        """
        ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS is_bot_running BOOLEAN DEFAULT TRUE;
        ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS target_login BIGINT DEFAULT NULL;
        ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS session_guard_enabled BOOLEAN DEFAULT TRUE;
        ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS session_start_hour DOUBLE PRECISION DEFAULT 12.0;
        ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS session_end_hour DOUBLE PRECISION DEFAULT 16.0;
        ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS session2_enabled BOOLEAN DEFAULT TRUE;
        ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS session2_start_hour DOUBLE PRECISION DEFAULT 18.0;
        ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS session2_end_hour DOUBLE PRECISION DEFAULT 22.0;
        ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS metrics_reset_at TIMESTAMP DEFAULT NULL;
        ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS enabled_symbols TEXT DEFAULT NULL;
        ALTER TABLE trades ADD COLUMN IF NOT EXISTS mt5_login BIGINT DEFAULT NULL;
        ALTER TABLE signals ADD COLUMN IF NOT EXISTS entry_price NUMERIC(15, 5) DEFAULT NULL;
        ALTER TABLE signals ADD COLUMN IF NOT EXISTS sl NUMERIC(15, 5) DEFAULT NULL;
        ALTER TABLE signals ADD COLUMN IF NOT EXISTS tp1 NUMERIC(15, 5) DEFAULT NULL;
        ALTER TABLE signals ADD COLUMN IF NOT EXISTS tp NUMERIC(15, 5) DEFAULT NULL;
        ALTER TABLE signals ADD COLUMN IF NOT EXISTS signal_lots NUMERIC(10, 2) DEFAULT NULL;
        ALTER TABLE signals ADD COLUMN IF NOT EXISTS execution_mode VARCHAR(20) DEFAULT NULL;
        ALTER TABLE signals ADD COLUMN IF NOT EXISTS signal_status VARCHAR(20) DEFAULT NULL;
        ALTER TABLE signals ADD COLUMN IF NOT EXISTS close_price NUMERIC(15, 5) DEFAULT NULL;
        ALTER TABLE signals ADD COLUMN IF NOT EXISTS simulated_profit NUMERIC(15, 2) DEFAULT NULL;
        ALTER TABLE signals ADD COLUMN IF NOT EXISTS closed_at TIMESTAMP DEFAULT NULL;
        ALTER TABLE signals ADD COLUMN IF NOT EXISTS tp1_hit BOOLEAN DEFAULT FALSE;
        ALTER TABLE signals ADD COLUMN IF NOT EXISTS tp1_profit NUMERIC(15, 2) DEFAULT NULL;
        ALTER TABLE signals ADD COLUMN IF NOT EXISTS tp1_hit_at TIMESTAMP DEFAULT NULL;
        ALTER TABLE signals ADD COLUMN IF NOT EXISTS exit_reason VARCHAR(160) DEFAULT NULL;

        CREATE TABLE IF NOT EXISTS mt5_accounts (
            id SERIAL PRIMARY KEY,
            login BIGINT NOT NULL UNIQUE,
            server VARCHAR(255) NOT NULL,
            password VARCHAR(255),
            account_name VARCHAR(255) DEFAULT 'MT5 Account',
            account_type VARCHAR(50) DEFAULT 'DEMO',
            is_active BOOLEAN DEFAULT FALSE,
            balance NUMERIC(15, 2) DEFAULT 0,
            equity NUMERIC(15, 2) DEFAULT 0,
            currency VARCHAR(10) DEFAULT 'USD',
            company VARCHAR(255),
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """,
        """
        CREATE TABLE IF NOT EXISTS fvg_zones (
            id SERIAL PRIMARY KEY,
            symbol VARCHAR(50) NOT NULL,
            zone_type VARCHAR(30) NOT NULL,
            low_price NUMERIC(15, 5) NOT NULL,
            high_price NUMERIC(15, 5) NOT NULL,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS scanned_assets (
            symbol_pair VARCHAR(100) PRIMARY KEY,
            price_a NUMERIC(15, 5),
            price_b NUMERIC(15, 5),
            win_rate NUMERIC(5, 2),
            z_score NUMERIC(10, 4),
            action VARCHAR(20),
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS account_states (
            mt5_login BIGINT PRIMARY KEY,
            initial_balance NUMERIC(15, 2) NOT NULL,
            max_equity_peak NUMERIC(15, 2) NOT NULL,
            overall_drawdown NUMERIC(5, 2) DEFAULT 0.00,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS smc_telemetry (
            symbol_pair VARCHAR(100) PRIMARY KEY,
            m15_bias VARCHAR(20),
            sweep_status VARCHAR(100),
            sweep_price NUMERIC(15, 5),
            choch_status VARCHAR(100),
            choch_price NUMERIC(15, 5),
            fvg_status VARCHAR(100),
            fvg_bounds_json TEXT,
            rejection_status VARCHAR(100),
            action VARCHAR(20),
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    ]

    conn = None
    try:
        conn = get_connection()
        cur = conn.cursor()
        for cmd in commands:
            cur.execute(cmd)
        conn.commit()

        # Add risk_limits_enabled column to bot_state if it doesn't exist yet
        cur.execute("""
            SELECT 1 FROM information_schema.columns 
            WHERE table_name='bot_state' AND column_name='risk_limits_enabled'
        """)
        if not cur.fetchone():
            cur.execute("ALTER TABLE bot_state ADD COLUMN risk_limits_enabled BOOLEAN DEFAULT TRUE")
            conn.commit()
            print("Added risk_limits_enabled column to bot_state table.")

        # Add 9-condition telemetry columns to smc_telemetry table if they don't exist
        for col in ['retest_status', 's6_status', 's7_status', 's8_status', 's9_status']:
            try:
                cur.execute(f"""
                    SELECT 1 FROM information_schema.columns 
                    WHERE table_name='smc_telemetry' AND column_name='{col}'
                """)
                if not cur.fetchone():
                    cur.execute(f"ALTER TABLE smc_telemetry ADD COLUMN {col} VARCHAR(150)")
                    conn.commit()
            except Exception:
                pass

        # Add signal_id column to trades if it doesn't exist yet
        cur.execute("""
            SELECT 1 FROM information_schema.columns 
            WHERE table_name='trades' AND column_name='signal_id'
        """)
        if not cur.fetchone():
            cur.execute("ALTER TABLE trades ADD COLUMN signal_id INTEGER REFERENCES signals(id)")
            conn.commit()
            print("Added signal_id column to trades table.")

        # Add z_entry_threshold column to bot_state if it doesn't exist yet
        cur.execute("""
            SELECT 1 FROM information_schema.columns 
            WHERE table_name='bot_state' AND column_name='z_entry_threshold'
        """)
        if not cur.fetchone():
            cur.execute("ALTER TABLE bot_state ADD COLUMN z_entry_threshold NUMERIC(4, 2) DEFAULT 2.00")
            conn.commit()
            print("Added z_entry_threshold column to bot_state table.")

        # Add tp_pips column to bot_state if it doesn't exist yet
        cur.execute("""
            SELECT 1 FROM information_schema.columns 
            WHERE table_name='bot_state' AND column_name='tp_pips'
        """)
        if not cur.fetchone():
            cur.execute("ALTER TABLE bot_state ADD COLUMN tp_pips NUMERIC(6, 1) DEFAULT 20.0")
            conn.commit()
            print("Added tp_pips column to bot_state table.")

        # Add default_lots column to bot_state if it doesn't exist yet
        cur.execute("""
            SELECT 1 FROM information_schema.columns 
            WHERE table_name='bot_state' AND column_name='default_lots'
        """)
        if not cur.fetchone():
            cur.execute("ALTER TABLE bot_state ADD COLUMN default_lots NUMERIC(5, 3) DEFAULT 0.01")
            conn.commit()
            print("Added default_lots column to bot_state table.")

        # Add admin_username column to bot_state if it doesn't exist yet
        cur.execute("""
            SELECT 1 FROM information_schema.columns 
            WHERE table_name='bot_state' AND column_name='admin_username'
        """)
        if not cur.fetchone():
            cur.execute("ALTER TABLE bot_state ADD COLUMN admin_username VARCHAR(50) DEFAULT 'wasee'")
            conn.commit()
            print("Added admin_username column to bot_state table.")

        # Add admin_password column to bot_state if it doesn't exist yet
        cur.execute("""
            SELECT 1 FROM information_schema.columns 
            WHERE table_name='bot_state' AND column_name='admin_password'
        """)
        if not cur.fetchone():
            cur.execute("ALTER TABLE bot_state ADD COLUMN admin_password VARCHAR(100) DEFAULT 'AWais1133@'")
            conn.commit()
            print("Added admin_password column to bot_state table.")

        # Add user_password column to bot_state if it doesn't exist yet
        cur.execute("""
            SELECT 1 FROM information_schema.columns 
            WHERE table_name='bot_state' AND column_name='user_password'
        """)
        if not cur.fetchone():
            cur.execute("ALTER TABLE bot_state ADD COLUMN user_password VARCHAR(100) DEFAULT 'user123'")
            conn.commit()
            print("Added user_password column to bot_state table.")

        # Add stocks_enabled column to bot_state if it doesn't exist yet
        cur.execute("""
            SELECT 1 FROM information_schema.columns 
            WHERE table_name='bot_state' AND column_name='stocks_enabled'
        """)
        if not cur.fetchone():
            cur.execute("ALTER TABLE bot_state ADD COLUMN stocks_enabled BOOLEAN DEFAULT TRUE")
            conn.commit()
            print("Added stocks_enabled column to bot_state table.")

        # Add atr_multiplier column to bot_state if it doesn't exist yet
        cur.execute("""
            SELECT 1 FROM information_schema.columns 
            WHERE table_name='bot_state' AND column_name='atr_multiplier'
        """)
        if not cur.fetchone():
            cur.execute("ALTER TABLE bot_state ADD COLUMN atr_multiplier NUMERIC(3, 1) DEFAULT 1.5")
            conn.commit()
            print("Added atr_multiplier column to bot_state table.")

        # Add halt_daily_drawdown_pct column to bot_state if it doesn't exist yet
        cur.execute("""
            SELECT 1 FROM information_schema.columns 
            WHERE table_name='bot_state' AND column_name='halt_daily_drawdown_pct'
        """)
        if not cur.fetchone():
            cur.execute("ALTER TABLE bot_state ADD COLUMN halt_daily_drawdown_pct NUMERIC(5, 2) DEFAULT 1.00")
            conn.commit()

        # Add max_daily_drawdown_pct column to bot_state if it doesn't exist yet
        cur.execute("""
            SELECT 1 FROM information_schema.columns 
            WHERE table_name='bot_state' AND column_name='max_daily_drawdown_pct'
        """)
        if not cur.fetchone():
            cur.execute("ALTER TABLE bot_state ADD COLUMN max_daily_drawdown_pct NUMERIC(5, 2) DEFAULT 3.00")
            conn.commit()

        # Multi-account schema isolation upgrades (non-destructive)
        cur.execute("""
            ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS account_label VARCHAR(100) DEFAULT 'BG-10K CORE';
            ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS m1_ltf_enabled BOOLEAN DEFAULT FALSE;
            ALTER TABLE mt5_accounts ADD COLUMN IF NOT EXISTS account_label VARCHAR(100);
            ALTER TABLE mt5_accounts ADD COLUMN IF NOT EXISTS capital_usd NUMERIC(15, 2) DEFAULT 10000.00;
            ALTER TABLE mt5_accounts ADD COLUMN IF NOT EXISTS terminal_path TEXT;
            ALTER TABLE signals ADD COLUMN IF NOT EXISTS mt5_login BIGINT DEFAULT NULL;
            ALTER TABLE signals ADD COLUMN IF NOT EXISTS account_label VARCHAR(100) DEFAULT NULL;
            ALTER TABLE fvg_zones ADD COLUMN IF NOT EXISTS mt5_login BIGINT DEFAULT 530316;
            ALTER TABLE trade_commands ADD COLUMN IF NOT EXISTS mt5_login BIGINT DEFAULT 530316;
            ALTER TABLE manual_commands ADD COLUMN IF NOT EXISTS mt5_login BIGINT DEFAULT 530316;
            ALTER TABLE scanned_assets ADD COLUMN IF NOT EXISTS mt5_login BIGINT DEFAULT 530316;
            ALTER TABLE smc_telemetry ADD COLUMN IF NOT EXISTS mt5_login BIGINT DEFAULT 530316;
        """)
        conn.commit()

        cur.execute("UPDATE bot_state SET mt5_login = 530316 WHERE id = 1 AND mt5_login IS NULL")
        cur.execute("UPDATE fvg_zones SET mt5_login = 530316 WHERE mt5_login IS NULL")
        cur.execute("UPDATE trade_commands SET mt5_login = 530316 WHERE mt5_login IS NULL")
        cur.execute("UPDATE manual_commands SET mt5_login = 530316 WHERE mt5_login IS NULL")
        cur.execute("UPDATE scanned_assets SET mt5_login = 530316 WHERE mt5_login IS NULL")
        cur.execute("UPDATE smc_telemetry SET mt5_login = 530316 WHERE mt5_login IS NULL")
        cur.execute("""
            UPDATE signals s
            SET mt5_login = t.mt5_login
            FROM trades t
            WHERE t.signal_id = s.id AND s.mt5_login IS NULL AND t.mt5_login IS NOT NULL
        """)
        cur.execute("UPDATE signals SET mt5_login = 530316, account_label = 'BG-10K CORE' WHERE mt5_login IS NULL AND id >= 1055")
        cur.execute("UPDATE signals SET account_label = 'BG-10K CORE' WHERE mt5_login = 530316 AND (account_label IS NULL OR account_label = '')")
        conn.commit()

        # Upgrade PKs on smc_telemetry and scanned_assets to compound (mt5_login, symbol_pair)
        for tbl_pk in ("smc_telemetry", "scanned_assets"):
            cur.execute(f"ALTER TABLE {tbl_pk} ALTER COLUMN mt5_login SET NOT NULL")
            cur.execute("""
                SELECT COUNT(*)
                FROM information_schema.key_column_usage
                WHERE table_schema = 'public' AND table_name = %s AND constraint_name = %s
            """, (tbl_pk, f"{tbl_pk}_pkey"))
            pk_cols = cur.fetchone()[0]
            if pk_cols == 1:
                cur.execute(f"ALTER TABLE {tbl_pk} DROP CONSTRAINT IF EXISTS {tbl_pk}_pkey")
                cur.execute(f"ALTER TABLE {tbl_pk} ADD CONSTRAINT {tbl_pk}_pkey PRIMARY KEY (mt5_login, symbol_pair)")
                conn.commit()

        cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS bot_state_mt5_login_uniq ON bot_state (mt5_login) WHERE mt5_login IS NOT NULL")
        cur.execute("CREATE INDEX IF NOT EXISTS signals_mt5_login_ts_idx ON signals (mt5_login, timestamp DESC)")
        cur.execute("CREATE INDEX IF NOT EXISTS trades_mt5_login_status_idx ON trades (mt5_login, status)")
        conn.commit()

        # Auto-migrate any legacy NDX100 active_pair in bot_state to US30/NAS100 and clean tables
        cur.execute("UPDATE bot_state SET active_pair = 'US30/NAS100' WHERE active_pair LIKE '%NDX100%'")
        cur.execute("UPDATE bot_state SET obi_enabled = FALSE, knife_protection_enabled = FALSE, volatility_filter_enabled = FALSE")
        cur.execute("DELETE FROM scanned_assets WHERE symbol_pair LIKE '%NDX100%'")
        cur.execute("DELETE FROM fvg_zones WHERE symbol LIKE '%NDX100%'")
        conn.commit()

        cur.close()
        print("Database initialized successfully!")
    except Exception as e:
        print(f"Failed to initialize database: {e}")
        if conn:
            conn.rollback()
    finally:
        if conn:
            conn.close()


def ensure_bot_state_for_login(login_id, account_label=None, initial_balance=None):
    """Ensures an isolated bot_state row exists for login_id (cloning toggles if newly seeded)."""
    login_val = resolve_active_login(login_id)
    if login_val <= 0:
        return
    conn = None
    try:
        conn = get_connection()
        cur = conn.cursor()
        cur.execute("SELECT id FROM bot_state WHERE mt5_login = %s LIMIT 1", (login_val,))
        if cur.fetchone():
            cur.close()
            return
        cur.execute("""
            SELECT active_pair, sl_pips, tp_pips, smc_enabled, auto_execute,
                   metals_enabled, forex_enabled, indices_enabled,
                   z_entry_threshold, default_lots, max_trades,
                   admin_username, admin_password, user_password,
                   session_guard_enabled, session_start_hour, session_end_hour,
                   session2_enabled, session2_start_hour, session2_end_hour
            FROM bot_state
            ORDER BY id ASC
            LIMIT 1
        """)
        tmpl = cur.fetchone()
        init_bal = float(initial_balance or (25000.0 if login_val in (649570, 5059973150) else 10000.0))
        lbl = str(
            account_label
            or (
                "BG-25K TITAN"
                if login_val == 649570
                else (
                    "DEMO-25K TITAN"
                    if login_val == 5059973150
                    else (
                        "BG-10K CORE"
                        if login_val == 530316
                        else ("DEMO-10K CORE" if login_val == 5055596269 else f"MT5 #{login_val}")
                    )
                )
            )
        )
        if tmpl:
            cur.execute("""
                INSERT INTO bot_state (
                    mt5_login, account_label, active_pair, system_status,
                    equity, drawdown_percent, floating_profit, trades_today,
                    sl_pips, tp_pips, smc_enabled, auto_execute,
                    crypto_enabled, metals_enabled, forex_enabled, indices_enabled, stocks_enabled, m1_ltf_enabled,
                    risk_limits_enabled, z_entry_threshold, default_lots, max_trades,
                    admin_username, admin_password, user_password,
                    initial_balance, overall_drawdown, max_equity_peak,
                    knife_protection_enabled, obi_enabled, volatility_filter_enabled,
                    halt_drawdown_limit, max_drawdown_limit, halt_daily_drawdown_pct, max_daily_drawdown_pct,
                    session_guard_enabled, session_start_hour, session_end_hour,
                    session2_enabled, session2_start_hour, session2_end_hour,
                    is_bot_running, updated_at
                )
                VALUES (
                    %s, %s, %s, 'BOT OFFLINE',
                    %s, 0.00, 0.00, 0,
                    %s, %s, %s, %s,
                    FALSE, %s, %s, %s, FALSE, FALSE,
                    TRUE, %s, %s, %s,
                    %s, %s, %s,
                    %s, 0.00, %s,
                    FALSE, FALSE, FALSE,
                    1.00, 2.50, 2.00, 3.00,
                    %s, %s, %s,
                    %s, %s, %s,
                    TRUE, CURRENT_TIMESTAMP
                )
                ON CONFLICT DO NOTHING
            """, (
                login_val, lbl, tmpl[0],
                init_bal,
                tmpl[1], tmpl[2], tmpl[3], tmpl[4],
                tmpl[5], tmpl[6], tmpl[7],
                tmpl[8], tmpl[9], tmpl[10],
                tmpl[11], tmpl[12], tmpl[13],
                init_bal, init_bal,
                tmpl[14], tmpl[15], tmpl[16],
                tmpl[17], tmpl[18], tmpl[19],
            ))
        conn.commit()
        cur.close()
    except Exception as e:
        print(f"Error ensuring bot_state for login {login_id}: {e}")
        if conn:
            conn.rollback()
    finally:
        if conn:
            conn.close()

def update_bot_state(active_pair, system_status, equity, drawdown_percent,
                     floating_profit, z_score, hedge_ratio, obi_a, obi_b,
                     trades_today, sl_pips=10.0, login_id=None):
    """
    Updates live bot telemetry for the current worker's MT5 login in bot_state table.
    Tracks overall drawdown, max equity peak, and persists account_states independently per login.
    """
    def _do_update():
        conn = None
        try:
            conn = get_connection()
            cur = conn.cursor()

            mt5_login_val = resolve_active_login(login_id)
            terminal_active = mt5_login_val > 0

            row = None
            if mt5_login_val > 0:
                cur.execute("SELECT initial_balance, max_equity_peak, mt5_login FROM bot_state WHERE mt5_login = %s LIMIT 1", (mt5_login_val,))
                row = cur.fetchone()
            if row is None and mt5_login_val == 0:
                cur.execute("SELECT initial_balance, max_equity_peak, mt5_login FROM bot_state ORDER BY id ASC LIMIT 1")
                row = cur.fetchone()

            initial_balance_val = float(equity)
            max_equity_peak_val = float(equity)
            saved_login = int(mt5_login_val or 0)

            if row:
                initial_balance_val = float(row[0] or equity)
                max_equity_peak_val = float(row[1] or equity)
                saved_login = int(row[2] or saved_login or 0)

            saved_initial = None
            saved_peak = None
            saved_dd = None

            if mt5_login_val > 0:
                cur.execute("SELECT initial_balance, max_equity_peak, overall_drawdown FROM account_states WHERE mt5_login = %s", (mt5_login_val,))
                acc_row = cur.fetchone()
                if acc_row:
                    saved_initial = float(acc_row[0])
                    saved_peak = float(acc_row[1])
                    saved_dd = float(acc_row[2])
                    if saved_initial > 0 and abs(initial_balance_val - saved_initial) > 0.01:
                        initial_balance_val = saved_initial
                        max_equity_peak_val = max(saved_peak or initial_balance_val, float(equity))
                elif terminal_active and row is None:
                    initial_balance_val = float(equity)
                    max_equity_peak_val = float(equity)
                    saved_dd = 0.00

            if float(equity) > max_equity_peak_val:
                max_equity_peak_val = float(equity)

            overall_drawdown_val = 0.00
            if initial_balance_val > 0.0:
                overall_drawdown_val = ((initial_balance_val - float(equity)) / initial_balance_val) * 100.0
                overall_drawdown_val = max(0.00, overall_drawdown_val)

            if mt5_login_val > 0:
                cur.execute("""
                    UPDATE bot_state
                    SET system_status    = %s,
                        equity           = %s,
                        drawdown_percent = %s,
                        floating_profit  = %s,
                        z_score          = %s,
                        hedge_ratio      = %s,
                        obi_a            = %s,
                        obi_b            = %s,
                        trades_today     = %s,
                        initial_balance  = %s,
                        overall_drawdown = %s,
                        max_equity_peak  = %s,
                        last_heartbeat   = CURRENT_TIMESTAMP,
                        updated_at       = CURRENT_TIMESTAMP
                    WHERE mt5_login = %s
                """, (
                    str(system_status), float(equity), float(drawdown_percent),
                    float(floating_profit), float(z_score), float(hedge_ratio),
                    float(obi_a), float(obi_b), int(trades_today),
                    float(initial_balance_val), float(overall_drawdown_val),
                    float(max_equity_peak_val), int(mt5_login_val)
                ))
                if cur.rowcount == 0:
                    conn.commit()
                    cur.close()
                    conn.close()
                    conn = None
                    ensure_bot_state_for_login(mt5_login_val, initial_balance=initial_balance_val)
                    return

            if saved_login > 0:
                cur.execute("""
                    INSERT INTO account_states (mt5_login, initial_balance, max_equity_peak, overall_drawdown, updated_at)
                    VALUES (%s, %s, %s, %s, CURRENT_TIMESTAMP)
                    ON CONFLICT (mt5_login) DO UPDATE SET
                        initial_balance = EXCLUDED.initial_balance,
                        max_equity_peak = EXCLUDED.max_equity_peak,
                        overall_drawdown = EXCLUDED.overall_drawdown,
                        updated_at = CURRENT_TIMESTAMP
                """, (int(saved_login), float(initial_balance_val), float(max_equity_peak_val), float(overall_drawdown_val)))

            conn.commit()
            cur.close()
        except Exception as e:
            if conn:
                conn.rollback()
            raise e
        finally:
            if conn:
                conn.close()

    try:
        execute_with_deadlock_retry(_do_update)
    except Exception as e:
        print(f"Error updating bot_state: {e}")

def update_session_guard_settings(enabled, start_hour, end_hour, session2_enabled=True, start2_hour=18.0, end2_hour=22.0, login_id=None):
    """Updates dual-window session guard configuration in bot_state table (PKT time hours) for login_id."""
    def _do_update():
        conn = get_connection()
        try:
            login_val = resolve_active_login(login_id)
            cur = conn.cursor()
            cur.execute("""
                ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS session_guard_enabled BOOLEAN DEFAULT TRUE;
                ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS session_start_hour DOUBLE PRECISION DEFAULT 12.0;
                ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS session_end_hour DOUBLE PRECISION DEFAULT 16.0;
                ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS session2_enabled BOOLEAN DEFAULT TRUE;
                ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS session2_start_hour DOUBLE PRECISION DEFAULT 18.0;
                ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS session2_end_hour DOUBLE PRECISION DEFAULT 22.0;
            """)
            if login_val > 0:
                cur.execute("""
                    UPDATE bot_state
                    SET session_guard_enabled = %s,
                        session_start_hour = %s,
                        session_end_hour = %s,
                        session2_enabled = %s,
                        session2_start_hour = %s,
                        session2_end_hour = %s,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE mt5_login = %s;
                """, (bool(enabled), float(start_hour), float(end_hour), bool(session2_enabled), float(start2_hour), float(end2_hour), login_val))
            else:
                cur.execute("""
                    UPDATE bot_state
                    SET session_guard_enabled = %s,
                        session_start_hour = %s,
                        session_end_hour = %s,
                        session2_enabled = %s,
                        session2_start_hour = %s,
                        session2_end_hour = %s,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = (SELECT MIN(id) FROM bot_state);
                """, (bool(enabled), float(start_hour), float(end_hour), bool(session2_enabled), float(start2_hour), float(end2_hour)))
            conn.commit()
            cur.close()
        finally:
            conn.close()
    try:
        execute_with_deadlock_retry(_do_update)
        return True
    except Exception as e:
        print(f"Error updating session guard settings: {e}")
        return False

def get_auto_execute(login_id=None):
    """
    Reads auto_execute flag from bot_state for the specified (or active worker's) MT5 login.
    """
    login_val = resolve_active_login(login_id)
    conn = None
    try:
        conn = get_connection()
        cur = conn.cursor()
        if login_val > 0:
            cur.execute("SELECT auto_execute FROM bot_state WHERE mt5_login = %s LIMIT 1", (login_val,))
        else:
            cur.execute("SELECT auto_execute FROM bot_state ORDER BY id ASC LIMIT 1")
        row = cur.fetchone()
        cur.close()
        if row is not None:
            return bool(row[0])
        return True
    except Exception as e:
        print(f"Error reading auto_execute: {e}")
        return True
    finally:
        if conn:
            conn.close()

def log_fvg_zones(symbol, zones_dict, login_id=None):
    """
    Replaces active FVG/OB/Breaker/iFVG zones for a symbol scoped to login_id.
    """
    if not symbol or "USDT" in str(symbol).upper():
        return

    login_val = resolve_active_login(login_id) or 530316
    zone_type_map = {
        'bullish_ob':      'bullish_ob',
        'bearish_ob':      'bearish_ob',
        'bullish_fvg':     'bullish_fvg',
        'bearish_fvg':     'bearish_fvg',
        'bullish_breaker': 'bullish_breaker',
        'bearish_breaker': 'bearish_breaker',
        'bullish_ifvg':    'bullish_ifvg',
        'bearish_ifvg':    'bearish_ifvg',
    }

    rows = []
    seen_ranges = set()
    for zone_key, db_type in zone_type_map.items():
        for (low, high) in zones_dict.get(zone_key, [])[-1:]:
            low_f = round(float(low), 2)
            high_f = round(float(high), 2)
            range_key = (low_f, high_f)
            if high_f > low_f and range_key not in seen_ranges:
                seen_ranges.add(range_key)
                rows.append((symbol, db_type, low_f, high_f, login_val))

    conn = None
    try:
        conn = get_connection()
        cur = conn.cursor()
        cur.execute("DELETE FROM fvg_zones WHERE symbol = %s AND (mt5_login = %s OR mt5_login IS NULL)", (symbol, login_val))
        if rows:
            cur.executemany(
                "INSERT INTO fvg_zones (symbol, zone_type, low_price, high_price, mt5_login, updated_at) "
                "VALUES (%s, %s, %s, %s, %s, CURRENT_TIMESTAMP)",
                rows
            )
        conn.commit()
        cur.close()
    except Exception as e:
        print(f"Error logging FVG zones: {e}")
        if conn:
            conn.rollback()
    finally:
        if conn:
            conn.close()

def purge_disabled_category_zones(forex_enabled=True, metals_enabled=True, indices_enabled=True, stocks_enabled=True, login_id=None, enabled_symbols=None):
    """
    Deletes fvg_zones, scanned_assets, and smc_telemetry rows for disabled categories or
    individually filtered-out instruments scoped to login_id.
    """
    login_val = resolve_active_login(login_id) or 530316
    allowed_set = parse_enabled_symbols_filter(enabled_symbols)
    conn = None
    try:
        conn = get_connection()
        cur = conn.cursor()

        cur.execute("DELETE FROM fvg_zones WHERE mt5_login = %s AND symbol LIKE '%%USDT%%'", (login_val,))

        if not forex_enabled:
            cur.execute("""
                DELETE FROM fvg_zones 
                WHERE mt5_login = %s
                  AND symbol NOT LIKE '%%XAU%%' AND symbol NOT LIKE '%%XAG%%' AND symbol NOT LIKE '%%XPT%%' AND symbol NOT LIKE '%%XPD%%'
                  AND symbol NOT LIKE '%%AAPL%%' AND symbol NOT LIKE '%%MSFT%%' AND symbol NOT LIKE '%%GOOGL%%' AND symbol NOT LIKE '%%TSLA%%'
                  AND symbol NOT LIKE '%%NVDA%%' AND symbol NOT LIKE '%%AMD%%' AND symbol NOT LIKE '%%META%%' AND symbol NOT LIKE '%%AMZN%%'
                  AND symbol NOT LIKE '%%US500%%' AND symbol NOT LIKE '%%US30%%' AND symbol NOT LIKE '%%DJ30%%' AND symbol NOT LIKE '%%WS30%%'
                  AND symbol NOT LIKE '%%NAS100%%' AND symbol NOT LIKE '%%US100%%' AND symbol NOT LIKE '%%NDX%%'
                  AND symbol NOT LIKE '%%GER40%%' AND symbol NOT LIKE '%%GER30%%' AND symbol NOT LIKE '%%DAX%%' AND symbol NOT LIKE '%%DE40%%' AND symbol NOT LIKE '%%DE30%%'
                  AND symbol NOT LIKE '%%UK100%%' AND symbol NOT LIKE '%%USTEC%%'
            """, (login_val,))
            cur.execute("""
                DELETE FROM scanned_assets 
                WHERE mt5_login = %s
                  AND symbol_pair NOT LIKE '%%XAU%%' AND symbol_pair NOT LIKE '%%XAG%%' AND symbol_pair NOT LIKE '%%XPT%%' AND symbol_pair NOT LIKE '%%XPD%%'
                  AND symbol_pair NOT LIKE '%%AAPL%%' AND symbol_pair NOT LIKE '%%MSFT%%' AND symbol_pair NOT LIKE '%%GOOGL%%' AND symbol_pair NOT LIKE '%%TSLA%%'
                  AND symbol_pair NOT LIKE '%%NVDA%%' AND symbol_pair NOT LIKE '%%AMD%%' AND symbol_pair NOT LIKE '%%META%%' AND symbol_pair NOT LIKE '%%AMZN%%'
                  AND symbol_pair NOT LIKE '%%US500%%' AND symbol_pair NOT LIKE '%%US30%%' AND symbol_pair NOT LIKE '%%DJ30%%' AND symbol_pair NOT LIKE '%%WS30%%'
                  AND symbol_pair NOT LIKE '%%NAS100%%' AND symbol_pair NOT LIKE '%%US100%%' AND symbol_pair NOT LIKE '%%NDX%%'
                  AND symbol_pair NOT LIKE '%%GER40%%' AND symbol_pair NOT LIKE '%%GER30%%' AND symbol_pair NOT LIKE '%%DAX%%' AND symbol_pair NOT LIKE '%%DE40%%' AND symbol_pair NOT LIKE '%%DE30%%'
                  AND symbol_pair NOT LIKE '%%UK100%%' AND symbol_pair NOT LIKE '%%USTEC%%'
            """, (login_val,))
            cur.execute("""
                DELETE FROM smc_telemetry 
                WHERE mt5_login = %s
                  AND symbol_pair NOT LIKE '%%XAU%%' AND symbol_pair NOT LIKE '%%XAG%%' AND symbol_pair NOT LIKE '%%XPT%%' AND symbol_pair NOT LIKE '%%XPD%%'
                  AND symbol_pair NOT LIKE '%%AAPL%%' AND symbol_pair NOT LIKE '%%MSFT%%' AND symbol_pair NOT LIKE '%%GOOGL%%' AND symbol_pair NOT LIKE '%%TSLA%%'
                  AND symbol_pair NOT LIKE '%%NVDA%%' AND symbol_pair NOT LIKE '%%AMD%%' AND symbol_pair NOT LIKE '%%META%%' AND symbol_pair NOT LIKE '%%AMZN%%'
                  AND symbol_pair NOT LIKE '%%US500%%' AND symbol_pair NOT LIKE '%%US30%%' AND symbol_pair NOT LIKE '%%DJ30%%' AND symbol_pair NOT LIKE '%%WS30%%'
                  AND symbol_pair NOT LIKE '%%NAS100%%' AND symbol_pair NOT LIKE '%%US100%%' AND symbol_pair NOT LIKE '%%NDX%%'
                  AND symbol_pair NOT LIKE '%%GER40%%' AND symbol_pair NOT LIKE '%%GER30%%' AND symbol_pair NOT LIKE '%%DAX%%' AND symbol_pair NOT LIKE '%%DE40%%' AND symbol_pair NOT LIKE '%%DE30%%'
                  AND symbol_pair NOT LIKE '%%UK100%%' AND symbol_pair NOT LIKE '%%USTEC%%'
            """, (login_val,))

        if not metals_enabled:
            cur.execute("DELETE FROM fvg_zones WHERE mt5_login = %s AND (symbol LIKE '%%XAU%%' OR symbol LIKE '%%XAG%%' OR symbol LIKE '%%XPT%%' OR symbol LIKE '%%XPD%%')", (login_val,))
            cur.execute("DELETE FROM scanned_assets WHERE mt5_login = %s AND (symbol_pair LIKE '%%XAU%%' OR symbol_pair LIKE '%%XAG%%' OR symbol_pair LIKE '%%XPT%%' OR symbol_pair LIKE '%%XPD%%')", (login_val,))
            cur.execute("DELETE FROM smc_telemetry WHERE mt5_login = %s AND (symbol_pair LIKE '%%XAU%%' OR symbol_pair LIKE '%%XAG%%' OR symbol_pair LIKE '%%XPT%%' OR symbol_pair LIKE '%%XPD%%')", (login_val,))

        if not indices_enabled:
            cur.execute("DELETE FROM fvg_zones WHERE mt5_login = %s AND (symbol LIKE '%%US30%%' OR symbol LIKE '%%DJ30%%' OR symbol LIKE '%%WS30%%' OR symbol LIKE '%%NAS100%%' OR symbol LIKE '%%US100%%' OR symbol LIKE '%%NDX%%' OR symbol LIKE '%%US500%%' OR symbol LIKE '%%GER40%%' OR symbol LIKE '%%GER30%%' OR symbol LIKE '%%DAX%%' OR symbol LIKE '%%DE40%%' OR symbol LIKE '%%DE30%%' OR symbol LIKE '%%UK100%%' OR symbol LIKE '%%USTEC%%')", (login_val,))
            cur.execute("DELETE FROM scanned_assets WHERE mt5_login = %s AND (symbol_pair LIKE '%%US30%%' OR symbol_pair LIKE '%%DJ30%%' OR symbol_pair LIKE '%%WS30%%' OR symbol_pair LIKE '%%NAS100%%' OR symbol_pair LIKE '%%US100%%' OR symbol_pair LIKE '%%NDX%%' OR symbol_pair LIKE '%%US500%%' OR symbol_pair LIKE '%%GER40%%' OR symbol_pair LIKE '%%GER30%%' OR symbol_pair LIKE '%%DAX%%' OR symbol_pair LIKE '%%DE40%%' OR symbol_pair LIKE '%%DE30%%' OR symbol_pair LIKE '%%UK100%%' OR symbol_pair LIKE '%%USTEC%%')", (login_val,))
            cur.execute("DELETE FROM smc_telemetry WHERE mt5_login = %s AND (symbol_pair LIKE '%%US30%%' OR symbol_pair LIKE '%%DJ30%%' OR symbol_pair LIKE '%%WS30%%' OR symbol_pair LIKE '%%NAS100%%' OR symbol_pair LIKE '%%US100%%' OR symbol_pair LIKE '%%NDX%%' OR symbol_pair LIKE '%%US500%%' OR symbol_pair LIKE '%%GER40%%' OR symbol_pair LIKE '%%GER30%%' OR symbol_pair LIKE '%%DAX%%' OR symbol_pair LIKE '%%DE40%%' OR symbol_pair LIKE '%%DE30%%' OR symbol_pair LIKE '%%UK100%%' OR symbol_pair LIKE '%%USTEC%%')", (login_val,))

        cur.execute("DELETE FROM fvg_zones WHERE mt5_login = %s AND (symbol LIKE '%%US500%%' OR symbol LIKE '%%SPX%%')", (login_val,))
        cur.execute("DELETE FROM scanned_assets WHERE mt5_login = %s AND (symbol_pair LIKE '%%US500%%' OR symbol_pair LIKE '%%SPX%%')", (login_val,))
        cur.execute("DELETE FROM smc_telemetry WHERE mt5_login = %s AND (symbol_pair LIKE '%%US500%%' OR symbol_pair LIKE '%%SPX%%')", (login_val,))

        cur.execute("DELETE FROM fvg_zones WHERE mt5_login = %s AND (UPPER(symbol) LIKE '%%XAG%%' OR UPPER(symbol) LIKE '%%SILVER%%')", (login_val,))
        cur.execute("DELETE FROM scanned_assets WHERE mt5_login = %s AND (UPPER(symbol_pair) LIKE '%%XAG%%' OR UPPER(symbol_pair) LIKE '%%SILVER%%')", (login_val,))
        cur.execute("DELETE FROM smc_telemetry WHERE mt5_login = %s AND (UPPER(symbol_pair) LIKE '%%XAG%%' OR UPPER(symbol_pair) LIKE '%%SILVER%%')", (login_val,))

        if not stocks_enabled:
            cur.execute("DELETE FROM fvg_zones WHERE mt5_login = %s AND (symbol LIKE '%%AAPL%%' OR symbol LIKE '%%MSFT%%' OR symbol LIKE '%%GOOGL%%' OR symbol LIKE '%%TSLA%%' OR symbol LIKE '%%NVDA%%' OR symbol LIKE '%%AMD%%' OR symbol LIKE '%%META%%' OR symbol LIKE '%%AMZN%%')", (login_val,))
            cur.execute("DELETE FROM scanned_assets WHERE mt5_login = %s AND (symbol_pair LIKE '%%AAPL%%' OR symbol_pair LIKE '%%MSFT%%' OR symbol_pair LIKE '%%GOOGL%%' OR symbol_pair LIKE '%%TSLA%%' OR symbol_pair LIKE '%%NVDA%%' OR symbol_pair LIKE '%%AMD%%' OR symbol_pair LIKE '%%META%%' OR symbol_pair LIKE '%%AMZN%%')", (login_val,))
            cur.execute("DELETE FROM smc_telemetry WHERE mt5_login = %s AND (symbol_pair LIKE '%%AAPL%%' OR symbol_pair LIKE '%%MSFT%%' OR symbol_pair LIKE '%%GOOGL%%' OR symbol_pair LIKE '%%TSLA%%' OR symbol_pair LIKE '%%NVDA%%' OR symbol_pair LIKE '%%AMD%%' OR symbol_pair LIKE '%%META%%' OR symbol_pair LIKE '%%AMZN%%')", (login_val,))

        if allowed_set is not None:
            cur.execute("SELECT DISTINCT symbol FROM fvg_zones WHERE mt5_login = %s", (login_val,))
            for (raw_sym,) in cur.fetchall():
                if raw_sym and normalize_asset_symbol_key(raw_sym) not in allowed_set:
                    cur.execute("DELETE FROM fvg_zones WHERE mt5_login = %s AND symbol = %s", (login_val, raw_sym))
            cur.execute("SELECT DISTINCT symbol_pair FROM scanned_assets WHERE mt5_login = %s", (login_val,))
            for (raw_pair,) in cur.fetchall():
                if raw_pair and normalize_asset_symbol_key(raw_pair) not in allowed_set:
                    cur.execute("DELETE FROM scanned_assets WHERE mt5_login = %s AND symbol_pair = %s", (login_val, raw_pair))
            cur.execute("SELECT DISTINCT symbol_pair FROM smc_telemetry WHERE mt5_login = %s", (login_val,))
            for (raw_pair,) in cur.fetchall():
                if raw_pair and normalize_asset_symbol_key(raw_pair) not in allowed_set:
                    cur.execute("DELETE FROM smc_telemetry WHERE mt5_login = %s AND symbol_pair = %s", (login_val, raw_pair))

        conn.commit()
        cur.close()
    except Exception as e:
        print(f"Error purging disabled category zones: {e}")
        if conn:
            conn.rollback()
    finally:
        if conn:
            conn.close()

def purge_all_broker_telemetry(login_id=None):
    """Clears zones, scanner telemetry, and SMC sequence tables for THIS account login only."""
    login_val = resolve_active_login(login_id)
    conn = None
    try:
        conn = get_connection()
        cur = conn.cursor()
        if login_val > 0:
            cur.execute("DELETE FROM fvg_zones WHERE mt5_login = %s", (login_val,))
            cur.execute("DELETE FROM scanned_assets WHERE mt5_login = %s", (login_val,))
            cur.execute("DELETE FROM smc_telemetry WHERE mt5_login = %s", (login_val,))
        else:
            cur.execute("DELETE FROM fvg_zones")
            cur.execute("DELETE FROM scanned_assets")
            cur.execute("DELETE FROM smc_telemetry")
        conn.commit()
        cur.close()
        print(f"🧹 [BROKER CACHE PURGE] Cleared stale telemetry for account #{login_val}.")
    except Exception as e:
        print(f"Error purging broker telemetry: {e}")
        if conn:
            conn.rollback()
    finally:
        if conn:
            conn.close()

def purge_symbol_telemetry(symbol: str, symbol_pair: str = None, login_id=None):
    """Deletes stale zones/telemetry for an instrument scoped to login_id."""
    login_val = resolve_active_login(login_id) or 530316
    conn = None
    try:
        conn = get_connection()
        cur = conn.cursor()
        if symbol:
            from data_ingestion import SYMBOL_ALIASES
            sym_u = symbol.strip().upper()
            alias_list = SYMBOL_ALIASES.get(sym_u, [sym_u])
            for alias_tok in alias_list:
                sym_like = f"%{alias_tok}%"
                cur.execute("DELETE FROM fvg_zones WHERE mt5_login = %s AND (UPPER(symbol) = %s OR UPPER(symbol) LIKE %s)", (login_val, alias_tok, sym_like))
        if symbol_pair:
            cur.execute("DELETE FROM scanned_assets WHERE mt5_login = %s AND symbol_pair = %s", (login_val, symbol_pair))
            cur.execute("DELETE FROM smc_telemetry WHERE mt5_login = %s AND symbol_pair = %s", (login_val, symbol_pair))
        conn.commit()
        cur.close()
    except Exception as e:
        print(f"Error purging symbol telemetry for {symbol}/{symbol_pair}: {e}")
        if conn:
            conn.rollback()
    finally:
        if conn:
            conn.close()

_SIGNALS_TP1_VERIFIED = False

def _ensure_signals_tp1_column(conn):
    global _SIGNALS_TP1_VERIFIED
    if _SIGNALS_TP1_VERIFIED:
        return
    try:
        cur = conn.cursor()
        cur.execute("""
            ALTER TABLE signals ADD COLUMN IF NOT EXISTS tp1 NUMERIC(15, 5) DEFAULT NULL;
            ALTER TABLE signals ADD COLUMN IF NOT EXISTS tp1_hit BOOLEAN DEFAULT FALSE;
            ALTER TABLE signals ADD COLUMN IF NOT EXISTS tp1_profit NUMERIC(15, 2) DEFAULT NULL;
            ALTER TABLE signals ADD COLUMN IF NOT EXISTS tp1_hit_at TIMESTAMP DEFAULT NULL;
            ALTER TABLE signals ADD COLUMN IF NOT EXISTS exit_reason VARCHAR(160) DEFAULT NULL;
        """)
        conn.commit()
        cur.close()
        _SIGNALS_TP1_VERIFIED = True
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass

def log_signal(symbol_a, symbol_b, price_a, price_b, beta, alpha, z_score, obi, action, entry_price=None, sl=None, tp=None, signal_lots=None, execution_mode=None, signal_status=None, mt5_login=None, account_label=None, login_id=None, tp1=None):
    """Logs a generated signal tagged with its owning mt5_login and account_label. Returns signal ID."""
    target_login = mt5_login if mt5_login is not None else login_id
    login_val, resolved_lbl, _, _ = get_account_branding(target_login)
    eff_login = login_val if login_val > 0 else None
    eff_lbl = account_label or (resolved_lbl if eff_login else None)
    query = """
        INSERT INTO signals (symbol_a, symbol_b, price_a, price_b, beta, alpha, z_score, obi, action, entry_price, sl, tp1, tp, signal_lots, execution_mode, signal_status, mt5_login, account_label)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id
    """
    conn = None
    try:
        conn = get_connection()
        _ensure_signals_tp1_column(conn)
        cur = conn.cursor()
        cur.execute(query, (
            symbol_a, symbol_b,
            float(price_a), float(price_b),
            float(beta), float(alpha),
            float(z_score), float(obi),
            action,
            float(entry_price) if entry_price is not None else float(price_a),
            float(sl) if sl is not None else None,
            float(tp1) if tp1 is not None else None,
            float(tp) if tp is not None else None,
            float(signal_lots) if signal_lots is not None else None,
            str(execution_mode) if execution_mode else None,
            str(signal_status) if signal_status else None,
            eff_login,
            eff_lbl,
        ))
        row = cur.fetchone()
        conn.commit()
        cur.close()

        if row:
            return row[0]
    except Exception as e:
        print(f"Error logging signal to database: {e}")
    finally:
        if conn:
            conn.close()
    return None

def get_open_signal_only_trades(lookback_hours=48, login_id=None, include_tp1=False):
    """Fetches Signal-Only entries awaiting SL/TP resolution scoped cleanly to login_id."""
    login_val = resolve_active_login(login_id)
    conn = None
    try:
        conn = get_connection()
        _ensure_signals_tp1_column(conn)
        cur = conn.cursor()
        tp1_col = ", tp1" if include_tp1 else ""
        if login_val > 0:
            cur.execute(f"""
                SELECT id, timestamp, symbol_a, action, entry_price, price_a, sl, tp, signal_lots, execution_mode{tp1_col}
                FROM signals
                WHERE signal_status = 'OPEN'
                  AND sl IS NOT NULL
                  AND tp IS NOT NULL
                  AND mt5_login = %s
                  AND timestamp >= (CURRENT_TIMESTAMP - (%s || ' hours')::INTERVAL)
                ORDER BY timestamp ASC
            """, (login_val, str(int(lookback_hours))))
        else:
            cur.execute(f"""
                SELECT id, timestamp, symbol_a, action, entry_price, price_a, sl, tp, signal_lots, execution_mode{tp1_col}
                FROM signals
                WHERE signal_status = 'OPEN'
                  AND sl IS NOT NULL
                  AND tp IS NOT NULL
                  AND timestamp >= (CURRENT_TIMESTAMP - (%s || ' hours')::INTERVAL)
                ORDER BY timestamp ASC
            """, (str(int(lookback_hours)),))
        rows = cur.fetchall()
        cur.close()
        return rows
    except Exception as e:
        print(f"Error loading open signal-only trades: {e}")
        return []
    finally:
        if conn:
            conn.close()

def get_active_signal_only_symbols(lookback_hours=24, login_id=None):
    """
    Returns base symbols currently OPEN in Signal-Only tracking (non-crypto, unexecuted on MT5)
    so Signals-Only Mode enforces the same Single-Trade Concurrency Lock as Live execution.
    """
    login_val = resolve_active_login(login_id)
    conn = None
    try:
        conn = get_connection()
        cur = conn.cursor()
        if login_val > 0:
            cur.execute("""
                SELECT DISTINCT UPPER(SPLIT_PART(symbol_a, '.', 1))
                FROM signals s
                WHERE s.signal_status = 'OPEN'
                  AND s.mt5_login = %s
                  AND s.timestamp >= (CURRENT_TIMESTAMP - (%s || ' hours')::INTERVAL)
                  AND NOT EXISTS (
                      SELECT 1 FROM trades t WHERE t.signal_id = s.id AND t.mt5_login = %s
                  )
            """, (login_val, str(int(lookback_hours)), login_val))
        else:
            cur.execute("""
                SELECT DISTINCT UPPER(SPLIT_PART(symbol_a, '.', 1))
                FROM signals s
                WHERE s.signal_status = 'OPEN'
                  AND s.timestamp >= (CURRENT_TIMESTAMP - (%s || ' hours')::INTERVAL)
                  AND NOT EXISTS (SELECT 1 FROM trades t WHERE t.signal_id = s.id)
            """, (str(int(lookback_hours)),))
        syms = {
            str(r[0]).strip().upper()
            for r in cur.fetchall()
            if r and r[0] and not any(c in str(r[0]).upper() for c in ("BTC", "ETH", "SOL", "BNB", "XRP", "USDT"))
        }
        cur.close()
        return syms
    except Exception as e:
        print(f"Error loading active Signal-Only symbols: {e}")
        return set()
    finally:
        if conn:
            conn.close()

def get_recent_closed_signal_outcomes(window_minutes=45, login_id=None):
    """Fetches recently closed Signals-Only outcomes for Post-SL / Post-Close cooldown enforcement."""
    login_val = resolve_active_login(login_id)
    conn = None
    try:
        conn = get_connection()
        cur = conn.cursor()
        if login_val > 0:
            cur.execute("""
                SELECT symbol_a, signal_status, simulated_profit, closed_at, timestamp
                FROM signals
                WHERE mt5_login = %s
                  AND signal_status IN ('SL_HIT', 'TP_HIT', 'BE_HIT')
                  AND COALESCE(closed_at, timestamp) >= (CURRENT_TIMESTAMP - (%s || ' minutes')::INTERVAL)
                ORDER BY COALESCE(closed_at, timestamp) DESC
                LIMIT 20
            """, (login_val, str(int(window_minutes))))
        else:
            cur.execute("""
                SELECT symbol_a, signal_status, simulated_profit, closed_at, timestamp
                FROM signals
                WHERE signal_status IN ('SL_HIT', 'TP_HIT', 'BE_HIT')
                  AND COALESCE(closed_at, timestamp) >= (CURRENT_TIMESTAMP - (%s || ' minutes')::INTERVAL)
                ORDER BY COALESCE(closed_at, timestamp) DESC
                LIMIT 20
            """, (str(int(window_minutes)),))
        rows = cur.fetchall()
        cur.close()
        return rows
    except Exception as e:
        print(f"Error loading recent closed signals: {e}")
        return []
    finally:
        if conn:
            conn.close()

def record_signal_tp1_hit(signal_id, tp1_profit=None):
    """Atomically marks an OPEN signal as having booked 50% TP1 partial profit (fires at most once)."""
    query = """
        UPDATE signals
        SET tp1_hit = TRUE,
            tp1_profit = %s,
            tp1_hit_at = CURRENT_TIMESTAMP
        WHERE id = %s
          AND signal_status = 'OPEN'
          AND COALESCE(tp1_hit, FALSE) = FALSE
    """
    conn = None
    try:
        conn = get_connection()
        _ensure_signals_tp1_column(conn)
        cur = conn.cursor()
        cur.execute(query, (
            float(tp1_profit) if tp1_profit is not None else None,
            int(signal_id),
        ))
        changed = cur.rowcount > 0
        conn.commit()
        cur.close()
        return changed
    except Exception as e:
        print(f"Error recording TP1 hit for signal #{signal_id}: {e}")
        return False
    finally:
        if conn:
            conn.close()


def close_signal_only_trade(signal_id, status, close_price=None, simulated_profit=None, tp1_hit=None, tp1_profit=None, exit_reason=None):
    """Atomically resolves an OPEN Signal-Only record so close alerts fire at most once."""
    query = """
        UPDATE signals
        SET signal_status = %s,
            close_price = %s,
            simulated_profit = %s,
            tp1_hit = CASE WHEN %s IS TRUE THEN TRUE ELSE COALESCE(tp1_hit, FALSE) END,
            tp1_profit = CASE WHEN %s IS NOT NULL THEN COALESCE(tp1_profit, %s) ELSE tp1_profit END,
            tp1_hit_at = CASE WHEN %s IS TRUE THEN COALESCE(tp1_hit_at, CURRENT_TIMESTAMP) ELSE tp1_hit_at END,
            exit_reason = COALESCE(%s, exit_reason),
            closed_at = CURRENT_TIMESTAMP
        WHERE id = %s
          AND signal_status = 'OPEN'
    """
    conn = None
    try:
        conn = get_connection()
        _ensure_signals_tp1_column(conn)
        cur = conn.cursor()
        tp1_flag = bool(tp1_hit) if tp1_hit is not None else None
        tp1_val = float(tp1_profit) if tp1_profit is not None else None
        cur.execute(query, (
            str(status),
            float(close_price) if close_price is not None else None,
            float(simulated_profit) if simulated_profit is not None else None,
            tp1_flag,
            tp1_val,
            tp1_val,
            tp1_flag,
            str(exit_reason)[:160] if exit_reason else None,
            int(signal_id),
        ))
        changed = cur.rowcount > 0
        conn.commit()
        cur.close()
        return changed
    except Exception as e:
        print(f"Error closing signal-only trade #{signal_id}: {e}")
        return False
    finally:
        if conn:
            conn.close()


def update_signal_execution_status(signal_id, status):
    """Updates signals.signal_status cleanly (e.g. PENDING -> EXECUTED or FAILED)."""
    if not signal_id:
        return False
    conn = None
    try:
        conn = get_connection()
        cur = conn.cursor()
        cur.execute(
            "UPDATE signals SET signal_status = %s WHERE id = %s",
            (str(status), int(signal_id)),
        )
        changed = cur.rowcount > 0
        conn.commit()
        cur.close()
        return changed
    except Exception as e:
        print(f"Error updating signal status #{signal_id} -> {status}: {e}")
        return False
    finally:
        if conn:
            conn.close()


def get_recent_signal_timestamps(window_minutes=15, login_id=None):
    """Returns recent non-FAILED signals for boot-time duplicate-bar hydration."""
    conn = None
    try:
        login_val = resolve_active_login(login_id)
        conn = get_connection()
        cur = conn.cursor()
        if login_val > 0:
            cur.execute(
                """
                SELECT symbol_a, action, timestamp
                FROM signals
                WHERE COALESCE(mt5_login, %s) = %s
                  AND COALESCE(UPPER(signal_status), '') <> 'FAILED'
                  AND timestamp >= (CURRENT_TIMESTAMP - (%s * INTERVAL '1 minute'))
                ORDER BY id DESC
                LIMIT 30
                """,
                (login_val, login_val, int(window_minutes)),
            )
        else:
            cur.execute(
                """
                SELECT symbol_a, action, timestamp
                FROM signals
                WHERE COALESCE(UPPER(signal_status), '') <> 'FAILED'
                  AND timestamp >= (CURRENT_TIMESTAMP - (%s * INTERVAL '1 minute'))
                ORDER BY id DESC
                LIMIT 30
                """,
                (int(window_minutes),),
            )
        rows = cur.fetchall()
        cur.close()
        return rows
    except Exception:
        return []
    finally:
        if conn:
            conn.close()


def send_discord_message(content, login_id=None):
    """Sends a general plain text message or embed to the Discord Webhook (per-login optional)."""
    import requests
    webhook_url = get_discord_webhook_url(login_id)
    if not webhook_url:
        return False
    try:
        payload = {"content": content}
        res = requests.post(webhook_url, json=payload, timeout=5)
        return res.status_code in (200, 204)
    except Exception as e:
        print(f"Error sending general Discord notification: {e}")
        return False

def log_trade_entry(ticket, symbol, order_type, lots, entry_price, entry_time, comment="", signal_id=None, sl=0.0, tp=0.0, mt5_login=None, suppress_discord=False, login_id=None):
    """Logs the entry of a trade isolated to its mt5_login."""
    login_val = resolve_active_login(mt5_login if mt5_login is not None else login_id)
    eff_login = login_val if login_val > 0 else None

    query = """
        INSERT INTO trades (ticket, symbol, order_type, lots, entry_price, entry_time, status, comment, signal_id, sl, tp, mt5_login)
        VALUES (%s, %s, %s, %s, %s, %s, 'OPEN', %s, %s, %s, %s, %s)
        ON CONFLICT (ticket) DO UPDATE 
        SET status = 'OPEN',
            lots = EXCLUDED.lots,
            entry_price = EXCLUDED.entry_price,
            entry_time = EXCLUDED.entry_time,
            comment = EXCLUDED.comment,
            signal_id = COALESCE(EXCLUDED.signal_id, trades.signal_id),
            sl = COALESCE(NULLIF(EXCLUDED.sl, 0), trades.sl),
            tp = COALESCE(NULLIF(EXCLUDED.tp, 0), trades.tp),
            mt5_login = COALESCE(EXCLUDED.mt5_login, trades.mt5_login)
    """

    conn = None
    try:
        conn = get_connection()
        cur = conn.cursor()
        cur.execute(query, (
            int(ticket), symbol, order_type,
            float(lots), float(entry_price), entry_time, comment,
            int(signal_id) if signal_id is not None else None,
            float(sl) if sl else None,
            float(tp) if tp else None,
            eff_login
        ))
        conn.commit()
        cur.close()

        if not suppress_discord:
            _, _, _, acct_banner = get_account_branding(eff_login)
            time_str = format_pkt_time(entry_time, "%Y-%m-%d %I:%M:%S %p")
            open_msg = (
                f"{acct_banner}\n"
                f"🚀 **JANE STREET POSITION OPENED** 🚀\n\n"
                f"🎫 **Ticket:** `{ticket}`\n"
                f"💱 **Symbol:** `{symbol}` ({order_type} {float(lots):.2f} lots)\n"
                f"📥 **Entry Price:** `{float(entry_price):.5f}`\n"
                f"⏱ **Open Time:** `{time_str}`\n"
                f"📝 **Comment:** `{comment}`\n"
            )
            send_discord_message(open_msg, login_id=eff_login)
    except Exception as e:
        print(f"Error logging trade entry: {e}")
    finally:
        if conn:
            conn.close()

def get_open_trades_count(symbol=None, login_id=None):
    """Returns the number of currently open trades in the database for login_id."""
    login_val = resolve_active_login(login_id)
    query = "SELECT COUNT(*) FROM trades WHERE status = 'OPEN'"
    params = []
    if login_val > 0:
        query += " AND mt5_login = %s"
        params.append(login_val)
    if symbol:
        query += " AND symbol = %s"
        params.append(symbol)
    conn = None
    count = 0
    try:
        conn = get_connection()
        cur = conn.cursor()
        cur.execute(query, tuple(params))
        count = cur.fetchone()[0]
        cur.close()
    except Exception as e:
        print(f"Error fetching open trades count: {e}")
    finally:
        if conn:
            conn.close()
    return count

def log_trade_exit(ticket, close_price, profit, close_time, suppress_discord=False, login_id=None, mt5_login=None):
    """Updates a trade when it is closed and sends a Discord exit notification with account badge."""
    req_login = mt5_login if mt5_login is not None else login_id
    fallback_login = resolve_active_login(req_login)
    query = """
        UPDATE trades
        SET close_price = %s, profit = %s, close_time = %s, status = 'CLOSED'
        WHERE ticket = %s
        RETURNING symbol, order_type, lots, entry_price, mt5_login
    """
    conn = None
    try:
        close_time_utc = to_utc_naive(close_time)
        conn = get_connection()
        cur = conn.cursor()
        cur.execute(query, (
            float(close_price), float(profit), close_time_utc, int(ticket)
        ))
        row = cur.fetchone()
        conn.commit()
        cur.close()
        
        symbol_str = row[0] if row else "N/A"
        dir_str = row[1] if row else "TRADE"
        lots_val = float(row[2]) if row else 0.0
        trade_login = int(row[4]) if (row and len(row) > 4 and row[4] is not None) else fallback_login
        _, _, _, acct_banner = get_account_branding(trade_login)
        
        pnl_val = float(profit)
        pnl_emoji = "🟢" if pnl_val >= 0 else "🔴"
        pnl_sign = "+" if pnl_val >= 0 else ""
        close_time_str = format_pkt_time(close_time_utc, "%Y-%m-%d %I:%M:%S %p")
        
        print("================================================================================")
        print(f"🏁 [TRADE CLOSED | #{trade_login}] Symbol: {symbol_str} | Ticket #{ticket} | Close Price: {close_price} | Realized PnL: {pnl_sign}${pnl_val:.2f} USD {pnl_emoji}")
        print("================================================================================")
        
        if not suppress_discord:
            disc_msg = (
                f"{acct_banner}\n"
                f"🏁 **JANE STREET POSITION CLOSED** 🏁\n\n"
                f"🎫 **Ticket:** `{ticket}`\n"
                f"💱 **Symbol:** `{symbol_str}` ({dir_str} {lots_val:.2f} lots)\n"
                f"💵 **Close Price:** `{close_price:.5f}`\n"
                f"💰 **Realized PnL:** `{pnl_sign}${pnl_val:.2f} USD` {pnl_emoji}\n"
                f"⏱ **Close Time:** `{close_time_str}`\n"
            )
            send_discord_message(disc_msg, login_id=trade_login)
    except Exception as e:
        print(f"Error logging trade exit: {e}")
    finally:
        if conn:
            conn.close()

def update_daily_metrics(date_obj, start_equity, current_equity, max_dd, trades_count, login_id=0):
    """Updates the daily challenge metrics in database for a specific login_id."""
    query = """
        INSERT INTO daily_metrics (trading_date, mt5_login, start_equity, current_equity, max_drawdown_percent, trades_today, updated_at)
        VALUES (%s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
        ON CONFLICT (trading_date, mt5_login) DO UPDATE
        SET start_equity = EXCLUDED.start_equity,
            current_equity = EXCLUDED.current_equity,
            max_drawdown_percent = EXCLUDED.max_drawdown_percent,
            trades_today = EXCLUDED.trades_today,
            updated_at = CURRENT_TIMESTAMP
    """
    def _do_update():
        conn = None
        try:
            conn = get_connection()
            cur = conn.cursor()
            login_val = int(login_id) if login_id else 0
            cur.execute(query, (
                date_obj, login_val,
                float(start_equity), float(current_equity),
                float(max_dd), int(trades_count)
            ))
            conn.commit()
            cur.close()
        except Exception as e:
            if conn:
                conn.rollback()
            raise e
        finally:
            if conn:
                conn.close()

    try:
        execute_with_deadlock_retry(_do_update)
    except Exception as e:
        print(f"Error updating daily metrics: {e}")

def update_scanned_asset(symbol_pair, price_a, price_b, win_rate, z_score, action, login_id=None):
    login_val = resolve_active_login(login_id) or 530316
    query = """
        INSERT INTO scanned_assets (mt5_login, symbol_pair, price_a, price_b, win_rate, z_score, action, updated_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
        ON CONFLICT (mt5_login, symbol_pair) DO UPDATE
        SET price_a = EXCLUDED.price_a,
            price_b = EXCLUDED.price_b,
            win_rate = EXCLUDED.win_rate,
            z_score = EXCLUDED.z_score,
            action = EXCLUDED.action,
            updated_at = CURRENT_TIMESTAMP
    """
    conn = None
    try:
        conn = get_connection()
        cur = conn.cursor()
        cur.execute(query, (
            login_val, symbol_pair,
            float(price_a), float(price_b),
            float(win_rate), float(z_score),
            action
        ))
        conn.commit()
        cur.close()
    except Exception as e:
        print(f"Error updating scanned asset: {e}")
    finally:
        if conn:
            conn.close()


def reset_database_metrics_for_new_account(login_id, equity):
    """
    Syncs database metrics for a connected MT5 account.
    If the account exists in account_states, it RESTORES saved initial balance, peak equity,
    overall drawdown, and daily metrics without resetting history.
    Also inspects MT5 deal history to auto-detect true initial deposit balance.
    """
    today = datetime.date.today()
    conn = None
    try:
        conn = get_connection()
        cur = conn.cursor()
        login_val = int(login_id) if login_id else 0
        if login_val == 0:
            return

        current_equity_val = float(equity)

        # Check if account already exists in account_states history
        cur.execute("""
            SELECT initial_balance, max_equity_peak, overall_drawdown 
            FROM account_states 
            WHERE mt5_login = %s
        """, (login_val,))
        acc_row = cur.fetchone()

        # Attempt to auto-detect true initial deposit from MT5 deal history
        mt5_initial_deposit = None
        try:
            import MetaTrader5 as mt5
            acc_chk = mt5.account_info()
            if acc_chk is not None and int(acc_chk.login) == int(login_val):
                from_date = datetime.datetime(2020, 1, 1)
                to_date = datetime.datetime.now()
                deals = mt5.history_deals_get(from_date, to_date)
                if deals:
                    deposits = sum(d.profit for d in deals if d.entry == 0 and d.profit > 0 and d.type == 2)
                    if deposits > 0:
                        mt5_initial_deposit = float(deposits)
        except Exception:
            pass

        # Preserve saved account history from account_states so switching accounts
        # NEVER zeroes out previously recorded Initial Balance, Peak Equity, Profit, or Drawdown.
        saved_initial = float(acc_row[0]) if (acc_row and acc_row[0] is not None and float(acc_row[0]) > 0) else None
        saved_peak = float(acc_row[1]) if (acc_row and acc_row[1] is not None and float(acc_row[1]) > 0) else None

        initial_balance_val = saved_initial or mt5_initial_deposit or current_equity_val
        max_equity_peak_val = max(saved_peak or initial_balance_val, initial_balance_val, current_equity_val)
        overall_drawdown_val = max(0.0, ((initial_balance_val - current_equity_val) / initial_balance_val) * 100.0) if initial_balance_val > 0 else 0.0

        # Upsert preserved account_states for THIS login
        cur.execute("""
            INSERT INTO account_states (mt5_login, initial_balance, max_equity_peak, overall_drawdown, updated_at)
            VALUES (%s, %s, %s, %s, CURRENT_TIMESTAMP)
            ON CONFLICT (mt5_login) DO UPDATE SET
                initial_balance = EXCLUDED.initial_balance,
                max_equity_peak = GREATEST(account_states.max_equity_peak, EXCLUDED.max_equity_peak),
                overall_drawdown = EXCLUDED.overall_drawdown,
                updated_at = CURRENT_TIMESTAMP
        """, (login_val, initial_balance_val, max_equity_peak_val, overall_drawdown_val))

        # Preserve today's daily_metrics for THIS login if it already exists (avoid wiping DD/trades to 0)
        cur.execute("""
            SELECT start_equity, max_drawdown_percent, trades_today
            FROM daily_metrics
            WHERE trading_date = %s AND mt5_login = %s
        """, (today, login_val))
        daily_row = cur.fetchone()

        if daily_row:
            daily_start_eq = float(daily_row[0]) if (daily_row[0] is not None and float(daily_row[0]) > 0) else current_equity_val
            curr_daily_dd = max(0.0, ((daily_start_eq - current_equity_val) / daily_start_eq) * 100.0) if daily_start_eq > 0 else 0.0
            daily_max_dd = max(float(daily_row[1] or 0.0), curr_daily_dd)
            trades_cnt = int(daily_row[2] or 0)
            cur.execute("""
                UPDATE daily_metrics
                SET current_equity = %s,
                    max_drawdown_percent = %s,
                    updated_at = CURRENT_TIMESTAMP
                WHERE trading_date = %s AND mt5_login = %s
            """, (current_equity_val, daily_max_dd, today, login_val))
        else:
            daily_start_eq = current_equity_val
            daily_max_dd = 0.00
            trades_cnt = 0
            cur.execute("""
                INSERT INTO daily_metrics (trading_date, mt5_login, start_equity, current_equity, max_drawdown_percent, trades_today)
                VALUES (%s, %s, %s, %s, 0.00, 0)
                ON CONFLICT (trading_date, mt5_login) DO NOTHING
            """, (today, login_val, daily_start_eq, current_equity_val))

        # Update bot_state row strictly for THIS login (never touches other running accounts!)
        cur.execute("SELECT id FROM bot_state WHERE mt5_login = %s LIMIT 1", (login_val,))
        if not cur.fetchone():
            conn.commit()
            cur.close()
            conn.close()
            conn = None
            ensure_bot_state_for_login(login_val, initial_balance=initial_balance_val)
            conn = get_connection()
            cur = conn.cursor()

        cur.execute("""
            UPDATE bot_state 
            SET initial_balance = %s, max_equity_peak = %s, equity = %s, 
                drawdown_percent = %s, trades_today = %s, overall_drawdown = %s, updated_at = CURRENT_TIMESTAMP 
            WHERE mt5_login = %s
        """, (initial_balance_val, max_equity_peak_val, current_equity_val, daily_max_dd, trades_cnt, overall_drawdown_val, login_val))

        print(f"Restored/Synced account {login_val}: Initial=${initial_balance_val:.2f}, Peak=${max_equity_peak_val:.2f}, OverallDD={overall_drawdown_val:.2f}%, DailyDD={daily_max_dd:.2f}%, TradesToday={trades_cnt}")

        conn.commit()
        cur.close()
        return {
            "initial_balance": initial_balance_val,
            "max_equity_peak": max_equity_peak_val,
            "overall_drawdown": overall_drawdown_val,
            "daily_start_equity": daily_start_eq,
            "daily_max_dd": daily_max_dd,
            "trades_today": trades_cnt,
        }

    except Exception as e:
        print(f"Error syncing database metrics for account: {e}")
    finally:
        if conn:
            conn.close()




def update_bot_volatility_toggles(vol_enabled: bool, knife_enabled: bool, login_id=None):
    """
    Updates volatility_filter_enabled and knife_protection_enabled in bot_state table for login_id.
    """
    login_val = resolve_active_login(login_id)
    conn = None
    try:
        conn = get_connection()
        cur = conn.cursor()
        if login_val > 0:
            cur.execute("""
                UPDATE bot_state 
                SET volatility_filter_enabled = %s, knife_protection_enabled = %s, updated_at = CURRENT_TIMESTAMP 
                WHERE mt5_login = %s
            """, (bool(vol_enabled), bool(knife_enabled), login_val))
        else:
            cur.execute("""
                UPDATE bot_state 
                SET volatility_filter_enabled = %s, knife_protection_enabled = %s, updated_at = CURRENT_TIMESTAMP 
                WHERE id = (SELECT MIN(id) FROM bot_state)
            """, (bool(vol_enabled), bool(knife_enabled)))
        conn.commit()
        cur.close()
    except Exception as e:
        print(f"Error updating bot volatility toggles in database: {e}")
        if conn:
            conn.rollback()
    finally:
        if conn:
            conn.close()


def update_smc_telemetry(
    symbol_pair: str,
    m15_bias: str,
    sweep_status: str,
    sweep_price: float,
    choch_status: str,
    choch_price: float,
    fvg_status: str,
    fvg_bounds_json: str,
    rejection_status: str,
    action: str,
    retest_status: str = "FAIL ⚪",
    s6_status: str = "FAIL ⚪",
    s7_status: str = "FAIL ⚪",
    s8_status: str = "FAIL ⚪",
    s9_status: str = "FAIL ⚪",
    login_id=None
):
    """Upserts real-time 9-step Pure SMC telemetry scoped by (mt5_login, symbol_pair)."""
    login_val = resolve_active_login(login_id) or 530316
    conn = None
    try:
        conn = get_connection()
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO smc_telemetry (
                mt5_login, symbol_pair, m15_bias, sweep_status, sweep_price, choch_status, choch_price, 
                fvg_status, fvg_bounds_json, rejection_status, action, retest_status, 
                s6_status, s7_status, s8_status, s9_status, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
            ON CONFLICT (mt5_login, symbol_pair) DO UPDATE SET
                m15_bias = EXCLUDED.m15_bias,
                sweep_status = EXCLUDED.sweep_status,
                sweep_price = EXCLUDED.sweep_price,
                choch_status = EXCLUDED.choch_status,
                choch_price = EXCLUDED.choch_price,
                fvg_status = EXCLUDED.fvg_status,
                fvg_bounds_json = EXCLUDED.fvg_bounds_json,
                rejection_status = EXCLUDED.rejection_status,
                action = EXCLUDED.action,
                retest_status = EXCLUDED.retest_status,
                s6_status = EXCLUDED.s6_status,
                s7_status = EXCLUDED.s7_status,
                s8_status = EXCLUDED.s8_status,
                s9_status = EXCLUDED.s9_status,
                updated_at = CURRENT_TIMESTAMP
        """, (
            login_val, symbol_pair, m15_bias, sweep_status, sweep_price, choch_status, choch_price, 
            fvg_status, fvg_bounds_json, rejection_status, action, retest_status, 
            s6_status, s7_status, s8_status, s9_status
        ))
        conn.commit()
        cur.close()
    except Exception:
        if conn:
            conn.rollback()
    finally:
        if conn:
            conn.close()

def get_smc_telemetry(symbol_pair: str, login_id=None) -> dict:
    """Fetches latest 9-step Pure SMC telemetry scoped by login_id."""
    login_val = resolve_active_login(login_id)
    conn = None
    try:
        conn = get_connection()
        cur = conn.cursor()
        if login_val > 0:
            cur.execute("""
                SELECT symbol_pair, m15_bias, sweep_status, sweep_price, choch_status, choch_price, 
                       fvg_status, fvg_bounds_json, rejection_status, action, updated_at,
                       retest_status, s6_status, s7_status, s8_status, s9_status
                FROM smc_telemetry
                WHERE mt5_login = %s AND (symbol_pair = %s OR symbol_pair ILIKE %s)
                ORDER BY updated_at DESC LIMIT 1
            """, (login_val, symbol_pair, f"%{symbol_pair}%"))
        else:
            cur.execute("""
                SELECT symbol_pair, m15_bias, sweep_status, sweep_price, choch_status, choch_price, 
                       fvg_status, fvg_bounds_json, rejection_status, action, updated_at,
                       retest_status, s6_status, s7_status, s8_status, s9_status
                FROM smc_telemetry
                WHERE symbol_pair = %s OR symbol_pair ILIKE %s
                ORDER BY updated_at DESC LIMIT 1
            """, (symbol_pair, f"%{symbol_pair}%"))
        row = cur.fetchone()
        if not row:
            if login_val > 0:
                cur.execute("""
                    SELECT symbol_pair, m15_bias, sweep_status, sweep_price, choch_status, choch_price, 
                           fvg_status, fvg_bounds_json, rejection_status, action, updated_at,
                           retest_status, s6_status, s7_status, s8_status, s9_status
                    FROM smc_telemetry
                    WHERE mt5_login = %s
                    ORDER BY updated_at DESC LIMIT 1
                """, (login_val,))
            else:
                cur.execute("""
                    SELECT symbol_pair, m15_bias, sweep_status, sweep_price, choch_status, choch_price, 
                           fvg_status, fvg_bounds_json, rejection_status, action, updated_at,
                           retest_status, s6_status, s7_status, s8_status, s9_status
                    FROM smc_telemetry
                    ORDER BY updated_at DESC LIMIT 1
                """)
            row = cur.fetchone()
        cur.close()
        if row:
            raw_fvg = row[7] or "[]"
            candles_list = []
            try:
                import json
                p = json.loads(raw_fvg) if isinstance(raw_fvg, str) else raw_fvg
                if isinstance(p, dict) and "candles" in p and isinstance(p["candles"], list):
                    candles_list = p["candles"]
            except Exception:
                pass
            return {
                "symbol_pair": row[0] or symbol_pair,
                "m15_bias": row[1] or "NEUTRAL ⚪",
                "sweep_status": row[2] or "FAIL ⚪ (Scanning)",
                "sweep_price": float(row[3] or 0.0),
                "choch_status": row[4] or "FAIL ⚪ (Scanning)",
                "choch_price": float(row[5] or 0.0),
                "fvg_status": row[6] or "FAIL ⚪ (Scanning)",
                "fvg_bounds_json": raw_fvg,
                "candles": candles_list,
                "rejection_status": row[8] or "FAIL ⚪ (Scanning)",
                "action": row[9] or "NONE",
                "updated_at": str(row[10]) if row[10] else "",
                "retest_status": row[11] if len(row) > 11 and row[11] else (row[6] or "FAIL ⚪"),
                "s6_status": row[12] if len(row) > 12 and row[12] else (row[8] or "FAIL ⚪"),
                "s7_status": row[13] if len(row) > 13 and row[13] else "FAIL ⚪",
                "s8_status": row[14] if len(row) > 14 and row[14] else "PASS 🟢 ($0.75 Fixed)",
                "s9_status": row[15] if len(row) > 15 and row[15] else "FAIL ⚪ (Min 2.0R)"
            }
    except Exception:
        pass
    finally:
        if conn:
            conn.close()
    return {
        "symbol_pair": symbol_pair,
        "m15_bias": "NEUTRAL ⚪",
        "sweep_status": "FAIL ⚪ (Scanning Sweeps)",
        "choch_status": "FAIL ⚪ (Scanning CHoCH)",
        "sweep_price": 0.0,
        "choch_price": 0.0,
        "fvg_status": "FAIL ⚪ (Scanning FVGs)",
        "fvg_bounds_json": "[]",
        "candles": [],
        "rejection_status": "FAIL ⚪ (Scanning Rejection)",
        "action": "NONE",
        "updated_at": "",
        "retest_status": "FAIL ⚪",
        "s6_status": "FAIL ⚪",
        "s7_status": "FAIL ⚪",
        "s8_status": "PASS 🟢 ($0.75 Fixed)",
        "s9_status": "FAIL ⚪ (Min 2.0R)"
    }


# ── MT5 ACCOUNTS & MASTER BOT ENGINE CONTROL HELPERS ─────────────────────────

def get_mt5_accounts():
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("""
            SELECT id, login, server, account_name, account_type, is_active, balance, equity, currency, company,
                   updated_at, account_label, capital_usd, terminal_path
            FROM mt5_accounts
            ORDER BY capital_usd DESC NULLS LAST, is_active DESC, updated_at DESC
        """)
        rows = cur.fetchall()
        accounts = []
        for r in rows:
            accounts.append({
                "id": r[0],
                "login": r[1],
                "server": r[2],
                "account_name": r[3],
                "account_type": r[4],
                "is_active": bool(r[5]),
                "balance": float(r[6] or 0.0),
                "equity": float(r[7] or 0.0),
                "currency": r[8] or "USD",
                "company": r[9] or "",
                "updated_at": str(r[10]) if r[10] else "",
                "account_label": r[11] or r[3] or f"MT5 #{r[1]}",
                "capital_usd": float(r[12] or r[6] or 10000.0),
                "terminal_path": r[13] or "",
            })
        cur.close()
        return accounts
    except Exception as e:
        logger.error(f"Error fetching mt5_accounts: {e}")
        return []
    finally:
        if conn: conn.close()

def save_or_update_mt5_account(login, server, password="", account_name="MT5 Account", account_type="DEMO", is_active=False, balance=0.0, equity=0.0, currency="USD", company="", account_label=None, capital_usd=None, terminal_path=None, deactivate_others=False):
    conn = get_connection()
    try:
        cur = conn.cursor()
        if is_active and deactivate_others:
            cur.execute("UPDATE mt5_accounts SET is_active = FALSE WHERE is_active = TRUE AND login != %s", (int(login),))
        cur.execute("""
            INSERT INTO mt5_accounts (login, server, password, account_name, account_type, is_active, balance, equity, currency, company, account_label, capital_usd, terminal_path, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
            ON CONFLICT (login) DO UPDATE SET
                server = EXCLUDED.server,
                password = CASE WHEN EXCLUDED.password IS NOT NULL AND EXCLUDED.password != '' THEN EXCLUDED.password ELSE mt5_accounts.password END,
                account_name = CASE WHEN EXCLUDED.account_name IS NOT NULL AND EXCLUDED.account_name != '' THEN EXCLUDED.account_name ELSE mt5_accounts.account_name END,
                account_type = EXCLUDED.account_type,
                is_active = EXCLUDED.is_active,
                balance = EXCLUDED.balance,
                equity = EXCLUDED.equity,
                currency = EXCLUDED.currency,
                company = EXCLUDED.company,
                account_label = COALESCE(NULLIF(EXCLUDED.account_label, ''), mt5_accounts.account_label),
                capital_usd = COALESCE(NULLIF(EXCLUDED.capital_usd, 0), mt5_accounts.capital_usd),
                terminal_path = COALESCE(NULLIF(EXCLUDED.terminal_path, ''), mt5_accounts.terminal_path),
                updated_at = CURRENT_TIMESTAMP
        """, (
            int(login), server, password, account_name, account_type, is_active,
            float(balance), float(equity), currency, company,
            account_label, float(capital_usd) if capital_usd else None, terminal_path
        ))
        conn.commit()
        cur.close()
    except Exception as e:
        logger.error(f"Error saving mt5_account {login}: {e}")
    finally:
        if conn: conn.close()

def set_target_mt5_login(login: int, for_login=None):
    conn = get_connection()
    try:
        cur = conn.cursor()
        scope_login = resolve_active_login(for_login)
        if scope_login > 0:
            cur.execute("UPDATE bot_state SET target_login = %s WHERE mt5_login = %s", (int(login), scope_login))
        else:
            cur.execute("UPDATE bot_state SET target_login = %s WHERE id = (SELECT MIN(id) FROM bot_state)", (int(login),))
        conn.commit()
        cur.close()
    except Exception as e:
        logger.error(f"Error setting target_login {login}: {e}")
    finally:
        if conn: conn.close()

def get_target_mt5_login(login_id=None):
    conn = get_connection()
    try:
        cur = conn.cursor()
        scope_login = resolve_active_login(login_id)
        if scope_login > 0:
            cur.execute("SELECT target_login FROM bot_state WHERE mt5_login = %s LIMIT 1", (scope_login,))
        else:
            cur.execute("SELECT target_login FROM bot_state ORDER BY id ASC LIMIT 1")
        row = cur.fetchone()
        cur.close()
        return int(row[0]) if (row and row[0] is not None) else None
    except Exception as e:
        logger.error(f"Error getting target_login: {e}")
        return None
    finally:
        if conn: conn.close()

def clear_target_mt5_login(login_id=None):
    conn = get_connection()
    try:
        cur = conn.cursor()
        scope_login = resolve_active_login(login_id)
        if scope_login > 0:
            cur.execute("UPDATE bot_state SET target_login = NULL WHERE mt5_login = %s", (scope_login,))
        else:
            cur.execute("UPDATE bot_state SET target_login = NULL WHERE id = (SELECT MIN(id) FROM bot_state)")
        conn.commit()
        cur.close()
    except Exception as e:
        logger.error(f"Error clearing target_login: {e}")
    finally:
        if conn: conn.close()

def get_bot_running_state(login_id=None) -> bool:
    conn = get_connection()
    try:
        cur = conn.cursor()
        scope_login = resolve_active_login(login_id)
        if scope_login > 0:
            cur.execute("SELECT is_bot_running FROM bot_state WHERE mt5_login = %s LIMIT 1", (scope_login,))
        else:
            cur.execute("SELECT is_bot_running FROM bot_state ORDER BY id ASC LIMIT 1")
        row = cur.fetchone()
        cur.close()
        return bool(row[0]) if (row and row[0] is not None) else True
    except Exception:
        return True
    finally:
        if conn: conn.close()

def set_bot_running_state(is_running: bool, login_id=None):
    conn = get_connection()
    try:
        cur = conn.cursor()
        scope_login = resolve_active_login(login_id)
        status_txt = "RUNNING (Active)" if is_running else "ENGINE STOPPED 🛑 (Standby)"
        if scope_login > 0:
            cur.execute("UPDATE bot_state SET is_bot_running = %s, system_status = %s, updated_at = CURRENT_TIMESTAMP WHERE mt5_login = %s", (bool(is_running), status_txt, scope_login))
        else:
            cur.execute("UPDATE bot_state SET is_bot_running = %s, system_status = %s, updated_at = CURRENT_TIMESTAMP WHERE id = (SELECT MIN(id) FROM bot_state)", (bool(is_running), status_txt))
        conn.commit()
        cur.close()
    except Exception as e:
        logger.error(f"Error setting is_bot_running {is_running}: {e}")
    finally:
        if conn: conn.close()

if __name__ == "__main__":
    initialize_database()
