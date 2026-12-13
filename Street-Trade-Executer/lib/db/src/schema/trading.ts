import { pgTable, bigint, varchar, numeric, timestamp, serial, integer, date, boolean, text, doublePrecision } from "drizzle-orm/pg-core";

export const tradesTable = pgTable("trades", {
  ticket: bigint("ticket", { mode: "number" }).primaryKey(),
  symbol: varchar("symbol", { length: 50 }).notNull(),
  orderType: varchar("order_type", { length: 10 }).notNull(),
  lots: numeric("lots", { precision: 10, scale: 2 }).notNull(),
  entryPrice: numeric("entry_price", { precision: 15, scale: 5 }).notNull(),
  closePrice: numeric("close_price", { precision: 15, scale: 5 }),
  profit: numeric("profit", { precision: 15, scale: 2 }),
  entryTime: timestamp("entry_time").notNull(),
  closeTime: timestamp("close_time"),
  status: varchar("status", { length: 20 }).notNull().default("OPEN"),
  comment: varchar("comment", { length: 100 }),
  signalId: integer("signal_id"),
  sl: numeric("sl", { precision: 15, scale: 5 }),
  tp: numeric("tp", { precision: 15, scale: 5 }),
  mt5Login: bigint("mt5_login", { mode: "number" }),
});

export const signalsTable = pgTable("signals", {
  id: serial("id").primaryKey(),
  timestamp: timestamp("timestamp").defaultNow(),
  symbolA: varchar("symbol_a", { length: 50 }).notNull(),
  symbolB: varchar("symbol_b", { length: 50 }).notNull(),
  priceA: numeric("price_a", { precision: 15, scale: 5 }).notNull(),
  priceB: numeric("price_b", { precision: 15, scale: 5 }).notNull(),
  beta: numeric("beta", { precision: 15, scale: 5 }).notNull(),
  alpha: numeric("alpha", { precision: 15, scale: 5 }).notNull(),
  zScore: numeric("z_score", { precision: 10, scale: 4 }).notNull(),
  obi: numeric("obi", { precision: 10, scale: 4 }).notNull(),
  action: varchar("action", { length: 20 }).notNull(),
  entryPrice: numeric("entry_price", { precision: 15, scale: 5 }),
  sl: numeric("sl", { precision: 15, scale: 5 }),
  tp1: numeric("tp1", { precision: 15, scale: 5 }),
  tp: numeric("tp", { precision: 15, scale: 5 }),
  signalLots: numeric("signal_lots", { precision: 10, scale: 2 }),
  executionMode: varchar("execution_mode", { length: 20 }),
  signalStatus: varchar("signal_status", { length: 20 }),
  tp1Hit: boolean("tp1_hit").default(false),
  tp1Profit: numeric("tp1_profit", { precision: 15, scale: 2 }),
  tp1HitAt: timestamp("tp1_hit_at"),
  exitReason: varchar("exit_reason", { length: 160 }),
  closePrice: numeric("close_price", { precision: 15, scale: 5 }),
  simulatedProfit: numeric("simulated_profit", { precision: 15, scale: 2 }),
  closedAt: timestamp("closed_at"),
  mt5Login: bigint("mt5_login", { mode: "number" }),
  accountLabel: varchar("account_label", { length: 100 }),
});

export const dailyMetricsTable = pgTable("daily_metrics", {
  tradingDate: date("trading_date").notNull(),
  mt5Login: bigint("mt5_login", { mode: "number" }).default(0),
  startEquity: numeric("start_equity", { precision: 15, scale: 2 }).notNull(),
  currentEquity: numeric("current_equity", { precision: 15, scale: 2 }).notNull(),
  maxDrawdownPercent: numeric("max_drawdown_percent", { precision: 5, scale: 2 }).default("0.00"),
  tradesToday: integer("trades_today").default(0),
  botId: integer("bot_id").default(1),
  updatedAt: timestamp("updated_at").defaultNow(),
});

export const botStateTable = pgTable("bot_state", {
  id: serial("id").primaryKey(),
  mt5Login: bigint("mt5_login", { mode: "number" }),
  targetLogin: bigint("target_login", { mode: "number" }),
  accountLabel: varchar("account_label", { length: 100 }).default("BG-10K CORE"),
  isBotRunning: boolean("is_bot_running").default(true),
  activePair: varchar("active_pair", { length: 50 }).notNull().default("EURUSD/GBPUSD"),
  systemStatus: varchar("system_status", { length: 150 }).notNull().default("BOT OFFLINE"),
  equity: numeric("equity", { precision: 15, scale: 2 }).default("0"),
  drawdownPercent: numeric("drawdown_percent", { precision: 5, scale: 2 }).default("0"),
  floatingProfit: numeric("floating_profit", { precision: 15, scale: 2 }).default("0"),
  zScore: numeric("z_score", { precision: 10, scale: 4 }).default("0"),
  hedgeRatio: numeric("hedge_ratio", { precision: 10, scale: 4 }).default("0"),
  obiA: numeric("obi_a", { precision: 10, scale: 4 }).default("0"),
  obiB: numeric("obi_b", { precision: 10, scale: 4 }).default("0"),
  tradesToday: integer("trades_today").default(0),
  slPips: numeric("sl_pips", { precision: 6, scale: 1 }).default("10"),
  tpPips: numeric("tp_pips", { precision: 6, scale: 1 }).default("20"),
  smcEnabled: boolean("smc_enabled").default(true),
  autoExecute: boolean("auto_execute").default(true),
  cryptoEnabled: boolean("crypto_enabled").default(false),
  metalsEnabled: boolean("metals_enabled").default(true),
  forexEnabled: boolean("forex_enabled").default(true),
  indicesEnabled: boolean("indices_enabled").default(true),
  stocksEnabled: boolean("stocks_enabled").default(false),
  m1LtfEnabled: boolean("m1_ltf_enabled").default(false),
  enabledSymbols: text("enabled_symbols"),
  riskLimitsEnabled: boolean("risk_limits_enabled").default(true),
  knifeProtectionEnabled: boolean("knife_protection_enabled").default(false),
  obiEnabled: boolean("obi_enabled").default(false),
  volatilityFilterEnabled: boolean("volatility_filter_enabled").default(false),
  zEntryThreshold: numeric("z_entry_threshold", { precision: 4, scale: 2 }).default("2.00"),
  defaultLots: numeric("default_lots", { precision: 5, scale: 2 }).default("0.01"),
  maxTrades: integer("max_trades").default(30),
  adminUsername: varchar("admin_username", { length: 50 }).default("wasee"),
  adminPassword: varchar("admin_password", { length: 100 }).default("AWais1133@"),
  userPassword: varchar("user_password", { length: 100 }).default("user123"),
  initialBalance: numeric("initial_balance", { precision: 15, scale: 2 }).default("10000.00"),
  overallDrawdown: numeric("overall_drawdown", { precision: 5, scale: 2 }).default("0.00"),
  maxEquityPeak: numeric("max_equity_peak", { precision: 15, scale: 2 }).default("10000.00"),
  haltDrawdownLimit: numeric("halt_drawdown_limit", { precision: 5, scale: 2 }).default("1.00"),
  maxDrawdownLimit: numeric("max_drawdown_limit", { precision: 5, scale: 2 }).default("2.50"),
  sessionGuardEnabled: boolean("session_guard_enabled").default(true),
  sessionStartHour: doublePrecision("session_start_hour").default(12.0),
  sessionEndHour: doublePrecision("session_end_hour").default(16.0),
  session2Enabled: boolean("session2_enabled").default(true),
  session2StartHour: doublePrecision("session2_start_hour").default(18.0),
  session2EndHour: doublePrecision("session2_end_hour").default(22.0),
  metricsResetAt: timestamp("metrics_reset_at"),
  lastHeartbeat: timestamp("last_heartbeat"),
  updatedAt: timestamp("updated_at").defaultNow(),
});

export const tradeCommandsTable = pgTable("trade_commands", {
  id: serial("id").primaryKey(),
  symbol: varchar("symbol", { length: 50 }).notNull(),
  direction: varchar("direction", { length: 10 }).notNull(),
  lots: numeric("lots", { precision: 10, scale: 2 }).notNull(),
  slPips: numeric("sl_pips", { precision: 6, scale: 1 }),
  tpPips: numeric("tp_pips", { precision: 6, scale: 1 }),
  comment: varchar("comment", { length: 100 }),
  status: varchar("status", { length: 20 }).notNull().default("PENDING"),
  createdAt: timestamp("created_at").defaultNow(),
  executedAt: timestamp("executed_at"),
  errorMsg: text("error_msg"),
  mt5Login: bigint("mt5_login", { mode: "number" }).default(530316),
});

export const fvgZonesTable = pgTable("fvg_zones", {
  id: serial("id").primaryKey(),
  symbol: varchar("symbol", { length: 50 }).notNull(),
  zoneType: varchar("zone_type", { length: 30 }).notNull(),
  lowPrice: numeric("low_price", { precision: 15, scale: 5 }).notNull(),
  highPrice: numeric("high_price", { precision: 15, scale: 5 }).notNull(),
  mt5Login: bigint("mt5_login", { mode: "number" }).default(530316),
  updatedAt: timestamp("updated_at").defaultNow(),
});

export type Trade = typeof tradesTable.$inferSelect;
export type Signal = typeof signalsTable.$inferSelect;
export type DailyMetric = typeof dailyMetricsTable.$inferSelect;
export type BotState = typeof botStateTable.$inferSelect;
export type TradeCommand = typeof tradeCommandsTable.$inferSelect;
export type FvgZone = typeof fvgZonesTable.$inferSelect;

export const scannedAssetsTable = pgTable("scanned_assets", {
  mt5Login: bigint("mt5_login", { mode: "number" }).notNull().default(530316),
  symbolPair: varchar("symbol_pair", { length: 100 }).notNull(),
  priceA: numeric("price_a", { precision: 15, scale: 5 }),
  priceB: numeric("price_b", { precision: 15, scale: 5 }),
  winRate: numeric("win_rate", { precision: 5, scale: 2 }),
  zScore: numeric("z_score", { precision: 10, scale: 4 }),
  action: varchar("action", { length: 20 }),
  updatedAt: timestamp("updated_at").defaultNow(),
});

export type ScannedAsset = typeof scannedAssetsTable.$inferSelect;


export const mt5AccountsTable = pgTable("mt5_accounts", {
  id: serial("id").primaryKey(),
  login: bigint("login", { mode: "number" }).notNull().unique(),
  server: varchar("server", { length: 255 }).notNull(),
  password: varchar("password", { length: 255 }),
  accountName: varchar("account_name", { length: 255 }).default("MT5 Account"),
  accountLabel: varchar("account_label", { length: 100 }),
  capitalUsd: numeric("capital_usd", { precision: 15, scale: 2 }).default("10000.00"),
  terminalPath: text("terminal_path"),
  accountType: varchar("account_type", { length: 50 }).default("DEMO"),
  isActive: boolean("is_active").default(false),
  balance: numeric("balance", { precision: 15, scale: 2 }).default("0"),
  equity: numeric("equity", { precision: 15, scale: 2 }).default("0"),
  currency: varchar("currency", { length: 10 }).default("USD"),
  company: varchar("company", { length: 255 }),
  updatedAt: timestamp("updated_at").defaultNow(),
});

export const smcTelemetryTable = pgTable("smc_telemetry", {
  mt5Login: bigint("mt5_login", { mode: "number" }).notNull().default(530316),
  symbolPair: varchar("symbol_pair", { length: 100 }).notNull(),
  m15Bias: varchar("m15_bias", { length: 100 }),
  sweepStatus: varchar("sweep_status", { length: 100 }),
  sweepPrice: numeric("sweep_price", { precision: 15, scale: 5 }),
  chochStatus: varchar("choch_status", { length: 100 }),
  chochPrice: numeric("choch_price", { precision: 15, scale: 5 }),
  fvgStatus: varchar("fvg_status", { length: 100 }),
  fvgBoundsJson: text("fvg_bounds_json"),
  rejectionStatus: varchar("rejection_status", { length: 100 }),
  action: varchar("action", { length: 50 }),
  retestStatus: varchar("retest_status", { length: 100 }),
  s6Status: varchar("s6_status", { length: 100 }),
  s7Status: varchar("s7_status", { length: 100 }),
  s8Status: varchar("s8_status", { length: 100 }),
  s9Status: varchar("s9_status", { length: 100 }),
  updatedAt: timestamp("updated_at").defaultNow(),
});

export type SmcTelemetry = typeof smcTelemetryTable.$inferSelect;

