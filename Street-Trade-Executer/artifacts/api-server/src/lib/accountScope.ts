import type { Request } from "express";
import { db } from "@workspace/db";
import { botStateTable, mt5AccountsTable } from "@workspace/db";
import { asc, desc, eq, sql } from "drizzle-orm";
import { ensureSessionGuardColumns } from "./sessionGuard";
import { ensureAssetFilterColumn } from "./assetFilters";

export function parseLoginParam(raw: unknown): number | null {
  if (raw === undefined || raw === null || raw === "") return null;
  const n = Number(Array.isArray(raw) ? raw[0] : raw);
  return Number.isInteger(n) && n > 0 ? n : null;
}

export function extractRequestLogin(req: Request): number | null {
  return (
    parseLoginParam(req.query?.login) ??
    parseLoginParam((req.body as any)?.login) ??
    parseLoginParam(req.header("x-mt5-login"))
  );
}

export async function resolveScopedBotState(requestedLogin?: number | null) {
  await ensureSessionGuardColumns();
  await ensureAssetFilterColumn();

  if (requestedLogin && requestedLogin > 0) {
    const exactRows = await db
      .select()
      .from(botStateTable)
      .where(eq(botStateTable.mt5Login, requestedLogin))
      .limit(1);
    if (exactRows[0]) {
      return { botState: exactRows[0], effectiveLogin: requestedLogin };
    }
    const accRows = await db
      .select()
      .from(mt5AccountsTable)
      .where(eq(mt5AccountsTable.login, requestedLogin))
      .limit(1);
    if (accRows[0]) {
      const cap = Number(accRows[0].capitalUsd ?? accRows[0].balance ?? ([649570, 5059973150].includes(requestedLogin) ? 25000 : 10000));
      const lbl =
        accRows[0].accountLabel ||
        (requestedLogin === 649570
          ? "BG-25K TITAN"
          : requestedLogin === 5059973150
          ? "DEMO-25K TITAN"
          : requestedLogin === 530316
          ? "BG-10K CORE"
          : requestedLogin === 5055596269
          ? "DEMO-10K CORE"
          : `MT5 #${requestedLogin}`);
      await db.execute(sql`
        INSERT INTO bot_state (
          mt5_login, account_label, active_pair, system_status,
          equity, drawdown_percent, floating_profit, trades_today,
          sl_pips, tp_pips, smc_enabled, auto_execute,
          crypto_enabled, metals_enabled, forex_enabled, indices_enabled, stocks_enabled, m1_ltf_enabled,
          risk_limits_enabled, z_entry_threshold, default_lots, max_trades,
          initial_balance, max_equity_peak, halt_drawdown_limit, max_drawdown_limit,
          max_daily_drawdown_pct, session_guard_enabled, session_start_hour, session_end_hour,
          session2_enabled, session2_start_hour, session2_end_hour, is_bot_running, updated_at
        )
        VALUES (
          ${requestedLogin}, ${lbl}, 'XAUUSD/XAUUSD', 'BOT OFFLINE',
          ${cap}, 0.00, 0.00, 0,
          10.0, 20.0, TRUE, FALSE,
          FALSE, TRUE, FALSE, TRUE, FALSE, FALSE,
          TRUE, 3.0, 0.01, 30,
          ${cap}, ${cap}, 1.00, 2.50,
          3.00, TRUE, 12.0, 16.0,
          TRUE, 18.0, 22.0, TRUE, NOW()
        )
        ON CONFLICT DO NOTHING
      `);
      const seeded = await db
        .select()
        .from(botStateTable)
        .where(eq(botStateTable.mt5Login, requestedLogin))
        .limit(1);
      if (seeded[0]) {
        return { botState: seeded[0], effectiveLogin: requestedLogin };
      }
    }
  }

  // Default fallback to primary active account (#530316 or lowest id row)
  const fallbackRows = await db
    .select()
    .from(botStateTable)
    .orderBy(asc(botStateTable.id))
    .limit(1);
  const botState = fallbackRows[0];
  const effectiveLogin = requestedLogin && requestedLogin > 0
    ? requestedLogin
    : Number(botState?.mt5Login ?? 530316);
  return { botState, effectiveLogin };
}

export async function getAccountBrandingMeta(effectiveLogin: number, botState?: any) {
  const accRows = effectiveLogin > 0
    ? await db.select({
        login: mt5AccountsTable.login,
        accountLabel: mt5AccountsTable.accountLabel,
        accountName: mt5AccountsTable.accountName,
        accountType: mt5AccountsTable.accountType,
        capitalUsd: mt5AccountsTable.capitalUsd,
        balance: mt5AccountsTable.balance,
      }).from(mt5AccountsTable).where(eq(mt5AccountsTable.login, effectiveLogin)).limit(1)
    : [];
  const acc = accRows[0];
  const label =
    acc?.accountLabel ||
    botState?.accountLabel ||
    (effectiveLogin === 649570
      ? "BG-25K TITAN"
      : effectiveLogin === 5059973150
      ? "DEMO-25K TITAN"
      : effectiveLogin === 530316
      ? "BG-10K CORE"
      : effectiveLogin === 5055596269
      ? "DEMO-10K CORE"
      : acc?.accountName || `MT5 #${effectiveLogin}`);
  const capitalUsd = Number(
    acc?.capitalUsd ?? botState?.initialBalance ?? acc?.balance ?? ([649570, 5059973150].includes(effectiveLogin) ? 25000 : 10000)
  ) || 10000;
  const scale = Number((capitalUsd / 10000).toFixed(4));
  return {
    accountLabel: label,
    accountType: acc?.accountType || "REAL",
    capitalUsd,
    scale,
    maxRiskUsd: Number((52 * scale).toFixed(2)),
    beTriggerUsd: Number((72 * scale).toFixed(2)),
    floatingCapUsd: Number((capitalUsd * 0.025).toFixed(2)),
  };
}

export async function listManagedAccountsSummary() {
  const result = await db.execute(sql`
    SELECT ma.id,
           ma.login,
           ma.server,
           ma.account_name,
           ma.account_type,
           ma.is_active,
           COALESCE(bs.equity, ma.equity, 0) AS equity,
           COALESCE(ma.balance, ma.equity, 0) AS balance,
           ma.currency,
           ma.company,
           COALESCE(bs.account_label, ma.account_label, ma.account_name) AS account_label,
           COALESCE(NULLIF(ma.capital_usd, 0), NULLIF(bs.initial_balance, 0), 10000) AS capital_usd,
           (NULLIF(ma.password, '') IS NOT NULL) AS has_password,
           bs.auto_execute,
           bs.system_status,
           bs.last_heartbeat,
           ma.updated_at
    FROM mt5_accounts ma
    LEFT JOIN bot_state bs ON bs.mt5_login = ma.login
    ORDER BY
      CASE
        WHEN ma.login = 530316 THEN 0
        WHEN ma.login = 649570 THEN 1
        WHEN ma.login = 5055596269 THEN 2
        WHEN ma.login = 5059973150 THEN 3
        WHEN ma.login = 5056986261 THEN 4
        ELSE 5
      END,
      ma.is_active DESC,
      ma.updated_at DESC
  `);
  const rows = (result as any).rows || [];
  return rows.map((r: any) => ({
    ...r,
    id: Number(r.id ?? 0),
    login: Number(r.login),
    equity: Number(r.equity ?? 0),
    balance: Number(r.balance ?? 0),
    capital_usd: Number(r.capital_usd ?? 10000),
    has_password: Boolean(r.has_password),
    is_bot_online: r.last_heartbeat != null && (Date.now() - new Date(r.last_heartbeat).getTime()) < 60_000,
  }));
}
