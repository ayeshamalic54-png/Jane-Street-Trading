import { pool } from "@workspace/db";
import { logger } from "./logger";

export async function initDb(): Promise<void> {
  const statements = [
    `CREATE TABLE IF NOT EXISTS bot_state (
      id SERIAL PRIMARY KEY,
      active_pair VARCHAR(50) NOT NULL DEFAULT 'EURUSD/GBPUSD',
      system_status VARCHAR(50) NOT NULL DEFAULT 'BOT OFFLINE',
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
      risk_limits_enabled BOOLEAN DEFAULT TRUE,
      last_heartbeat TIMESTAMP,
      updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )`,
    `CREATE TABLE IF NOT EXISTS trades (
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
    )`,
    `CREATE TABLE IF NOT EXISTS signals (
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
    )`,
    `CREATE TABLE IF NOT EXISTS fvg_zones (
      id SERIAL PRIMARY KEY,
      symbol VARCHAR(50) NOT NULL,
      zone_type VARCHAR(30) NOT NULL,
      low_price NUMERIC(15, 5) NOT NULL,
      high_price NUMERIC(15, 5) NOT NULL,
      updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )`,
    `CREATE TABLE IF NOT EXISTS daily_metrics (
      trading_date DATE PRIMARY KEY,
      start_equity NUMERIC(15, 2) NOT NULL,
      current_equity NUMERIC(15, 2) NOT NULL,
      max_drawdown_percent NUMERIC(5, 2) DEFAULT 0.00,
      trades_today INTEGER DEFAULT 0,
      updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )`,
    `CREATE TABLE IF NOT EXISTS trade_commands (
      id SERIAL PRIMARY KEY,
      symbol VARCHAR(20) NOT NULL,
      direction VARCHAR(10) NOT NULL,
      lots NUMERIC(10, 2) NOT NULL,
      sl_pips NUMERIC(6, 1),
      tp_pips NUMERIC(6, 1),
      comment VARCHAR(100),
      status VARCHAR(20) DEFAULT 'PENDING',
      executed_at TIMESTAMP,
      error_msg TEXT,
      created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )`,
    `CREATE TABLE IF NOT EXISTS manual_commands (
      id SERIAL PRIMARY KEY,
      symbol VARCHAR(20) NOT NULL,
      direction VARCHAR(10) NOT NULL,
      lots NUMERIC(10, 2) NOT NULL,
      sl_pips NUMERIC(6, 1),
      tp_pips NUMERIC(6, 1),
      comment VARCHAR(100),
      status VARCHAR(20) DEFAULT 'PENDING',
      error_msg TEXT,
      created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
      updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )`,
    `CREATE TABLE IF NOT EXISTS scanned_assets (
      symbol_pair VARCHAR(100) PRIMARY KEY,
      price_a NUMERIC(15, 5),
      price_b NUMERIC(15, 5),
      win_rate NUMERIC(5, 2),
      z_score NUMERIC(10, 4),
      action VARCHAR(20),
      updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )`,
    `ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS metrics_reset_at TIMESTAMP DEFAULT NULL`,
    `ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS m1_ltf_enabled BOOLEAN DEFAULT FALSE`,
    `ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS mt5_login BIGINT DEFAULT NULL`,
    `ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS account_label VARCHAR(100) DEFAULT NULL`,
    `ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS max_drawdown_limit NUMERIC(5, 2) DEFAULT 2.50`,
    `ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS max_daily_drawdown_pct NUMERIC(5, 2) DEFAULT 3.00`,
    `ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS halt_drawdown_limit NUMERIC(5, 2) DEFAULT 1.00`,
    `CREATE UNIQUE INDEX IF NOT EXISTS bot_state_mt5_login_uniq ON bot_state(mt5_login)`,
    `CREATE TABLE IF NOT EXISTS mt5_accounts (
      login BIGINT PRIMARY KEY,
      password TEXT NOT NULL,
      server VARCHAR(100) NOT NULL,
      account_type VARCHAR(20) NOT NULL DEFAULT 'DEMO',
      is_active BOOLEAN DEFAULT FALSE,
      balance NUMERIC(15, 2) DEFAULT 0,
      equity NUMERIC(15, 2) DEFAULT 0,
      account_label VARCHAR(100) DEFAULT NULL,
      capital_usd NUMERIC(15, 2) DEFAULT 10000,
      terminal_path TEXT DEFAULT NULL,
      created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
      updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )`,
    `ALTER TABLE mt5_accounts ADD COLUMN IF NOT EXISTS account_label VARCHAR(100) DEFAULT NULL`,
    `ALTER TABLE mt5_accounts ADD COLUMN IF NOT EXISTS capital_usd NUMERIC(15, 2) DEFAULT 10000`,
    `ALTER TABLE mt5_accounts ADD COLUMN IF NOT EXISTS terminal_path TEXT DEFAULT NULL`,
    `CREATE TABLE IF NOT EXISTS smc_telemetry (
      mt5_login BIGINT NOT NULL DEFAULT 0,
      symbol_pair VARCHAR(100) NOT NULL,
      symbol VARCHAR(50) NOT NULL,
      timeframe VARCHAR(20) DEFAULT 'M15/M5',
      trend VARCHAR(50) DEFAULT 'RANGING',
      htf_bias VARCHAR(50) DEFAULT 'NEUTRAL',
      last_event VARCHAR(100) DEFAULT 'NONE',
      event_price NUMERIC(15, 5) DEFAULT 0,
      fvg_type VARCHAR(50) DEFAULT 'NONE',
      fvg_zone VARCHAR(100) DEFAULT 'NONE',
      sl_level NUMERIC(15, 5) DEFAULT 0,
      tp_level NUMERIC(15, 5) DEFAULT 0,
      confidence NUMERIC(5, 2) DEFAULT 0,
      status VARCHAR(100) DEFAULT 'SCANNING',
      updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
      PRIMARY KEY (mt5_login, symbol_pair)
    )`,
    `ALTER TABLE trades ADD COLUMN IF NOT EXISTS mt5_login BIGINT DEFAULT NULL`,
    `ALTER TABLE signals ADD COLUMN IF NOT EXISTS mt5_login BIGINT DEFAULT NULL`,
    `ALTER TABLE signals ADD COLUMN IF NOT EXISTS account_label VARCHAR(100) DEFAULT NULL`,
    `ALTER TABLE signals ADD COLUMN IF NOT EXISTS entry_price NUMERIC(15, 5) DEFAULT NULL`,
    `ALTER TABLE signals ADD COLUMN IF NOT EXISTS sl NUMERIC(15, 5) DEFAULT NULL`,
    `ALTER TABLE signals ADD COLUMN IF NOT EXISTS tp NUMERIC(15, 5) DEFAULT NULL`,
    `ALTER TABLE signals ADD COLUMN IF NOT EXISTS signal_lots NUMERIC(10, 2) DEFAULT NULL`,
    `ALTER TABLE signals ADD COLUMN IF NOT EXISTS execution_mode VARCHAR(20) DEFAULT NULL`,
    `ALTER TABLE signals ADD COLUMN IF NOT EXISTS signal_status VARCHAR(20) DEFAULT NULL`,
    `ALTER TABLE signals ADD COLUMN IF NOT EXISTS close_price NUMERIC(15, 5) DEFAULT NULL`,
    `ALTER TABLE signals ADD COLUMN IF NOT EXISTS simulated_profit NUMERIC(15, 2) DEFAULT NULL`,
    `ALTER TABLE signals ADD COLUMN IF NOT EXISTS closed_at TIMESTAMP DEFAULT NULL`,
    `ALTER TABLE signals ADD COLUMN IF NOT EXISTS tp1 NUMERIC(15, 5) DEFAULT NULL`,
    `ALTER TABLE signals ADD COLUMN IF NOT EXISTS tp1_hit BOOLEAN DEFAULT FALSE`,
    `ALTER TABLE signals ADD COLUMN IF NOT EXISTS tp1_profit NUMERIC(15, 2) DEFAULT NULL`,
    `ALTER TABLE signals ADD COLUMN IF NOT EXISTS tp1_hit_at TIMESTAMP DEFAULT NULL`,
    `ALTER TABLE signals ADD COLUMN IF NOT EXISTS exit_reason VARCHAR(160) DEFAULT NULL`,
    `ALTER TABLE fvg_zones ADD COLUMN IF NOT EXISTS mt5_login BIGINT DEFAULT NULL`,
    `ALTER TABLE trade_commands ADD COLUMN IF NOT EXISTS mt5_login BIGINT DEFAULT NULL`,
    `ALTER TABLE manual_commands ADD COLUMN IF NOT EXISTS mt5_login BIGINT DEFAULT NULL`,
    `ALTER TABLE daily_metrics ADD COLUMN IF NOT EXISTS mt5_login BIGINT NOT NULL DEFAULT 0`,
    `ALTER TABLE scanned_assets ADD COLUMN IF NOT EXISTS mt5_login BIGINT NOT NULL DEFAULT 0`,
    `ALTER TABLE smc_telemetry ADD COLUMN IF NOT EXISTS mt5_login BIGINT NOT NULL DEFAULT 0`,
    `ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS enabled_symbols TEXT DEFAULT NULL`,
  ];

  const client = await pool.connect();
  client.on("error", (err) => {
    logger.warn({ err }, "initDb pg client error");
  });
  try {
    // Fast lock-free schema check: skip all 35 DDL statements when tables & migrated columns already exist
    const checkRes = await client.query(`
      SELECT
        (SELECT COUNT(DISTINCT table_name)::int FROM information_schema.tables
         WHERE table_schema = 'public'
           AND table_name IN ('bot_state','trades','signals','fvg_zones','daily_metrics','trade_commands','manual_commands','scanned_assets','mt5_accounts','smc_telemetry')) AS tbl_cnt,
        EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='public' AND table_name='bot_state' AND column_name='halt_drawdown_limit') AS has_bs_col,
        EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='public' AND table_name='bot_state' AND column_name='enabled_symbols') AS has_filter_col,
        EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='public' AND table_name='signals' AND column_name='exit_reason') AS has_sig_col,
        EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='public' AND table_name='smc_telemetry' AND column_name='mt5_login') AS has_tel_col
    `);
    const row = checkRes.rows?.[0];
    if (row && Number(row.tbl_cnt) >= 10 && row.has_bs_col && row.has_filter_col && row.has_sig_col && row.has_tel_col) {
      logger.info("Database schema verified (lock-free fast path)");
      return;
    }

    await client.query(`SET lock_timeout = '4000'`);
    for (const sql of statements) {
      await client.query(sql);
    }
    logger.info("Database tables ready");
  } catch (err) {
    logger.error({ err }, "Failed to initialize database tables");
    throw err;
  } finally {
    client.release();
  }
}
