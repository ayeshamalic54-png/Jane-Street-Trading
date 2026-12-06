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

export function useLiveDashboard() {
  const [data, setData] = useState<WsDashboardData | null>(null);
  const [wsConnected, setWsConnected] = useState(false);
  const wsRef = useRef<WebSocket | null>(null);
  const reconnectRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const mountedRef = useRef(true);

  const connect = useCallback(() => {
    if (!mountedRef.current) return;

    const selectedLogin = getSelectedMt5Login() ?? 530316;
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
        const msg = JSON.parse(ev.data as string) as { type: string; data: WsDashboardData };
        if (msg.type === "dashboard") {
          setData(msg.data);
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
