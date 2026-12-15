import { Router } from "express";
import { db } from "@workspace/db";
import { UpdateConfigBody } from "@workspace/api-zod";
import { sql } from "drizzle-orm";
import { extractSessionGuardFields } from "../lib/sessionGuard";
import { broadcastDashboardNow, invalidateWsCacheForLogin } from "../lib/ws";
import { extractRequestLogin, getAccountBrandingMeta, listManagedAccountsSummary, resolveScopedBotState } from "../lib/accountScope";
import {
  type AssetFilterState,
  extractAssetFilterState,
  isSymbolEnabledByFilters,
  parseEnabledSymbols,
  pickFirstEnabledPair,
  purgeDisabledSymbolTelemetryInDb,
  serializeEnabledSymbols,
} from "../lib/assetFilters";

const router = Router();

function parseSessionHour(fallback: number, ...vals: unknown[]): number {
  for (const v of vals) {
    if (v === undefined || v === null || v === "") continue;
    const n = Number(v);
    if (Number.isFinite(n)) return ((n % 24) + 24) % 24;
  }
  return fallback;
}

router.get("/config", async (req, res) => {
  try {
    const { botState: state, effectiveLogin } = await resolveScopedBotState(extractRequestLogin(req));
    const brandMeta = await getAccountBrandingMeta(effectiveLogin, state);
    const rawStatePair = state?.activePair ?? "XAUUSD/XAUUSD";
    const pair = /xag|silver/i.test(rawStatePair) ? "XAUUSD/XAUUSD" : rawStatePair;
    const parts = pair.split("/");

    return res.json({
      mt5Login: effectiveLogin,
      accountLabel: brandMeta.accountLabel,
      capitalUsd: brandMeta.capitalUsd,
      maxRiskUsd: brandMeta.maxRiskUsd,
      beTriggerUsd: brandMeta.beTriggerUsd,
      activePair: pair,
      symbolA: parts[0] ?? "XAUUSD",
      symbolB: parts[1] ?? "XAUUSD",
      zEntryThreshold: Number(state?.zEntryThreshold ?? 3.0),
      maxDailyTrades: Number(state?.maxTrades ?? 30),
      maxDailyLossPercent: 3.0,
      requireSmcConfluence: state?.smcEnabled ?? true,
      slPips: Number(state?.slPips ?? 10),
      tpPips: Number(state?.tpPips ?? 20),
      smcEnabled: state?.smcEnabled ?? true,
      autoExecute: state?.autoExecute ?? false,
      cryptoEnabled: state?.cryptoEnabled ?? false,
      metalsEnabled: state?.metalsEnabled ?? true,
      forexEnabled: state?.forexEnabled ?? false,
      indicesEnabled: state?.indicesEnabled ?? true,
      stocksEnabled: state?.stocksEnabled ?? false,
      enabledSymbols: extractAssetFilterState(state).enabledSymbols,
      m1LtfEnabled: Boolean((state as any)?.m1LtfEnabled ?? (state as any)?.m1_ltf_enabled ?? false),
      riskLimitsEnabled: state?.riskLimitsEnabled ?? true,
      knifeProtectionEnabled: state?.knifeProtectionEnabled ?? false,
      obiEnabled: state?.obiEnabled ?? false,
      volatilityFilterEnabled: state?.volatilityFilterEnabled ?? false,
      defaultLots: Number(state?.defaultLots ?? 0.01),
      initialBalance: Number(state?.initialBalance ?? brandMeta.capitalUsd ?? 10000),
      haltDrawdownLimit: Number(state?.haltDrawdownLimit ?? (state as any)?.halt_drawdown_limit ?? 1.00),
      maxDrawdownLimit: Number(state?.maxDrawdownLimit ?? (state as any)?.max_drawdown_limit ?? 2.50),
      ...extractSessionGuardFields(state),
    });
  } catch (err) {
    console.error("Failed to get config", err);
    return res.status(500).json({ error: "Failed to get config" });
  }
});

router.post("/config", async (req, res) => {
  try {
    const parsed = UpdateConfigBody.safeParse(req.body);
    const bodyObj = req.body || {};

    const { botState: state, effectiveLogin } = await resolveScopedBotState(extractRequestLogin(req));
    const brandMeta = await getAccountBrandingMeta(effectiveLogin, state);
    const curSess = extractSessionGuardFields(state);
    const curFilters = extractAssetFilterState(state);

    const { activePair, slPips, tpPips, zEntryThreshold, smcEnabled, autoExecute, cryptoEnabled, metalsEnabled, forexEnabled, riskLimitsEnabled, defaultLots, maxDailyTrades, initialBalance, knifeProtectionEnabled, obiEnabled, volatilityFilterEnabled } = (parsed.success ? parsed.data : bodyObj) as any;
    const indicesEnabled = bodyObj.indicesEnabled !== undefined ? Boolean(bodyObj.indicesEnabled) : curFilters.indicesEnabled;
    const stocksEnabled = bodyObj.stocksEnabled !== undefined ? Boolean(bodyObj.stocksEnabled) : curFilters.stocksEnabled;
    const m1LtfRaw = bodyObj.m1LtfEnabled !== undefined ? bodyObj.m1LtfEnabled : bodyObj.m1_ltf_enabled;
    const m1LtfExec = m1LtfRaw !== undefined ? Boolean(m1LtfRaw) : Boolean((state as any)?.m1LtfEnabled ?? (state as any)?.m1_ltf_enabled ?? false);
    const enabledSymbolsRaw = bodyObj.enabledSymbols !== undefined ? bodyObj.enabledSymbols : bodyObj.enabled_symbols;
    const nextEnabledSymbols = enabledSymbolsRaw !== undefined ? parseEnabledSymbols(enabledSymbolsRaw) : curFilters.enabledSymbols;

    const haltLimit = bodyObj.haltDrawdownLimit !== undefined ? Number(bodyObj.haltDrawdownLimit) : (bodyObj.halt_drawdown_limit !== undefined ? Number(bodyObj.halt_drawdown_limit) : Number(state?.haltDrawdownLimit ?? (state as any)?.halt_drawdown_limit ?? 1.00));
    const maxLimit = bodyObj.maxDrawdownLimit !== undefined ? Number(bodyObj.maxDrawdownLimit) : (bodyObj.max_drawdown_limit !== undefined ? Number(bodyObj.max_drawdown_limit) : Number(state?.maxDrawdownLimit ?? (state as any)?.max_drawdown_limit ?? 2.50));

    const sessEnabled = bodyObj.sessionGuardEnabled !== undefined ? Boolean(bodyObj.sessionGuardEnabled) : (bodyObj.session_guard_enabled !== undefined ? Boolean(bodyObj.session_guard_enabled) : curSess.sessionGuardEnabled);
    const sessStart = parseSessionHour(curSess.sessionStartHour, bodyObj.sessionStartHour, bodyObj.session_start_hour);
    const sessEnd = parseSessionHour(curSess.sessionEndHour, bodyObj.sessionEndHour, bodyObj.session_end_hour);
    const sess2Enabled = bodyObj.session2Enabled !== undefined ? Boolean(bodyObj.session2Enabled) : (bodyObj.session2_enabled !== undefined ? Boolean(bodyObj.session2_enabled) : curSess.session2Enabled);
    const sess2Start = parseSessionHour(curSess.session2StartHour, bodyObj.session2StartHour, bodyObj.session2_start_hour);
    const sess2End = parseSessionHour(curSess.session2EndHour, bodyObj.session2EndHour, bodyObj.session2_end_hour);

    const rawPairToSave = activePair || state?.activePair || "XAUUSD/XAUUSD";
    let pairToSave = /xag|silver/i.test(rawPairToSave) ? "XAUUSD/XAUUSD" : rawPairToSave;
    let parts: string[] = ["XAUUSD", "XAUUSD"];
    if (pairToSave !== "ALL") {
      parts = pairToSave.split("/");
      if (parts.length !== 2 || !parts[0] || !parts[1]) {
        return res.status(400).json({ error: "activePair must be SYMBOL_A/SYMBOL_B or ALL" });
      }
    }

    const autoExec = autoExecute !== undefined ? Boolean(autoExecute) : (state?.autoExecute ?? false);
    const cryptoExec = cryptoEnabled !== undefined ? Boolean(cryptoEnabled) : (state?.cryptoEnabled ?? false);
    const metalsExec = metalsEnabled !== undefined ? Boolean(metalsEnabled) : curFilters.metalsEnabled;
    const forexExec = forexEnabled !== undefined ? Boolean(forexEnabled) : curFilters.forexEnabled;
    const indicesExec = Boolean(indicesEnabled);
    const stocksExec = Boolean(stocksEnabled);
    const nextFilters: AssetFilterState = {
      forexEnabled: forexExec,
      metalsEnabled: metalsExec,
      indicesEnabled: indicesExec,
      stocksEnabled: stocksExec,
      enabledSymbols: nextEnabledSymbols,
    };
    if (pairToSave !== "ALL" && !isSymbolEnabledByFilters(pairToSave, nextFilters)) {
      pairToSave = pickFirstEnabledPair(nextFilters);
      parts = pairToSave.split("/");
    }
    const serializedSymbols = serializeEnabledSymbols(nextEnabledSymbols);
    const riskLimits = riskLimitsEnabled !== undefined ? Boolean(riskLimitsEnabled) : (state?.riskLimitsEnabled ?? true);
    const knifeExec = knifeProtectionEnabled !== undefined ? Boolean(knifeProtectionEnabled) : (state?.knifeProtectionEnabled ?? false);
    const obiExec = obiEnabled !== undefined ? Boolean(obiEnabled) : (state?.obiEnabled ?? false);
    const volExec = volatilityFilterEnabled !== undefined ? Boolean(volatilityFilterEnabled) : (state?.volatilityFilterEnabled ?? false);
    const zEntry = zEntryThreshold !== undefined ? Number(zEntryThreshold) : Number(state?.zEntryThreshold ?? 3.0);
    const defLots = defaultLots !== undefined ? Number(defaultLots) : Number(state?.defaultLots ?? 0.01);
    const slVal = slPips !== undefined ? Number(slPips) : Number(state?.slPips ?? 10);
    const tpVal = tpPips !== undefined ? Number(tpPips) : Number(state?.tpPips ?? 20);
    const smcVal = smcEnabled !== undefined ? Boolean(smcEnabled) : (state?.smcEnabled ?? true);
    const maxTradesVal = maxDailyTrades !== undefined ? Number(maxDailyTrades) : Number(state?.maxTrades ?? 30);

    await db.execute(
      sql`UPDATE bot_state
          SET active_pair  = ${pairToSave},
              sl_pips      = ${slVal.toString()},
              tp_pips      = ${tpVal.toString()},
              z_entry_threshold = ${zEntry.toString()},
              smc_enabled  = ${smcVal},
              auto_execute = ${autoExec},
              crypto_enabled = ${cryptoExec},
              metals_enabled = ${metalsExec},
              forex_enabled = ${forexExec},
              indices_enabled = ${indicesExec},
              stocks_enabled  = ${stocksExec},
              enabled_symbols = ${serializedSymbols},
              m1_ltf_enabled  = ${m1LtfExec},
              risk_limits_enabled = ${riskLimits},
              knife_protection_enabled = ${knifeExec},
              obi_enabled = ${obiExec},
              volatility_filter_enabled = ${volExec},
              default_lots = ${defLots.toString()},
              max_trades   = ${maxTradesVal},
              halt_drawdown_limit = ${haltLimit.toString()},
              max_drawdown_limit = ${maxLimit.toString()},
              session_guard_enabled = ${sessEnabled},
              session_start_hour    = ${sessStart},
              session_end_hour      = ${sessEnd},
              session2_enabled      = ${sess2Enabled},
              session2_start_hour   = ${sess2Start},
              session2_end_hour     = ${sess2End},
              updated_at   = NOW()
          WHERE mt5_login = ${effectiveLogin}`
    );

    await purgeDisabledSymbolTelemetryInDb(effectiveLogin, nextFilters);
    invalidateWsCacheForLogin(effectiveLogin);
    void broadcastDashboardNow(effectiveLogin);
    const { botState: updated } = await resolveScopedBotState(effectiveLogin);
    const updatedPair = updated?.activePair ?? pairToSave;
    const updatedParts = updatedPair.split("/");
    const resolvedM1Ltf = typeof (updated as any)?.m1LtfEnabled === "boolean"
      ? (updated as any).m1LtfEnabled
      : Boolean((updated as any)?.m1_ltf_enabled ?? m1LtfExec);

    return res.json({
      mt5Login: effectiveLogin,
      accountLabel: brandMeta.accountLabel,
      capitalUsd: brandMeta.capitalUsd,
      maxRiskUsd: brandMeta.maxRiskUsd,
      beTriggerUsd: brandMeta.beTriggerUsd,
      activePair: updatedPair,
      symbolA: updatedParts[0] ?? parts[0],
      symbolB: updatedParts[1] ?? parts[1],
      zEntryThreshold: Number(updated?.zEntryThreshold ?? zEntry),
      maxDailyTrades: Number(updated?.maxTrades ?? maxDailyTrades ?? 30),
      maxDailyLossPercent: 3.0,
      requireSmcConfluence: updated?.smcEnabled ?? true,
      slPips: Number(updated?.slPips ?? slPips ?? 10),
      tpPips: Number(updated?.tpPips ?? tpPips ?? 20),
      smcEnabled: updated?.smcEnabled ?? true,
      autoExecute: updated?.autoExecute ?? autoExec,
      cryptoEnabled: updated?.cryptoEnabled ?? cryptoExec,
      metalsEnabled: updated?.metalsEnabled ?? metalsExec,
      forexEnabled: updated?.forexEnabled ?? forexExec,
      indicesEnabled: updated?.indicesEnabled ?? indicesExec,
      stocksEnabled: updated?.stocksEnabled ?? stocksExec,
      enabledSymbols: extractAssetFilterState(updated).enabledSymbols,
      m1LtfEnabled: resolvedM1Ltf,
      riskLimitsEnabled: updated?.riskLimitsEnabled ?? riskLimits,
      knifeProtectionEnabled: updated?.knifeProtectionEnabled ?? knifeExec,
      obiEnabled: updated?.obiEnabled ?? obiExec,
      volatilityFilterEnabled: updated?.volatilityFilterEnabled ?? volExec,
      defaultLots: Number(updated?.defaultLots ?? defLots),
      initialBalance: Number(updated?.initialBalance ?? initialBalance ?? brandMeta.capitalUsd),
      haltDrawdownLimit: haltLimit,
      maxDrawdownLimit: maxLimit,
      ...extractSessionGuardFields({
        sessionGuardEnabled: sessEnabled,
        sessionStartHour: sessStart,
        sessionEndHour: sessEnd,
        session2Enabled: sess2Enabled,
        session2StartHour: sess2Start,
        session2EndHour: sess2End,
      }),
    });
  } catch (err) {
    console.error("Failed to update config", err);
    return res.status(500).json({ error: "Failed to update config" });
  }
});

router.post("/toggle-risk-limits", async (req, res) => {
  try {
    const { effectiveLogin } = await resolveScopedBotState(extractRequestLogin(req));
    const body = req.body || {};
    const haltLimit = body.halt_drawdown_limit !== undefined ? Number(body.halt_drawdown_limit) : (body.haltDrawdownLimit !== undefined ? Number(body.haltDrawdownLimit) : 1.00);
    const maxLimit = body.max_drawdown_limit !== undefined ? Number(body.max_drawdown_limit) : (body.maxDrawdownLimit !== undefined ? Number(body.maxDrawdownLimit) : 2.50);
    const riskEnabled = body.risk_limits_enabled !== undefined ? Boolean(body.risk_limits_enabled) : true;

    await db.execute(
      sql`UPDATE bot_state
          SET halt_drawdown_limit = ${haltLimit.toString()},
              max_drawdown_limit  = ${maxLimit.toString()},
              risk_limits_enabled = ${riskEnabled},
              updated_at          = NOW()
          WHERE mt5_login = ${effectiveLogin}`
    );

    void broadcastDashboardNow(effectiveLogin);
    return res.json({ status: "success", mt5Login: effectiveLogin, halt_drawdown_limit: haltLimit, max_drawdown_limit: maxLimit });
  } catch (err) {
    return res.status(500).json({ error: "Failed to update drawdown limits" });
  }
});

router.post("/toggle-session-guard", async (req, res) => {
  try {
    const { botState, effectiveLogin } = await resolveScopedBotState(extractRequestLogin(req));
    const curSess = extractSessionGuardFields(botState);
    const body = req.body || {};

    const enabled = body.enabled !== undefined ? Boolean(body.enabled) : (body.sessionGuardEnabled !== undefined ? Boolean(body.sessionGuardEnabled) : curSess.sessionGuardEnabled);
    const startHour = parseSessionHour(curSess.sessionStartHour, body.start_hour, body.startHour, body.sessionStartHour);
    const endHour = parseSessionHour(curSess.sessionEndHour, body.end_hour, body.endHour, body.sessionEndHour);
    const session2Enabled = body.session2_enabled !== undefined ? Boolean(body.session2_enabled) : (body.session2Enabled !== undefined ? Boolean(body.session2Enabled) : curSess.session2Enabled);
    const session2StartHour = parseSessionHour(curSess.session2StartHour, body.session2_start_hour, body.session2StartHour);
    const session2EndHour = parseSessionHour(curSess.session2EndHour, body.session2_end_hour, body.session2EndHour);

    await db.execute(
      sql`UPDATE bot_state
          SET session_guard_enabled = ${enabled},
              session_start_hour    = ${startHour},
              session_end_hour      = ${endHour},
              session2_enabled      = ${session2Enabled},
              session2_start_hour   = ${session2StartHour},
              session2_end_hour     = ${session2EndHour},
              updated_at            = NOW()
          WHERE mt5_login = ${effectiveLogin}`
    );

    void broadcastDashboardNow(effectiveLogin);
    return res.json({
      status: "success",
      mt5Login: effectiveLogin,
      enabled,
      start_hour: startHour,
      end_hour: endHour,
      ...extractSessionGuardFields({
        sessionGuardEnabled: enabled,
        sessionStartHour: startHour,
        sessionEndHour: endHour,
        session2Enabled,
        session2StartHour,
        session2EndHour,
      }),
    });
  } catch (err) {
    console.error("Failed to toggle session guard", err);
    return res.status(500).json({ error: "Failed to toggle session guard" });
  }
});

// ── INSTANT M1 LTF EXECUTION TOGGLE (PER ACCOUNT) ────────────────
router.post("/toggle-m1-ltf", async (req, res) => {
  try {
    const { effectiveLogin } = await resolveScopedBotState(extractRequestLogin(req));
    const body = req.body || {};
    const rawVal = body.enabled !== undefined ? body.enabled : body.m1LtfEnabled;
    if (rawVal === undefined) {
      return res.status(400).json({ error: "enabled boolean is required" });
    }
    const nextEnabled = Boolean(rawVal);

    await db.execute(
      sql`UPDATE bot_state
          SET m1_ltf_enabled = ${nextEnabled},
              updated_at     = NOW()
          WHERE mt5_login = ${effectiveLogin}`
    );

    void broadcastDashboardNow(effectiveLogin);
    return res.json({ status: "success", mt5Login: effectiveLogin, m1LtfEnabled: nextEnabled });
  } catch (err) {
    console.error("Failed to toggle M1 LTF execution", err);
    return res.status(500).json({ error: "Failed to toggle M1 LTF execution" });
  }
});

// ── INSTANT ASSET CLASS & PER-INSTRUMENT FILTER TOGGLE (PER ACCOUNT) ──
router.post("/toggle-asset-filters", async (req, res) => {
  try {
    const { botState, effectiveLogin } = await resolveScopedBotState(extractRequestLogin(req));
    const cur = extractAssetFilterState(botState);
    const body = req.body || {};

    const nextMetals = body.metalsEnabled !== undefined ? Boolean(body.metalsEnabled) : cur.metalsEnabled;
    const nextForex = body.forexEnabled !== undefined ? Boolean(body.forexEnabled) : cur.forexEnabled;
    const nextIndices = body.indicesEnabled !== undefined ? Boolean(body.indicesEnabled) : cur.indicesEnabled;
    const nextStocks = body.stocksEnabled !== undefined ? Boolean(body.stocksEnabled) : cur.stocksEnabled;
    const nextEnabledSymbols =
      body.enabledSymbols !== undefined
        ? parseEnabledSymbols(body.enabledSymbols)
        : body.enabled_symbols !== undefined
        ? parseEnabledSymbols(body.enabled_symbols)
        : cur.enabledSymbols;

    const nextFilters: AssetFilterState = {
      forexEnabled: nextForex,
      metalsEnabled: nextMetals,
      indicesEnabled: nextIndices,
      stocksEnabled: nextStocks,
      enabledSymbols: nextEnabledSymbols,
    };

    const rawActive = botState?.activePair ?? "XAUUSD/XAUUSD";
    const nextActivePair = isSymbolEnabledByFilters(rawActive, nextFilters)
      ? rawActive
      : pickFirstEnabledPair(nextFilters);
    const serializedSymbols = serializeEnabledSymbols(nextEnabledSymbols);

    await db.execute(
      sql`UPDATE bot_state
          SET metals_enabled  = ${nextMetals},
              forex_enabled   = ${nextForex},
              indices_enabled = ${nextIndices},
              stocks_enabled  = ${nextStocks},
              enabled_symbols = ${serializedSymbols},
              active_pair     = ${nextActivePair},
              updated_at      = NOW()
          WHERE mt5_login = ${effectiveLogin}`
    );

    await purgeDisabledSymbolTelemetryInDb(effectiveLogin, nextFilters);
    invalidateWsCacheForLogin(effectiveLogin);
    void broadcastDashboardNow(effectiveLogin);

    return res.json({
      status: "success",
      mt5Login: effectiveLogin,
      metalsEnabled: nextMetals,
      forexEnabled: nextForex,
      indicesEnabled: nextIndices,
      stocksEnabled: nextStocks,
      enabledSymbols: nextEnabledSymbols,
      activePair: nextActivePair,
    });
  } catch (err) {
    console.error("Failed to toggle asset filters", err);
    return res.status(500).json({ error: "Failed to toggle asset filters" });
  }
});


// ── MASTER BOT ENGINE ON/OFF CONTROL (PER ACCOUNT) ───────────────
router.post("/bot/control", async (req, res) => {
  try {
    const { effectiveLogin } = await resolveScopedBotState(extractRequestLogin(req));
    const isRunning = Boolean(req.body.isRunning);
    const statusTxt = isRunning ? "RUNNING (Active)" : "ENGINE STOPPED 🛑 (Standby)";
    if (isRunning) {
      await db.execute(sql`
        UPDATE bot_state
        SET is_bot_running = TRUE,
            auto_execute   = TRUE,
            system_status  = ${statusTxt},
            updated_at     = NOW()
        WHERE mt5_login = ${effectiveLogin}
      `);
    } else {
      await db.execute(sql`
        UPDATE bot_state
        SET is_bot_running = FALSE,
            system_status  = ${statusTxt},
            updated_at     = NOW()
        WHERE mt5_login = ${effectiveLogin}
      `);
    }
    void broadcastDashboardNow(effectiveLogin);
    return res.json({ status: "success", mt5Login: effectiveLogin, isRunning, systemStatus: statusTxt });
  } catch (err) {
    console.error("Failed to update bot control:", err);
    return res.status(500).json({ error: "Failed to update bot control" });
  }
});

// ── MT5 ACCOUNTS REGISTRY & DUAL-VIEW SWITCHER (ZERO PASSWORD EXPOSURE) ──
router.get("/mt5/accounts", async (_req, res) => {
  try {
    const accounts = await listManagedAccountsSummary();
    return res.json({ accounts });
  } catch (err) {
    console.error("Failed to fetch mt5 accounts:", err);
    return res.status(500).json({ error: "Failed to fetch mt5 accounts" });
  }
});

router.post("/mt5/accounts", async (req, res) => {
  try {
    const { login, server, password, accountName, accountType, accountLabel, capitalUsd } = req.body || {};
    if (!login || !server) {
      return res.status(400).json({ error: "Login and server are required" });
    }
    const loginNum = Number(login);
    const labelStr = String(accountLabel || accountName || `MT5 #${loginNum}`);
    const capNum = Number(capitalUsd || ([649570, 5060420966].includes(loginNum) ? 25000 : 10000));
    await db.execute(sql`
      INSERT INTO mt5_accounts (login, server, password, account_name, account_type, account_label, capital_usd, is_active, updated_at)
      VALUES (${loginNum}, ${String(server)}, ${String(password || "")}, ${String(accountName || labelStr)}, ${String(accountType || "REAL")}, ${labelStr}, ${capNum}, TRUE, NOW())
      ON CONFLICT (login) DO UPDATE SET
        server        = EXCLUDED.server,
        password      = CASE WHEN EXCLUDED.password IS NOT NULL AND EXCLUDED.password != '' THEN EXCLUDED.password ELSE mt5_accounts.password END,
        account_name  = CASE WHEN EXCLUDED.account_name IS NOT NULL AND EXCLUDED.account_name != '' THEN EXCLUDED.account_name ELSE mt5_accounts.account_name END,
        account_label = CASE WHEN EXCLUDED.account_label IS NOT NULL AND EXCLUDED.account_label != '' THEN EXCLUDED.account_label ELSE mt5_accounts.account_label END,
        capital_usd   = CASE WHEN EXCLUDED.capital_usd > 0 THEN EXCLUDED.capital_usd ELSE mt5_accounts.capital_usd END,
        account_type  = EXCLUDED.account_type,
        updated_at    = NOW();
    `);
    await resolveScopedBotState(loginNum);
    return res.json({ status: "success", message: `Account #${loginNum} (${labelStr}) registered successfully` });
  } catch (err) {
    console.error("Failed to register mt5 account:", err);
    return res.status(500).json({ error: "Failed to register account" });
  }
});

router.post("/mt5/switch", async (req, res) => {
  try {
    const { login, switchTerminal } = req.body || {};
    if (!login) {
      return res.status(400).json({ error: "Login number is required" });
    }
    const targetLogin = Number(login);
    const { botState, effectiveLogin } = await resolveScopedBotState(targetLogin);
    const brandMeta = await getAccountBrandingMeta(effectiveLogin, botState);

    if (switchTerminal) {
      const is25kTier = brandMeta.capitalUsd >= 20000 || targetLogin === 649570 || targetLogin === 5060420966;
      // Set target_login across every bot_state row in this capital tier so whichever login currently holds
      // this tier's MT5 terminal picks up the switch within seconds (race-free Real <-> Demo switching).
      await db.execute(
        is25kTier
          ? sql`
              UPDATE bot_state bs
              SET target_login = ${targetLogin}, updated_at = NOW()
              WHERE bs.mt5_login IN (
                SELECT bs2.mt5_login
                FROM bot_state bs2
                LEFT JOIN mt5_accounts ma ON ma.login = bs2.mt5_login
                WHERE COALESCE(NULLIF(ma.capital_usd, 0), NULLIF(bs2.initial_balance, 0), 10000) >= 20000
                   OR bs2.mt5_login IN (649570, 5060420966)
              )
            `
          : sql`
              UPDATE bot_state bs
              SET target_login = ${targetLogin}, updated_at = NOW()
              WHERE bs.mt5_login IN (
                SELECT bs2.mt5_login
                FROM bot_state bs2
                LEFT JOIN mt5_accounts ma ON ma.login = bs2.mt5_login
                WHERE COALESCE(NULLIF(ma.capital_usd, 0), NULLIF(bs2.initial_balance, 0), 10000) < 20000
                  AND bs2.mt5_login NOT IN (649570, 5060420966)
              )
            `
      );
    }

    void broadcastDashboardNow(effectiveLogin);
    return res.json({
      status: "success",
      viewLogin: effectiveLogin,
      targetLogin: effectiveLogin,
      accountLabel: brandMeta.accountLabel,
      capitalUsd: brandMeta.capitalUsd,
      message: switchTerminal
        ? `MT5 Terminal switch queued cleanly on ${brandMeta.capitalUsd >= 20000 ? "25K" : "10K"} slot -> #${effectiveLogin}`
        : `Dashboard & controls switched cleanly to ${brandMeta.accountLabel} (#${effectiveLogin})`,
    });
  } catch (err) {
    console.error("Failed to switch account view:", err);
    return res.status(500).json({ error: "Failed to switch account" });
  }
});

export default router;
