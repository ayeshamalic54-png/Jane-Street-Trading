import { WebSocketServer, WebSocket } from "ws";
import type http from "http";
import { db } from "@workspace/db";
import { botStateTable, tradesTable, fvgZonesTable, scannedAssetsTable, smcTelemetryTable } from "@workspace/db";
import { desc, eq, inArray } from "drizzle-orm";
import { logger } from "./logger";
import { extractSessionGuardFields } from "./sessionGuard";
import { buildEnrichedScannedAssets, formatSmcTelemetryPayload } from "./smcTelemetrySummary";
import { getAccountBrandingMeta, parseLoginParam, resolveScopedBotState } from "./accountScope";
import {
  extractAssetFilterState,
  isSymbolEnabledByFilters,
  normalizeFilterSymbol,
  pickFirstEnabledPair,
} from "./assetFilters";

let wss: WebSocketServer | null = null;
let isBroadcasting = false;
let isTickPolling = false;

type ScopedWs = WebSocket & { selectedLogin?: number | null; effectiveLogin?: number | null };

const lastSentTickSigByLogin = new Map<number, string>();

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

export function initWsServer(server: http.Server) {
  wss = new WebSocketServer({ server, path: "/api/ws" });

  wss.on("connection", (ws: ScopedWs, req) => {
    try {
      const urlObj = new URL(req.url || "/api/ws", "http://localhost");
      ws.selectedLogin = parseLoginParam(urlObj.searchParams.get("login"));
    } catch {
      ws.selectedLogin = null;
    }
    logger.info({ login: ws.selectedLogin }, "WS client connected");
    ws.on("message", (raw) => {
      try {
        const msg = JSON.parse(String(raw));
        if (msg?.type === "select_account") {
          ws.selectedLogin = parseLoginParam(msg.login);
          ws.effectiveLogin = ws.selectedLogin ?? null;
          void sendSnapshot(ws);
        }
      } catch {
        // ignore non-JSON messages
      }
    });
    ws.on("close", () => logger.info("WS client disconnected"));
    ws.on("error", (err) => logger.warn({ err }, "WS client error"));
    void sendSnapshot(ws);
  });

  wss.on("error", (err) => logger.warn({ err }, "WebSocket server error"));

  setInterval(() => {
    if (!isBroadcasting) {
      void broadcastAll();
    }
  }, 2000);
  setInterval(() => {
    if (!isTickPolling) {
      void pollAndBroadcastPriceTicks();
    }
  }, 250);
  logger.info("WebSocket server active on /api/ws — broadcasting snapshots every 2s & price ticks every 250ms");
}

const cachedRecentTradesByLogin = new Map<number, { ts: number; rows: any[] }>();
const cachedZoneRowsByLogin = new Map<number, { ts: number; rows: any[] }>();

export function invalidateWsCacheForLogin(loginId?: number | null) {
  if (loginId && loginId > 0) {
    cachedZoneRowsByLogin.delete(loginId);
  } else {
    cachedZoneRowsByLogin.clear();
  }
}

async function buildDashboardPayload(requestedLogin?: number | null) {
  const { botState, effectiveLogin } = await resolveScopedBotState(requestedLogin);
  const brandMeta = await getAccountBrandingMeta(effectiveLogin, botState);
  const now = Date.now();

  const cachedT = cachedRecentTradesByLogin.get(effectiveLogin);
  let recentTradesRows = cachedT?.rows;
  if (!recentTradesRows || now - (cachedT?.ts ?? 0) > 3000) {
    recentTradesRows = await db
      .select()
      .from(tradesTable)
      .where(eq(tradesTable.mt5Login, effectiveLogin))
      .orderBy(desc(tradesTable.entryTime))
      .limit(10);
    cachedRecentTradesByLogin.set(effectiveLogin, { ts: now, rows: recentTradesRows });
  }

  const cachedZ = cachedZoneRowsByLogin.get(effectiveLogin);
  let cachedZoneRows = cachedZ?.rows;
  if (!cachedZoneRows || now - (cachedZ?.ts ?? 0) > 10000) {
    cachedZoneRows = await db
      .select()
      .from(fvgZonesTable)
      .where(eq(fvgZonesTable.mt5Login, effectiveLogin))
      .orderBy(desc(fvgZonesTable.updatedAt))
      .limit(30);
    cachedZoneRowsByLogin.set(effectiveLogin, { ts: now, rows: cachedZoneRows });
  }

  const [scannedAssetsRows, smcTelRows] = await Promise.all([
    db.select().from(scannedAssetsTable).where(eq(scannedAssetsTable.mt5Login, effectiveLogin)).orderBy(desc(scannedAssetsTable.winRate)),
    db.select().from(smcTelemetryTable).where(eq(smcTelemetryTable.mt5Login, effectiveLogin)).orderBy(desc(smcTelemetryTable.updatedAt)),
  ]);

  const filters = extractAssetFilterState(botState);
  const isSymbolEnabled = (sym: string) => isSymbolEnabledByFilters(sym, filters);

  const enabledTelRows = (smcTelRows || []).filter((r: any) => isSymbolEnabled(r.symbolPair));
  const smcTelemetryAll: Record<string, any> = {};
  for (const r of enabledTelRows) {
    const formatted = formatSmcTelemetryPayload(r);
    if (formatted) smcTelemetryAll[r.symbolPair] = formatted;
  }

  const isOnline =
    botState?.lastHeartbeat != null &&
    Date.now() - new Date(botState.lastHeartbeat).getTime() < 30_000;

  const openPositions = recentTradesRows
    .filter((t: any) => t.status === "OPEN")
    .map((t: any) => ({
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

  const rawPair = botState?.activePair ?? "XAUUSD/XAUUSD";
  const effectiveCurrentPair = isSymbolEnabled(rawPair) ? rawPair : pickFirstEnabledPair(filters);
  const activeKey = normalizeFilterSymbol(effectiveCurrentPair);
  const telRow =
    enabledTelRows.find((r: any) => normalizeFilterSymbol(r.symbolPair) === activeKey) ??
    enabledTelRows[0] ??
    null;
  const smcTelemetryPayload = telRow ? formatSmcTelemetryPayload(telRow) : null;

  const activeZones = (cachedZoneRows || [])
    .filter((z: any) => isSymbolEnabled(z.symbol))
    .map((z: any) => {
      const meta = ZONE_META[z.zoneType] ?? { label: z.zoneType.toUpperCase(), bullish: true };
      const dir = meta.bullish ? "BULLISH" : "BEARISH";
      return {
        type: `${dir}_${meta.label}`,
        label: `${meta.bullish ? "🟢" : "🔴"} ${meta.label} · ${z.symbol}`,
        range: `${Number(z.lowPrice).toFixed(5)}–${Number(z.highPrice).toFixed(5)}`,
      };
    });

  return {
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
    recentTrades: recentTradesRows.slice(0, 5).map((t: any) => ({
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
    })),
    activeZones,
    scannedAssets: buildEnrichedScannedAssets(scannedAssetsRows || [], smcTelRows || [], isSymbolEnabled),
    botOnline: isOnline,
    isBotRunning: !String(botState?.systemStatus ?? "").toUpperCase().includes("STOPPED") && Boolean((botState as any)?.is_bot_running ?? (botState as any)?.isBotRunning ?? true),
    autoExecute: botState?.autoExecute ?? false,
    cryptoEnabled: botState?.cryptoEnabled ?? false,
    metalsEnabled: filters.metalsEnabled,
    forexEnabled: filters.forexEnabled,
    indicesEnabled: filters.indicesEnabled,
    stocksEnabled: filters.stocksEnabled,
    enabledSymbols: filters.enabledSymbols,
    m1LtfEnabled: Boolean((botState as any)?.m1LtfEnabled ?? (botState as any)?.m1_ltf_enabled ?? false),
    halt_drawdown_limit: Number(botState?.haltDrawdownLimit ?? (botState as any)?.halt_drawdown_limit ?? 1.00),
    max_drawdown_limit: Number(botState?.maxDrawdownLimit ?? (botState as any)?.max_drawdown_limit ?? 2.50),
    ...extractSessionGuardFields(botState),
    smcTelemetry: smcTelemetryPayload,
    smcTelemetryAll,
  };
}

async function pollAndBroadcastPriceTicks() {
  if (!wss || isTickPolling) return;
  const clients = ([...wss.clients] as ScopedWs[]).filter((c) => {
    if (c.readyState !== WebSocket.OPEN) return false;
    const loginVal = Number(c.effectiveLogin ?? c.selectedLogin ?? 0);
    return Number.isInteger(loginVal) && loginVal > 0;
  });
  if (!clients.length) return;

  isTickPolling = true;
  try {
    const logins = [...new Set(clients.map((c) => Number(c.effectiveLogin ?? c.selectedLogin)))];
    const rows = await db
      .select({
        mt5Login: scannedAssetsTable.mt5Login,
        symbolPair: scannedAssetsTable.symbolPair,
        priceA: scannedAssetsTable.priceA,
        priceB: scannedAssetsTable.priceB,
        updatedAt: scannedAssetsTable.updatedAt,
      })
      .from(scannedAssetsTable)
      .where(inArray(scannedAssetsTable.mt5Login, logins));

    const byLogin = new Map<
      number,
      Array<{ symbolPair: string; priceA: number; priceB: number; updatedAt: string }>
    >();
    for (const r of rows) {
      const lg = Number(r.mt5Login);
      let list = byLogin.get(lg);
      if (!list) {
        list = [];
        byLogin.set(lg, list);
      }
      list.push({
        symbolPair: r.symbolPair,
        priceA: Number(r.priceA ?? 0),
        priceB: Number(r.priceB ?? 0),
        updatedAt: r.updatedAt ? new Date(r.updatedAt).toISOString() : new Date().toISOString(),
      });
    }

    for (const [login, ticks] of byLogin.entries()) {
      ticks.sort((a, b) => a.symbolPair.localeCompare(b.symbolPair));
      const sig = ticks.map((t) => `${t.symbolPair}:${t.priceA}:${t.priceB}`).join("|");
      if (lastSentTickSigByLogin.get(login) === sig) {
        continue;
      }
      lastSentTickSigByLogin.set(login, sig);
      const frame = JSON.stringify({ type: "price_ticks", mt5Login: login, ticks });
      for (const c of clients) {
        if (c.readyState === WebSocket.OPEN && Number(c.effectiveLogin ?? c.selectedLogin) === login) {
          c.send(frame);
        }
      }
    }
  } catch (err) {
    logger.debug({ err }, "WS price tick poll skip");
  } finally {
    isTickPolling = false;
  }
}

async function sendSnapshot(ws: ScopedWs) {
  if (ws.readyState !== WebSocket.OPEN) return;
  try {
    const data = await buildDashboardPayload(ws.selectedLogin);
    ws.effectiveLogin = data.mt5Login;
    ws.send(JSON.stringify({ type: "dashboard", data }));
  } catch (err) {
    logger.warn({ err }, "WS snapshot error");
  }
}

export function broadcastDashboardNow(loginId?: number | null) {
  return broadcastAll(loginId);
}

async function broadcastAll(onlyLogin?: number | null) {
  if (!wss) return;
  if (onlyLogin == null && isBroadcasting) return;
  const clients = ([...wss.clients] as ScopedWs[]).filter((c) => c.readyState === WebSocket.OPEN);
  if (!clients.length) return;
  isBroadcasting = true;
  try {
    const payloadCache = new Map<string, { encoded: string; mt5Login: number }>();
    for (const c of clients) {
      const key = String(c.selectedLogin ?? "default");
      if (onlyLogin != null && c.selectedLogin != null && Number(c.selectedLogin) !== Number(onlyLogin)) {
        continue;
      }
      let cached = payloadCache.get(key);
      if (!cached) {
        const data = await buildDashboardPayload(c.selectedLogin);
        cached = { encoded: JSON.stringify({ type: "dashboard", data }), mt5Login: data.mt5Login };
        payloadCache.set(key, cached);
      }
      c.effectiveLogin = cached.mt5Login;
      if (c.readyState === WebSocket.OPEN) {
        c.send(cached.encoded);
      }
    }
  } catch (err) {
    logger.warn({ err }, "WS broadcast error");
  } finally {
    isBroadcasting = false;
  }
}
