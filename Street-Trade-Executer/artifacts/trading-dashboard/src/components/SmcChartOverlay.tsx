import React, { useState, useEffect, useMemo, useRef } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { cn, formatPktTime } from "@/lib/utils";
import {
  CheckCircle2,
  Clock,
  Shield,
  Target,
  Zap,
  Layers,
  Activity,
  ZoomIn,
  ZoomOut,
  RotateCcw,
  BarChart2,
  Tv,
} from "lucide-react";

interface SmcChartOverlayProps {
  symbol: string;
  telemetry: any;
  currentPrice?: number;
  activePosition?: any;
  activeZones?: Array<{ type: string; label: string; range: string }>;
  m1LtfEnabled?: boolean;
}

let tvScriptLoadingPromise: Promise<void> | null = null;

function TradingViewEmbedded({ symbol, interval = "5" }: { symbol: string; interval?: "1" | "5" }) {
  const containerRef = useRef<HTMLDivElement>(null);

  const mapSymbolToTV = (sym: string): string => {
    const s = sym.toUpperCase().replace("/", "").trim();
    if (s === "EURUSD") return "FX:EURUSD";
    if (s === "GBPUSD") return "FX:GBPUSD";
    if (s === "USDJPY") return "FX:USDJPY";
    if (s === "AUDUSD") return "FX:AUDUSD";
    if (s === "USDCAD") return "FX:USDCAD";
    if (s === "USDCHF") return "FX:USDCHF";
    if (s === "NZDUSD") return "FX:NZDUSD";
    if (s === "XAUUSD" || s === "GOLD") return "OANDA:XAUUSD";
    if (s === "XAGUSD" || s === "SILVER") return "OANDA:XAGUSD";
    if (s === "BTCUSD" || s === "BTCUSDT") return "BINANCE:BTCUSDT";
    if (s === "ETHUSD" || s === "ETHUSDT") return "BINANCE:ETHUSDT";
    if (s === "SOLUSD" || s === "SOLUSDT") return "BINANCE:SOLUSDT";
    if (s === "AAPL") return "NASDAQ:AAPL";
    if (s === "MSFT") return "NASDAQ:MSFT";
    if (s === "TSLA") return "NASDAQ:TSLA";
    if (s === "GOOGL" || s === "GOOG") return "NASDAQ:GOOGL";
    if (s === "AMZN") return "NASDAQ:AMZN";
    if (s === "NVDA") return "NASDAQ:NVDA";
    if (s === "META") return "NASDAQ:META";
    if (s === "US500" || s === "SPX") return "SP:SPX";
    if (["NAS100", "USTEC", "US100", "NDX", "NQ100"].includes(s)) return "OANDA:NAS100USD";
    if (["US30", "DJ30", "WS30", "DOW30", "DJI"].includes(s)) return "OANDA:US30USD";
    if (["GER40", "GER30", "DAX", "DAX40", "DE40", "DE30"].includes(s)) return "OANDA:DE30EUR";
    return `FX:${s}`;
  };

  const tvSymbol = mapSymbolToTV(symbol);

  useEffect(() => {
    if (!tvScriptLoadingPromise) {
      tvScriptLoadingPromise = new Promise((resolve) => {
        const existing = document.getElementById("tradingview-widget-loading-script");
        if (existing) {
          resolve();
          return;
        }
        const script = document.createElement("script");
        script.id = "tradingview-widget-loading-script";
        script.src = "https://s3.tradingview.com/tv.js";
        script.type = "text/javascript";
        script.onload = () => resolve();
        document.head.appendChild(script);
      });
    }

    tvScriptLoadingPromise.then(() => {
      if (containerRef.current && typeof (window as any).TradingView !== "undefined") {
        containerRef.current.innerHTML = "";
        const widgetId = `tv_chart_embed_${symbol.replace(/[^a-zA-Z0-9]/g, "_")}_${interval}`;
        const widgetEl = document.createElement("div");
        widgetEl.id = widgetId;
        widgetEl.style.height = "560px";
        widgetEl.style.width = "100%";
        containerRef.current.appendChild(widgetEl);

        new (window as any).TradingView.widget({
          autosize: true,
          symbol: tvSymbol,
          interval,
          timezone: "Etc/UTC",
          theme: "dark",
          style: "1",
          locale: "en",
          toolbar_bg: "#090d16",
          enable_publishing: false,
          hide_side_toolbar: false,
          allow_symbol_change: true,
          container_id: widgetId,
          studies: ["MASimple@tv-basicstudies"],
        });
      }
    });
  }, [symbol, tvSymbol, interval]);

  return (
    <div className="w-full bg-[#070a12] overflow-hidden">
      <div ref={containerRef} className="h-[560px] w-full" />
    </div>
  );
}

interface Candle {
  time: string;
  open: number;
  high: number;
  low: number;
  close: number;
  isBullish: boolean;
  volume: number;
  isSweep?: boolean;
  isChoch?: boolean;
  isRetest?: boolean;
  isRejection?: boolean;
}

export function SmcChartOverlay({
  symbol,
  telemetry,
  currentPrice,
  activePosition,
  activeZones = [],
  m1LtfEnabled = false,
}: SmcChartOverlayProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const [containerWidth, setContainerWidth] = useState<number>(() =>
    typeof window !== "undefined" ? Math.min(1000, Math.max(320, window.innerWidth - 32)) : 1000
  );
  const [activeTab, setActiveTab] = useState<"smc" | "tv">("smc");
  const [mousePos, setMousePos] = useState<{ x: number; y: number } | null>(null);
  const [hoveredCandle, setHoveredCandle] = useState<Candle | null>(null);
  const [zoomLevel, setZoomLevel] = useState<number>(1.0);

  useEffect(() => {
    if (!containerRef.current) return;
    const updateSize = () => {
      if (containerRef.current) {
        const w = containerRef.current.clientWidth;
        if (w > 0) setContainerWidth(w);
      }
    };
    updateSize();

    const ro = new ResizeObserver((entries) => {
      for (const entry of entries) {
        if (entry.contentRect.width > 0) {
          setContainerWidth(Math.round(entry.contentRect.width));
        }
      }
    });
    ro.observe(containerRef.current);
    return () => ro.disconnect();
  }, []);

  const isMobile = containerWidth < 640;

  const symUp = symbol.toUpperCase();
  const isMetals =
    symUp.includes("XAU") ||
    symUp.includes("XAG") ||
    symUp.includes("GOLD");
  const isUs30 = ["US30", "DJ30", "WS30", "DOW", "DJI"].some((k) => symUp.includes(k));
  const isNas100 = ["NAS100", "USTEC", "US100", "NDX", "NQ100"].some((k) => symUp.includes(k));
  const isGer40 = ["GER40", "GER30", "DAX", "DAX40", "DE40", "DE30"].some((k) => symUp.includes(k));
  const isIndices = isUs30 || isNas100 || isGer40;
  const isJpy = symUp.includes("JPY");
  const isForex = !isIndices && !isMetals;
  const priceDecimals = isForex ? (isJpy ? 3 : 5) : 2;
  const roundPx = (val: number) => Number((Number(val) || 0).toFixed(priceDecimals));
  const fmtPx = (val: number) => (Number(val) || 0).toFixed(priceDecimals);
  const defaultBuf = isGer40 ? 5.50 : isIndices ? 6.50 : isMetals ? 0.75 : (isJpy ? 0.040 : 0.00040);
  const defaultMaxSlCap = isUs30 ? 105.0 : isNas100 ? 85.0 : isGer40 ? 80.0 : isMetals ? 10.0 : (isJpy ? 0.50 : 0.0050);
  const bufBadgeStr = isGer40 ? "5.50pt" : isIndices ? "6.50pt" : isMetals ? "$0.75" : "4p";
  const capBadgeStr = isUs30 ? "105pt" : isNas100 ? "85pt" : isGer40 ? "80pt" : isMetals ? "$10.00" : "50p";
  const pricePrefix = isMetals ? "$" : "";

  // Extract SMC parameters safely
  const sweepPrice = Number(telemetry?.sweep_price ?? telemetry?.sweepPrice ?? 0);
  const chochPrice = Number(telemetry?.choch_price ?? telemetry?.chochPrice ?? 0);
  const rawM15Bias = (telemetry?.m15_bias ?? telemetry?.m15Bias ?? "NEUTRAL ⚪").toUpperCase();
  const sweepStatus = telemetry?.sweep_status ?? telemetry?.sweepStatus ?? "FAIL ⚪";
  const chochStatus = telemetry?.choch_status ?? telemetry?.chochStatus ?? "FAIL ⚪";
  const fvgStatus = telemetry?.fvg_status ?? telemetry?.fvgStatus ?? "FAIL ⚪";
  const retestStatus = telemetry?.retest_status ?? telemetry?.retestStatus ?? "FAIL ⚪";
  const s6Status =
    telemetry?.s6_status ?? telemetry?.s6Status ?? telemetry?.rejection_status ?? "FAIL ⚪";
  const s7Status = telemetry?.s7_status ?? telemetry?.s7Status ?? "FAIL ⚪";
  const s8Status = telemetry?.s8_status ?? telemetry?.s8Status ?? "";
  const s9Status = telemetry?.s9_status ?? telemetry?.s9Status ?? "";
  const action = (telemetry?.action ?? "NONE").toUpperCase();

  const isM1Eligible = isIndices && m1LtfEnabled !== false;
  const telemetryM1Active = Boolean(
    telemetry?.m1_active ||
    telemetry?.execution_mode === "M1_LTF" ||
    String(chochStatus).includes("M1") ||
    String(fvgStatus).includes("M1") ||
    String(s7Status).includes("M1")
  );
  const showM1Mode = isIndices ? (m1LtfEnabled !== false && (isM1Eligible || telemetryM1Active)) : false;
  const [chartTimeframe, setChartTimeframe] = useState<"M1" | "M5">(showM1Mode ? "M1" : "M5");
  const lastAutoModeKeyRef = useRef<string>("");

  useEffect(() => {
    const modeKey = `${symbol}:${showM1Mode ? "M1" : "M5"}`;
    if (lastAutoModeKeyRef.current !== modeKey) {
      lastAutoModeKeyRef.current = modeKey;
      setChartTimeframe(showM1Mode ? "M1" : "M5");
    }
  }, [symbol, showM1Mode]);

  const isPassText = (val: string) =>
    typeof val === "string" && (val.includes("PASS") || val.includes("🟢"));

  // Check Step 1 (M15 Bias)
  const isM15Bullish = rawM15Bias.includes("BULLISH");
  const isM15Bearish = rawM15Bias.includes("BEARISH");
  const s1Pass = (isM15Bullish || isM15Bearish) && !rawM15Bias.includes("NEUTRAL");

  // Streamlined Sequential Verifications (6 Steps M1 LTF / 7 Steps M5 SMC)
  const s2Pass = s1Pass && isPassText(sweepStatus);
  const s3Pass = s2Pass && isPassText(chochStatus);
  const s4Pass = s3Pass && isPassText(fvgStatus);
  const s5Pass = s4Pass && isPassText(retestStatus);
  const s6Pass = s5Pass && isPassText(s6Status);
  const s7Pass = s6Pass && isPassText(s7Status);
  const closedRejectPass = s4Pass && (s7Pass || (s5Pass && s6Pass));
  const closedRejectFail = s4Pass && String(s6Status).includes("FAIL");

  const hasActivePosition = Boolean(
    activePosition && (activePosition.ticket || activePosition.entryPrice)
  );
  const isSignalFired = (action === "BUY" || action === "SELL") && closedRejectPass;
  const isTradeActive = hasActivePosition || isSignalFired;

  const s8Fail = String(s8Status).includes("FAIL");
  const s8Pass = !s8Fail && (isPassText(s8Status) || (s2Pass && isTradeActive));
  const s9Fail = String(s9Status).includes("FAIL");
  const s9Pass = !s9Fail && (isPassText(s9Status) || (closedRejectPass && isTradeActive));
  const slTpPass = s8Pass && s9Pass;
  const slTpFail = s8Fail || s9Fail;

  const totalSteps = showM1Mode ? 6 : 7;
  const passedCount = showM1Mode
    ? [s1Pass, s2Pass, s3Pass, s4Pass, closedRejectPass, slTpPass].filter(Boolean).length
    : [s1Pass, s2Pass, s3Pass, s4Pass, closedRejectPass, s8Pass, s9Pass].filter(Boolean).length;

  const tradeDirection = hasActivePosition
    ? (activePosition.orderType || (activePosition.type === 0 ? "BUY" : "SELL")).toUpperCase()
    : action !== "NONE"
    ? action
    : isM15Bullish
    ? "BUY"
    : isM15Bearish
    ? "SELL"
    : "NONE";

  const isBullishSetup = tradeDirection === "BUY" || isM15Bullish;
  const isBearishSetup = tradeDirection === "SELL" || isM15Bearish;

  const livePrice = useMemo(() => {
    if (currentPrice && currentPrice > 0) return currentPrice;
    if (sweepPrice > 0) return sweepPrice;
    const rawM5Arr = Array.isArray(telemetry?.candles) ? telemetry.candles : null;
    if (rawM5Arr && rawM5Arr.length > 0) {
      const lastC = Number(rawM5Arr[rawM5Arr.length - 1]?.close || 0);
      if (lastC > 0) return lastC;
    }
    const rawM1Arr = Array.isArray(telemetry?.candles_m1) ? telemetry.candles_m1 : null;
    if (rawM1Arr && rawM1Arr.length > 0) {
      const lastC = Number(rawM1Arr[rawM1Arr.length - 1]?.close || 0);
      if (lastC > 0) return lastC;
    }
    if (isJpy) return 155.000;
    if (isForex) return 1.10000;
    if (isUs30) return 44000.00;
    if (isNas100) return 21000.00;
    if (isGer40) return 21500.00;
    return 3500.00;
  }, [currentPrice, sweepPrice, telemetry, isJpy, isForex, isUs30, isNas100, isGer40]);

  // Reliable Projected / Active Entry Price
  const effectiveEntryPrice = useMemo(() => {
    if (hasActivePosition && (activePosition.entryPrice || activePosition.entry)) {
      return Number(activePosition.entryPrice || activePosition.entry);
    }
    return livePrice;
  }, [hasActivePosition, activePosition, livePrice]);

  // Strict SL: prioritize active position SL, then engine/telemetry sl_price (M1/FVG-Refined), then Sweep ± asset buffer
  const effectiveSlPrice = useMemo(() => {
    if (hasActivePosition && activePosition && (Number(activePosition.sl) > 0 || Number(activePosition.slPrice) > 0)) {
      return Number(activePosition.sl || activePosition.slPrice);
    }
    let telSl = Number(telemetry?.sl_price ?? telemetry?.slPrice ?? 0);
    if (!(telSl > 0)) {
      const rawJson = telemetry?.fvg_bounds_json ?? telemetry?.fvgBoundsJson;
      if (rawJson) {
        try {
          const parsed = typeof rawJson === "string" ? JSON.parse(rawJson) : rawJson;
          if (parsed?.sl_price && Number(parsed.sl_price) > 0) telSl = Number(parsed.sl_price);
        } catch {}
      }
    }
    const minSlSpan = isIndices ? 12.0 : isMetals ? 2.0 : (isJpy ? 0.05 : 0.0005);
    if (telSl > 0 && Math.abs(effectiveEntryPrice - telSl) >= minSlSpan) {
      return roundPx(telSl);
    }
    const minSweepDist = isIndices ? 15.0 : isMetals ? 3.0 : (isJpy ? 0.10 : 0.0010);
    if (sweepPrice > 0 && Math.abs(effectiveEntryPrice - sweepPrice) >= minSweepDist) {
      return isBearishSetup
        ? roundPx(sweepPrice + defaultBuf)
        : roundPx(sweepPrice - defaultBuf);
    }
    // Baseline institutional SMC structural risk:
    const defaultSlDist = isIndices ? 58.0 : isMetals ? 7.50 : (isJpy ? 0.18 : 0.0018);
    return isBearishSetup
      ? roundPx(effectiveEntryPrice + defaultSlDist)
      : roundPx(effectiveEntryPrice - defaultSlDist);
  }, [hasActivePosition, activePosition, telemetry, sweepPrice, isBearishSetup, defaultBuf, effectiveEntryPrice, isMetals, isIndices, isJpy, priceDecimals]);

  // Strict TP: dynamically prioritize opposing liquidity target from engine/telemetry, or calculated opposing target
  const effectiveTpPrice = useMemo(() => {
    if (hasActivePosition && activePosition && (Number(activePosition.tp) > 0 || Number(activePosition.tpPrice) > 0)) {
      return Number(activePosition.tp || activePosition.tpPrice);
    }
    let telTp: number | null = null;
    if (telemetry?.opposing_tp && Number(telemetry.opposing_tp) > 0) {
      telTp = Number(telemetry.opposing_tp);
    } else if (telemetry?.tp_price && Number(telemetry.tp_price) > 0) {
      telTp = Number(telemetry.tp_price);
    } else {
      const rawJson = telemetry?.fvg_bounds_json ?? telemetry?.fvgBoundsJson;
      if (rawJson) {
        try {
          const parsed = typeof rawJson === "string" ? JSON.parse(rawJson) : rawJson;
          if (parsed?.opposing_tp && Number(parsed.opposing_tp) > 0) telTp = Number(parsed.opposing_tp);
          else if (parsed?.tp_price && Number(parsed.tp_price) > 0) telTp = Number(parsed.tp_price);
        } catch {}
      }
    }
    if (telTp && telTp > 0) {
      return roundPx(telTp);
    }
    // Structural dealing range fallback: Target Swing Low (Bearish) or Swing High (Bullish) front-run by buffer
    const frontRunBuf = isIndices ? 9.35 : isMetals ? 0.75 : (isJpy ? 0.035 : 0.00035);
    let swLo = 0, swHi = 0;
    try {
      const rawJson = telemetry?.fvg_bounds_json ?? telemetry?.fvgBoundsJson;
      const parsed = typeof rawJson === "string" ? JSON.parse(rawJson) : rawJson;
      const cArr = Array.isArray(telemetry?.candles) ? telemetry.candles : parsed?.candles;
      if (Array.isArray(cArr) && cArr.length > 2) {
        const slc = cArr.slice(0, -1);
        swHi = Math.max(...slc.map((c: any) => Number(c.high || 0)));
        swLo = Math.min(...slc.filter((c: any) => Number(c.low) > 0).map((c: any) => Number(c.low)));
      }
    } catch {}
    if (isBearishSetup && swLo > 0 && swLo < effectiveEntryPrice) {
      return roundPx(swLo + frontRunBuf);
    }
    if (isBullishSetup && swHi > 0 && swHi > effectiveEntryPrice) {
      return roundPx(swHi - frontRunBuf);
    }
    const minFallbackSl = isIndices ? 21.25 : isMetals ? 2.5 : (isJpy ? 0.12 : 0.0012);
    const slDist = Math.max(minFallbackSl, Math.abs(effectiveEntryPrice - effectiveSlPrice));
    return isBearishSetup
      ? roundPx(effectiveEntryPrice - 2.60 * slDist)
      : roundPx(effectiveEntryPrice + 2.60 * slDist);
  }, [hasActivePosition, activePosition, effectiveEntryPrice, effectiveSlPrice, isBearishSetup, isBullishSetup, isMetals, isIndices, isJpy, priceDecimals, telemetry]);

  // Dual Target 1 (50% Partial Cash Book @ ~1.85R+ before Extended TP2 Runner)
  const effectiveTp1Price = useMemo(() => {
    let telTp1: number | null = null;
    if (telemetry?.tp1_price && Number(telemetry.tp1_price) > 0) {
      telTp1 = Number(telemetry.tp1_price);
    } else {
      const rawJson = telemetry?.fvg_bounds_json ?? telemetry?.fvgBoundsJson;
      if (rawJson) {
        try {
          const parsed = typeof rawJson === "string" ? JSON.parse(rawJson) : rawJson;
          if (parsed?.tp1_price && Number(parsed.tp1_price) > 0) telTp1 = Number(parsed.tp1_price);
        } catch {}
      }
    }
    if (telTp1 && telTp1 > 0) {
      return roundPx(telTp1);
    }
    if (effectiveTpPrice > 0 && effectiveEntryPrice > 0) {
      const fullMove = effectiveTpPrice - effectiveEntryPrice;
      const sepTol = isIndices ? 4.0 : isMetals ? 0.5 : (isJpy ? 0.05 : 0.0005);
      if (Math.abs(fullMove) > sepTol * 2) {
        return roundPx(effectiveEntryPrice + fullMove * 0.60);
      }
    }
    return 0;
  }, [telemetry, effectiveTpPrice, effectiveEntryPrice, isIndices, isMetals, isJpy, priceDecimals]);

  const effectiveRrr = useMemo(() => {
    const slDist = Math.abs(effectiveEntryPrice - effectiveSlPrice);
    if (slDist <= 0.00001) return 2.0;
    const tpDist = Math.abs(effectiveTpPrice - effectiveEntryPrice);
    return Number((tpDist / slDist).toFixed(2));
  }, [effectiveEntryPrice, effectiveSlPrice, effectiveTpPrice]);

  const effectiveRrr1 = useMemo(() => {
    if (!(effectiveTp1Price > 0)) return 0;
    const slDist = Math.abs(effectiveEntryPrice - effectiveSlPrice);
    if (slDist <= 0.00001) return 1.85;
    return Number((Math.abs(effectiveTp1Price - effectiveEntryPrice) / slDist).toFixed(2));
  }, [effectiveEntryPrice, effectiveSlPrice, effectiveTp1Price]);

  const entryPrice = effectiveEntryPrice;
  const slPrice = effectiveSlPrice;
  const tpPrice = effectiveTpPrice;

  // ATTACH NATIVE NON-PASSIVE WHEEL LISTENER FOR SMOOTH CURSOR ZOOMING
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      e.stopPropagation();
      const zoomStep = 0.25;
      if (e.deltaY < 0) {
        setZoomLevel((prev) => Math.min(3.5, Number((prev + zoomStep).toFixed(2))));
      } else {
        setZoomLevel((prev) => Math.max(0.4, Number((prev - zoomStep).toFixed(2))));
      }
    };

    el.addEventListener("wheel", onWheel, { passive: false });
    return () => {
      el.removeEventListener("wheel", onWheel);
    };
  }, []);

  // 1. Extract Real MT5 M1/M5 Candlesticks from Bot Telemetry Feed
  const { realCandles, hasRealM1, hasRealM5 } = useMemo<{
    realCandles: Candle[] | null;
    hasRealM1: boolean;
    hasRealM5: boolean;
  }>(() => {
    try {
      let rawM5: any[] | null = null;
      let rawM1: any[] | null = null;
      if (Array.isArray(telemetry?.candles) && telemetry.candles.length >= 8) {
        rawM5 = telemetry.candles;
      }
      if (Array.isArray(telemetry?.candles_m1) && telemetry.candles_m1.length >= 8) {
        rawM1 = telemetry.candles_m1;
      }
      if (!rawM5 || !rawM1) {
        const rawJson = telemetry?.fvg_bounds_json ?? telemetry?.fvgBoundsJson;
        if (rawJson) {
          const parsed = typeof rawJson === "string" ? JSON.parse(rawJson) : rawJson;
          if (!rawM5 && Array.isArray(parsed?.candles) && parsed.candles.length >= 8) {
            rawM5 = parsed.candles;
          }
          if (!rawM1 && Array.isArray(parsed?.candles_m1) && parsed.candles_m1.length >= 8) {
            rawM1 = parsed.candles_m1;
          }
        }
      }

      const m1Ok = Boolean(rawM1 && rawM1.length >= 8);
      const m5Ok = Boolean(rawM5 && rawM5.length >= 8);
      const rawList = chartTimeframe === "M1" && m1Ok ? rawM1 : rawM5;

      if (!rawList || rawList.length < 8) {
        return { realCandles: null, hasRealM1: m1Ok, hasRealM5: m5Ok };
      }

      // Slice to match zoom level or responsive count
      const maxCount = isMobile
        ? Math.max(12, Math.min(48, Math.round((chartTimeframe === "M1" ? 26 : 18) / zoomLevel)))
        : Math.max(16, Math.min(60, Math.round((chartTimeframe === "M1" ? 45 : 32) / zoomLevel)));

      const sliced = rawList.slice(-maxCount);

      // Guard against stale cross-asset candle scale mismatches (e.g., XAUUSD $3500 vs EURUSD 1.09)
      const sampleClose = Number(rawList[rawList.length - 1]?.close || 0);
      if (currentPrice && currentPrice > 0 && sampleClose > 0 && Math.abs(sampleClose - currentPrice) > Math.max(currentPrice * 0.25, 0.1)) {
        return { realCandles: null, hasRealM1: false, hasRealM5: false };
      }

      // Map to Candle objects
      const mapped: Candle[] = sliced.map((c, i) => {
        const isLast = i === sliced.length - 1;
        const openP = Number(c.open);
        const closeP = isLast && livePrice > 0 && Math.abs(livePrice - openP) < Math.max(openP * 0.15, 0.05) ? livePrice : Number(c.close);
        const highP = isLast ? Math.max(Number(c.high), closeP) : Number(c.high);
        const lowP = isLast ? Math.min(Number(c.low), closeP) : Number(c.low);
        return {
          time: c.time || "",
          open: openP,
          high: highP,
          low: lowP,
          close: closeP,
          isBullish: closeP >= openP,
          volume: Number(c.volume || 100),
          isSweep: Boolean(c.isSweep),
          isChoch: Boolean(c.isChoch),
          isRetest: Boolean(c.isRetest),
          isRejection: Boolean(c.isRejection),
        };
      });

      const markerTol = isIndices ? 17.0 : isMetals ? 2.5 : (isJpy ? 0.30 : 0.0030);
      // Identify milestone candles if not already tagged
      if (s2Pass && sweepPrice > 0 && !mapped.some((c) => c.isSweep)) {
        let bestIdx = -1;
        let bestDiff = Infinity;
        mapped.forEach((c, idx) => {
          const target = isBullishSetup ? c.low : c.high;
          const diff = Math.abs(target - sweepPrice);
          if (diff < bestDiff) {
            bestDiff = diff;
            bestIdx = idx;
          }
        });
        if (bestIdx >= 0 && bestDiff < markerTol) {
          mapped[bestIdx].isSweep = true;
        }
      }

      if (s3Pass && chochPrice > 0 && !mapped.some((c) => c.isChoch)) {
        let bestIdx = -1;
        let bestDiff = Infinity;
        mapped.forEach((c, idx) => {
          const target = isBullishSetup ? c.high : c.low;
          const diff = Math.abs(target - chochPrice);
          if (diff < bestDiff) {
            bestDiff = diff;
            bestIdx = idx;
          }
        });
        if (bestIdx >= 0 && bestDiff < markerTol) {
          mapped[bestIdx].isChoch = true;
        }
      }

      return { realCandles: mapped, hasRealM1: m1Ok, hasRealM5: m5Ok };
    } catch {
      return { realCandles: null, hasRealM1: false, hasRealM5: false };
    }
  }, [telemetry, chartTimeframe, currentPrice, livePrice, zoomLevel, isMobile, s2Pass, s3Pass, sweepPrice, chochPrice, isBullishSetup, isMetals, isIndices, isJpy]);

  // Construct Realistic M5/M1 Candlesticks Graphically Representing the SMC Sequence (Real MT5 + Schematic Fallback)
  const candles = useMemo<Candle[]>(() => {
    // If real MT5 candlesticks are available from bot telemetry, use them directly!
    if (realCandles && realCandles.length >= 8) {
      return realCandles;
    }

    const bars: Candle[] = [];
    const step = isIndices ? 5.5 : isMetals ? 0.65 : (isJpy ? 0.03 : 0.0003);
    const now = Date.now();
    const count = isMobile
      ? Math.max(8, Math.min(36, Math.round(18 / zoomLevel)))
      : Math.max(8, Math.min(60, Math.round(28 / zoomLevel)));

    // Reference SMC anchor levels
    const swP =
      sweepPrice > 0
        ? sweepPrice
        : isBullishSetup
        ? roundPx(livePrice - step * 6.5)
        : roundPx(livePrice + step * 6.5);

    const chP =
      chochPrice > 0
        ? chochPrice
        : isBullishSetup
        ? roundPx(swP + step * 4.0)
        : roundPx(swP - step * 4.0);

    // Milestone bar indices across the timeline (0 = oldest, count - 1 = live forming bar)
    const sweepIdx = Math.max(2, Math.floor(count * 0.35));
    const chochIdx = Math.max(sweepIdx + 2, Math.floor(count * 0.55));
    const retestIdx = Math.max(chochIdx + 2, Math.floor(count * 0.72));
    const rejectionIdx = Math.max(retestIdx + 1, Math.min(count - 2, Math.floor(count * 0.86)));
    const liveIdx = count - 1;

    // Build contiguous sequence: bar[k].open ALWAYS equals bar[k-1].close
    let prevClose = isBullishSetup
      ? swP + step * (sweepIdx * 0.45 + 1.2)
      : swP - step * (sweepIdx * 0.45 + 1.2);

    for (let k = 0; k < count; k++) {
      const idxFromEnd = count - 1 - k;
      const t = new Date(now - idxFromEnd * 5 * 60 * 1000);
      const timeStr = formatPktTime(t, { withSeconds: false, hour12: false, suffix: false });

      const openP = prevClose;
      let closeP = openP;
      let isSweep = false;
      let isChoch = false;
      let isRetest = false;
      let isRejection = false;

      if (k === liveIdx) {
        // Current forming candle: close is strictly identical to livePrice
        closeP = livePrice;
      } else if (k < sweepIdx) {
        // Phase 1: Pre-sweep trend leading down (or up) to liquidity level
        const progress = (k + 1) / sweepIdx;
        const target = isBullishSetup
          ? swP + step * 0.35 + (1 - progress) * step * 2.5
          : swP - step * 0.35 - (1 - progress) * step * 2.5;
        // Alternating small candles with net drift towards sweep
        const micro = (k % 3 === 0 ? 0.3 : -0.2) * step;
        closeP = isBullishSetup
          ? Math.max(swP + step * 0.2, target + micro)
          : Math.min(swP - step * 0.2, target + micro);
      } else if (k === sweepIdx) {
        // Phase 2: Liquidity sweep candle
        isSweep = s2Pass;
        // Closes back inside structure
        closeP = isBullishSetup ? swP + step * 0.5 : swP - step * 0.5;
      } else if (k > sweepIdx && k < chochIdx) {
        // Phase 3: Displacement impulse surge towards CHoCH
        const progress = (k - sweepIdx) / (chochIdx - sweepIdx);
        closeP = isBullishSetup
          ? openP + step * (0.8 + progress * 0.4)
          : openP - step * (0.8 + progress * 0.4);
      } else if (k === chochIdx) {
        // Phase 4: CHoCH breakout candle (closes beyond chochPrice)
        isChoch = s3Pass;
        closeP = isBullishSetup ? chP + step * 0.45 : chP - step * 0.45;
      } else if (k > chochIdx && k < retestIdx) {
        // Phase 5: Post-CHoCH peak / transition to pullback
        const fvgMid = (swP + chP) * 0.5;
        closeP = (openP + fvgMid) * 0.5;
      } else if (k === retestIdx) {
        // Phase 6: Retest candle dipping into FVG zone
        isRetest = s5Pass;
        const fvgMid = (swP + chP) * 0.5;
        closeP = isBullishSetup ? fvgMid + step * 0.15 : fvgMid - step * 0.15;
      } else if (k === rejectionIdx) {
        // Phase 7: Rejection candle closing in trend direction away from FVG
        isRejection = s6Pass;
        closeP = isBullishSetup ? openP + step * 0.65 : openP - step * 0.65;
      } else {
        // Phase 8: Expansion after closed rejection confirmation
        const remaining = liveIdx - k;
        const stepDelta = (livePrice - openP) / (remaining + 1);
        closeP = openP + stepDelta;
      }

      // Calculate realistic wicks
      let highP = Math.max(openP, closeP) + step * 0.25;
      let lowP = Math.min(openP, closeP) - step * 0.25;

      if (k === sweepIdx) {
        // Accentuate the liquidity sweep wick
        const sweepDip = isIndices ? 3.0 : isMetals ? 0.35 : (isJpy ? 0.02 : 0.0002);
        if (isBullishSetup) {
          lowP = swP - sweepDip;
          highP = Math.max(openP, closeP) + step * 0.2;
        } else {
          highP = swP + sweepDip;
          lowP = Math.min(openP, closeP) - step * 0.2;
        }
      } else if (k === liveIdx) {
        // Final live candle: ensure wick wraps livePrice neatly
        highP = Math.max(openP, livePrice) + (livePrice >= openP ? step * 0.2 : step * 0.08);
        lowP = Math.min(openP, livePrice) - (livePrice <= openP ? step * 0.2 : step * 0.08);
      } else if (k === rejectionIdx) {
        const fvgMid = (swP + chP) * 0.5;
        if (isBullishSetup) {
          lowP = Math.min(lowP, fvgMid - step * 0.3);
        } else {
          highP = Math.max(highP, fvgMid + step * 0.3);
        }
      }

      bars.push({
        time: timeStr,
        open: roundPx(openP),
        high: roundPx(highP),
        low: roundPx(lowP),
        close: roundPx(closeP),
        isBullish: closeP >= openP,
        volume: 720,
        isSweep,
        isChoch,
        isRetest,
        isRejection,
      });

      prevClose = closeP;
    }

    return bars;
  }, [
    realCandles,
    livePrice,
    sweepPrice,
    chochPrice,
    isMetals,
    isBullishSetup,
    isBearishSetup,
    zoomLevel,
    isMobile,
    s2Pass,
    s3Pass,
    s5Pass,
    s6Pass,
  ]);

  const shouldShowTradeLevels = isTradeActive || s7Pass;

  // Parsed Active SMC Zones (FVG, OB, Breaker, iFVG) from telemetry + activeZones + local candle OB detector
  const parsedActiveZones = useMemo(() => {
    const rawInputs: Array<{ type: string; label: string; range: string }> = [...(activeZones || [])];
    try {
      const rawJson = telemetry?.fvg_bounds_json ?? telemetry?.fvgBoundsJson;
      if (rawJson) {
        const parsed = typeof rawJson === "string" ? JSON.parse(rawJson) : rawJson;
        if (parsed && typeof parsed === "object") {
          const mapTel = (arr: any[], type: string, label: string) => {
            if (!Array.isArray(arr)) return;
            for (const pair of arr) {
              if (Array.isArray(pair) && pair.length >= 2) {
                rawInputs.push({ type, label, range: `${pair[0]}-${pair[1]}` });
              }
            }
          };
          mapTel(parsed.bullish_ob, "BULLISH_OB", "🟢 BULLISH ORDER BLOCK");
          mapTel(parsed.bearish_ob, "BEARISH_OB", "🔴 BEARISH ORDER BLOCK");
          mapTel(parsed.bullish_breaker, "BULLISH_BREAKER", "🟠 BULLISH BREAKER");
          mapTel(parsed.bearish_breaker, "BEARISH_BREAKER", "🟠 BEARISH BREAKER");
          mapTel(parsed.bullish_ifvg, "BULLISH_IFVG", "🟣 BULLISH iFVG");
          mapTel(parsed.bearish_ifvg, "BEARISH_IFVG", "🟣 BEARISH iFVG");
          mapTel(parsed.bullish_fvg, "BULLISH_FVG", "🟢 BULLISH FVG");
          mapTel(parsed.bearish_fvg, "BEARISH_FVG", "🔴 BEARISH FVG");
        }
      }
    } catch {}

    // Local Order Block detection on visible candlesticks if telemetry lacked OB bounds
    const hasObInRaw = rawInputs.some((z) => String(z.type).toUpperCase().includes("OB"));
    if (!hasObInRaw && candles && candles.length >= 6) {
      const minDisp = isIndices ? 6.8 : isMetals ? 0.8 : (isJpy ? 0.025 : 0.0004);
      let foundBull: [number, number] | null = null;
      let foundBear: [number, number] | null = null;
      for (let i = candles.length - 2; i >= 2; i--) {
        const disp = Math.abs(candles[i].close - candles[i].open);
        if (disp < minDisp) continue;
        if (!foundBull && candles[i - 1].close < candles[i - 1].open && candles[i].close > candles[i].open && candles[i].close > candles[i - 2].high) {
          foundBull = [candles[i - 1].low, candles[i - 1].high];
        }
        if (!foundBear && candles[i - 1].close > candles[i - 1].open && candles[i].close < candles[i].open && candles[i].close < candles[i - 2].low) {
          foundBear = [candles[i - 1].low, candles[i - 1].high];
        }
        if (foundBull && foundBear) break;
      }
      if (foundBull) rawInputs.push({ type: "BULLISH_OB", label: "🟢 BULLISH ORDER BLOCK", range: `${foundBull[0]}-${foundBull[1]}` });
      if (foundBear) rawInputs.push({ type: "BEARISH_OB", label: "🔴 BEARISH ORDER BLOCK", range: `${foundBear[0]}-${foundBear[1]}` });
    }

    if (rawInputs.length === 0) return [];
    const list: Array<{
      type: string;
      name: string;
      isBullish: boolean;
      low: number;
      high: number;
      label: string;
    }> = [];
    const maxDist = isIndices ? 185.0 : isMetals ? 22.0 : (isJpy ? 1.80 : 0.0180);
    const dupTol = isIndices ? 3.0 : isMetals ? 0.35 : (isJpy ? 0.03 : 0.0003);
    const seenRanges: string[] = [];

    const getCategory = (typeStr: string, labelStr: string) => {
      const u = `${typeStr} ${labelStr}`.toUpperCase();
      if (u.includes("IFVG")) return "IFVG";
      if (u.includes("BREAKER")) return "BREAKER";
      if (u.includes("OB")) return "OB";
      return "FVG";
    };

    for (const z of rawInputs) {
      if (!z.range || (z.label && z.label.toUpperCase().includes("USDT")) || (z.type && z.type.toUpperCase().includes("USDT"))) continue;
      const parts = z.range.split(/[\u2013\-]/);
      if (parts.length >= 2) {
        const low = parseFloat(parts[0].trim());
        const high = parseFloat(parts[1].trim());
        if (!isNaN(low) && !isNaN(high) && high > low) {
          const mid = (low + high) / 2;
          if (Math.abs(mid - livePrice) > maxDist) continue;

          const cat = getCategory(z.type || "", z.label || "");
          const isDuplicate = seenRanges.some((r) => {
            const [rCat, rL, rH] = r.split(":");
            return rCat === cat && Math.abs(Number(rL) - low) < dupTol && Math.abs(Number(rH) - high) < dupTol;
          });
          if (isDuplicate) continue;
          seenRanges.push(`${cat}:${low.toFixed(4)}:${high.toFixed(4)}`);

          const isBullish = z.type.toUpperCase().includes("BULLISH") || z.label.includes("🟢");
          const name = z.type.replace("BULLISH_", "").replace("BEARISH_", "");
          list.push({
            type: z.type,
            name,
            isBullish,
            low,
            high,
            label: z.label,
          });
        }
      }
    }

    // Guarantee visibility for BOTH Bullish/Bearish OB, BREAKER, iFVG & FVG (max 6 zones cleanly)
    const picked: typeof list = [];
    const pickedKeys = new Set<string>();
    const pushItem = (match: (typeof list)[0] | undefined) => {
      if (!match) return;
      const key = `${match.type}:${match.low.toFixed(4)}:${match.high.toFixed(4)}`;
      if (!pickedKeys.has(key)) {
        picked.push(match);
        pickedKeys.add(key);
      }
    };
    pushItem(list.find((item) => getCategory(item.type, item.label) === "OB" && item.isBullish));
    pushItem(list.find((item) => getCategory(item.type, item.label) === "OB" && !item.isBullish));
    for (const cat of ["IFVG", "BREAKER", "FVG"]) {
      pushItem(list.find((item) => getCategory(item.type, item.label) === cat));
    }
    for (const item of list) {
      if (picked.length >= 6) break;
      pushItem(item);
    }
    return picked;
  }, [activeZones, telemetry, candles, livePrice, isMetals, isIndices, isJpy]);

  // FVG Bounds: When M1 LTF active check M1 candles first, then bot telemetry M5 zones; never fabricate fake FVG before CHoCH
  const fvgBounds = useMemo(() => {
    if (chartTimeframe === "M1" && showM1Mode && hasRealM1 && realCandles && realCandles.length >= 6) {
      const m1GapMin = isIndices ? 2.2 : isMetals ? 0.25 : (isJpy ? 0.015 : 0.00015);
      for (let i = realCandles.length - 1; i >= 2; i--) {
        if (isBullishSetup) {
          const lowB = realCandles[i - 2].high;
          const highB = realCandles[i].low;
          if (highB - lowB >= m1GapMin && Math.abs((lowB + highB) / 2 - livePrice) <= (isIndices ? 120.0 : isMetals ? 12.0 : (isJpy ? 0.80 : 0.0080))) {
            let mit = false;
            for (let j = i + 1; j < realCandles.length - 1; j++) {
              if (realCandles[j].close < lowB - (isIndices ? 1.0 : isMetals ? 0.10 : (isJpy ? 0.01 : 0.0001))) { mit = true; break; }
            }
            if (!mit) return { low: lowB, high: highB, label: "M1 DISPLACEMENT FVG" };
          }
        } else {
          const highB = realCandles[i - 2].low;
          const lowB = realCandles[i].high;
          if (highB - lowB >= m1GapMin && Math.abs((lowB + highB) / 2 - livePrice) <= (isIndices ? 120.0 : isMetals ? 12.0 : (isJpy ? 0.80 : 0.0080))) {
            let mit = false;
            for (let j = i + 1; j < realCandles.length - 1; j++) {
              if (realCandles[j].close > highB + (isIndices ? 1.0 : isMetals ? 0.10 : (isJpy ? 0.01 : 0.0001))) { mit = true; break; }
            }
            if (!mit) return { low: lowB, high: highB, label: "M1 DISPLACEMENT FVG" };
          }
        }
      }
    }

    // 1. Check telemetry JSON for exact FVG bounds
    try {
      const rawJson = telemetry?.fvg_bounds_json ?? telemetry?.fvgBoundsJson;
      if (rawJson) {
        const parsed = typeof rawJson === "string" ? JSON.parse(rawJson) : rawJson;
        if (typeof parsed === "object" && parsed !== null) {
          const list = isBullishSetup
            ? parsed.bullish_fvg || []
            : parsed.bearish_fvg || [];
          const fvgProx = isIndices ? 153.0 : isMetals ? 15.0 : (isJpy ? 1.20 : 0.0120);
          for (const item of [...list].reverse()) {
            if (Array.isArray(item) && item.length >= 2) {
              const l = Number(item[0]);
              const h = Number(item[1]);
              const avg = (l + h) / 2;
              if (Math.abs(avg - livePrice) <= fvgProx && h > l) {
                return { low: l, high: h, label: chartTimeframe === "M1" ? "M5/M1 BOT FVG" : "BOT DETECTED FVG" };
              }
            }
          }
        }
      }
    } catch {}

    // 2. Check activeZones from bot scanner (exclude iFVG so iFVG renders separately as Inversion FVG)
    if (parsedActiveZones && parsedActiveZones.length > 0) {
      const fvgZone = parsedActiveZones.find((z) => z.type.toUpperCase().includes("FVG") && !z.type.toUpperCase().includes("IFVG"));
      if (fvgZone && fvgZone.high > fvgZone.low) {
        return { low: fvgZone.low, high: fvgZone.high, label: fvgZone.label || "ACTIVE FVG" };
      }
    }

    // 3. Structural displacement fallback only after CHoCH + Sweep actually confirmed (never draw fake FVG while Sweep is pending)
    if (s4Pass && sweepPrice > 0 && chochPrice > 0) {
      const low = isBullishSetup ? roundPx(sweepPrice + (chochPrice - sweepPrice) * 0.35) : roundPx(chochPrice + (sweepPrice - chochPrice) * 0.35);
      const high = isBullishSetup ? roundPx(sweepPrice + (chochPrice - sweepPrice) * 0.65) : roundPx(chochPrice + (sweepPrice - chochPrice) * 0.65);
      if (high > low) {
        return { low: Math.min(low, high), high: Math.max(low, high), label: chartTimeframe === "M1" ? "M1 DISPLACEMENT FVG" : "C4 DISPLACEMENT FVG" };
      }
    }

    return null;
  }, [telemetry, chartTimeframe, showM1Mode, hasRealM1, realCandles, parsedActiveZones, livePrice, sweepPrice, chochPrice, isMetals, isIndices, isJpy, priceDecimals, isBullishSetup, s4Pass]);

  // Institutional Swing Structure Levels (Buy-Side & Sell-Side Liquidity + Real Confirmed CHoCH Only)
  const swingStructure = useMemo(() => {
    if (!candles || candles.length < 5) {
      return { swingHigh: 0, swingLow: 0, chochLvl: 0 };
    }
    const completed = candles.slice(0, -1);
    const highs = completed.map((c) => c.high);
    const lows = completed.map((c) => c.low);

    const highest = Math.max(...highs);
    const lowest = Math.min(...lows);

    const swingHigh = sweepPrice > 0 && isBearishSetup ? sweepPrice : highest;
    const swingLow = sweepPrice > 0 && isBullishSetup ? sweepPrice : lowest;
    const chochLvl = chochPrice > 0 && s3Pass ? chochPrice : 0;

    return {
      swingHigh: roundPx(swingHigh),
      swingLow: roundPx(swingLow),
      chochLvl: roundPx(chochLvl),
    };
  }, [candles, sweepPrice, chochPrice, s3Pass, isBullishSetup, isBearishSetup, priceDecimals]);

  // Dimensions & Price Mapping (Full-Height TradingView Candlestick Proportions)
  const svgWidth = Math.max(320, containerWidth);
  const svgHeight = isMobile ? 410 : 470;
  const chartLeft = isMobile ? 6 : 20;
  const rightTagWidth = isMobile ? 96 : 154;
  const chartRight = svgWidth - (rightTagWidth + 6);
  const chartTop = isMobile ? 16 : 25;
  const chartBottom = svgHeight - (isMobile ? 26 : 35);
  const plotWidth = Math.max(100, chartRight - chartLeft);
  const plotHeight = Math.max(100, chartBottom - chartTop);

  const showSlLevel = isTradeActive || s2Pass;
  const showTpLevel = isTradeActive || s4Pass;
  const showEntryLevel = isTradeActive || closedRejectPass;

  // STRICT SCALPING SCALING: Scale cleanly to VISIBLE CANDLESTICKS across Metals, Indices & 5-decimal Forex/JPY!
  const rawCandleLows = useMemo(() => candles.map((c) => c.low), [candles]);
  const rawCandleHighs = useMemo(() => candles.map((c) => c.high), [candles]);
  const candleBaseLow = Math.min(...rawCandleLows);
  const candleBaseHigh = Math.max(...rawCandleHighs);
  const baseSpan = Math.max(candleBaseHigh - candleBaseLow, isIndices ? 5.0 : isMetals ? 0.5 : (isJpy ? 0.01 : 0.0001));
  const useLiveInBounds = livePrice > 0 && Math.abs(livePrice - (candleBaseLow + candleBaseHigh) / 2) <= Math.max(baseSpan * 15, isIndices ? 300 : isMetals ? 35 : (isJpy ? 2.5 : 0.025));
  const candleMin = useLiveInBounds ? Math.min(candleBaseLow, livePrice) : candleBaseLow;
  const candleMax = useLiveInBounds ? Math.max(candleBaseHigh, livePrice) : candleBaseHigh;
  const candleSpan = Math.max(candleMax - candleMin, isIndices ? 5.0 : isMetals ? 0.5 : (isJpy ? 0.01 : 0.0001));
  const vertPad = Math.max(candleSpan * 0.16, isIndices ? 7.5 : isMetals ? 0.90 : (isJpy ? 0.008 : 0.00008));

  const minPrice = useMemo(() => {
    let min = candleMin - vertPad;
    const pad = Math.max(candleSpan * 0.10, isIndices ? 6.8 : isMetals ? 0.80 : (isJpy ? 0.006 : 0.00006));
    if (showSlLevel && effectiveSlPrice > 0 && candleMin - effectiveSlPrice <= candleSpan * 1.5) {
      min = Math.min(min, effectiveSlPrice - pad);
    }
    if (showTpLevel && effectiveTpPrice > 0 && candleMin - effectiveTpPrice <= candleSpan * 1.5) {
      min = Math.min(min, effectiveTpPrice - pad);
    }
    if (swingStructure.swingLow > 0 && candleMin - swingStructure.swingLow <= candleSpan * 1.3) {
      min = Math.min(min, swingStructure.swingLow - pad);
    }
    if (fvgBounds && fvgBounds.low > 0 && candleMin - fvgBounds.low <= candleSpan * 1.2) {
      min = Math.min(min, fvgBounds.low - pad);
    }
    return roundPx(min);
  }, [candleMin, vertPad, candleSpan, showSlLevel, effectiveSlPrice, showTpLevel, effectiveTpPrice, swingStructure.swingLow, fvgBounds, isMetals, isIndices, isJpy, priceDecimals]);

  const maxPrice = useMemo(() => {
    let max = candleMax + vertPad;
    const pad = Math.max(candleSpan * 0.10, isIndices ? 6.8 : isMetals ? 0.80 : (isJpy ? 0.006 : 0.00006));
    if (showTpLevel && effectiveTpPrice > 0 && effectiveTpPrice - candleMax <= candleSpan * 1.5) {
      max = Math.max(max, effectiveTpPrice + pad);
    }
    if (showSlLevel && effectiveSlPrice > 0 && effectiveSlPrice - candleMax <= candleSpan * 1.5) {
      max = Math.max(max, effectiveSlPrice + pad);
    }
    if (swingStructure.swingHigh > 0 && swingStructure.swingHigh - candleMax <= candleSpan * 1.3) {
      max = Math.max(max, swingStructure.swingHigh + pad);
    }
    if (fvgBounds && fvgBounds.high > 0 && fvgBounds.high - candleMax <= candleSpan * 1.2) {
      max = Math.max(max, fvgBounds.high + pad);
    }
    return roundPx(max);
  }, [candleMax, vertPad, candleSpan, showTpLevel, effectiveTpPrice, showSlLevel, effectiveSlPrice, swingStructure.swingHigh, fvgBounds, isMetals, isIndices, isJpy, priceDecimals]);

  const minRangeFloor = isIndices ? 1.0 : isMetals ? 0.10 : (isJpy ? 0.01 : 0.00010);
  const priceRange = Math.max(maxPrice - minPrice, minRangeFloor);

  const getY = (priceVal: number) => {
    const clamped = Math.max(minPrice, Math.min(maxPrice, priceVal));
    return chartBottom - ((clamped - minPrice) / priceRange) * plotHeight;
  };

  const candleSpacing = plotWidth / candles.length;
  // Thick, bold, high-visibility TradingView-like candlesticks that enlarge when zoomed in!
  const candleBodyWidth = Math.max(isMobile ? 10 : 14, Math.min(isMobile ? 26 : 42, candleSpacing * 0.76));

  // Market Structure Zigzag Path & Fractal Swing Points
  const marketStructure = useMemo(() => {
    if (!candles || candles.length < 5) {
      return {
        swings: [] as Array<{ idx: number; price: number; type: "HH" | "HL" | "LH" | "LL"; x: number; y: number; label: string; isHigh: boolean }>,
        path: "",
        bosMarkers: [] as Array<{ x1: number; x2: number; y: number; price: number; isBull: boolean }>,
        hasEqh: false,
        hasEql: false,
      };
    }

    const swings: Array<{
      idx: number;
      price: number;
      type: "HH" | "HL" | "LH" | "LL";
      x: number;
      y: number;
      label: string;
      isHigh: boolean;
    }> = [];

    // Find fractal swing peaks & valleys calibrated to active M1 vs M5 timeframe & asset scale
    const minAmp = chartTimeframe === "M1"
      ? (isIndices ? 6.0 : isMetals ? 0.90 : (isJpy ? 0.04 : 0.0003))
      : (isIndices ? 21.25 : isMetals ? 2.50 : (isJpy ? 0.10 : 0.0009));

    // Find institutional structural swing peaks & valleys (2-bar window + min depth filter)
    for (let i = 2; i < candles.length - 2; i++) {
      const curr = candles[i];
      const cx = chartLeft + (i + 0.5) * candleSpacing;

      let isFractalHigh = true;
      let isFractalLow = true;

      for (let j = 1; j <= 2; j++) {
        if (candles[i - j].high > curr.high || candles[i + j].high > curr.high) isFractalHigh = false;
        if (candles[i - j].low < curr.low || candles[i + j].low < curr.low) isFractalLow = false;
      }

      if (isFractalHigh) {
        const localMin = Math.min(...candles.slice(Math.max(0, i - 4), Math.min(candles.length, i + 5)).map((c) => c.low));
        if (curr.high - localMin < minAmp) isFractalHigh = false;
      }

      if (isFractalLow) {
        const localMax = Math.max(...candles.slice(Math.max(0, i - 4), Math.min(candles.length, i + 5)).map((c) => c.high));
        if (localMax - curr.low < minAmp) isFractalLow = false;
      }

      if (isFractalHigh && !isFractalLow) {
        const lastSwing = swings[swings.length - 1];
        if (lastSwing && lastSwing.isHigh) {
          if (curr.high > lastSwing.price) {
            const prevHigh = [...swings.slice(0, -1)].reverse().find((s) => s.isHigh);
            const tag: "HH" | "LH" = prevHigh ? (curr.high >= prevHigh.price ? "HH" : "LH") : (isBullishSetup ? "HH" : "LH");
            swings[swings.length - 1] = {
              idx: i,
              price: curr.high,
              type: tag,
              x: cx,
              y: getY(curr.high),
              label: tag,
              isHigh: true,
            };
          }
        } else {
          const prevHigh = [...swings].reverse().find((s) => s.isHigh);
          const tag: "HH" | "LH" = prevHigh ? (curr.high >= prevHigh.price ? "HH" : "LH") : (isBullishSetup ? "HH" : "LH");
          swings.push({
            idx: i,
            price: curr.high,
            type: tag,
            x: cx,
            y: getY(curr.high),
            label: tag,
            isHigh: true,
          });
        }
      } else if (isFractalLow && !isFractalHigh) {
        const lastSwing = swings[swings.length - 1];
        if (lastSwing && !lastSwing.isHigh) {
          if (curr.low < lastSwing.price) {
            const prevLow = [...swings.slice(0, -1)].reverse().find((s) => !s.isHigh);
            const tag: "HL" | "LL" = prevLow ? (curr.low <= prevLow.price ? "LL" : "HL") : (isBullishSetup ? "HL" : "LL");
            swings[swings.length - 1] = {
              idx: i,
              price: curr.low,
              type: tag,
              x: cx,
              y: getY(curr.low),
              label: tag,
              isHigh: false,
            };
          }
        } else {
          const prevLow = [...swings].reverse().find((s) => !s.isHigh);
          const tag: "HL" | "LL" = prevLow ? (curr.low <= prevLow.price ? "LL" : "HL") : (isBullishSetup ? "HL" : "LL");
          swings.push({
            idx: i,
            price: curr.low,
            type: tag,
            x: cx,
            y: getY(curr.low),
            label: tag,
            isHigh: false,
          });
        }
      }
    }

    // Polyline path connecting the structural swings + BOS levels + Equal Highs/Lows
    let path = "";
    if (swings.length >= 2) {
      path = swings.map((s, idx) => `${idx === 0 ? "M" : "L"} ${s.x.toFixed(1)} ${s.y.toFixed(1)}`).join(" ");
    }

    const bosMarkers: Array<{ x1: number; x2: number; y: number; price: number; isBull: boolean }> = [];
    const hiSwings = swings.filter((s) => s.isHigh);
    const loSwings = swings.filter((s) => !s.isHigh);
    for (let i = 1; i < hiSwings.length; i++) {
      if (hiSwings[i].type === "HH" && hiSwings[i].price > hiSwings[i - 1].price) {
        bosMarkers.push({
          x1: hiSwings[i - 1].x,
          x2: hiSwings[i].x,
          y: getY(hiSwings[i - 1].price),
          price: hiSwings[i - 1].price,
          isBull: true,
        });
      }
    }
    for (let i = 1; i < loSwings.length; i++) {
      if (loSwings[i].type === "LL" && loSwings[i].price < loSwings[i - 1].price) {
        bosMarkers.push({
          x1: loSwings[i - 1].x,
          x2: loSwings[i].x,
          y: getY(loSwings[i - 1].price),
          price: loSwings[i - 1].price,
          isBull: false,
        });
      }
    }

    const eqTol = isIndices ? 8.5 : isMetals ? 0.9 : (isJpy ? 0.04 : 0.0004);
    const hasEqh = hiSwings.length >= 2 && Math.abs(hiSwings[hiSwings.length - 1].price - hiSwings[hiSwings.length - 2].price) <= eqTol;
    const hasEql = loSwings.length >= 2 && Math.abs(loSwings[loSwings.length - 1].price - loSwings[loSwings.length - 2].price) <= eqTol;

    return { swings, path, bosMarkers: bosMarkers.slice(-3), hasEqh, hasEql };
  }, [candles, candleSpacing, chartLeft, isBullishSetup, minPrice, maxPrice, priceRange, plotHeight, chartBottom, isIndices, isMetals, isJpy]);

  // Fibonacci OTE Retracement Levels (50.0% EQ -> 61.8% -> 70.2% -> 78.6% Discount/Premium)
  const fibOverlay = useMemo(() => {
    let fib100 = 0;
    let fib0 = 0;
    let isBull = isBullishSetup;
    try {
      const rawJson = telemetry?.fvg_bounds_json ?? telemetry?.fvgBoundsJson;
      const parsed = rawJson ? (typeof rawJson === "string" ? JSON.parse(rawJson) : rawJson) : null;
      if (parsed?.fib_swing && Number(parsed.fib_swing.fib_100) > 0 && Number(parsed.fib_swing.fib_0) > 0) {
        fib100 = Number(parsed.fib_swing.fib_100);
        fib0 = Number(parsed.fib_swing.fib_0);
        isBull = Boolean(parsed.fib_swing.is_bull);
      }
    } catch {}

    if (!(fib100 > 0 && fib0 > 0) && swingStructure.swingHigh > swingStructure.swingLow) {
      fib100 = isBull ? swingStructure.swingLow : swingStructure.swingHigh;
      fib0 = isBull ? swingStructure.swingHigh : swingStructure.swingLow;
    }

    const minSpan = isIndices ? 12.0 : isMetals ? 1.5 : (isJpy ? 0.08 : 0.0008);
    if (!(fib100 > 0 && fib0 > 0) || Math.abs(fib0 - fib100) < minSpan) {
      return null;
    }

    const levelAt = (ratio: number) => roundPx(fib0 + (fib100 - fib0) * ratio);
    return {
      isBull,
      fib0: roundPx(fib0),
      fib100: roundPx(fib100),
      p50: levelAt(0.5),
      p618: levelAt(0.618),
      p702: levelAt(0.702),
      p786: levelAt(0.786),
    };
  }, [telemetry, swingStructure, isBullishSetup, isIndices, isMetals, isJpy, priceDecimals]);

  // Key milestone candle indices across the 9-step SMC sequence
  const candleMilestones = useMemo(() => {
    const count = candles.length;
    const defaultSweep = Math.max(2, Math.floor(count * 0.35));
    const defaultChoch = Math.max(defaultSweep + 2, Math.floor(count * 0.55));
    const defaultRetest = Math.max(defaultChoch + 2, Math.floor(count * 0.72));
    const defaultRejection = Math.max(defaultRetest + 1, Math.min(count - 2, Math.floor(count * 0.86)));

    const sIdx = candles.findIndex((c) => c.isSweep);
    const cIdx = candles.findIndex((c) => c.isChoch);
    const rIdx = candles.findIndex((c) => c.isRetest);
    const jIdx = candles.findIndex((c) => c.isRejection);

    const sweep = sIdx >= 0 ? sIdx : defaultSweep;
    const choch = cIdx >= 0 ? cIdx : defaultChoch;
    const retest = rIdx >= 0 ? rIdx : defaultRetest;
    const rejection = jIdx >= 0 ? jIdx : defaultRejection;
    const entry = isTradeActive || s7Pass ? rejection : (s5Pass ? retest : choch);

    return { sweep, choch, retest, rejection, entry };
  }, [candles, isTradeActive, s7Pass, s5Pass]);

  interface RenderedZone {
    id: string;
    type: "FVG" | "OB" | "BREAKER" | "IFVG" | "OTHER";
    name: string;
    low: number;
    high: number;
    originIdx: number;
    originX: number;
    originAnchorY: number;
    originLabel: string;
    topY: number;
    botY: number;
    boxHeight: number;
    boxWidth: number;
    badgeX: number;
    badgeY: number;
    badgeWidth: number;
    badgeHeight: number;
    badgeBg: string;
    badgeStroke: string;
    badgeTextColor: string;
    boxFill: string;
    boxStroke: string;
    strokeDash: string;
    strokeWidth: number;
    glowFilter?: string;
    badgeTitle: string;
    badgeSub: string;
    isPrimaryFvg: boolean;
  }

  // Institutional SMC Zones with Precise Origin Candlestick Anchoring & Collision Prevention
  const renderedSmcZones = useMemo<RenderedZone[]>(() => {
    if (!candles || candles.length === 0) return [];
    const list: RenderedZone[] = [];
    const candleCount = candles.length;

    // Helper: find originating candle for a zone
    const findOrigin = (zLow: number, zHigh: number, type: string) => {
      const uType = type.toUpperCase();
      let bestIdx = -1;

      // 1. Structural window search based on SMC type
      if (uType.includes("BREAKER")) {
        // Breaker was an old swing high/low broken during displacement (between sweep and choch)
        for (let k = Math.max(0, candleMilestones.sweep - 2); k <= Math.min(candleCount - 1, candleMilestones.choch); k++) {
          const c = candles[k];
          if (c && c.high >= zLow && c.low <= zHigh) return k;
        }
        bestIdx = Math.max(1, candleMilestones.sweep - 1);
      } else if (uType.includes("OB")) {
        // Order Block is the last opposing bar before sweep/displacement
        for (let k = Math.max(0, candleMilestones.sweep - 2); k <= candleMilestones.sweep; k++) {
          const c = candles[k];
          if (c && c.high >= zLow && c.low <= zHigh) return k;
        }
        bestIdx = Math.max(0, candleMilestones.sweep - 1);
      } else if (uType.includes("IFVG")) {
        // Inversion FVG created near sweep/choch
        for (let k = candleMilestones.sweep; k <= candleMilestones.choch; k++) {
          const c = candles[k];
          if (c && c.high >= zLow && c.low <= zHigh) return k;
        }
        bestIdx = Math.min(candleCount - 2, candleMilestones.sweep + 1);
      } else {
        // Standard FVG displacement around CHoCH
        for (let k = Math.max(0, candleMilestones.choch - 1); k <= Math.min(candleCount - 2, candleMilestones.choch + 1); k++) {
          const c = candles[k];
          if (c && c.high >= zLow && c.low <= zHigh) return k;
        }
        bestIdx = Math.min(candleCount - 2, candleMilestones.choch);
      }

      // 2. Global candle overlap scan if specific window didn't intersect
      for (let k = 0; k < candleCount - 1; k++) {
        const c = candles[k];
        if (c.high >= zLow && c.low <= zHigh) {
          return k;
        }
      }

      return Math.max(0, Math.min(candleCount - 2, bestIdx));
    };

    // 1. Primary Setup Post-CHoCH FVG (fvgBounds)
    if (fvgBounds && fvgBounds.high > fvgBounds.low) {
      const originIdx = findOrigin(fvgBounds.low, fvgBounds.high, "FVG");
      const originX = chartLeft + (originIdx + 0.5) * candleSpacing;
      const topY = getY(fvgBounds.high);
      const botY = getY(fvgBounds.low);
      const boxHeight = Math.max(12, Math.abs(botY - topY));
      const boxWidth = Math.max(candleSpacing * 2.5, chartRight - originX);
      const originCandle = candles[originIdx];
      const candleCenterY = originCandle ? getY((originCandle.open + originCandle.close) / 2) : topY + boxHeight / 2;

      const fvgTitle = s5Pass
        ? "🟢 S5 RETEST CONFIRMED"
        : s4Pass
        ? "⏳ S4 DISPLACEMENT FVG — RETESTING"
        : isBullishSetup
        ? "🟢 BULLISH FVG ZONE"
        : "🔴 BEARISH FVG ZONE";

      const badgeTitleText = s5Pass ? "S5 FVG" : s4Pass ? "S4 FVG" : "FVG";
      const badgeSubText = `${fmtPx(fvgBounds.low)}-${fmtPx(fvgBounds.high)}`;
      const fullBadgeText = `${badgeTitleText} ${badgeSubText}`;
      const maxBadgeW = Math.max(108, plotWidth - (isMobile ? 14 : 114));
      const dynBadgeW = Math.min(maxBadgeW, Math.round(fullBadgeText.length * (isMobile ? 5.0 : 6.0) + (isMobile ? 14 : 18)));
      const anchorOriginX = Math.max(chartLeft + 6, Math.min(chartRight - dynBadgeW - (isMobile ? 8 : 104), originX + 4));

      list.push({
        id: "fvg-primary",
        type: "FVG",
        name: "S4/S5 Displacement FVG",
        low: fvgBounds.low,
        high: fvgBounds.high,
        originIdx,
        originX,
        originAnchorY: candleCenterY,
        originLabel: `⚓ C#${originIdx + 1} FVG ORIGIN`,
        topY,
        botY,
        boxHeight,
        boxWidth,
        badgeX: anchorOriginX,
        badgeY: Math.min(chartBottom - 36, Math.max(chartTop + 20, topY + 2)),
        badgeWidth: dynBadgeW,
        badgeHeight: isMobile ? 15 : 17,
        badgeBg: s5Pass ? "#064e3b" : s4Pass ? "#134e4a" : "#0b1120",
        badgeStroke: s5Pass ? "#10b981" : s4Pass ? "#14b8a6" : isBullishSetup ? "#10b981" : "#f43f5e",
        badgeTextColor: "#ffffff",
        boxFill: "url(#fvgGradientZone)",
        boxStroke: s5Pass ? "#10b981" : s4Pass ? "#14b8a6" : isBullishSetup ? "#10b981" : "#f43f5e",
        strokeDash: s5Pass ? "none" : "4 4",
        strokeWidth: s5Pass ? 2.5 : 1.5,
        glowFilter: s5Pass ? "url(#glowGreen)" : undefined,
        badgeTitle: badgeTitleText,
        badgeSub: badgeSubText,
        isPrimaryFvg: true,
      });
    }

    // 2. Active Zones (Order Blocks, Breakers, iFVG)
    parsedActiveZones.forEach((z, idx) => {
      const isOB = z.type.toUpperCase().includes("OB");
      const isBreaker = z.type.toUpperCase().includes("BREAKER");
      const isIFVG = z.type.toUpperCase().includes("IFVG") || z.name.toUpperCase().includes("IFVG");
      const dupZoneTol = isIndices ? 0.5 : isMetals ? 0.05 : (isJpy ? 0.005 : 0.00005);

      // Exclude only duplicate FVG ranges already rendered by primary fvgBounds (never suppress OB/BREAKER/iFVG)
      if (!isOB && !isBreaker && !isIFVG && fvgBounds && Math.abs(fvgBounds.low - z.low) < dupZoneTol && Math.abs(fvgBounds.high - z.high) < dupZoneTol) {
        return;
      }

      const zoneType: "FVG" | "OB" | "BREAKER" | "IFVG" | "OTHER" = isOB
        ? "OB"
        : isBreaker
        ? "BREAKER"
        : isIFVG
        ? "IFVG"
        : "FVG";

      const originIdx = findOrigin(z.low, z.high, z.type);
      const originX = chartLeft + (originIdx + 0.5) * candleSpacing;
      const topY = getY(z.high);
      const botY = getY(z.low);
      const boxHeight = Math.max(9, Math.abs(botY - topY));
      const boxWidth = Math.max(candleSpacing * 2.5, chartRight - originX);
      const originCandle = candles[originIdx];
      const candleCenterY = originCandle ? getY((originCandle.open + originCandle.close) / 2) : topY + boxHeight / 2;

      let boxFill = "rgba(6, 182, 212, 0.16)";
      let boxStroke = "#06b6d4";
      let badgeBg = "#082f49";
      let badgeStroke = "#22d3ee";
      let strokeDash = "4 3";
      let strokeWidth = 1.3;

      if (isOB) {
        boxFill = z.isBullish ? "rgba(59, 130, 246, 0.16)" : "rgba(168, 85, 247, 0.16)";
        boxStroke = z.isBullish ? "#3b82f6" : "#a855f7";
        badgeBg = z.isBullish ? "#0f172a" : "#2e1065";
        badgeStroke = z.isBullish ? "#60a5fa" : "#c084fc";
        strokeDash = "none";
        strokeWidth = 1.5;
      } else if (isBreaker) {
        boxFill = "rgba(245, 158, 11, 0.16)";
        boxStroke = "#f59e0b";
        badgeBg = "#271406";
        badgeStroke = "#fbbf24";
        strokeDash = "5 3";
        strokeWidth = 1.5;
      } else if (isIFVG) {
        boxFill = "rgba(6, 182, 212, 0.16)";
        boxStroke = "#06b6d4";
        badgeBg = "#082f49";
        badgeStroke = "#22d3ee";
        strokeDash = "3 3";
      }

      const shortName = isOB
        ? (isMobile ? (z.isBullish ? "BULL OB" : "BEAR OB") : (z.isBullish ? "BULLISH OB" : "BEARISH OB"))
        : isBreaker
        ? (isMobile ? "BREAKER" : "BREAKER BLOCK")
        : isIFVG
        ? (isMobile ? "iFVG" : "INVERSION FVG")
        : (isMobile ? "FVG" : (z.isBullish ? "BULLISH FVG" : "BEARISH FVG"));

      const subStr = `${fmtPx(z.low)}-${fmtPx(z.high)}`;
      const fullBadgeText = `${shortName} ${subStr}`;
      const maxBadgeW = Math.max(108, plotWidth - (isMobile ? 14 : 114));
      const dynBadgeW = Math.min(maxBadgeW, Math.round(fullBadgeText.length * (isMobile ? 5.0 : 6.0) + (isMobile ? 14 : 18)));
      const anchorOriginX = Math.max(chartLeft + 6, Math.min(chartRight - dynBadgeW - (isMobile ? 8 : 104), originX + 4));

      list.push({
        id: `parsed-zone-${idx}`,
        type: zoneType,
        name: z.label || z.name,
        low: z.low,
        high: z.high,
        originIdx,
        originX,
        originAnchorY: candleCenterY,
        originLabel: `⚓ C#${originIdx + 1} ${shortName}`,
        topY,
        botY,
        boxHeight,
        boxWidth,
        badgeX: anchorOriginX,
        badgeY: Math.min(chartBottom - 36, Math.max(chartTop + 20, topY + 2)),
        badgeWidth: dynBadgeW,
        badgeHeight: isMobile ? 15 : 17,
        badgeBg,
        badgeStroke,
        badgeTextColor: z.isBullish && isOB ? "#93c5fd" : isOB ? "#e9d5ff" : isBreaker ? "#fde68a" : "#a5f3fc",
        boxFill,
        boxStroke,
        strokeDash,
        strokeWidth,
        badgeTitle: shortName,
        badgeSub: subStr,
        isPrimaryFvg: false,
      });
    });

    // 3. Multi-Pass Bidirectional Anti-Collision Solver (Guarantees ZERO Zone Badge Overlap on Desktop & Mobile)
    const zoneCullPad = Math.max(priceRange * 0.30, isIndices ? 10.0 : isMetals ? 2.5 : (isJpy ? 0.25 : 0.0025));
    const visibleBadges = list.filter((z) => !(z.low > maxPrice + zoneCullPad || z.high < minPrice - zoneCullPad));
    visibleBadges.sort((a, b) => a.badgeY - b.badgeY);
    const minZoneGap = (isMobile ? 15 : 17) + 4;
    const minBadgeY = chartTop + 20;
    const maxBadgeY = chartBottom - (isMobile ? 34 : 38);

    for (let iter = 0; iter < 16; iter++) {
      for (let i = 1; i < visibleBadges.length; i++) {
        const prev = visibleBadges[i - 1];
        const curr = visibleBadges[i];
        const gap = curr.badgeY - prev.badgeY;
        if (gap < minZoneGap) {
          const ov = minZoneGap - gap;
          prev.badgeY -= ov * 0.45;
          curr.badgeY += ov * 0.55;
        }
      }
      for (let i = visibleBadges.length - 2; i >= 0; i--) {
        const curr = visibleBadges[i];
        const next = visibleBadges[i + 1];
        const gap = next.badgeY - curr.badgeY;
        if (gap < minZoneGap) {
          const ov = minZoneGap - gap;
          curr.badgeY -= ov * 0.5;
          next.badgeY += ov * 0.5;
        }
      }
    }

    for (let i = 1; i < visibleBadges.length; i++) {
      if (visibleBadges[i].badgeY < visibleBadges[i - 1].badgeY + minZoneGap) {
        visibleBadges[i].badgeY = visibleBadges[i - 1].badgeY + minZoneGap;
      }
    }
    if (visibleBadges.length > 0 && visibleBadges[visibleBadges.length - 1].badgeY > maxBadgeY) {
      const over = visibleBadges[visibleBadges.length - 1].badgeY - maxBadgeY;
      for (const b of visibleBadges) b.badgeY -= over;
    }
    if (visibleBadges.length > 0 && visibleBadges[0].badgeY < minBadgeY) {
      const under = minBadgeY - visibleBadges[0].badgeY;
      for (const b of visibleBadges) b.badgeY += under;
    }

    return list;
  }, [
    candles,
    candleMilestones,
    fvgBounds,
    parsedActiveZones,
    chartLeft,
    chartRight,
    chartTop,
    chartBottom,
    plotWidth,
    candleSpacing,
    isMobile,
    isIndices,
    isMetals,
    isJpy,
    isBullishSetup,
    s4Pass,
    s5Pass,
    minPrice,
    maxPrice,
    priceRange,
    plotHeight,
  ]);

  // Anti-Collision Right Axis Tags Algorithm
  interface RightAxisTag {
    id: string;
    price: number;
    targetY: number;
    renderedY: number;
    bgFill: string;
    borderStroke: string;
    textColor: string;
    fontSize: string;
    label: string;
    priority: number;
  }

  const tagHeight = isMobile ? 16 : 18;
  const minTagGap = tagHeight + 2;

  const stackedTags = useMemo<RightAxisTag[]>(() => {
    const list: RightAxisTag[] = [];

    // 1. Live Price (Exact True Y Anchor)
    list.push({
      id: "live",
      price: livePrice,
      targetY: getY(livePrice),
      renderedY: getY(livePrice),
      bgFill: "#ffffff",
      borderStroke: "#94a3b8",
      textColor: "#000000",
      fontSize: isMobile ? "8.2" : "10.5",
      label: `LIVE ${pricePrefix}${fmtPx(livePrice)}`,
      priority: 100,
    });

    const entrySepTol = isIndices ? 0.5 : isMetals ? 0.15 : (isJpy ? 0.015 : 0.00015);
    const beCheckTol = isIndices ? 2.5 : isMetals ? 0.40 : (isJpy ? 0.04 : 0.0004);
    // 2. Active Entry Level (Only show if separate from LIVE)
    if (showEntryLevel && effectiveEntryPrice > 0 && (isTradeActive || Math.abs(effectiveEntryPrice - livePrice) >= entrySepTol)) {
      list.push({
        id: "entry",
        price: effectiveEntryPrice,
        targetY: getY(effectiveEntryPrice),
        renderedY: getY(effectiveEntryPrice),
        bgFill: "#0284c7",
        borderStroke: "#38bdf8",
        textColor: "#ffffff",
        fontSize: isMobile ? "8" : "10",
        label: isMobile ? `ENT ${pricePrefix}${fmtPx(effectiveEntryPrice)}` : `🔵 ENTRY ${pricePrefix}${fmtPx(effectiveEntryPrice)}`,
        priority: 92,
      });
    }

    // 3. CHoCH Level (High priority so cursor row aligns accurately with orange CHoCH line)
    if (swingStructure.chochLvl > 0) {
      list.push({
        id: "choch",
        price: swingStructure.chochLvl,
        targetY: getY(swingStructure.chochLvl),
        renderedY: getY(swingStructure.chochLvl),
        bgFill: s3Pass ? "#d97706" : "#78350f",
        borderStroke: s3Pass ? "#fde68a" : "#d97706",
        textColor: "#ffffff",
        fontSize: isMobile ? "7.8" : "10",
        label: `CHOCH ${pricePrefix}${fmtPx(swingStructure.chochLvl)}`,
        priority: 95,
      });
    }

    // 4. Stop Loss (SL)
    if (showSlLevel && effectiveSlPrice > 0) {
      list.push({
        id: "sl",
        price: effectiveSlPrice,
        targetY: getY(effectiveSlPrice),
        renderedY: getY(effectiveSlPrice),
        bgFill: isTradeActive ? "#dc2626" : "#7f1d1d",
        borderStroke: isTradeActive ? "#fca5a5" : "#b91c1c",
        textColor: "#ffffff",
        fontSize: isMobile ? "8" : "10",
        label: isMobile
          ? `SL ${pricePrefix}${fmtPx(effectiveSlPrice)}`
          : isTradeActive
          ? Math.abs(effectiveSlPrice - effectiveEntryPrice) < beCheckTol
            ? `BE ${pricePrefix}${fmtPx(effectiveSlPrice)}`
            : `SL ${pricePrefix}${fmtPx(effectiveSlPrice)}`
          : `SL ${pricePrefix}${fmtPx(effectiveSlPrice)}`,
        priority: 88,
      });
    }

    // 5. Dual Take Profits (TP1 Partial Book + TP2 Structural Runner)
    if (showTpLevel && effectiveTpPrice > 0) {
      const hasDistinctTp1 = effectiveTp1Price > 0 && Math.abs(effectiveTpPrice - effectiveTp1Price) >= entrySepTol * 2;
      if (hasDistinctTp1) {
        list.push({
          id: "tp1",
          price: effectiveTp1Price,
          targetY: getY(effectiveTp1Price),
          renderedY: getY(effectiveTp1Price),
          bgFill: "#047857",
          borderStroke: "#34d399",
          textColor: "#ffffff",
          fontSize: isMobile ? "7.8" : "9.5",
          label: `TP1 ${pricePrefix}${fmtPx(effectiveTp1Price)}`,
          priority: 85,
        });
      }
      list.push({
        id: "tp",
        price: effectiveTpPrice,
        targetY: getY(effectiveTpPrice),
        renderedY: getY(effectiveTpPrice),
        bgFill: isTradeActive ? "#059669" : "#064e3b",
        borderStroke: isTradeActive ? "#6ee7b7" : "#059669",
        textColor: "#ffffff",
        fontSize: isMobile ? "8" : "10",
        label: hasDistinctTp1 ? `TP2 ${pricePrefix}${fmtPx(effectiveTpPrice)}` : `TP ${pricePrefix}${fmtPx(effectiveTpPrice)}`,
        priority: 86,
      });
    }

    // 6. Swing High (only add if not colliding with SL pill within minTagGap)
    if (swingStructure.swingHigh > 0) {
      const shY = getY(swingStructure.swingHigh);
      const nearExisting = list.some((t) => Math.abs(t.targetY - shY) < minTagGap);
      if (!nearExisting) {
        const isSwept = s2Pass && isBearishSetup;
        list.push({
          id: "swingHigh",
          price: swingStructure.swingHigh,
          targetY: shY,
          renderedY: shY,
          bgFill: isSwept ? "#0891b2" : "#164e63",
          borderStroke: isSwept ? "#a5f3fc" : "#0891b2",
          textColor: "#ffffff",
          fontSize: isMobile ? "7.8" : "9.5",
          label: isSwept ? `SWEPT ${pricePrefix}${fmtPx(swingStructure.swingHigh)}` : `SW HI ${pricePrefix}${fmtPx(swingStructure.swingHigh)}`,
          priority: 50,
        });
      }
    }

    // 7. Swing Low (only add if not colliding with SL/TP/LIVE pill within minTagGap)
    if (swingStructure.swingLow > 0) {
      const slY = getY(swingStructure.swingLow);
      const nearExisting = list.some((t) => Math.abs(t.targetY - slY) < minTagGap);
      if (!nearExisting) {
        const isSwept = s2Pass && isBullishSetup;
        list.push({
          id: "swingLow",
          price: swingStructure.swingLow,
          targetY: slY,
          renderedY: slY,
          bgFill: isSwept ? "#0891b2" : "#164e63",
          borderStroke: isSwept ? "#a5f3fc" : "#0891b2",
          textColor: "#ffffff",
          fontSize: isMobile ? "7.8" : "9.5",
          label: isSwept ? `SWEPT ${pricePrefix}${fmtPx(swingStructure.swingLow)}` : `SW LO ${pricePrefix}${fmtPx(swingStructure.swingLow)}`,
          priority: 50,
        });
      }
    }

    // Sort by natural targetY ascending (top to bottom on chart)
    list.sort((a, b) => a.targetY - b.targetY);

    // Iterative relaxation to eliminate label collisions
    for (let iter = 0; iter < 16; iter++) {
      for (let i = 1; i < list.length; i++) {
        const prev = list[i - 1];
        const curr = list[i];
        const gap = curr.renderedY - prev.renderedY;
        if (gap < minTagGap) {
          const overlap = minTagGap - gap;
          if (curr.priority > prev.priority) {
            prev.renderedY -= overlap * 0.7;
            curr.renderedY += overlap * 0.3;
          } else if (prev.priority > curr.priority) {
            prev.renderedY -= overlap * 0.3;
            curr.renderedY += overlap * 0.7;
          } else {
            prev.renderedY -= overlap * 0.5;
            curr.renderedY += overlap * 0.5;
          }
        }
      }
      for (let i = list.length - 2; i >= 0; i--) {
        const curr = list[i];
        const next = list[i + 1];
        const gap = next.renderedY - curr.renderedY;
        if (gap < minTagGap) {
          const overlap = minTagGap - gap;
          curr.renderedY -= overlap * 0.5;
          next.renderedY += overlap * 0.5;
        }
      }
    }

    // STRICT GUARANTEE: Enforce absolute minimum spacing sequentially so no two badges can ever overlap
    for (let i = 1; i < list.length; i++) {
      if (list[i].renderedY < list[i - 1].renderedY + minTagGap) {
        list[i].renderedY = list[i - 1].renderedY + minTagGap;
      }
    }

    // Boundary constraints: keep within chart viewport
    const topLimit = chartTop + tagHeight / 2 + 2;
    const botLimit = chartBottom - tagHeight / 2 - 2;

    if (list.length > 0 && list[list.length - 1].renderedY > botLimit) {
      const overflow = list[list.length - 1].renderedY - botLimit;
      for (let i = 0; i < list.length; i++) {
        list[i].renderedY -= overflow;
      }
    }

    if (list.length > 0 && list[0].renderedY < topLimit) {
      const underflow = topLimit - list[0].renderedY;
      for (let i = 0; i < list.length; i++) {
        list[i].renderedY += underflow;
      }
    }

    return list;
  }, [
    chartTop,
    chartBottom,
    isMobile,
    tagHeight,
    minTagGap,
    livePrice,
    showEntryLevel,
    effectiveEntryPrice,
    showSlLevel,
    effectiveSlPrice,
    showTpLevel,
    effectiveTpPrice,
    effectiveTp1Price,
    swingStructure,
    s2Pass,
    s3Pass,
    isTradeActive,
    isBullishSetup,
    isBearishSetup,
    minPrice,
    priceRange,
    plotHeight,
  ]);

  // 6 Clean Price Grid Ticks
  const gridTicks = useMemo(() => {
    const ticks = [];
    const step = priceRange / 5;
    for (let i = 0; i <= 5; i++) {
      const p = minPrice + step * i;
      ticks.push({
        price: p,
        y: getY(p),
      });
    }
    return ticks;
  }, [minPrice, priceRange]);

  // Real-time cursor price calculation on hover
  const cursorPrice = useMemo(() => {
    if (!mousePos || mousePos.y < chartTop || mousePos.y > chartBottom) return null;
    const ratio = (chartBottom - mousePos.y) / plotHeight;
    return minPrice + ratio * priceRange;
  }, [mousePos, minPrice, priceRange, plotHeight, chartTop, chartBottom]);

  const updatePointerAtClient = (clientX: number, clientY: number, svgEl: SVGSVGElement) => {
    const rect = svgEl.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const x = ((clientX - rect.left) / rect.width) * svgWidth;
    const y = ((clientY - rect.top) / rect.height) * svgHeight;
    setMousePos({ x, y });

    if (x >= chartLeft && x <= chartRight) {
      const candleIdx = Math.floor((x - chartLeft) / candleSpacing);
      if (candleIdx >= 0 && candleIdx < candles.length) {
        setHoveredCandle(candles[candleIdx]);
      }
    } else {
      setHoveredCandle(null);
    }
  };

  const handleMouseMove = (e: React.MouseEvent<SVGSVGElement>) => {
    updatePointerAtClient(e.clientX, e.clientY, e.currentTarget);
  };

  const handleTouchMove = (e: React.TouchEvent<SVGSVGElement>) => {
    if (e.touches && e.touches.length > 0) {
      updatePointerAtClient(e.touches[0].clientX, e.touches[0].clientY, e.currentTarget);
    }
  };

  const handleMouseLeave = () => {
    setMousePos(null);
    setHoveredCandle(null);
  };

  return (
    <div className="w-full space-y-4 font-sans select-none">
      {/* 1. MASTER STATUS HUD BANNER */}
      <div
        className={cn(
          "px-4 py-3 rounded-xl border transition-all duration-300 flex flex-col md:flex-row items-start md:items-center justify-between gap-3 shadow-xl",
          isTradeActive
            ? "bg-emerald-950/40 border-emerald-500 text-emerald-100 shadow-[0_0_24px_rgba(16,185,129,0.3)]"
            : s1Pass
            ? "bg-[#101726] border-indigo-500/50 text-indigo-100"
            : "bg-[#0b0e14] border-zinc-800 text-zinc-300"
        )}
      >
        <div className="flex items-center gap-3">
          <div
            className={cn(
              "w-10 h-10 rounded-full flex items-center justify-center font-bold text-sm shadow-md shrink-0",
              isTradeActive
                ? "bg-emerald-500 text-black animate-pulse"
                : s1Pass
                ? "bg-amber-500 text-black"
                : "bg-zinc-800 text-zinc-300"
            )}
          >
            {isTradeActive ? (
              <Zap className="w-5 h-5 text-black" />
            ) : (
              <Activity className="w-5 h-5" />
            )}
          </div>
          <div>
            <div className="flex items-center gap-2">
              <span className="font-mono text-sm font-black uppercase tracking-wider text-white">
                {isTradeActive
                  ? `⚡ TRADE ACTIVE: ${tradeDirection} EXECUTED @ ${pricePrefix}${fmtPx(entryPrice)}`
                  : s1Pass
                  ? `🔍 SETUP SCANNING — ${passedCount} OF ${totalSteps} (${showM1Mode ? "M1 LTF" : "M5"}) CONDITIONS VERIFIED`
                  : "⚪ ORDER FLOW MONITORING — NO ACTIVE TRADE"}
              </span>
              <Badge
                variant="outline"
                className={cn(
                  "font-mono text-[10px] px-2 py-0.5 uppercase font-bold",
                  isTradeActive
                    ? "bg-emerald-500/20 text-emerald-300 border-emerald-400 animate-pulse"
                    : s1Pass
                    ? "bg-amber-500/20 text-amber-300 border-amber-400"
                    : "bg-zinc-800 text-zinc-400 border-zinc-700"
                )}
              >
                {isTradeActive ? "TRADE ACTIVE" : "AWAITING SETUP"}
              </Badge>
            </div>
            <p className="text-xs text-zinc-300 mt-0.5">
              {isTradeActive
                ? `Running ${tradeDirection} on ${symbol} | Lot: ${Number(activePosition?.volume || activePosition?.lots || (isMetals ? 0.07 : isIndices ? 0.70 : 0.51)).toFixed(2)} | SL: ${pricePrefix}${fmtPx(slPrice)} ${
                    Math.abs(slPrice - entryPrice) < (isIndices ? 2.5 : isMetals ? 0.40 : (isJpy ? 0.04 : 0.0004)) ? "(Breakeven 🛡️)" : `(${bufBadgeStr} Buf)`
                  } | TP: ${pricePrefix}${fmtPx(tpPrice)} (Opposing Liquidity Target) ${
                    hasActivePosition && activePosition.profit !== undefined
                      ? `| Float P&L: $${Number(activePosition.profit).toFixed(2)}`
                      : ""
                  }`
                : !s1Pass
                ? "Step 1 PENDING ⚪: M15 Structure is Neutral (Waiting for Higher High / Lower Low confirmation)"
                : !s2Pass
                ? "Step 1 PASS 🟢 — Step 2 PENDING ⚪: Waiting for M5 Liquidity Sweep wick"
                : !s3Pass
                ? (showM1Mode
                    ? "Step 1 & 2 PASS 🟢 — Step 3 PENDING ⚪: Waiting for M1 LTF CHoCH break"
                    : "Step 1 & 2 PASS 🟢 — Step 3 PENDING ⚪: Waiting for M5 CHoCH candle close break")
                : !s4Pass
                ? `Step 1-3 PASS 🟢 — Step 4 PENDING ⚪: Waiting for ${showM1Mode ? "M1 LTF" : "M5"} Displacement FVG`
                : !closedRejectPass
                ? (closedRejectFail
                    ? `Step 1-4 PASS 🟢 — Step 5 BLOCKED 🔴: ${s6Status || "Weak Body Rejection"}`
                    : `Step 1-4 PASS 🟢 — Step 5 PENDING ⚪: Waiting for Closed ${showM1Mode ? "M1" : "M5"} FVG Rejection`)
                : showM1Mode
                ? (!slTpPass
                    ? `Step 1-5 PASS 🟢 — Step 6 SL & TP: ${s8Status || "38pt+ SL"} | ${s9Status || ">=1.85R"}`
                    : "Step 1-6 PASS 🟢 — All 6 M1 LTF Conditions Verified!")
                : !s8Pass
                ? `Step 1-5 PASS 🟢 — Step 6 SL Guard: ${s8Status || "Checking Tight SL Cap"}`
                : !s9Pass
                ? "Step 1-6 PASS 🟢 — Step 7 BLOCKED 🔴: Opposing M15 Liquidity Target < 1.85R"
                : "Step 1-7 PASS 🟢 — All 7 M5 SMC Conditions Verified!"}
            </p>
          </div>
        </div>

        {/* Live Metrics Pills - Clean, High Contrast */}
        <div className="flex flex-wrap items-center gap-2 self-end md:self-center font-mono text-xs">
          {isMetals && new Date().getUTCHours() === 21 && (
            <div className="px-3 py-1 rounded bg-amber-950/90 border border-amber-400 text-amber-200 font-bold shadow-sm flex items-center gap-1.5 animate-pulse text-[11px]">
              <span className="w-2 h-2 rounded-full bg-amber-400" />
              <span>⏸️ Market Rollover Break (Resumes 03:00 PKT / 22:00 UTC)</span>
            </div>
          )}

          <div className="px-3 py-1 rounded bg-zinc-900 border border-zinc-700 text-white font-bold shadow-sm" title="Exact MT5 Broker Midpoint (Bid+Ask)/2">
            MT5 Broker: <span className="text-emerald-400 font-black">{pricePrefix}{fmtPx(livePrice)}</span>
          </div>

          {sweepPrice > 0 && (
            <div className="px-3 py-1 rounded bg-cyan-950 border border-cyan-500 text-cyan-300 font-bold shadow-sm">
              Sweep: {pricePrefix}{fmtPx(sweepPrice)}
            </div>
          )}

          {chochPrice > 0 && (
            <div className="px-3 py-1 rounded bg-amber-950 border border-amber-500 text-amber-300 font-bold shadow-sm">
              CHoCH: {pricePrefix}{fmtPx(chochPrice)}
            </div>
          )}

          <div className="flex items-center gap-2">
            <div className={cn(
              "px-3 py-1 rounded font-black shadow-sm text-xs font-mono transition-all",
              isTradeActive
                ? "bg-rose-600 text-white border border-rose-400 shadow-[0_0_12px_rgba(244,63,94,0.4)]"
                : s2Pass
                ? "bg-rose-950 border border-rose-500 text-rose-200"
                : "bg-zinc-900/60 border border-zinc-800 text-zinc-500"
            )}>
              {isTradeActive
                ? Math.abs(slPrice - entryPrice) < (isIndices ? 2.5 : isMetals ? 0.40 : (isJpy ? 0.04 : 0.0004))
                  ? `🛡️ BREAKEVEN SL: ${pricePrefix}${fmtPx(slPrice)} (Risk-Free)`
                  : `🔴 ACTIVE SL: ${pricePrefix}${fmtPx(slPrice)} (${(isMetals || isIndices) ? "~$52 Risk" : "Max $52"})`
                : s2Pass
                ? `🔒 SL (${bufBadgeStr} Buf): ${pricePrefix}${fmtPx(slPrice)} (Max $52)`
                : "⏳ SL: Locks at Sweep (C2)"}
            </div>
            <div className={cn(
              "px-3 py-1 rounded font-black shadow-sm text-xs font-mono transition-all",
              isTradeActive
                ? "bg-emerald-600 text-white border border-emerald-400 shadow-[0_0_12px_rgba(16,185,129,0.4)]"
                : s4Pass
                ? "bg-emerald-950 border border-emerald-500 text-emerald-200"
                : "bg-zinc-900/60 border border-zinc-800 text-zinc-500"
            )}>
              {isTradeActive
                ? `🟢 ACTIVE TP: ${pricePrefix}${fmtPx(tpPrice)} (${effectiveRrr}R Target)`
                : s4Pass
                ? `🎯 TARGET: ${pricePrefix}${fmtPx(tpPrice)} (${effectiveRrr}R Opposing Liquidity)`
                : "⏳ TP: Locks at FVG (C4)"}
            </div>
          </div>
        </div>
      </div>

      {/* 2. DUAL CHART VIEW TOGGLE, M1/M5 TIMEFRAME SWITCHER & ZOOM CONTROLS */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 px-1">
        <div className="flex flex-wrap items-center gap-1.5 sm:gap-2 w-full sm:w-auto">
          <Button
            size="sm"
            variant={activeTab === "smc" ? "default" : "outline"}
            className={cn(
              "h-9 sm:h-8 px-2 sm:px-3 text-xs font-mono font-bold transition-all justify-center",
              activeTab === "smc"
                ? "bg-emerald-600 text-white hover:bg-emerald-500 shadow-md ring-1 ring-emerald-400"
                : "bg-zinc-900 border-zinc-700 text-zinc-300 hover:text-white"
            )}
            onClick={() => setActiveTab("smc")}
          >
            <BarChart2 className="w-3.5 h-3.5 mr-1 text-white shrink-0" />
            <span className="hidden sm:inline">🎯 SMC Diagram ({chartTimeframe})</span>
            <span className="sm:hidden">🎯 SMC {chartTimeframe}</span>
          </Button>

          <Button
            size="sm"
            variant={activeTab === "tv" ? "default" : "outline"}
            className={cn(
              "h-9 sm:h-8 px-2 sm:px-3 text-xs font-mono font-bold transition-all justify-center",
              activeTab === "tv"
                ? "bg-indigo-600 text-white hover:bg-indigo-500 shadow-md ring-1 ring-indigo-400"
                : "bg-zinc-900 border-zinc-700 text-zinc-300 hover:text-white"
            )}
            onClick={() => setActiveTab("tv")}
          >
            <Tv className="w-3.5 h-3.5 mr-1 shrink-0" />
            <span className="hidden sm:inline">📈 Real TradingView ({chartTimeframe === "M1" ? "1m" : "5m"})</span>
            <span className="sm:hidden">📈 TV {chartTimeframe}</span>
          </Button>

          {/* Prominent M1 (1m) vs M5 (5m) Chart Timeframe Switcher (Always Clickable on All Symbols) */}
          <div className="flex items-center gap-1 bg-zinc-950 border-2 border-cyan-500/40 rounded-lg p-1 shadow-[0_0_12px_rgba(6,182,212,0.12)]">
            <span className="text-[10px] font-mono font-bold text-zinc-400 uppercase px-1.5 hidden sm:inline">
              TF:
            </span>
            <button
              type="button"
              onClick={() => setChartTimeframe("M1")}
              className={cn(
                "h-7 px-3 rounded-md text-xs font-mono font-black transition-all cursor-pointer select-none",
                chartTimeframe === "M1"
                  ? "bg-cyan-500 text-black shadow-[0_0_10px_rgba(6,182,212,0.5)] ring-1 ring-cyan-200"
                  : "bg-zinc-900 text-zinc-300 hover:text-white hover:bg-zinc-800"
              )}
              title="Switch Chart & TradingView to M1 (1-Minute) Candles"
            >
              ⚡ M1 (1m)
            </button>
            <button
              type="button"
              onClick={() => setChartTimeframe("M5")}
              className={cn(
                "h-7 px-3 rounded-md text-xs font-mono font-black transition-all cursor-pointer select-none",
                chartTimeframe === "M5"
                  ? "bg-amber-500 text-black shadow-[0_0_10px_rgba(245,158,11,0.5)] ring-1 ring-amber-200"
                  : "bg-zinc-900 text-zinc-300 hover:text-white hover:bg-zinc-800"
              )}
              title="Switch Chart & TradingView to M5 (5-Minute) Candles"
            >
              📊 M5 (5m)
            </button>
          </div>
        </div>

        {/* Zoom Controls when in SMC view */}
        {activeTab === "smc" && (
          <div className="flex items-center justify-between sm:justify-start gap-1.5 bg-zinc-900 border border-zinc-800 rounded-lg p-1 w-full sm:w-auto">
            <span className="text-xs font-mono font-bold text-zinc-300 px-2">
              Zoom: {Math.round(zoomLevel * 100)}%
            </span>
            <div className="flex items-center gap-1">
              <Button
                size="icon"
                variant="ghost"
                className="h-7 w-7 text-zinc-200 hover:text-white hover:bg-zinc-800 font-bold"
                onClick={() => setZoomLevel((z) => Math.min(3.5, Number((z + 0.35).toFixed(2))))}
                title="Zoom In (Enlarge Scalping Candles)"
              >
                <ZoomIn className="w-4 h-4" />
              </Button>
              <Button
                size="icon"
                variant="ghost"
                className="h-7 w-7 text-zinc-200 hover:text-white hover:bg-zinc-800 font-bold"
                onClick={() => setZoomLevel((z) => Math.max(0.4, Number((z - 0.35).toFixed(2))))}
                title="Zoom Out (Show More Structure)"
              >
                <ZoomOut className="w-4 h-4" />
              </Button>
              <Button
                size="icon"
                variant="ghost"
                className="h-7 w-7 text-zinc-200 hover:text-white hover:bg-zinc-800"
                onClick={() => setZoomLevel(1.0)}
                title="Reset Zoom (100%)"
              >
                <RotateCcw className="w-3.5 h-3.5" />
              </Button>
            </div>
          </div>
        )}
      </div>

      {/* 3. MAIN CHART CONTAINER (ALWAYS HOUSES 7-STEP SMC RIBBON ON TOP) */}
      <div
        ref={containerRef}
        className="relative w-full bg-[#070a12] border border-zinc-800 rounded-xl overflow-hidden shadow-2xl"
      >
        {/* TOP SMC STRUCTURE SEQUENCE BAR (INSIDE THE CHART CONTAINER - ALWAYS VISIBLE) */}
        <div className="px-3 py-2.5 bg-[#090d18] border-b border-zinc-800 text-xs font-mono">
            <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
              <div className="flex items-center gap-2">
                <span className="font-bold text-white tracking-wider flex items-center gap-1.5 text-xs">
                  <span className="w-2 h-2 rounded-full bg-emerald-400 animate-pulse" />
                  {symbol} <span className="text-zinc-400 font-normal">Pure SMC Structure Sequence</span>
                </span>
                <Badge
                  variant="outline"
                  className={cn(
                    "text-[10px] px-2 py-0.5 font-bold",
                    s1Pass && isM15Bullish
                      ? "bg-emerald-500/20 text-emerald-300 border-emerald-500"
                      : s1Pass && isM15Bearish
                      ? "bg-rose-500/20 text-rose-300 border-rose-500"
                      : "bg-zinc-800 text-zinc-300 border-zinc-700"
                  )}
                >
                  HTF Bias: {rawM15Bias}
                </Badge>
                <button
                  type="button"
                  onClick={() => setChartTimeframe((prev) => (prev === "M1" ? "M5" : "M1"))}
                  title="Click to toggle between M1 (1m) and M5 (5m) candles"
                  className={cn(
                    "inline-flex items-center rounded-md border text-[10px] px-2.5 py-0.5 font-bold cursor-pointer transition-all hover:brightness-125",
                    chartTimeframe === "M1"
                      ? "bg-cyan-500/25 text-cyan-200 border-cyan-400 shadow-[0_0_10px_rgba(6,182,212,0.35)]"
                      : "bg-amber-500/20 text-amber-200 border-amber-400 shadow-[0_0_8px_rgba(245,158,11,0.25)]"
                  )}
                >
                  {chartTimeframe === "M1" && hasRealM1
                    ? "⚡ REAL MT5 M1 (1m) FEED ⇄"
                    : hasRealM5
                    ? (chartTimeframe === "M1" ? "📐 M1 VIEW (LOADING MT5 M1) ⇄" : "⚡ REAL MT5 M5 (5m) FEED ⇄")
                    : chartTimeframe === "M1"
                    ? "📐 M1 (1m) CANVAS ⇄"
                    : "📐 M5 (5m) CANVAS ⇄"}
                </button>
              </div>

              <div className="flex items-center gap-2 text-[11px]">
                <div className="inline-flex items-center rounded border border-zinc-700 bg-zinc-950 p-0.5">
                  <button
                    type="button"
                    onClick={() => setChartTimeframe("M1")}
                    className={cn(
                      "px-2 py-0.5 rounded text-[10px] font-black cursor-pointer transition-all",
                      chartTimeframe === "M1" ? "bg-cyan-500 text-black" : "text-zinc-400 hover:text-white"
                    )}
                  >
                    M1
                  </button>
                  <button
                    type="button"
                    onClick={() => setChartTimeframe("M5")}
                    className={cn(
                      "px-2 py-0.5 rounded text-[10px] font-black cursor-pointer transition-all",
                      chartTimeframe === "M5" ? "bg-amber-500 text-black" : "text-zinc-400 hover:text-white"
                    )}
                  >
                    M5
                  </button>
                </div>
                <span className="text-zinc-400 font-bold hidden sm:inline">{showM1Mode ? "M1 LTF Progress:" : "M5 SMC Progress:"}</span>
                <span className="font-black px-2 py-0.5 rounded bg-zinc-800 text-emerald-400 border border-zinc-700">
                  {isTradeActive ? "TRADE ACTIVE 🟢" : `${Math.min(totalSteps, passedCount)} / ${totalSteps} Steps Verified`}
                </span>
              </div>
            </div>

            {/* Streamlined 6-Step (M1 LTF) / 7-Step (M5 SMC) Sequential Micro-Grid */}
            <div className={cn("grid grid-cols-3 gap-1.5", showM1Mode ? "sm:grid-cols-6" : "sm:grid-cols-7")}>
              {/* 1. M15 Bias */}
              <div className={cn(
                "min-h-[46px] px-1 py-1.5 rounded-lg border-2 flex flex-col items-center justify-center text-center transition-all",
                s1Pass && isM15Bullish
                  ? "bg-emerald-950/80 border-emerald-400 text-emerald-200 shadow-[0_0_10px_rgba(16,185,129,0.25)]"
                  : s1Pass && isM15Bearish
                  ? "bg-rose-950/80 border-rose-500 text-rose-200 shadow-[0_0_10px_rgba(244,63,94,0.25)]"
                  : "bg-slate-900 border-slate-600 text-slate-200"
              )}>
                <div className="text-[10px] leading-none text-slate-300 uppercase font-bold tracking-tight whitespace-nowrap">1. M15 Bias</div>
                <div className="text-[11px] leading-tight font-black whitespace-nowrap mt-1">
                  {s1Pass ? (isM15Bullish ? "BULL 🟢" : "BEAR 🔴") : "NEUT ⚪"}
                </div>
              </div>

              {/* 2. M5 Sweep */}
              <div className={cn(
                "min-h-[46px] px-1 py-1.5 rounded-lg border-2 flex flex-col items-center justify-center text-center transition-all",
                s2Pass
                  ? "bg-cyan-950/80 border-cyan-400 text-cyan-200 shadow-[0_0_10px_rgba(6,182,212,0.25)]"
                  : s1Pass
                  ? "bg-amber-950/70 border-amber-400 text-amber-200 animate-pulse"
                  : "bg-slate-900 border-slate-600 text-slate-200"
              )}>
                <div className="text-[10px] leading-none text-slate-300 uppercase font-bold tracking-tight whitespace-nowrap">2. M5 Sweep</div>
                <div className="text-[11px] leading-tight font-black whitespace-nowrap mt-1">
                  {s2Pass ? "PASS 🟢" : s1Pass ? "SCAN ⏳" : "WAIT ⚪"}
                </div>
              </div>

              {/* 3. CHoCH */}
              <div className={cn(
                "min-h-[46px] px-1 py-1.5 rounded-lg border-2 flex flex-col items-center justify-center text-center transition-all",
                s3Pass
                  ? "bg-amber-950/80 border-amber-400 text-amber-200 shadow-[0_0_10px_rgba(245,158,11,0.25)]"
                  : s2Pass
                  ? "bg-amber-950/70 border-amber-400 text-amber-200 animate-pulse"
                  : "bg-slate-900 border-slate-600 text-slate-200"
              )}>
                <div className="text-[10px] leading-none text-slate-300 uppercase font-bold tracking-tight whitespace-nowrap">
                  {showM1Mode ? "3. M1 CHoCH" : "3. M5 CHoCH"}
                </div>
                <div className="text-[11px] leading-tight font-black whitespace-nowrap mt-1">
                  {s3Pass ? "PASS 🟢" : s2Pass ? "SCAN ⏳" : "WAIT ⚪"}
                </div>
              </div>

              {/* 4. FVG */}
              <div className={cn(
                "min-h-[46px] px-1 py-1.5 rounded-lg border-2 flex flex-col items-center justify-center text-center transition-all",
                s4Pass
                  ? "bg-teal-950/80 border-teal-400 text-teal-200 shadow-[0_0_10px_rgba(20,184,166,0.25)]"
                  : s3Pass
                  ? "bg-amber-950/70 border-amber-400 text-amber-200 animate-pulse"
                  : "bg-slate-900 border-slate-600 text-slate-200"
              )}>
                <div className="text-[10px] leading-none text-slate-300 uppercase font-bold tracking-tight whitespace-nowrap">
                  {showM1Mode ? "4. M1 FVG" : "4. M5 FVG"}
                </div>
                <div className="text-[11px] leading-tight font-black whitespace-nowrap mt-1">
                  {s4Pass ? "PASS 🟢" : s3Pass ? "SCAN ⏳" : "WAIT ⚪"}
                </div>
              </div>

              {/* 5. Closed FVG Rejection (Retest + Rejection + Close unified) */}
              <div className={cn(
                "min-h-[46px] px-1 py-1.5 rounded-lg border-2 flex flex-col items-center justify-center text-center transition-all",
                closedRejectPass
                  ? "bg-emerald-950/80 border-emerald-400 text-emerald-200 shadow-[0_0_10px_rgba(16,185,129,0.25)]"
                  : closedRejectFail
                  ? "bg-rose-950/80 border-rose-500 text-rose-200"
                  : s4Pass
                  ? "bg-amber-950/70 border-amber-400 text-amber-200 animate-pulse"
                  : "bg-slate-900 border-slate-600 text-slate-200"
              )}>
                <div className="text-[10px] leading-none text-slate-300 uppercase font-bold tracking-tight whitespace-nowrap">
                  {showM1Mode ? "5. M1 Reject" : "5. Closed Rej"}
                </div>
                <div className="text-[11px] leading-tight font-black whitespace-nowrap mt-1">
                  {closedRejectPass ? "PASS 🟢" : closedRejectFail ? "FAIL 🔴" : s4Pass ? "WAIT ⏳" : "WAIT ⚪"}
                </div>
              </div>

              {showM1Mode ? (
                /* 6 (M1 Mode). SL Guard (38pt+) & M15 TP (>=1.85R) */
                <div className={cn(
                  "min-h-[46px] px-1 py-1.5 rounded-lg border-2 flex flex-col items-center justify-center text-center transition-all",
                  slTpFail
                    ? "bg-rose-950/80 border-rose-500 text-rose-200"
                    : slTpPass
                    ? "bg-emerald-950/80 border-emerald-400 text-emerald-200 shadow-[0_0_10px_rgba(16,185,129,0.25)]"
                    : closedRejectPass
                    ? "bg-amber-950/70 border-amber-400 text-amber-200 animate-pulse"
                    : "bg-slate-900 border-slate-600 text-slate-200"
                )}>
                  <div className="text-[10px] leading-none text-slate-300 uppercase font-bold tracking-tight whitespace-nowrap">6. SL &amp; M15 TP</div>
                  <div className="text-[11px] leading-tight font-black whitespace-nowrap mt-1">
                    {slTpFail ? "FAIL 🔴" : slTpPass ? "LOCK 🟢" : "WAIT ⚪"}
                  </div>
                </div>
              ) : (
                <>
                  {/* 6 (M5 Mode). Structural SL Guard */}
                  <div className={cn(
                    "min-h-[46px] px-1 py-1.5 rounded-lg border-2 flex flex-col items-center justify-center text-center transition-all",
                    s8Fail
                      ? "bg-rose-950/80 border-rose-500 text-rose-200"
                      : s8Pass
                      ? "bg-rose-950/80 border-rose-400 text-rose-200 shadow-[0_0_10px_rgba(244,63,94,0.25)]"
                      : s2Pass
                      ? "bg-amber-950/70 border-amber-400 text-amber-200 animate-pulse"
                      : "bg-slate-900 border-slate-600 text-slate-200"
                  )}>
                    <div className="text-[10px] leading-none text-slate-300 uppercase font-bold tracking-tight whitespace-nowrap">6. SL {bufBadgeStr}</div>
                    <div className="text-[11px] leading-tight font-black whitespace-nowrap mt-1">
                      {s8Fail ? "FAIL 🔴" : s8Pass ? "LOCK 🟢" : "WAIT ⚪"}
                    </div>
                  </div>

                  {/* 7 (M5 Mode). M15 Opposing TP */}
                  <div className={cn(
                    "min-h-[46px] px-1 py-1.5 rounded-lg border-2 flex flex-col items-center justify-center text-center transition-all",
                    s9Pass
                      ? "bg-emerald-950/80 border-emerald-400 text-emerald-200 shadow-[0_0_10px_rgba(16,185,129,0.25)]"
                      : s9Fail
                      ? "bg-rose-950/80 border-rose-500 text-rose-200"
                      : closedRejectPass
                      ? "bg-amber-950/70 border-amber-400 text-amber-200 animate-pulse"
                      : "bg-slate-900 border-slate-600 text-slate-200"
                  )}>
                    <div className="text-[10px] leading-none text-slate-300 uppercase font-bold tracking-tight whitespace-nowrap">7. M15 TP</div>
                    <div className="text-[11px] leading-tight font-black whitespace-nowrap mt-1">
                      {s9Pass ? "SET 🟢" : s9Fail ? "FAIL 🔴" : "WAIT ⚪"}
                    </div>
                  </div>
                </>
              )}
            </div>
          </div>

        {/* ACTIVE CHART DISPLAY: REAL TRADINGVIEW (M1 / M5) OR SMC DIAGRAM CANVAS */}
        {activeTab === "tv" ? (
          <TradingViewEmbedded key={`${symbol}_${chartTimeframe}`} symbol={symbol} interval={chartTimeframe === "M1" ? "1" : "5"} />
        ) : (
          <>
          {/* SVG Canvas with Crisp Rendering and Real-time Mouse + Mobile Touch Tracking */}
          <div className="relative w-full h-[410px] sm:h-[470px] touch-pan-y">
            <svg
              viewBox={`0 0 ${svgWidth} ${svgHeight}`}
              preserveAspectRatio="none"
              className="w-full h-full cursor-crosshair select-none"
              onMouseMove={handleMouseMove}
              onMouseLeave={handleMouseLeave}
              onTouchStart={handleTouchMove}
              onTouchMove={handleTouchMove}
              onTouchEnd={handleMouseLeave}
            >
              <defs>
                <linearGradient id="fvgGradientZone" x1="0" y1="0" x2="0" y2="1">
                  <stop
                    offset="0%"
                    stopColor={isBullishSetup ? "#10b981" : "#f43f5e"}
                    stopOpacity="0.28"
                  />
                  <stop
                    offset="100%"
                    stopColor={isBullishSetup ? "#10b981" : "#f43f5e"}
                    stopOpacity="0.08"
                  />
                </linearGradient>

                <filter id="glowGreen" x="-20%" y="-20%" width="140%" height="140%">
                  <feDropShadow dx="0" dy="0" stdDeviation="3" floodColor="#10b981" floodOpacity="0.9" />
                </filter>
                <filter id="glowRed" x="-20%" y="-20%" width="140%" height="140%">
                  <feDropShadow dx="0" dy="0" stdDeviation="3" floodColor="#ef4444" floodOpacity="0.9" />
                </filter>
                <filter id="glowCyan" x="-20%" y="-20%" width="140%" height="140%">
                  <feDropShadow dx="0" dy="0" stdDeviation="2.5" floodColor="#06b6d4" floodOpacity="0.9" />
                </filter>
                <filter id="glowAmber" x="-20%" y="-20%" width="140%" height="140%">
                  <feDropShadow dx="0" dy="0" stdDeviation="2.5" floodColor="#f59e0b" floodOpacity="0.9" />
                </filter>
                <filter id="glowBlue" x="-20%" y="-20%" width="140%" height="140%">
                  <feDropShadow dx="0" dy="0" stdDeviation="2.5" floodColor="#38bdf8" floodOpacity="0.9" />
                </filter>
              </defs>

              {/* TradingView Right Price Scale Panel Background */}
              <rect
                x={chartRight}
                y={chartTop}
                width={svgWidth - chartRight}
                height={plotHeight}
                fill="#080c16"
              />
              <line
                x1={chartRight}
                y1={chartTop}
                x2={chartRight}
                y2={chartBottom}
                stroke="#1e293b"
                strokeWidth="1.5"
              />

              {/* Horizontal Price Grid Lines & High Contrast Silver Numbers */}
              {gridTicks.map((tick, idx) => (
                <g key={idx}>
                  <line
                    x1={chartLeft}
                    y1={tick.y}
                    x2={chartRight}
                    y2={tick.y}
                    stroke="#1e293b"
                    strokeWidth="1"
                    strokeDasharray="4 4"
                  />
                  <text
                    x={chartRight + (isMobile ? 5 : 10)}
                    y={tick.y + 4}
                    fill="#64748b"
                    fontSize={isMobile ? "9" : "11.5"}
                    fontFamily="monospace"
                    fontWeight="700"
                  >
                    {pricePrefix}{fmtPx(tick.price)}
                  </text>
                </g>
              ))}

              {/* ══ LAYER 1 (BEHIND CANDLES): Zone Rectangles, Fib Band & Horizontal Lines ONLY ══ */}
              {fibOverlay && (() => {
                const y50 = getY(fibOverlay.p50);
                const y786 = getY(fibOverlay.p786);
                const yTopOte = Math.min(y50, y786);
                const hOte = Math.max(4, Math.abs(y786 - y50));
                const fibX1 = chartLeft + (candleMilestones.sweep + 0.5) * candleSpacing;
                const fibLevelsList = [
                  { r: "50.0% EQ", p: fibOverlay.p50, col: "#c084fc", dash: "4 3" },
                  { r: "61.8%", p: fibOverlay.p618, col: "#a855f7", dash: "2 3" },
                  { r: "70.2% OTE", p: fibOverlay.p702, col: "#f59e0b", dash: "4 3" },
                  { r: "78.6%", p: fibOverlay.p786, col: "#a855f7", dash: "2 3" },
                ];
                return (
                  <g pointerEvents="none">
                    <rect
                      x={fibX1}
                      y={yTopOte}
                      width={Math.max(candleSpacing * 2, chartRight - fibX1)}
                      height={hOte}
                      fill="rgba(168, 85, 247, 0.08)"
                      stroke="rgba(168, 85, 247, 0.28)"
                      strokeWidth="0.8"
                      strokeDasharray="3 3"
                    />
                    <line
                      x1={fibX1}
                      y1={getY(fibOverlay.fib100)}
                      x2={Math.min(chartRight - 20, fibX1 + candleSpacing * 10)}
                      y2={getY(fibOverlay.fib0)}
                      stroke="#94a3b8"
                      strokeWidth="1"
                      strokeDasharray="3 4"
                      opacity="0.55"
                    />
                    {fibLevelsList.map((lvl) => {
                      const ly = getY(lvl.p);
                      if (ly < chartTop + 4 || ly > chartBottom - 4) return null;
                      return (
                        <line
                          key={lvl.r}
                          x1={fibX1}
                          y1={ly}
                          x2={chartRight}
                          y2={ly}
                          stroke={lvl.col}
                          strokeWidth="1"
                          strokeDasharray={lvl.dash}
                          opacity="0.55"
                        />
                      );
                    })}
                  </g>
                );
              })()}

              {/* SMC Zone Rectangles (Behind Candles; Text Badges Render in Layer 3 On Top of Candles) */}
              {renderedSmcZones.map((zone) => {
                const originCandle = candles[zone.originIdx];
                const candleCenterY = originCandle ? getY((originCandle.open + originCandle.close) / 2) : zone.topY;
                const zoneCullPad = Math.max(priceRange * 0.30, isIndices ? 10.0 : isMetals ? 2.5 : (isJpy ? 0.25 : 0.0025));
                if (zone.low > maxPrice + zoneCullPad || zone.high < minPrice - zoneCullPad) {
                  return null;
                }

                return (
                  <g key={`bg-${zone.id}`} pointerEvents="none">
                    <rect
                      x={zone.originX}
                      y={zone.topY}
                      width={zone.boxWidth}
                      height={zone.boxHeight}
                      fill={zone.boxFill}
                      stroke={zone.boxStroke}
                      strokeWidth={zone.strokeWidth}
                      strokeDasharray={zone.strokeDash}
                      opacity={zone.isPrimaryFvg && s5Pass ? 0.95 : 0.78}
                      filter={zone.glowFilter}
                      rx="2"
                    />
                    <line
                      x1={zone.originX}
                      y1={Math.min(zone.topY, candleCenterY)}
                      x2={zone.originX}
                      y2={Math.max(zone.botY, candleCenterY)}
                      stroke={zone.boxStroke}
                      strokeWidth="1.2"
                      strokeDasharray="2 2"
                      opacity="0.7"
                    />
                  </g>
                );
              })}

              {/* Step 2A/2B: Swing High/Low Lines (Labels Render in Layer 3 On Top of Candles) */}
              {swingStructure.swingHigh > 0 && (
                <line
                  x1={chartLeft}
                  y1={getY(swingStructure.swingHigh)}
                  x2={chartRight}
                  y2={getY(swingStructure.swingHigh)}
                  stroke={(s2Pass && isBearishSetup) ? "#06b6d4" : "#0891b2"}
                  strokeWidth={(s2Pass && isBearishSetup) ? 2.5 : 1.5}
                  strokeDasharray={(s2Pass && isBearishSetup) ? "none" : "6 4"}
                  opacity={(s2Pass && isBearishSetup) ? 1 : 0.75}
                  filter={(s2Pass && isBearishSetup) ? "url(#glowCyan)" : undefined}
                />
              )}
              {swingStructure.swingLow > 0 && (
                <line
                  x1={chartLeft}
                  y1={getY(swingStructure.swingLow)}
                  x2={chartRight}
                  y2={getY(swingStructure.swingLow)}
                  stroke={(s2Pass && isBullishSetup) ? "#06b6d4" : "#0891b2"}
                  strokeWidth={(s2Pass && isBullishSetup) ? 2.5 : 1.5}
                  strokeDasharray={(s2Pass && isBullishSetup) ? "none" : "6 4"}
                  opacity={(s2Pass && isBullishSetup) ? 1 : 0.75}
                  filter={(s2Pass && isBullishSetup) ? "url(#glowCyan)" : undefined}
                />
              )}

              {/* Break of Structure (BOS) Dashed Lines (Tags Render in Layer 3 On Top of Candles) */}
              {marketStructure.bosMarkers.map((bos, bIdx) => (
                <line
                  key={`bos-line-${bIdx}`}
                  x1={bos.x1}
                  y1={bos.y}
                  x2={bos.x2}
                  y2={bos.y}
                  stroke={bos.isBull ? "#60a5fa" : "#f472b6"}
                  strokeWidth="1.4"
                  strokeDasharray="3 3"
                  opacity="0.88"
                />
              ))}

              {/* Step 3: CHoCH Level Line */}
              {swingStructure.chochLvl > 0 && (
                <line
                  x1={chartLeft}
                  y1={getY(swingStructure.chochLvl)}
                  x2={chartRight}
                  y2={getY(swingStructure.chochLvl)}
                  stroke={s3Pass ? "#f59e0b" : "#d97706"}
                  strokeWidth={s3Pass ? 2.5 : 1.5}
                  strokeDasharray={s3Pass ? "none" : "6 4"}
                  opacity={s3Pass ? 1 : 0.75}
                  filter={s3Pass ? "url(#glowAmber)" : undefined}
                />
              )}

              {/* Position Profit/Risk Shading & Level Lines (Pills Render in Layer 3 On Top of Candles) */}
              {(() => {
                const entryX = chartLeft + (candleMilestones.entry + 0.5) * candleSpacing;
                const sweepX = chartLeft + (candleMilestones.sweep + 0.5) * candleSpacing;
                const chochX = chartLeft + (candleMilestones.choch + 0.5) * candleSpacing;
                const hasActiveTradeOrSignal = isTradeActive || (s7Pass && s9Pass);

                return (
                  <g pointerEvents="none">
                    {hasActiveTradeOrSignal && effectiveEntryPrice > 0 && effectiveTpPrice > 0 && effectiveSlPrice > 0 && (
                      <g>
                        <rect
                          x={entryX}
                          y={Math.min(getY(effectiveEntryPrice), getY(effectiveTpPrice))}
                          width={Math.max(candleSpacing * 2, chartRight - entryX)}
                          height={Math.max(4, Math.abs(getY(effectiveTpPrice) - getY(effectiveEntryPrice)))}
                          fill="rgba(16, 185, 129, 0.09)"
                          stroke="#10b981"
                          strokeWidth="1"
                          strokeDasharray="4 3"
                        />
                        <rect
                          x={entryX}
                          y={Math.min(getY(effectiveEntryPrice), getY(effectiveSlPrice))}
                          width={Math.max(candleSpacing * 2, chartRight - entryX)}
                          height={Math.max(4, Math.abs(getY(effectiveSlPrice) - getY(effectiveEntryPrice)))}
                          fill="rgba(239, 68, 68, 0.09)"
                          stroke="#ef4444"
                          strokeWidth="1"
                          strokeDasharray="4 3"
                        />
                      </g>
                    )}

                    {showEntryLevel && effectiveEntryPrice > 0 && (
                      <line
                        x1={hasActiveTradeOrSignal ? entryX : chartLeft}
                        y1={getY(effectiveEntryPrice)}
                        x2={chartRight}
                        y2={getY(effectiveEntryPrice)}
                        stroke="#38bdf8"
                        strokeWidth={2.5}
                        filter="url(#glowBlue)"
                      />
                    )}

                    {showSlLevel && effectiveSlPrice > 0 && (
                      <g>
                        <line
                          x1={s2Pass ? sweepX : chartLeft}
                          y1={getY(effectiveSlPrice)}
                          x2={chartRight}
                          y2={getY(effectiveSlPrice)}
                          stroke="#ef4444"
                          strokeWidth={isTradeActive ? 3 : 1.8}
                          strokeDasharray={isTradeActive ? "none" : "5 5"}
                          opacity={isTradeActive ? 1 : 0.85}
                          filter={isTradeActive ? "url(#glowRed)" : undefined}
                        />
                        {s2Pass && (
                          <line
                            x1={sweepX}
                            y1={getY(isBullishSetup ? (swingStructure.swingLow || livePrice) : (swingStructure.swingHigh || livePrice))}
                            x2={sweepX}
                            y2={getY(effectiveSlPrice)}
                            stroke="#ef4444"
                            strokeWidth="1.2"
                            strokeDasharray="2 2"
                            opacity="0.85"
                          />
                        )}
                      </g>
                    )}

                    {showTpLevel && effectiveTp1Price > 0 && Math.abs(effectiveTpPrice - effectiveTp1Price) >= (isIndices ? 4.0 : isMetals ? 0.4 : (isJpy ? 0.04 : 0.0004)) && (
                      <line
                        x1={s4Pass ? chochX : chartLeft}
                        y1={getY(effectiveTp1Price)}
                        x2={chartRight}
                        y2={getY(effectiveTp1Price)}
                        stroke="#34d399"
                        strokeWidth="1.6"
                        strokeDasharray="6 4"
                        opacity="0.9"
                      />
                    )}

                    {showTpLevel && effectiveTpPrice > 0 && (
                      <line
                        x1={s4Pass ? chochX : chartLeft}
                        y1={getY(effectiveTpPrice)}
                        x2={chartRight}
                        y2={getY(effectiveTpPrice)}
                        stroke="#10b981"
                        strokeWidth={isTradeActive ? 3 : 2}
                        strokeDasharray={isTradeActive ? "none" : "5 5"}
                        opacity={isTradeActive ? 1 : 0.9}
                        filter={isTradeActive ? "url(#glowGreen)" : undefined}
                      />
                    )}
                  </g>
                );
              })()}

              {/* MARKET STRUCTURE ZIGZAG PATH (Order Flow Connecting Fractal Swings) */}
              {marketStructure.path && (
                <path
                  d={marketStructure.path}
                  fill="none"
                  stroke="#818cf8"
                  strokeWidth="2.2"
                  strokeDasharray="5 3"
                  opacity="0.85"
                />
              )}

              {/* Live Market Price Line */}
              <line
                x1={chartLeft}
                y1={getY(livePrice)}
                x2={chartRight}
                y2={getY(livePrice)}
                stroke="#ffffff"
                strokeWidth="1.75"
                strokeDasharray="4 3"
              />

              {/* CRISP CANDLESTICKS RENDERING */}
              {candles.map((c, idx) => {
                const cx = chartLeft + (idx + 0.5) * candleSpacing;
                const yHigh = getY(c.high);
                const yLow = getY(c.low);
                const yOpen = getY(c.open);
                const yClose = getY(c.close);
                const yBodyTop = Math.min(yOpen, yClose);
                const bodyHeight = Math.max(3, Math.abs(yClose - yOpen));
                const isGreen = c.isBullish;
                const bodyFill = isGreen ? "#00c076" : "#ff3b69";
                const strokeColor = isGreen ? "#00e68c" : "#ff5c85";

                return (
                  <g key={idx} className="cursor-pointer">
                    {/* Candlestick Wick */}
                    <line
                      x1={cx}
                      y1={yHigh}
                      x2={cx}
                      y2={yLow}
                      stroke={strokeColor}
                      strokeWidth="2"
                      shapeRendering="crispEdges"
                    />

                    {/* Candlestick Body */}
                    <rect
                      x={cx - candleBodyWidth / 2}
                      y={yBodyTop}
                      width={candleBodyWidth}
                      height={bodyHeight}
                      fill={bodyFill}
                      stroke={strokeColor}
                      strokeWidth="1.5"
                      rx="1"
                      shapeRendering="crispEdges"
                    />

                    {/* Sweep Marker on the Sweep Candle (High for Bearish, Low for Bullish) */}
                    {c.isSweep && (
                      <g>
                        {isBullishSetup ? (
                          <>
                            <path
                              d={`M ${cx} ${yLow + 6} L ${cx - 7} ${yLow + 18} L ${cx + 7} ${yLow + 18} Z`}
                              fill="#06b6d4"
                            />
                            <rect
                              x={cx - (isMobile ? 32 : 42)}
                              y={yLow + 22}
                              width={isMobile ? 64 : 84}
                              height={isMobile ? 18 : 20}
                              fill="#0891b2"
                              rx="4"
                              stroke="#22d3ee"
                              strokeWidth="1.5"
                            />
                            <text
                              x={cx}
                              y={yLow + (isMobile ? 34 : 36)}
                              fill="#ffffff"
                              fontSize={isMobile ? "8.5" : "9.5"}
                              fontFamily="monospace"
                              fontWeight="900"
                              textAnchor="middle"
                            >
                              SWEEP
                            </text>
                          </>
                        ) : (
                          <>
                            <path
                              d={`M ${cx} ${yHigh - 6} L ${cx - 7} ${yHigh - 18} L ${cx + 7} ${yHigh - 18} Z`}
                              fill="#06b6d4"
                            />
                            <rect
                              x={cx - (isMobile ? 32 : 42)}
                              y={yHigh - 42}
                              width={isMobile ? 64 : 84}
                              height={isMobile ? 18 : 20}
                              fill="#0891b2"
                              rx="4"
                              stroke="#22d3ee"
                              strokeWidth="1.5"
                            />
                            <text
                              x={cx}
                              y={yHigh - (isMobile ? 30 : 28)}
                              fill="#ffffff"
                              fontSize={isMobile ? "8.5" : "9.5"}
                              fontFamily="monospace"
                              fontWeight="900"
                              textAnchor="middle"
                            >
                              SWEEP
                            </text>
                          </>
                        )}
                      </g>
                    )}

                    {/* CHoCH Marker on the Break Candle (High for Bullish, Low for Bearish) */}
                    {c.isChoch && (
                      <g>
                        {isBullishSetup ? (
                          <>
                            <circle cx={cx} cy={yHigh - 8} r="4" fill="#f59e0b" />
                            <rect
                              x={cx - (isMobile ? 24 : 28)}
                              y={yHigh - 30}
                              width={isMobile ? 48 : 56}
                              height={18}
                              fill="#d97706"
                              rx="4"
                              stroke="#fde68a"
                              strokeWidth="1.5"
                            />
                            <text
                              x={cx}
                              y={yHigh - 17}
                              fill="#ffffff"
                              fontSize={isMobile ? "8.5" : "9.5"}
                              fontFamily="monospace"
                              fontWeight="900"
                              textAnchor="middle"
                            >
                              CHOCH
                            </text>
                          </>
                        ) : (
                          <>
                            <circle cx={cx} cy={yLow + 8} r="4" fill="#f59e0b" />
                            <rect
                              x={cx - (isMobile ? 24 : 28)}
                              y={yLow + 14}
                              width={isMobile ? 48 : 56}
                              height={18}
                              fill="#d97706"
                              rx="4"
                              stroke="#fde68a"
                              strokeWidth="1.5"
                            />
                            <text
                              x={cx}
                              y={yLow + 27}
                              fill="#ffffff"
                              fontSize={isMobile ? "8.5" : "9.5"}
                              fontFamily="monospace"
                              fontWeight="900"
                              textAnchor="middle"
                            >
                              CHOCH
                            </text>
                          </>
                        )}
                      </g>
                    )}

                    {/* Bottom Time Axis Label */}
                    {idx % (isMobile ? 5 : 4) === 0 && (
                      <text
                        x={cx}
                        y={chartBottom + (isMobile ? 18 : 22)}
                        fill="#cbd5e1"
                        fontSize={isMobile ? "9.5" : "11"}
                        fontFamily="monospace"
                        fontWeight="700"
                        textAnchor="middle"
                      >
                        {c.time}
                      </text>
                    )}
                  </g>
                );
              })}

              {/* MARKET STRUCTURE FRACTAL SWING LABELS (HH / HL / LH / LL) */}
              {marketStructure.swings.map((swing, sIdx) => {
                const isHH = swing.type === "HH";
                const isHL = swing.type === "HL";

                const badgeBg = isHH || isHL ? "#064e3b" : "#450a0a";
                const badgeBorder = isHH || isHL ? "#10b981" : "#ef4444";
                const badgeText = isHH || isHL ? "#34d399" : "#f87171";

                const tagY = swing.isHigh
                  ? Math.max(chartTop + 4, swing.y - 18)
                  : Math.min(chartBottom - 18, swing.y + 7);

                return (
                  <g key={`ms-swing-${sIdx}`}>
                    {/* Circle marker at fractal tip */}
                    <circle
                      cx={swing.x}
                      cy={swing.y}
                      r="3.5"
                      fill={badgeBorder}
                      stroke="#ffffff"
                      strokeWidth="1.2"
                    />
                    {/* Tag badge */}
                    <rect
                      x={swing.x - 14}
                      y={tagY}
                      width="28"
                      height="15"
                      rx="3"
                      fill={badgeBg}
                      stroke={badgeBorder}
                      strokeWidth="1"
                    />
                    <text
                      x={swing.x}
                      y={tagY + 11}
                      fill={badgeText}
                      fontSize="9"
                      fontFamily="monospace"
                      fontWeight="900"
                      textAnchor="middle"
                    >
                      {swing.type}
                    </text>
                  </g>
                );
              })}

              {/* ══ LAYER 3 (FOREGROUND — ON TOP OF CANDLES): Zone Labels, Fib Pills, Liquidity & Trade Badges ══ */}
              {fibOverlay && (() => {
                const fibLevelsList = [
                  { r: isMobile ? "50% EQ" : "50.0% EQ", p: fibOverlay.p50, col: "#c084fc" },
                  { r: "61.8%", p: fibOverlay.p618, col: "#a855f7" },
                  { r: isMobile ? "70.2% OTE" : "70.2% OTE", p: fibOverlay.p702, col: "#f59e0b" },
                  { r: "78.6%", p: fibOverlay.p786, col: "#a855f7" },
                ];
                return (
                  <g pointerEvents="none">
                    {fibLevelsList.map((lvl) => {
                      const ly = getY(lvl.p);
                      if (ly < chartTop + 14 || ly > chartBottom - 8) return null;
                      const txt = `${lvl.r} ${pricePrefix}${fmtPx(lvl.p)}`;
                      const pw = Math.min(isMobile ? 96 : 138, Math.round(txt.length * (isMobile ? 4.6 : 5.4) + 10));
                      const px = chartRight - pw - 4;
                      const py = Math.max(chartTop + 2, Math.min(chartBottom - 16, ly - 13));
                      return (
                        <g key={`fib-lbl-${lvl.r}`}>
                          <rect
                            x={px}
                            y={py}
                            width={pw}
                            height="13"
                            rx="3"
                            fill="#090d16"
                            fillOpacity={0.92}
                            stroke={lvl.col}
                            strokeWidth="0.8"
                          />
                          <text
                            x={px + pw / 2}
                            y={py + 9.5}
                            fill={lvl.col}
                            fontSize={isMobile ? "7" : "8"}
                            fontFamily="monospace"
                            fontWeight="800"
                            textAnchor="middle"
                          >
                            {txt}
                          </text>
                        </g>
                      );
                    })}
                  </g>
                );
              })()}

              {/* SMC Zone Foreground Badges + Origin Dots + Leader Lines (NEVER Hidden by Candles!) */}
              {renderedSmcZones.map((zone) => {
                const originCandle = candles[zone.originIdx];
                const candleCenterY = originCandle ? getY((originCandle.open + originCandle.close) / 2) : zone.topY;
                const zoneCullPad = Math.max(priceRange * 0.30, isIndices ? 10.0 : isMetals ? 2.5 : (isJpy ? 0.25 : 0.0025));
                if (zone.low > maxPrice + zoneCullPad || zone.high < minPrice - zoneCullPad) {
                  return null;
                }
                const clampedZoneY = Math.max(chartTop + 2, Math.min(chartBottom - 2, zone.topY));
                const badgeMidY = zone.badgeY + zone.badgeHeight / 2;
                const needsLeader = Math.abs(badgeMidY - clampedZoneY) > 6 || Math.abs(zone.badgeX - zone.originX) > 10;

                return (
                  <g key={`fg-${zone.id}`} pointerEvents="none">
                    {needsLeader && (
                      <line
                        x1={zone.originX}
                        y1={clampedZoneY}
                        x2={zone.badgeX}
                        y2={badgeMidY}
                        stroke={zone.badgeStroke}
                        strokeWidth="1"
                        strokeDasharray="2 2"
                        opacity="0.8"
                      />
                    )}
                    <circle
                      cx={zone.originX}
                      cy={candleCenterY}
                      r="3"
                      fill={zone.boxStroke}
                      stroke="#ffffff"
                      strokeWidth="1.1"
                    />
                    <rect
                      x={zone.badgeX}
                      y={zone.badgeY}
                      width={zone.badgeWidth}
                      height={zone.badgeHeight}
                      fill={zone.badgeBg}
                      fillOpacity={0.95}
                      rx="4"
                      stroke={zone.badgeStroke}
                      strokeWidth="1.25"
                    />
                    <text
                      x={zone.badgeX + (isMobile ? 6 : 7)}
                      y={zone.badgeY + (isMobile ? 10.5 : 12)}
                      fill={zone.isPrimaryFvg ? "#ffffff" : zone.badgeTextColor}
                      fontSize={isMobile ? "7.8" : "9.2"}
                      fontFamily="monospace"
                      fontWeight="900"
                    >
                      {zone.badgeTitle} {zone.badgeSub}
                    </text>
                  </g>
                );
              })}

              {/* Step 2A/2B: Swing High & Swing Low Liquidity Pills (On Top of Candles) */}
              {swingStructure.swingHigh > 0 && (
                <g pointerEvents="none">
                  <rect
                    x={chartLeft + 6}
                    y={Math.max(chartTop + 2, getY(swingStructure.swingHigh) - 16)}
                    width={marketStructure.hasEqh ? (isMobile ? 124 : 178) : (isMobile ? 112 : 156)}
                    height="14"
                    rx="3"
                    fill="#083344"
                    fillOpacity={0.95}
                    stroke="#06b6d4"
                    strokeWidth="0.9"
                  />
                  <text
                    x={chartLeft + 11}
                    y={Math.max(chartTop + 2, getY(swingStructure.swingHigh) - 16) + 10}
                    fill="#67e8f9"
                    fontSize={isMobile ? "7.2" : "8.5"}
                    fontFamily="monospace"
                    fontWeight="800"
                  >
                    {marketStructure.hasEqh ? "⚖️ EQUAL HIGHS (LIQ)" : "💧 BUY-SIDE LIQUIDITY"}
                  </text>
                </g>
              )}
              {swingStructure.swingLow > 0 && (
                <g pointerEvents="none">
                  <rect
                    x={chartLeft + 6}
                    y={Math.min(chartBottom - 16, getY(swingStructure.swingLow) + 3)}
                    width={marketStructure.hasEql ? (isMobile ? 124 : 178) : (isMobile ? 114 : 160)}
                    height="14"
                    rx="3"
                    fill="#083344"
                    fillOpacity={0.95}
                    stroke="#06b6d4"
                    strokeWidth="0.9"
                  />
                  <text
                    x={chartLeft + 11}
                    y={Math.min(chartBottom - 16, getY(swingStructure.swingLow) + 3) + 10}
                    fill="#67e8f9"
                    fontSize={isMobile ? "7.2" : "8.5"}
                    fontFamily="monospace"
                    fontWeight="800"
                  >
                    {marketStructure.hasEql ? "⚖️ EQUAL LOWS (LIQ)" : "💧 SELL-SIDE LIQUIDITY"}
                  </text>
                </g>
              )}

              {/* Break of Structure (BOS) Pills (On Top of Candles) */}
              {marketStructure.bosMarkers.map((bos, bIdx) => (
                <g key={`bos-fg-${bIdx}`} pointerEvents="none">
                  <rect
                    x={(bos.x1 + bos.x2) / 2 - 14}
                    y={Math.max(chartTop + 2, bos.y - 14)}
                    width="28"
                    height="12"
                    rx="3"
                    fill={bos.isBull ? "#1e3a8a" : "#831843"}
                    fillOpacity={0.96}
                    stroke={bos.isBull ? "#60a5fa" : "#f472b6"}
                    strokeWidth="0.9"
                  />
                  <text
                    x={(bos.x1 + bos.x2) / 2}
                    y={Math.max(chartTop + 2, bos.y - 14) + 9}
                    fill="#ffffff"
                    fontSize="8"
                    fontFamily="monospace"
                    fontWeight="900"
                    textAnchor="middle"
                  >
                    BOS
                  </text>
                </g>
              ))}

              {/* Trade Bracket Metric, ENTRY, SL ANCHOR, TP1 & TP2 Pills (On Top of Candles) */}
              {(() => {
                const entryX = chartLeft + (candleMilestones.entry + 0.5) * candleSpacing;
                const sweepX = chartLeft + (candleMilestones.sweep + 0.5) * candleSpacing;
                const chochX = chartLeft + (candleMilestones.choch + 0.5) * candleSpacing;
                const hasActiveTradeOrSignal = isTradeActive || (s7Pass && s9Pass);

                return (
                  <g pointerEvents="none">
                    {hasActiveTradeOrSignal && effectiveEntryPrice > 0 && effectiveTpPrice > 0 && effectiveSlPrice > 0 && (
                      <g>
                        <rect
                          x={Math.min(chartRight - (isMobile ? 128 : 165), entryX + 16)}
                          y={Math.max(chartTop + 2, Math.min(chartBottom - 24, getY(effectiveEntryPrice) - 11))}
                          width={isMobile ? 124 : 160}
                          height="20"
                          rx="4"
                          fill="#090d16"
                          fillOpacity={0.95}
                          stroke="#38bdf8"
                          strokeWidth="1.2"
                        />
                        <text
                          x={Math.min(chartRight - (isMobile ? 128 : 165), entryX + 16) + (isMobile ? 62 : 80)}
                          y={Math.max(chartTop + 2, Math.min(chartBottom - 24, getY(effectiveEntryPrice) - 11)) + 13}
                          fill="#38bdf8"
                          fontSize={isMobile ? "8" : "9.5"}
                          fontFamily="monospace"
                          fontWeight="900"
                          textAnchor="middle"
                        >
                          {isTradeActive ? `⚡ ACTIVE ${effectiveRrr}R TARGET` : `🎯 SIGNAL ${effectiveRrr}R TARGET`} ({isBullishSetup ? "BUY" : "SELL"})
                        </text>
                      </g>
                    )}

                    {showEntryLevel && effectiveEntryPrice > 0 && (
                      <g>
                        <circle
                          cx={entryX}
                          cy={getY(effectiveEntryPrice)}
                          r="4.5"
                          fill="#38bdf8"
                          stroke="#ffffff"
                          strokeWidth="1.5"
                        />
                        <rect
                          x={Math.max(chartLeft + 2, Math.min(chartRight - (isMobile ? 66 : 82), entryX - (isMobile ? 32 : 40)))}
                          y={Math.max(chartTop + 2, getY(effectiveEntryPrice) - 24)}
                          width={isMobile ? 64 : 80}
                          height="17"
                          rx="4"
                          fill="#0284c7"
                          fillOpacity={0.96}
                          stroke="#38bdf8"
                          strokeWidth="1.2"
                        />
                        <text
                          x={Math.max(chartLeft + 2, Math.min(chartRight - (isMobile ? 66 : 82), entryX - (isMobile ? 32 : 40))) + (isMobile ? 32 : 40)}
                          y={Math.max(chartTop + 2, getY(effectiveEntryPrice) - 24) + 11.5}
                          fill="#ffffff"
                          fontSize={isMobile ? "7.8" : "9"}
                          fontFamily="monospace"
                          fontWeight="900"
                          textAnchor="middle"
                        >
                          ⚡ ENTRY C#{candleMilestones.entry + 1}
                        </text>
                      </g>
                    )}

                    {showSlLevel && effectiveSlPrice > 0 && s2Pass && (
                      <g>
                        <circle
                          cx={sweepX}
                          cy={getY(effectiveSlPrice)}
                          r="3.5"
                          fill="#ef4444"
                          stroke="#ffffff"
                          strokeWidth="1"
                        />
                        <rect
                          x={Math.min(chartRight - (isMobile ? 124 : 158), sweepX + 6)}
                          y={Math.max(chartTop + 2, Math.min(chartBottom - 20, getY(effectiveSlPrice) - 18))}
                          width={isMobile ? 120 : 155}
                          height="17"
                          rx="3"
                          fill="#450a0a"
                          fillOpacity={0.95}
                          stroke="#ef4444"
                          strokeWidth="1"
                        />
                        <text
                          x={Math.min(chartRight - (isMobile ? 124 : 158), sweepX + 6) + 4}
                          y={Math.max(chartTop + 2, Math.min(chartBottom - 20, getY(effectiveSlPrice) - 18)) + 12}
                          fill="#fca5a5"
                          fontSize={isMobile ? "7.5" : "9"}
                          fontFamily="monospace"
                          fontWeight="900"
                        >
                          🛡️ SL ANCHOR ({bufBadgeStr})
                        </text>
                      </g>
                    )}

                    {showTpLevel && effectiveTp1Price > 0 && Math.abs(effectiveTpPrice - effectiveTp1Price) >= (isIndices ? 4.0 : isMetals ? 0.4 : (isJpy ? 0.04 : 0.0004)) && (
                      <g>
                        <rect
                          x={Math.min(chartRight - (isMobile ? 124 : 172), (s4Pass ? chochX : chartLeft) + 6)}
                          y={getY(effectiveTp1Price) + 20 > chartBottom ? Math.max(chartTop + 2, getY(effectiveTp1Price) - 18) : getY(effectiveTp1Price) + 3}
                          width={isMobile ? 120 : 168}
                          height="16"
                          rx="3"
                          fill="#065f46"
                          fillOpacity={0.95}
                          stroke="#34d399"
                          strokeWidth="1"
                        />
                        <text
                          x={Math.min(chartRight - (isMobile ? 124 : 172), (s4Pass ? chochX : chartLeft) + 6) + 5}
                          y={(getY(effectiveTp1Price) + 20 > chartBottom ? Math.max(chartTop + 2, getY(effectiveTp1Price) - 18) : getY(effectiveTp1Price) + 3) + 11.5}
                          fill="#a7f3d0"
                          fontSize={isMobile ? "7.2" : "8.5"}
                          fontFamily="monospace"
                          fontWeight="900"
                        >
                          🎯 TP1 (50% · {effectiveRrr1}R)
                        </text>
                      </g>
                    )}

                    {showTpLevel && effectiveTpPrice > 0 && s4Pass && (
                      <g>
                        <circle
                          cx={chochX}
                          cy={getY(effectiveTpPrice)}
                          r="3.5"
                          fill="#10b981"
                          stroke="#ffffff"
                          strokeWidth="1"
                        />
                        <rect
                          x={Math.min(chartRight - (isMobile ? 128 : 184), chochX + 6)}
                          y={getY(effectiveTpPrice) + 22 > chartBottom ? Math.max(chartTop + 2, getY(effectiveTpPrice) - 20) : getY(effectiveTpPrice) + 3}
                          width={isMobile ? 124 : 180}
                          height="17"
                          rx="3"
                          fill="#064e3b"
                          fillOpacity={0.95}
                          stroke="#10b981"
                          strokeWidth="1"
                        />
                        <text
                          x={Math.min(chartRight - (isMobile ? 128 : 184), chochX + 6) + 5}
                          y={(getY(effectiveTpPrice) + 22 > chartBottom ? Math.max(chartTop + 2, getY(effectiveTpPrice) - 20) : getY(effectiveTpPrice) + 3) + 12}
                          fill="#6ee7b7"
                          fontSize={isMobile ? "7.5" : "9"}
                          fontFamily="monospace"
                          fontWeight="900"
                        >
                          🚀 TP2 (RUNNER · {effectiveRrr}R)
                        </text>
                      </g>
                    )}
                  </g>
                );
              })()}

              {/* ANTI-COLLISION STACKED RIGHT-AXIS BADGES & LEADERS */}
              {stackedTags.map((tag) => {
                const isShifted = Math.abs(tag.renderedY - tag.targetY) > 2.0;
                const badgeX = chartRight + 5;
                const badgeY = tag.renderedY - tagHeight / 2;
                const textY = tag.renderedY + (isMobile ? 3.5 : 4.5);

                return (
                  <g key={tag.id}>
                    {/* Leader line connecting badge to exact price line if shifted */}
                    {isShifted && (
                      <path
                        d={`M ${chartRight} ${tag.targetY} L ${badgeX} ${tag.renderedY}`}
                        stroke={tag.borderStroke}
                        strokeWidth="1.2"
                        strokeDasharray="2 2"
                        opacity={0.85}
                      />
                    )}

                    {/* Badge Pill */}
                    <rect
                      x={badgeX}
                      y={badgeY}
                      width={rightTagWidth}
                      height={tagHeight}
                      fill={tag.bgFill}
                      rx="4"
                      stroke={tag.borderStroke}
                      strokeWidth={tag.id === "live" ? 1.5 : 1.2}
                    />

                    {/* Badge Text */}
                    <text
                      x={badgeX + (isMobile ? 4 : 7)}
                      y={textY}
                      fill={tag.textColor}
                      fontSize={tag.fontSize}
                      fontFamily="monospace"
                      fontWeight="900"
                    >
                      {tag.label}
                    </text>
                  </g>
                );
              })}

              {/* CURSOR PRICE TRACKING ON HOVER (Full Interactive Crosshair & Axis Pill) */}
              {mousePos &&
                mousePos.x >= chartLeft &&
                mousePos.x <= chartRight &&
                mousePos.y >= chartTop &&
                mousePos.y <= chartBottom &&
                cursorPrice !== null && (
                  <g pointerEvents="none">
                    {/* Vertical Crosshair Line */}
                    <line
                      x1={mousePos.x}
                      y1={chartTop}
                      x2={mousePos.x}
                      y2={chartBottom}
                      stroke="#94a3b8"
                      strokeWidth="1.5"
                      strokeDasharray="4 4"
                    />

                    {/* Horizontal Crosshair Line */}
                    <line
                      x1={chartLeft}
                      y1={mousePos.y}
                      x2={chartRight}
                      y2={mousePos.y}
                      stroke="#94a3b8"
                      strokeWidth="1.5"
                      strokeDasharray="4 4"
                    />

                    {/* LIVE CURSOR PRICE PILL ON RIGHT AXIS */}
                    <rect
                      x={chartRight + 5}
                      y={mousePos.y - tagHeight / 2}
                      width={rightTagWidth}
                      height={tagHeight}
                      fill="#2563eb"
                      rx="4"
                      stroke="#bfdbfe"
                      strokeWidth="1.5"
                    />
                    <text
                      x={chartRight + (isMobile ? 6 : 10)}
                      y={mousePos.y + (isMobile ? 3.5 : 4.5)}
                      fill="#ffffff"
                      fontSize={isMobile ? "10" : "12"}
                      fontFamily="monospace"
                      fontWeight="900"
                    >
                      {pricePrefix}{fmtPx(cursorPrice)}
                    </text>
                  </g>
                )}
            </svg>

            {/* Hover Tooltip Card */}
            {hoveredCandle && (
              <div className="absolute top-2 left-2 sm:top-3 sm:left-4 bg-[#0d121f]/95 border border-zinc-700 px-2.5 py-1.5 sm:px-3.5 sm:py-2.5 rounded-lg text-[10px] sm:text-xs font-mono text-zinc-100 shadow-2xl backdrop-blur-md pointer-events-none z-10 flex flex-wrap items-center gap-2 sm:gap-4">
                <div>
                  <span className="text-zinc-400">Time:</span>{" "}
                  <span className="text-white font-black">{hoveredCandle.time}</span>
                </div>
                <div className="flex items-center gap-2.5">
                  <span>
                    O:{" "}
                    <strong className={hoveredCandle.isBullish ? "text-emerald-400" : "text-rose-400"}>
                      {pricePrefix}{fmtPx(hoveredCandle.open)}
                    </strong>
                  </span>
                  <span>
                    H: <strong className="text-white">{pricePrefix}{fmtPx(hoveredCandle.high)}</strong>
                  </span>
                  <span>
                    L: <strong className="text-white">{pricePrefix}{fmtPx(hoveredCandle.low)}</strong>
                  </span>
                  <span>
                    C:{" "}
                    <strong className={hoveredCandle.isBullish ? "text-emerald-400" : "text-rose-400"}>
                      {pricePrefix}{fmtPx(hoveredCandle.close)}
                    </strong>
                  </span>
                </div>
              </div>
            )}
          </div>
          {renderedSmcZones.length > 0 && (
            <div className="px-2.5 py-2 border-t border-zinc-800/80 bg-[#080c16] flex flex-wrap items-center gap-1.5 font-mono">
              <span className="text-[10px] text-zinc-400 uppercase font-bold mr-1">Active Zones:</span>
              {renderedSmcZones.map((zone) => (
                <span
                  key={`legend-${zone.id}`}
                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded border text-[10px] font-bold"
                  style={{
                    backgroundColor: zone.badgeBg,
                    borderColor: zone.badgeStroke,
                    color: zone.isPrimaryFvg ? "#ffffff" : zone.badgeTextColor,
                  }}
                >
                  <span>{zone.badgeTitle}</span>
                  <span className="text-white/90">{pricePrefix}{zone.badgeSub}</span>
                </span>
              ))}
            </div>
          )}
        </>
        )}
      </div>

      {/* 4. PURE SMC STREAMLINED 6/7-STEP VERIFICATION STATUS PIPELINE */}
      <div className="space-y-2">
        <div className="flex items-center justify-between">
          <h4 className="text-xs font-mono font-bold text-white uppercase tracking-wider flex items-center gap-2">
            <Layers className="w-4 h-4 text-indigo-400" /> Pure SMC {totalSteps}-Condition Verification Status ({showM1Mode ? "M1 LTF" : "M5"})
          </h4>
          <span className="text-[11px] font-mono text-zinc-400">
            {showM1Mode ? "6 Active M1 LTF Rules (Indices)" : "7 Active M5 SMC Rules"} · Real-time VPS Sync
          </span>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2.5 font-mono text-xs">
          {/* C1 */}
          <div
            className={cn(
              "p-3 rounded-lg border transition-all",
              s1Pass && isM15Bullish
                ? "bg-emerald-950/30 border-emerald-500/50 text-white"
                : s1Pass && isM15Bearish
                ? "bg-rose-950/30 border-rose-500/50 text-white"
                : "bg-[#0d121f] border-zinc-800 text-zinc-400"
            )}
          >
            <div className="flex items-center justify-between mb-1">
              <span className="font-bold flex items-center gap-1.5 text-white">
                {s1Pass ? (
                  <CheckCircle2 className={cn("w-4 h-4", isM15Bearish ? "text-rose-400" : "text-emerald-400")} />
                ) : (
                  <Clock className="w-4 h-4 text-zinc-500" />
                )}
                C1: M15 Structural Bias
              </span>
              <Badge
                variant="outline"
                className={cn(
                  "text-[10px] px-1.5 py-0.2 font-bold",
                  s1Pass && isM15Bullish
                    ? "bg-emerald-500/20 text-emerald-300 border-emerald-400"
                    : s1Pass && isM15Bearish
                    ? "bg-rose-500/20 text-rose-300 border-rose-400"
                    : "bg-zinc-800 text-zinc-400 border-zinc-700"
                )}
              >
                {s1Pass ? rawM15Bias : "NEUTRAL ⚪"}
              </Badge>
            </div>
            <p className="text-[11px] text-zinc-300 leading-snug">
              {s1Pass
                ? `Order flow confirmed ${rawM15Bias.includes("BULLISH") ? "Bullish (HH/HL)" : "Bearish (LH/LL)"}.`
                : "Scanning M15 fractal swing structure (waiting for directional trend)."}
            </p>
          </div>

          {/* C2 */}
          <div
            className={cn(
              "p-3 rounded-lg border transition-all",
              s2Pass
                ? "bg-cyan-950/30 border-cyan-500/50 text-white"
                : "bg-[#0d121f] border-zinc-800 text-zinc-400"
            )}
          >
            <div className="flex items-center justify-between mb-1">
              <span className="font-bold flex items-center gap-1.5 text-white">
                {s2Pass ? (
                  <CheckCircle2 className="w-4 h-4 text-cyan-400" />
                ) : (
                  <Clock className="w-4 h-4 text-zinc-500" />
                )}
                C2: M5 Liquidity Sweep
              </span>
              <Badge
                variant="outline"
                className={cn(
                  "text-[10px] px-1.5 py-0.2 font-bold",
                  s2Pass
                    ? "bg-cyan-500/20 text-cyan-300 border-cyan-400"
                    : "bg-zinc-800 text-zinc-400 border-zinc-700"
                )}
              >
                {s2Pass ? sweepStatus : "PENDING ⚪"}
              </Badge>
            </div>
            <p className="text-[11px] text-zinc-300 leading-snug">
              {s2Pass
                ? `Absorbed retail stops at ${pricePrefix}${fmtPx(sweepPrice)} via M5 wick rejection.`
                : "Waiting for candle wick to sweep previous M5 swing high/low."}
            </p>
          </div>

          {/* C3 */}
          <div
            className={cn(
              "p-3 rounded-lg border transition-all",
              s3Pass
                ? "bg-amber-950/30 border-amber-500/50 text-white"
                : "bg-[#0d121f] border-zinc-800 text-zinc-400"
            )}
          >
            <div className="flex items-center justify-between mb-1">
              <span className="font-bold flex items-center gap-1.5 text-white">
                {s3Pass ? (
                  <CheckCircle2 className="w-4 h-4 text-amber-400" />
                ) : (
                  <Clock className="w-4 h-4 text-zinc-500" />
                )}
                {showM1Mode ? "C3: M1 LTF CHoCH Break" : "C3: M5 CHoCH Break"}
              </span>
              <Badge
                variant="outline"
                className={cn(
                  "text-[10px] px-1.5 py-0.2 font-bold",
                  s3Pass
                    ? "bg-amber-500/20 text-amber-300 border-amber-400"
                    : "bg-zinc-800 text-zinc-400 border-zinc-700"
                )}
              >
                {s3Pass ? chochStatus : "PENDING ⚪"}
              </Badge>
            </div>
            <p className="text-[11px] text-zinc-300 leading-snug">
              {s3Pass
                ? `Confirmed trend shift by closing past ${pricePrefix}${fmtPx(chochPrice)}.`
                : (showM1Mode ? "Waiting for M1 LTF candle close beyond minor pivot point." : "Waiting for M5 candle body close beyond minor pivot point.")}
            </p>
          </div>

          {/* C4 */}
          <div
            className={cn(
              "p-3 rounded-lg border transition-all",
              s4Pass
                ? "bg-emerald-950/30 border-emerald-500/50 text-white"
                : "bg-[#0d121f] border-zinc-800 text-zinc-400"
            )}
          >
            <div className="flex items-center justify-between mb-1">
              <span className="font-bold flex items-center gap-1.5 text-white">
                {s4Pass ? (
                  <CheckCircle2 className="w-4 h-4 text-emerald-400" />
                ) : (
                  <Clock className="w-4 h-4 text-zinc-500" />
                )}
                {showM1Mode ? "C4: M1 Displacement FVG / OB" : "C4: M5 Displacement FVG / OB"}
              </span>
              <Badge
                variant="outline"
                className={cn(
                  "text-[10px] px-1.5 py-0.2 font-bold",
                  s4Pass
                    ? "bg-emerald-500/20 text-emerald-300 border-emerald-400"
                    : "bg-zinc-800 text-zinc-400 border-zinc-700"
                )}
              >
                {s4Pass ? fvgStatus : "PENDING ⚪"}
              </Badge>
            </div>
            <p className="text-[11px] text-zinc-300 leading-snug">
              {s4Pass
                ? `Institutional POI (${String(fvgStatus).includes("M1") ? "M1 FVG/OB" : "M5 FVG/OB"}) formed on Sweep-to-CHoCH leg.`
                : `Waiting for ${showM1Mode ? "M1" : "M5"} displacement Fair Value Gap or Order Block.`}
            </p>
          </div>

          {/* C5: Unified Closed FVG/OB + 50% OTE Retest + Rejection + Candle Close */}
          <div
            className={cn(
              "p-3 rounded-lg border transition-all",
              closedRejectPass
                ? "bg-emerald-950/30 border-emerald-500/50 text-white"
                : closedRejectFail
                ? "bg-rose-950/30 border-rose-500/60 text-white"
                : "bg-[#0d121f] border-zinc-800 text-zinc-400"
            )}
          >
            <div className="flex items-center justify-between mb-1">
              <span className="font-bold flex items-center gap-1.5 text-white">
                {closedRejectPass ? (
                  <CheckCircle2 className="w-4 h-4 text-emerald-400" />
                ) : (
                  <Clock className="w-4 h-4 text-zinc-500" />
                )}
                {showM1Mode ? "C5: M1 POI (50%+ OTE) Reject" : "C5: M5 POI (50%+ OTE) Reject"}
              </span>
              <Badge
                variant="outline"
                className={cn(
                  "text-[10px] px-1.5 py-0.2 font-bold",
                  closedRejectPass
                    ? "bg-emerald-500/20 text-emerald-300 border-emerald-400"
                    : closedRejectFail
                    ? "bg-rose-500/20 text-rose-300 border-rose-400"
                    : "bg-zinc-800 text-zinc-400 border-zinc-700"
                )}
              >
                {closedRejectPass
                  ? (s7Status && isPassText(s7Status) ? s7Status : s6Status && isPassText(s6Status) ? s6Status : retestStatus || "PASS 🟢")
                  : closedRejectFail
                  ? (String(s7Status).includes("FAIL") ? s7Status : s6Status || "FAIL 🔴")
                  : "PENDING ⚪"}
              </Badge>
            </div>
            <p className="text-[11px] text-zinc-300 leading-snug">
              {closedRejectPass
                ? `Closed ${String(s7Status).includes("M1") || showM1Mode ? "M1 LTF" : "M5"} candle tapped FVG/OB inside Discount/Premium (OTE) & rejected.`
                : closedRejectFail
                ? (String(s7Status).includes("FAIL") ? s7Status : s6Status || "Closed POI rejection check failed — awaiting fresh setup.")
                : `Waits for pullback into FVG/OB (50%+ Fib Discount/Premium) + closed rejection.`}
            </p>
          </div>

          {showM1Mode ? (
            /* C6 (M1 Mode): Unified SL Guard (38pt+ & Cap) + M15 Opposing Liquidity Target (>=1.85R) */
            <div
              className={cn(
                "p-3 rounded-lg border transition-all",
                slTpFail
                  ? "bg-rose-950/30 border-rose-500/60 text-white"
                  : slTpPass
                  ? "bg-emerald-950/30 border-emerald-500/50 text-white"
                  : "bg-[#0d121f] border-zinc-800 text-zinc-400"
              )}
            >
              <div className="flex items-center justify-between mb-1">
                <span className="font-bold flex items-center gap-1.5 text-white">
                  {slTpPass ? <Shield className="w-4 h-4 text-emerald-400" /> : <Clock className="w-4 h-4 text-zinc-500" />}
                  C6: SL Guard &amp; M15 Target
                </span>
                <Badge
                  variant="outline"
                  className={cn(
                    "text-[10px] px-1.5 py-0.2 font-bold",
                    slTpFail
                      ? "bg-rose-500/20 text-rose-300 border-rose-400"
                      : slTpPass
                      ? "bg-emerald-500/20 text-emerald-300 border-emerald-400"
                      : "bg-zinc-800 text-zinc-400 border-zinc-700"
                  )}
                >
                  {slTpFail
                    ? (s8Fail ? s8Status : s9Status)
                    : slTpPass
                    ? "LOCKED 🟢 (>=1.85R)"
                    : "PENDING ⚪"}
                </Badge>
              </div>
              <p className="text-[11px] text-zinc-300 leading-snug">
                {slTpFail
                  ? (s8Fail ? s8Status : s9Status)
                  : slTpPass
                  ? `Tight M1 SL (${pricePrefix}${fmtPx(slPrice)}, 38pt+ floor / ${capBadgeStr} cap) + M15 TP ${effectiveTpPrice > 0 ? `${pricePrefix}${fmtPx(effectiveTpPrice)} ` : ""}(>=1.85R, <=$52 risk).`
                  : `Enforces 38pt min SL floor, ${capBadgeStr} cap, <=$52 risk & >=1.85R M15 Target.`}
              </p>
            </div>
          ) : (
            <>
              {/* C6 (M5 Mode): SL Placement */}
              <div
                className={cn(
                  "p-3 rounded-lg border transition-all",
                  s8Fail
                    ? "bg-rose-950/30 border-rose-500/60 text-white"
                    : s8Pass
                    ? "bg-rose-950/40 border-rose-500/60 text-white"
                    : "bg-[#0d121f] border-zinc-800 text-zinc-400"
                )}
              >
                <div className="flex items-center justify-between mb-1">
                  <span className="font-bold flex items-center gap-1.5 text-white">
                    {s8Pass ? <Shield className="w-4 h-4 text-rose-400" /> : <Clock className="w-4 h-4 text-zinc-500" />}
                    C6: SL Placement ({bufBadgeStr} Buf)
                  </span>
                  <Badge variant="outline" className={cn("text-[10px] px-1.5 py-0.2 font-bold", s8Fail ? "bg-rose-500/20 text-rose-300 border-rose-400" : s8Pass ? "bg-rose-500/20 text-rose-300 border-rose-400" : "bg-zinc-800 text-zinc-400 border-zinc-700")}>
                    {s8Fail
                      ? s8Status
                      : s8Pass
                      ? (s8Status && isPassText(s8Status) ? s8Status : `PASS 🟢 (${bufBadgeStr} Buf)`)
                      : "PENDING ⚪"}
                  </Badge>
                </div>
                <p className="text-[11px] text-zinc-300 leading-snug">
                  {s8Fail
                    ? s8Status
                    : s8Pass
                    ? `${String(s8Status).includes("FVG-Refined") ? "FVG-Defense Refined SL" : `Sweep ± ${bufBadgeStr}`} (${pricePrefix}${fmtPx(slPrice)}) within ${capBadgeStr} (${defaultMaxSlCap.toFixed(isMetals || isIndices ? 1 : 4)}) cap.`
                    : `Will lock ${bufBadgeStr} behind Sweep extreme (max ${capBadgeStr} cap, <=$52 risk).`}
                </p>
              </div>

              {/* C7 (M5 Mode): M15 Opposing Liquidity Target */}
              <div
                className={cn(
                  "p-3 rounded-lg border transition-all",
                  s9Pass
                    ? "bg-emerald-950/30 border-emerald-500/50 text-white"
                    : s9Fail
                    ? "bg-rose-950/30 border-rose-500/60 text-white"
                    : "bg-[#0d121f] border-zinc-800 text-zinc-400"
                )}
              >
                <div className="flex items-center justify-between mb-1">
                  <span className="font-bold flex items-center gap-1.5 text-white">
                    {s9Pass ? <Target className="w-4 h-4 text-emerald-400" /> : <Clock className="w-4 h-4 text-zinc-500" />}
                    C7: M15 Opposing Target
                  </span>
                  <Badge variant="outline" className={cn("text-[10px] px-1.5 py-0.2 font-bold", s9Pass ? "bg-emerald-500/20 text-emerald-300 border-emerald-400" : s9Fail ? "bg-rose-500/20 text-rose-300 border-rose-400" : "bg-zinc-800 text-zinc-400 border-zinc-700")}>
                    {s9Status || (s9Pass ? "PASS 🟢 (>=1.85R Target)" : "PENDING ⚪")}
                  </Badge>
                </div>
                <p className="text-[11px] text-zinc-300 leading-snug">
                  {s9Pass
                    ? (effectiveTpPrice > 0 ? `M15 liquidity TP placed at ${pricePrefix}${fmtPx(effectiveTpPrice)} (min 1.85R).` : "Verified >= 1.85R path to M15 opposing liquidity.")
                    : (s9Fail ? s9Status : "Requires >= 1.85R space to M15 structural liquidity pool.")}
                </p>
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
