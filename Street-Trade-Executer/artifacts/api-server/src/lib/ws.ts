import { WebSocketServer, WebSocket } from "ws";
import type http from "http";
import { db } from "@workspace/db";
import { botStateTable, tradesTable, fvgZonesTable, scannedAssetsTable, smcTelemetryTable } from "@workspace/db";
import { desc, eq } from "drizzle-orm";
import { logger } from "./logger";
import { extractSessionGuardFields } from "./sessionGuard";
import { buildEnrichedScannedAssets, formatSmcTelemetryPayload } from "./smcTelemetrySummary";
import { getAccountBrandingMeta, parseLoginParam, resolveScopedBotState } from "./accountScope";

let wss: WebSocketServer | null = null;
let isBroadcasting = false;

type ScopedWs = WebSocket & { selectedLogin?: number | null };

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
  logger.info("WebSocket server active on /api/ws — broadcasting per-account snapshots every 2s");
}

const cachedRecentTradesByLogin = new Map<number, { ts: number; rows: any[] }>();
const cachedZoneRowsByLogin = new Map<number, { ts: number; rows: any[] }>();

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
  const telRow = enabledTelRows[0] ?? smcTelRows[0];
  const smcTelemetryPayload = formatSmcTelemetryPayload(telRow);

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
  const pairSymA = (rawPair.split(/[\/\s]/)[0] || "").toUpperCase();
  const isRawPairEnabled = isSymbolEnabled(pairSymA) && !rawPair.toUpperCase().includes("XAG") && !rawPair.toUpperCase().includes("SILVER");

  let effectiveCurrentPair = rawPair;
  if (!isRawPairEnabled) {
    if (metalsOn) effectiveCurrentPair = "XAUUSD/XAUUSD";
    else if (indicesOn) effectiveCurrentPair = "US30/NAS100";
    else if (stocksOn) effectiveCurrentPair = "AAPL/MSFT";
    else if (forexOn) effectiveCurrentPair = "EURUSD/GBPUSD";
  }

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
  };
}

async function sendSnapshot(ws: ScopedWs) {
  if (ws.readyState !== WebSocket.OPEN) return;
  try {
    const data = await buildDashboardPayload(ws.selectedLogin);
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
    const payloadCache = new Map<string, string>();
    for (const c of clients) {
      const key = String(c.selectedLogin ?? "default");
      if (onlyLogin != null && c.selectedLogin != null && Number(c.selectedLogin) !== Number(onlyLogin)) {
        continue;
      }
      let encoded = payloadCache.get(key);
      if (!encoded) {
        const data = await buildDashboardPayload(c.selectedLogin);
        encoded = JSON.stringify({ type: "dashboard", data });
        payloadCache.set(key, encoded);
      }
      if (c.readyState === WebSocket.OPEN) {
        c.send(encoded);
      }
    }
  } catch (err) {
    logger.warn({ err }, "WS broadcast error");
  } finally {
    isBroadcasting = false;
  }
}
