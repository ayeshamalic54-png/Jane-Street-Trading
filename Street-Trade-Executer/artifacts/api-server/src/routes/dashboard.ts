import { Router } from "express";
import { db } from "@workspace/db";
import { botStateTable, tradesTable, fvgZonesTable, scannedAssetsTable, smcTelemetryTable } from "@workspace/db";
import { and, desc, eq, or, ilike } from "drizzle-orm";
import { extractSessionGuardFields } from "../lib/sessionGuard";
import { buildEnrichedScannedAssets, formatSmcTelemetryPayload } from "../lib/smcTelemetrySummary";
import { extractRequestLogin, getAccountBrandingMeta, resolveScopedBotState } from "../lib/accountScope";

const router = Router();

router.get("/smc_telemetry", async (req, res) => {
  try {
    const pair = (req.query.pair as string) || "XAUUSD/XAUUSD";
    const { effectiveLogin } = await resolveScopedBotState(extractRequestLogin(req));
    const baseSym = pair.split("/")[0]?.trim().toUpperCase() || pair.toUpperCase();
    const prefixAliases =
      baseSym === "NAS100"
        ? ["NAS100", "USTEC", "US100", "NDX"]
        : baseSym === "US30"
        ? ["US30", "DJ30", "WS30", "DOW30", "DJI"]
        : ["GER40", "GER30", "DAX", "DAX40", "DE40", "DE30"].some((k) => baseSym.includes(k))
        ? ["GER40", "GER30", "DAX40", "DAX", "DE40", "DE30"]
        : baseSym === "XAUUSD"
        ? ["XAUUSD", "GOLD"]
        : [baseSym];
    const prefixConditions = [
      eq(smcTelemetryTable.symbolPair, pair),
      ...prefixAliases.flatMap((alias) => [
        ilike(smcTelemetryTable.symbolPair, `${alias}/%`),
        ilike(smcTelemetryTable.symbolPair, alias),
      ]),
    ];
    const prefixRows = await db
      .select()
      .from(smcTelemetryTable)
      .where(and(eq(smcTelemetryTable.mt5Login, effectiveLogin), or(...prefixConditions)))
      .orderBy(desc(smcTelemetryTable.updatedAt))
      .limit(1);

    let row = prefixRows[0];
    if (!row) {
      const broadRows = await db
        .select()
        .from(smcTelemetryTable)
        .where(and(eq(smcTelemetryTable.mt5Login, effectiveLogin), ilike(smcTelemetryTable.symbolPair, `%${pair}%`)))
        .orderBy(desc(smcTelemetryTable.updatedAt))
        .limit(1);
      row = broadRows[0];
    }
    if (!row) {
      return res.json({
        symbol_pair: pair,
        m15_bias: "NEUTRAL ⚪",
        sweep_status: "WAITING ⚪",
        sweep_price: 0,
        choch_status: "WAITING ⚪",
        choch_price: 0,
        fvg_status: "WAITING ⚪",
        fvg_bounds_json: "{}",
        candles: [],
        candles_m1: [],
        m1_active: false,
        execution_mode: "M5_STRICT",
        conditions_count: 7,
        rejection_status: "WAITING ⚪",
        action: "NONE",
        updated_at: "",
        retest_status: "WAITING ⚪",
        s6_status: "WAITING ⚪",
        s7_status: "WAITING ⚪",
        s8_status: "PASS 🟢 (Structural Cap)",
        s9_status: "WAITING ⚪ (Opposing Target)",
        opposing_tp: 0,
        target_rrr: 0,
        steps_passed: 0,
      });
    }

    const payload = formatSmcTelemetryPayload(row);
    if (payload) {
      return res.json(payload);
    }

    return res.json({
      symbol_pair: pair,
      m15_bias: "NEUTRAL ⚪",
      sweep_status: "FAIL ⚪",
      sweep_price: 0,
      choch_status: "FAIL ⚪",
      choch_price: 0,
      fvg_status: "FAIL ⚪",
      fvg_bounds_json: "[]",
      candles: [],
      candles_m1: [],
      m1_active: false,
      execution_mode: "M5_STRICT",
      conditions_count: 7,
      rejection_status: "FAIL ⚪",
      action: "NONE",
      updated_at: "",
      retest_status: "FAIL ⚪",
      s6_status: "FAIL ⚪",
      s7_status: "FAIL ⚪",
      s8_status: "PASS 🟢 (Structural Cap)",
      s9_status: "PASS 🟢 (>=1.85R Target)",
    });
  } catch (err) {
    req.log?.error?.({ err }, "Failed to get SMC telemetry data");
    return res.status(500).json({ error: "Failed to get SMC telemetry data" });
  }
});

const ZONE_META: Record<string, { label: string; bullish: boolean }> = {
  bullish_ob:      { label: "OB",      bullish: true },
  bearish_ob:      { label: "OB",      bullish: false },
  bullish_fvg:     { label: "FVG",     bullish: true },
  bearish_fvg:     { label: "FVG",     bullish: false },
  bullish_breaker: { label: "BREAKER", bullish: true },
  bearish_breaker: { label: "BREAKER", bullish: false },
  bullish_ifvg:    { label: "iFVG",    bullish: true },
  bearish_ifvg:    { label: "iFVG",    bullish: false },
};

router.get("/dashboard", async (req, res) => {
  try {
    const { botState, effectiveLogin } = await resolveScopedBotState(extractRequestLogin(req));
    const brandMeta = await getAccountBrandingMeta(effectiveLogin, botState);
    const [openDbTrades, recentClosedTradesRows, zoneRows, scannedAssetsRows, smcTelRows] = await Promise.all([
      db.select().from(tradesTable).where(and(eq(tradesTable.status, "OPEN"), eq(tradesTable.mt5Login, effectiveLogin))),
      db.select().from(tradesTable).where(and(eq(tradesTable.status, "CLOSED"), eq(tradesTable.mt5Login, effectiveLogin))).orderBy(desc(tradesTable.entryTime)).limit(10),
      db.select().from(fvgZonesTable).where(eq(fvgZonesTable.mt5Login, effectiveLogin)).orderBy(desc(fvgZonesTable.updatedAt)).limit(30),
      db.select().from(scannedAssetsTable).where(eq(scannedAssetsTable.mt5Login, effectiveLogin)).orderBy(desc(scannedAssetsTable.winRate)),
      db.select().from(smcTelemetryTable).where(eq(smcTelemetryTable.mt5Login, effectiveLogin)).orderBy(desc(smcTelemetryTable.updatedAt)),
    ]);

    const isOnline =
      botState?.lastHeartbeat != null &&
      Date.now() - new Date(botState.lastHeartbeat).getTime() < 60_000;

    const openPositions = openDbTrades.map((t) => ({
      ticket: Number(t.ticket),
      symbol: t.symbol,
      type: t.orderType,
      lots: Number(t.lots),
      entry: Number(t.entryPrice),
      entryPrice: Number(t.entryPrice),
      current: Number(t.closePrice ?? t.entryPrice),
      profit: Number(t.profit ?? 0),
      comment: t.comment ?? "",
      sl: t.sl != null ? Number(t.sl) : 0,
      tp: t.tp != null ? Number(t.tp) : 0,
    }));

    const recentClosedTrades = recentClosedTradesRows.map((t) => ({
      ticket: Number(t.ticket),
      symbol: t.symbol,
      orderType: t.orderType,
      lots: Number(t.lots),
      entryPrice: Number(t.entryPrice),
      closePrice: t.closePrice != null ? Number(t.closePrice) : null,
      profit: t.profit != null ? Number(t.profit) : null,
      entryTime: t.entryTime.toISOString(),
      closeTime: t.closeTime?.toISOString() ?? null,
      status: t.status,
      comment: t.comment ?? null,
    }));

    const forexOn = botState?.forexEnabled ?? true;
    const metalsOn = botState?.metalsEnabled ?? true;
    const indicesOn = botState?.indicesEnabled ?? true;
    const stocksOn = botState?.stocksEnabled ?? true;

    const isSymbolEnabled = (sym: string) => {
      const s = (sym || "").toUpperCase();
      if (s.includes("USDT") || s.includes("US500") || s.includes("SPX") || s.includes("XAG") || s.includes("SILVER")) return false;
      if (s.includes("XAU") || s.includes("XPT") || s.includes("XPD")) return metalsOn;
      if (s.includes("AAPL") || s.includes("MSFT") || s.includes("GOOGL") || s.includes("TSLA") || s.includes("NVDA") || s.includes("AMD") || s.includes("META") || s.includes("AMZN")) return stocksOn;
      if (["US30", "DJ30", "WS30", "DOW", "DJI", "NAS100", "US100", "NDX", "GER40", "GER30", "DAX", "DE40", "DE30", "UK100", "USTEC"].some((k) => s.includes(k))) return indicesOn;
      return forexOn;
    };

    const enabledTelRows = (smcTelRows || []).filter((r: any) => isSymbolEnabled(r.symbolPair));
    const smcTelemetryAll: Record<string, any> = {};
    for (const r of enabledTelRows) {
      const formatted = formatSmcTelemetryPayload(r);
      if (formatted) smcTelemetryAll[r.symbolPair] = formatted;
    }
    const smcTelemetryPayload = formatSmcTelemetryPayload(enabledTelRows[0] ?? smcTelRows[0]);

    const rawPair = botState?.activePair ?? "XAUUSD/XAUUSD";
    const pairSymA = (rawPair.split(/[\/\s]/)[0] || "").toUpperCase();
    const isRawPairEnabled = isSymbolEnabled(pairSymA) && !rawPair.toUpperCase().includes("XAG") && !rawPair.toUpperCase().includes("SILVER");

    let effectiveCurrentPair = rawPair;
    if (!isRawPairEnabled) {
      if (metalsOn) effectiveCurrentPair = "XAUUSD/XAUUSD";
      else if (indicesOn) effectiveCurrentPair = "US30/NAS100";
      else if (stocksOn) effectiveCurrentPair = "AAPL/MSFT";
      else if (forexOn) effectiveCurrentPair = "EURUSD/GBPUSD";
      
      try {
        await db.update(botStateTable).set({ activePair: effectiveCurrentPair }).where(eq(botStateTable.mt5Login, effectiveLogin));
      } catch (e) {}
    }

    const activeZones = zoneRows
      .filter((z) => isSymbolEnabled(z.symbol))
      .map((z) => {
        const meta = ZONE_META[z.zoneType] ?? { label: z.zoneType.toUpperCase(), bullish: true };
        const dir = meta.bullish ? "BULLISH" : "BEARISH";
        return {
          type: `${dir}_${meta.label}`,
          label: `${meta.bullish ? "🟢" : "🔴"} ${meta.label} · ${z.symbol}`,
          range: `${Number(z.lowPrice).toFixed(5)}–${Number(z.highPrice).toFixed(5)}`,
        };
      });

    return res.json({
      systemStatus: botState?.systemStatus ?? "BOT OFFLINE",
      currentPair: effectiveCurrentPair,
      lastUpdate: botState?.updatedAt?.toISOString() ?? null,
      equity: Number(botState?.equity ?? brandMeta.capitalUsd ?? 0),
      drawdownPercent: Number(botState?.drawdownPercent ?? 0),
      floatingProfit: Number(botState?.floatingProfit ?? 0),
      zScore: Number(botState?.zScore ?? 0),
      hedgeRatio: Number(botState?.hedgeRatio ?? 0),
      obiA: Number(botState?.obiA ?? 0),
      obiB: Number(botState?.obiB ?? 0),
      tradesToday: botState?.tradesToday ?? 0,
      maxTrades: Number(botState?.maxTrades ?? 30),
      initialBalance: Number(botState?.initialBalance ?? brandMeta.capitalUsd ?? 10000),
      overallDrawdown: Number(botState?.overallDrawdown ?? 0.00),
      maxEquityPeak: Number(botState?.maxEquityPeak ?? brandMeta.capitalUsd ?? 0.00),
      mt5Login: effectiveLogin,
      accountLabel: brandMeta.accountLabel,
      capitalUsd: brandMeta.capitalUsd,
      maxRiskUsd: brandMeta.maxRiskUsd,
      beTriggerUsd: brandMeta.beTriggerUsd,
      floatingCapUsd: brandMeta.floatingCapUsd,
      activePositions: openPositions,
      recentTrades: recentClosedTrades,
      activeZones,
      scannedAssets: buildEnrichedScannedAssets(scannedAssetsRows || [], smcTelRows || [], isSymbolEnabled),
      botOnline: isOnline,
      isBotRunning: !String(botState?.systemStatus ?? "").toUpperCase().includes("STOPPED") && Boolean((botState as any)?.is_bot_running ?? (botState as any)?.isBotRunning ?? true),
      autoExecute: botState?.autoExecute ?? false,
      cryptoEnabled: botState?.cryptoEnabled ?? false,
      metalsEnabled: botState?.metalsEnabled ?? true,
      forexEnabled: botState?.forexEnabled ?? true,
      indicesEnabled: botState?.indicesEnabled ?? true,
      stocksEnabled: botState?.stocksEnabled ?? false,
      m1LtfEnabled: Boolean((botState as any)?.m1LtfEnabled ?? (botState as any)?.m1_ltf_enabled ?? false),
      halt_drawdown_limit: Number(botState?.haltDrawdownLimit ?? (botState as any)?.halt_drawdown_limit ?? 1.00),
      max_drawdown_limit: Number(botState?.maxDrawdownLimit ?? (botState as any)?.max_drawdown_limit ?? 2.50),
      ...extractSessionGuardFields(botState),
      smcTelemetry: smcTelemetryPayload,
      smcTelemetryAll,
    });

  } catch (err) {
    req.log.error({ err }, "Failed to get dashboard data");
    return res.status(500).json({ error: "Failed to get dashboard data" });
  }
});

export default router;
