import { and, eq, inArray, sql } from "drizzle-orm";
import { db, fvgZonesTable, scannedAssetsTable, smcTelemetryTable } from "@workspace/db";

export interface AssetFilterState {
  forexEnabled: boolean;
  metalsEnabled: boolean;
  indicesEnabled: boolean;
  stocksEnabled: boolean;
  enabledSymbols: string[] | null;
}

const DEFAULT_FALLBACK_PAIRS: Record<"metals" | "indices" | "stocks" | "forex", Array<{ key: string; pair: string }>> = {
  metals: [{ key: "XAUUSD", pair: "XAUUSD/XAUUSD" }],
  indices: [
    { key: "US30", pair: "US30/NAS100" },
    { key: "NAS100", pair: "NAS100/US30" },
    { key: "GER40", pair: "GER40/US30" },
  ],
  stocks: [
    { key: "AAPL", pair: "AAPL/MSFT" },
    { key: "MSFT", pair: "MSFT/GOOGL" },
    { key: "NVDA", pair: "NVDA/AMD" },
    { key: "AMZN", pair: "AMZN/GOOGL" },
    { key: "META", pair: "META/GOOGL" },
  ],
  forex: [
    { key: "EURUSD", pair: "EURUSD/GBPUSD" },
    { key: "GBPUSD", pair: "GBPUSD/USDJPY" },
    { key: "AUDUSD", pair: "AUDUSD/NZDUSD" },
  ],
};

let filterColumnEnsured = false;

export async function ensureAssetFilterColumn(): Promise<void> {
  if (filterColumnEnsured) return;
  await db.execute(sql`
    ALTER TABLE bot_state ADD COLUMN IF NOT EXISTS enabled_symbols TEXT DEFAULT NULL;
  `);
  filterColumnEnsured = true;
}

/**
 * Normalizes any broker ticker or pair ("GER40/US30", "GOLD.m", "USTEC") to its canonical Leg-A key
 * so "GER40/US30" is classified as GER40 and never misclassified by Leg-B's "US30".
 */
export function normalizeFilterSymbol(sym: string): string {
  const raw = String(sym || "").trim().toUpperCase();
  const legA = (raw.split(/[\/\s]/)[0] || "").trim();
  const clean = legA.split(".")[0].replace(/\+$/, "");

  const aliases: Array<[string, string[]]> = [
    ["US30", ["US30", "DJ30", "WS30", "DOW", "USIND30", "USA30", "WALLST30", "DJI"]],
    ["NAS100", ["NAS100", "USTEC", "US100", "NDX", "NQ100", "NASDAQ", "USA100", "TECH100"]],
    ["US500", ["US500", "SPX", "SP500"]],
    ["GER40", ["GER40", "GER30", "DAX", "DAX40", "DE40", "DE30"]],
    ["XAUUSD", ["XAUUSD", "GOLD"]],
    ["XAGUSD", ["XAGUSD", "SILVER"]],
  ];
  for (const [canon, keys] of aliases) {
    if (keys.some((k) => clean.includes(k))) return canon;
  }
  if (clean.length > 6 && /^[A-Z]+$/.test(clean)) {
    return clean.slice(0, 6);
  }
  return clean;
}

export function getCanonicalSymbolCategory(sym: string): "metals" | "indices" | "stocks" | "forex" | "retired" {
  const norm = normalizeFilterSymbol(sym);
  if (!norm || norm.includes("USDT") || norm === "US500" || norm === "XAGUSD") {
    return "retired";
  }
  if (norm.includes("XAU") || norm.includes("XPT") || norm.includes("XPD")) return "metals";
  if (["AAPL", "MSFT", "GOOGL", "TSLA", "NVDA", "AMD", "META", "AMZN"].some((k) => norm.includes(k))) {
    return "stocks";
  }
  if (["US30", "NAS100", "GER40", "UK100"].some((k) => norm.includes(k))) {
    return "indices";
  }
  return "forex";
}

export function parseEnabledSymbols(raw: unknown): string[] | null {
  if (raw === undefined || raw === null) return null;
  let list: unknown[] | null = null;
  if (Array.isArray(raw)) {
    list = raw;
  } else {
    const txt = String(raw).trim();
    if (!txt) return null;
    try {
      const parsed = JSON.parse(txt);
      if (parsed === null) return null;
      list = Array.isArray(parsed) ? parsed : [parsed];
    } catch {
      list = txt.split(",").map((s) => s.trim()).filter(Boolean);
    }
  }
  const seen = new Set<string>();
  for (const item of list) {
    const norm = normalizeFilterSymbol(String(item || ""));
    if (norm && norm !== "XAGUSD" && norm !== "US500") {
      seen.add(norm);
    }
  }
  return Array.from(seen);
}

export function serializeEnabledSymbols(raw: unknown): string | null {
  const parsed = parseEnabledSymbols(raw);
  return parsed === null ? null : JSON.stringify(parsed);
}

export function extractAssetFilterState(botState: any): AssetFilterState {
  return {
    forexEnabled: Boolean(botState?.forexEnabled ?? botState?.forex_enabled ?? true),
    metalsEnabled: Boolean(botState?.metalsEnabled ?? botState?.metals_enabled ?? true),
    indicesEnabled: Boolean(botState?.indicesEnabled ?? botState?.indices_enabled ?? true),
    stocksEnabled: Boolean(botState?.stocksEnabled ?? botState?.stocks_enabled ?? false),
    enabledSymbols: parseEnabledSymbols(botState?.enabledSymbols ?? botState?.enabled_symbols ?? null),
  };
}

export function isSymbolEnabledByFilters(sym: string, filters: AssetFilterState): boolean {
  const norm = normalizeFilterSymbol(sym);
  const cat = getCanonicalSymbolCategory(norm);
  if (cat === "retired") return false;
  if (cat === "metals" && !filters.metalsEnabled) return false;
  if (cat === "indices" && !filters.indicesEnabled) return false;
  if (cat === "stocks" && !filters.stocksEnabled) return false;
  if (cat === "forex" && !filters.forexEnabled) return false;
  if (filters.enabledSymbols !== null) {
    return filters.enabledSymbols.includes(norm);
  }
  return true;
}

export function pickFirstEnabledPair(filters: AssetFilterState): string {
  const order: Array<"metals" | "indices" | "stocks" | "forex"> = ["metals", "indices", "stocks", "forex"];
  for (const cat of order) {
    if (cat === "metals" && !filters.metalsEnabled) continue;
    if (cat === "indices" && !filters.indicesEnabled) continue;
    if (cat === "stocks" && !filters.stocksEnabled) continue;
    if (cat === "forex" && !filters.forexEnabled) continue;
    for (const candidate of DEFAULT_FALLBACK_PAIRS[cat]) {
      if (isSymbolEnabledByFilters(candidate.key, filters)) {
        return candidate.pair;
      }
    }
  }
  return "XAUUSD/XAUUSD";
}

export async function purgeDisabledSymbolTelemetryInDb(loginId: number, filters: AssetFilterState): Promise<void> {
  if (!loginId || loginId <= 0) return;
  const [zones, scanned, telemetry] = await Promise.all([
    db.select({ symbol: fvgZonesTable.symbol }).from(fvgZonesTable).where(eq(fvgZonesTable.mt5Login, loginId)),
    db.select({ symbolPair: scannedAssetsTable.symbolPair }).from(scannedAssetsTable).where(eq(scannedAssetsTable.mt5Login, loginId)),
    db.select({ symbolPair: smcTelemetryTable.symbolPair }).from(smcTelemetryTable).where(eq(smcTelemetryTable.mt5Login, loginId)),
  ]);

  const badZoneSyms = Array.from(new Set(zones.map((z) => z.symbol).filter((s) => s && !isSymbolEnabledByFilters(s, filters))));
  const badScannedPairs = Array.from(new Set(scanned.map((r) => r.symbolPair).filter((s) => s && !isSymbolEnabledByFilters(s, filters))));
  const badTelPairs = Array.from(new Set(telemetry.map((r) => r.symbolPair).filter((s) => s && !isSymbolEnabledByFilters(s, filters))));

  const tasks: Promise<any>[] = [];
  if (badZoneSyms.length > 0) {
    tasks.push(db.delete(fvgZonesTable).where(and(eq(fvgZonesTable.mt5Login, loginId), inArray(fvgZonesTable.symbol, badZoneSyms))));
  }
  if (badScannedPairs.length > 0) {
    tasks.push(db.delete(scannedAssetsTable).where(and(eq(scannedAssetsTable.mt5Login, loginId), inArray(scannedAssetsTable.symbolPair, badScannedPairs))));
  }
  if (badTelPairs.length > 0) {
    tasks.push(db.delete(smcTelemetryTable).where(and(eq(smcTelemetryTable.mt5Login, loginId), inArray(smcTelemetryTable.symbolPair, badTelPairs))));
  }
  if (tasks.length > 0) {
    await Promise.all(tasks);
  }
}
