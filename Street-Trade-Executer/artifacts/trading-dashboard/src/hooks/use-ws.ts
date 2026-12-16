import { useState, useEffect, useRef, useCallback } from "react";
import { getSelectedMt5Login } from "@workspace/api-client-react";

export interface WsDashboardData {
  systemStatus: string;
  currentPair: string;
  lastUpdate: string | null;
  equity: number;
  drawdownPercent: number;
  floatingProfit: number;
  zScore: number;
  hedgeRatio: number;
  obiA: number;
  obiB: number;
  tradesToday: number;
  maxTrades: number;
  activePositions: Array<{
    ticket: number;
    symbol: string;
    type: string;
    lots: number;
    entry: number;
    current: number;
    profit: number;
    comment: string;
  }>;
  recentTrades: Array<{
    ticket: number;
    symbol: string;
    orderType: string;
    lots: number;
    entryPrice: number;
    closePrice: number | null;
    profit: number | null;
    entryTime: string;
    closeTime: string | null;
    status: string;
    comment: string | null;
  }>;
  activeZones: Array<{ type: string; label: string; range: string }>;
  scannedAssets: Array<{
    symbolPair: string;
    symbol?: string;
    priceA: number;
    priceB: number;
    winRate: number;
    zScore: number;
    action: string;
    opposingTp?: number;
    targetRrr?: number;
    stepsPassed?: number;
    m15Bias?: string;
    telemetryUpdatedAt?: string | null;
  }>;
  botOnline: boolean;
  autoExecute: boolean;
  cryptoEnabled?: boolean;
  metalsEnabled?: boolean;
  forexEnabled?: boolean;
  indicesEnabled?: boolean;
  stocksEnabled?: boolean;
  initialBalance?: number;
  overallDrawdown?: number;
  maxEquityPeak?: number;
  mt5Login?: number;
  accountLabel?: string;
  capitalUsd?: number;
  maxRiskUsd?: number;
  beTriggerUsd?: number;
  floatingCapUsd?: number;
  halt_drawdown_limit?: number;
  max_drawdown_limit?: number;
  sessionGuardEnabled?: boolean;
  sessionStartHour?: number;
  sessionEndHour?: number;
  session_guard_enabled?: boolean;
  session_start_hour?: number;
  session_end_hour?: number;
  smcTelemetry?: any;
  smcTelemetryAll?: Record<string, any>;
}

export interface WsPriceTick {
  symbolPair: string;
  priceA: number;
  priceB: number;
  updatedAt?: string;
}

export function useLiveDashboard() {
  const [data, setData] = useState<WsDashboardData | null>(null);
  const [wsConnected, setWsConnected] = useState(false);
  const wsRef = useRef<WebSocket | null>(null);
  const reconnectRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const mountedRef = useRef(true);
  const selectedLoginRef = useRef<number>(getSelectedMt5Login() ?? 530316);
  const latestTickByPairRef = useRef<Map<string, { priceA: number; priceB: number; ts: number }>>(new Map());

  const connect = useCallback(() => {
    if (!mountedRef.current) return;

    const selectedLogin = getSelectedMt5Login() ?? 530316;
    selectedLoginRef.current = selectedLogin;
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${protocol}//${window.location.host}/api/ws?login=${selectedLogin}`);
    wsRef.current = ws;

    ws.onopen = () => {
      if (mountedRef.current) setWsConnected(true);
    };

    ws.onclose = () => {
      if (mountedRef.current) {
        setWsConnected(false);
        reconnectRef.current = setTimeout(connect, 2500);
      }
    };

    ws.onerror = () => {
      ws.close();
    };

    ws.onmessage = (ev) => {
      if (!mountedRef.current) return;
      try {
        const msg = JSON.parse(ev.data as string) as {
          type: string;
          data?: WsDashboardData;
          mt5Login?: number;
          ticks?: WsPriceTick[];
        };
        if (msg.type === "dashboard" && msg.data) {
          const snap = msg.data;
          if (snap.mt5Login != null && Number(snap.mt5Login) !== Number(selectedLoginRef.current)) {
            return;
          }
          const latestTicks = latestTickByPairRef.current;
          if (latestTicks.size > 0 && Array.isArray(snap.scannedAssets)) {
            snap.scannedAssets = snap.scannedAssets.map((asset) => {
              const cached = latestTicks.get(asset.symbolPair);
              if (!cached) return asset;
              const snapTs = (asset as { updatedAt?: string | null }).updatedAt
                ? Date.parse(String((asset as { updatedAt?: string | null }).updatedAt))
                : 0;
              if (snapTs > 0 && Number.isFinite(cached.ts) && snapTs < cached.ts) {
                return { ...asset, priceA: cached.priceA, priceB: cached.priceB };
              }
              if (snapTs >= cached.ts) {
                latestTicks.set(asset.symbolPair, {
                  priceA: Number(asset.priceA),
                  priceB: Number(asset.priceB),
                  ts: snapTs,
                });
              }
              return asset;
            });
          }
          setData(snap);
        } else if (msg.type === "price_ticks" && Array.isArray(msg.ticks)) {
          if (msg.mt5Login != null && Number(msg.mt5Login) !== Number(selectedLoginRef.current)) {
            return;
          }
          const byPair = new Map<string, WsPriceTick>();
          const nowTs = Date.now();
          for (const t of msg.ticks) {
            if (!t?.symbolPair) continue;
            byPair.set(t.symbolPair, t);
            const ts = t.updatedAt ? Date.parse(t.updatedAt) : nowTs;
            latestTickByPairRef.current.set(t.symbolPair, {
              priceA: Number(t.priceA),
              priceB: Number(t.priceB),
              ts: Number.isFinite(ts) ? ts : nowTs,
            });
          }
          if (byPair.size === 0) return;
          setData((prev) => {
            if (!prev || !Array.isArray(prev.scannedAssets)) return prev;
            let changed = false;
            const nextAssets = prev.scannedAssets.map((asset) => {
              const tick = byPair.get(asset.symbolPair);
              if (!tick) return asset;
              const nextA = Number(tick.priceA);
              const nextB = Number(tick.priceB);
              if (Number(asset.priceA) === nextA && Number(asset.priceB) === nextB) {
                return asset;
              }
              changed = true;
              return { ...asset, priceA: nextA, priceB: nextB };
            });
            return changed ? { ...prev, scannedAssets: nextAssets } : prev;
          });
        }
      } catch {
        // ignore parse errors
      }
    };
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    connect();

    const handleAccountChange = (ev: Event) => {
      const nextLogin = (ev as CustomEvent)?.detail?.login ?? getSelectedMt5Login() ?? 530316;
      selectedLoginRef.current = nextLogin;
      latestTickByPairRef.current.clear();
      setData(null);
      if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
        wsRef.current.send(JSON.stringify({ type: "select_account", login: nextLogin }));
      } else {
        wsRef.current?.close();
      }
    };

    window.addEventListener("mt5-account-changed", handleAccountChange);
    return () => {
      window.removeEventListener("mt5-account-changed", handleAccountChange);
      mountedRef.current = false;
      if (reconnectRef.current) clearTimeout(reconnectRef.current);
      wsRef.current?.close();
    };
  }, [connect]);

  return { data, wsConnected };
}
