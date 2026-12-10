export type AssetCategoryKey = "metals" | "indices" | "forex" | "stocks";

export interface AssetInstrumentDef {
  symbol: string;
  label: string;
  category: AssetCategoryKey;
  defaultPair: string;
}

export interface ClientAssetFilterState {
  forexEnabled: boolean;
  metalsEnabled: boolean;
  indicesEnabled: boolean;
  stocksEnabled: boolean;
  enabledSymbols: string[] | null;
}

export const ASSET_CATALOG: Record<AssetCategoryKey, AssetInstrumentDef[]> = {
  metals: [{ symbol: "XAUUSD", label: "XAUUSD (Gold)", category: "metals", defaultPair: "XAUUSD/XAUUSD" }],
  indices: [
    { symbol: "US30", label: "US30", category: "indices", defaultPair: "US30/NAS100" },
    { symbol: "NAS100", label: "NAS100", category: "indices", defaultPair: "NAS100/US30" },
    { symbol: "GER40", label: "GER40 (DAX)", category: "indices", defaultPair: "GER40/US30" },
  ],
  forex: [
    { symbol: "EURUSD", label: "EURUSD", category: "forex", defaultPair: "EURUSD/GBPUSD" },
    { symbol: "GBPUSD", label: "GBPUSD", category: "forex", defaultPair: "GBPUSD/USDJPY" },
    { symbol: "AUDUSD", label: "AUDUSD", category: "forex", defaultPair: "AUDUSD/NZDUSD" },
  ],
  stocks: [
    { symbol: "AAPL", label: "AAPL", category: "stocks", defaultPair: "AAPL/MSFT" },
    { symbol: "MSFT", label: "MSFT", category: "stocks", defaultPair: "MSFT/GOOGL" },
    { symbol: "NVDA", label: "NVDA", category: "stocks", defaultPair: "NVDA/AMD" },
    { symbol: "AMZN", label: "AMZN", category: "stocks", defaultPair: "AMZN/GOOGL" },
    { symbol: "META", label: "META", category: "stocks", defaultPair: "META/GOOGL" },
  ],
};

export const ALL_MANAGED_SYMBOLS = Object.values(ASSET_CATALOG)
  .flat()
  .map((item) => item.symbol);

export function normalizeClientSymbolKey(sym: string): string {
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

export function getClientSymbolCategory(sym: string): AssetCategoryKey | "retired" {
  const norm = normalizeClientSymbolKey(sym);
  if (!norm || norm.includes("USDT") || norm === "US500" || norm === "XAGUSD") return "retired";
  if (norm.includes("XAU") || norm.includes("XPT") || norm.includes("XPD")) return "metals";
  if (["AAPL", "MSFT", "GOOGL", "TSLA", "NVDA", "AMD", "META", "AMZN"].some((k) => norm.includes(k))) return "stocks";
  if (["US30", "NAS100", "GER40", "UK100"].some((k) => norm.includes(k))) return "indices";
  return "forex";
}

export function extractClientAssetFilters(src: any): ClientAssetFilterState {
  const raw = src?.enabledSymbols ?? src?.enabled_symbols ?? null;
  let enabledSymbols: string[] | null = null;
  if (Array.isArray(raw)) {
    enabledSymbols = Array.from(new Set(raw.map((s) => normalizeClientSymbolKey(String(s))).filter(Boolean)));
  }
  return {
    forexEnabled: Boolean(src?.forexEnabled ?? src?.forex_enabled ?? true),
    metalsEnabled: Boolean(src?.metalsEnabled ?? src?.metals_enabled ?? true),
    indicesEnabled: Boolean(src?.indicesEnabled ?? src?.indices_enabled ?? true),
    stocksEnabled: Boolean(src?.stocksEnabled ?? src?.stocks_enabled ?? false),
    enabledSymbols,
  };
}

export function isClientSymbolEnabled(sym: string, filters: ClientAssetFilterState): boolean {
  const norm = normalizeClientSymbolKey(sym);
  const cat = getClientSymbolCategory(norm);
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

export function getActiveAllowedSymbols(filters: ClientAssetFilterState): string[] {
  return ALL_MANAGED_SYMBOLS.filter((sym) => isClientSymbolEnabled(sym, filters));
}

export function computeToggledEnabledSymbols(
  symbol: string,
  filters: ClientAssetFilterState
): {
  enabledSymbols: string[];
  nextCategories: Pick<ClientAssetFilterState, "forexEnabled" | "metalsEnabled" | "indicesEnabled" | "stocksEnabled">;
} {
  const target = normalizeClientSymbolKey(symbol);
  const currentlyActive = getActiveAllowedSymbols(filters);
  const hasTarget = currentlyActive.includes(target);
  const nextList = hasTarget
    ? currentlyActive.filter((s) => s !== target)
    : [...currentlyActive, target];

  const targetCat = getClientSymbolCategory(target);
  return {
    enabledSymbols: nextList,
    nextCategories: {
      forexEnabled: filters.forexEnabled || (!hasTarget && targetCat === "forex"),
      metalsEnabled: filters.metalsEnabled || (!hasTarget && targetCat === "metals"),
      indicesEnabled: filters.indicesEnabled || (!hasTarget && targetCat === "indices"),
      stocksEnabled: filters.stocksEnabled || (!hasTarget && targetCat === "stocks"),
    },
  };
}

export function getQuickChartSymbols(filters: ClientAssetFilterState, scannedAssets?: any[]): string[] {
  const defaults = ALL_MANAGED_SYMBOLS.filter((sym) => isClientSymbolEnabled(sym, filters));
  const extra = (scannedAssets || [])
    .map((a: any) => normalizeClientSymbolKey(String(a?.symbol || a?.symbolPair || "")))
    .filter((sym) => sym && isClientSymbolEnabled(sym, filters));
  return Array.from(new Set([...defaults, ...extra]));
}
