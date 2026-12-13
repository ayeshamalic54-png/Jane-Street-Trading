import { useGetSignals, getGetSignalsQueryKey, useGetConfig, useExecuteTrade } from "@workspace/api-client-react";
import { Card, CardContent } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Skeleton } from "@/components/ui/skeleton";
import { cn, formatPktDateTime } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { useToast } from "@/hooks/use-toast";
import { useAccount } from "@/contexts/account-context";

export default function Signals() {
  const executeTrade = useExecuteTrade();
  const { toast } = useToast();
  const { selectedLogin, activeAccount } = useAccount();
  const isReadOnly = localStorage.getItem("wasee_role") === "user";
  const { data: signals, isLoading: isSignalsLoading } = useGetSignals({ limit: 100 }, {
    query: {
      refetchInterval: 3000,
      queryKey: [...getGetSignalsQueryKey({ limit: 100 }), selectedLogin]
    }
  });

  const { data: config, isLoading: isConfigLoading } = useGetConfig({
    query: {
      queryKey: [...["config"], selectedLogin]
    }
  });

  const isLoading = isSignalsLoading || isConfigLoading;

  const getSymbolCategory = (sym: string): string => {
    const s = (sym ?? "").toUpperCase();
    if (["XAU", "XAG", "XPT", "XPD", "PLAT", "PALL", "GOLD", "SILVER"].some(x => s.includes(x))) return "metals";
    if (["US500", "US30", "NAS100", "USTEC", "GER40", "GER30", "DAX", "DE40", "DE30", "UK100", "SPX", "DJI", "NDX"].some(x => s.includes(x))) return "indices";
    if (["AAPL", "MSFT", "GOOGL", "TSLA", "NVDA", "AMD", "META", "AMZN"].some(x => s.includes(x))) return "stocks";
    if (s.endsWith("USDT") || ["BTC", "ETH", "SOL", "BNB"].some(x => s.includes(x))) return "crypto";
    return "forex";
  };

  const resolveSignalLots = (sig: any, tradesList: any[] = []): number => {
    if (tradesList.length > 0 && tradesList[0].lots != null) return Number(tradesList[0].lots);
    if (sig.signalLots != null && Number(sig.signalLots) > 0) return Number(sig.signalLots);
    if (sig.totalLots != null && Number(sig.totalLots) > 0) return Number(sig.totalLots);
    const cat = getSymbolCategory(sig.symbolA);
    const scale = (Number(activeAccount?.capital_usd || (selectedLogin === 649570 ? 25000 : 10000)) || 10000) / 10000;
    if (cat === "metals") return Number((0.07 * scale).toFixed(2));
    if (cat === "indices") return Number((0.60 * scale).toFixed(2));
    if (cat === "stocks") return 0.10;
    if (cat === "crypto") return 0.01;
    return Number((0.51 * scale).toFixed(2));
  };

  const handleExecuteSignal = (sig: any) => {
    const isBuy = sig.action === "BUY_SPREAD" || sig.action === "BUY";
    const dirA = isBuy ? "BUY" : "SELL";
    const execLots = resolveSignalLots(sig, sig.trades ?? []);

    const slPips = config?.slPips ?? 10;
    const tpPips = config?.tpPips ?? 20;

    executeTrade.mutate(
      { data: { symbol: sig.symbolA, direction: dirA, lots: execLots, slPips, tpPips } },
      {
        onSuccess: () => {
          toast({
            title: "🚀 Pure SMC Trade Executed",
            description: `Queued: ${dirA} ${sig.symbolA} (${execLots.toFixed(2)} lots) successfully!`,
          });
        },
        onError: () => {
          toast({ title: `Failed to queue ${dirA} ${sig.symbolA}`, variant: "destructive" });
        }
      }
    );
  };

  const getPipSize = (sym: string): number => {
    const s = sym.toUpperCase();
    if (s.includes("JPY")) return 0.01;
    if (["XAU", "XPT", "XPD", "PLAT", "PALL"].some(x => s.includes(x))) return 1.0;
    if (s.includes("XAG")) return 0.1;
    if (s.includes("BTC")) return 1.0;
    if (s.includes("ETH")) return 0.1;
    if (s.includes("SOL") || s.includes("BNB") || s.includes("AVAX")) return 0.01;
    if (s.includes("XRP") || s.includes("ADA") || s.includes("DOGE") || s.includes("MATIC")) return 0.0001;
    if (["US500", "US30", "NAS100", "GER40", "GER30", "DAX", "DE40", "DE30", "UK100", "SPX", "DJI", "NDX"].some(x => s.includes(x))) return 1.0;
    if (["AAPL", "MSFT", "GOOGL", "TSLA", "NVDA", "AMD", "META", "AMZN"].some(x => s.includes(x))) return 0.1;
    return 0.0001;
  };

  const getActionBadge = (action: string) => {
    switch(action) {
      case "BUY_SPREAD":
        return <Badge variant="outline" className="bg-green-500/10 text-green-500 border-green-500/30 rounded-sm font-mono text-[10px]">BUY_SPREAD</Badge>;
      case "SELL_SPREAD":
        return <Badge variant="outline" className="bg-red-500/10 text-red-500 border-red-500/30 rounded-sm font-mono text-[10px]">SELL_SPREAD</Badge>;
      default:
        return <Badge variant="outline" className="bg-gray-500/10 text-gray-400 border-gray-500/30 rounded-sm font-mono text-[10px]">NONE</Badge>;
    }
  };

  const getSignalDetails = (sig: any) => {
    const entry = Number(sig.priceA);
    const entryB = Number(sig.priceB);
    
    const s = (sig.symbolA ?? "").toUpperCase();
    const catA = getSymbolCategory(s);
    const isMetals = catA === "metals";
    const isIndices = catA === "indices";
    const isCrypto = catA === "crypto";
    const isJpy = s.includes("JPY");
    
    const slDist = isMetals ? 7.50 : isIndices ? 45.0 : isCrypto ? entry * 0.015 : isJpy ? 0.20 : 0.00194;
    const tpDist = slDist * 2.0; // Dynamic Opposing Liquidity Target
    const pricePrecision = (isCrypto || isIndices || isMetals) ? 2 : (getPipSize(sig.symbolA) <= 0.0001 ? 5 : getPipSize(sig.symbolA) <= 0.01 ? 3 : 2);

    const sB = (sig.symbolB ?? "").toUpperCase();
    const isCryptoB = getSymbolCategory(sB) === "crypto";
    const slDistB = isCryptoB ? entryB * 0.015 : 0.00194;
    const pricePrecisionB = isCryptoB ? 2 : (getPipSize(sig.symbolB) <= 0.0001 ? 5 : getPipSize(sig.symbolB) <= 0.01 ? 3 : 2);

    const isBuy = sig.action === "BUY_SPREAD" || sig.action === "BUY";
    const slB = isBuy ? (entryB + slDistB) : (entryB - slDistB);

    // Prioritize actual live MT5 / database recorded Entry, SL, TP1 & TP2
    const executedTrade = (sig.trades && sig.trades.length > 0) ? (sig.trades.find((t: any) => t.sl != null) || sig.trades[0]) : null;
    const realSl = (executedTrade?.sl != null ? Number(executedTrade.sl) : null) ?? (sig.sl != null ? Number(sig.sl) : null);
    const realTp1 = sig.tp1 != null && Number(sig.tp1) > 0 ? Number(sig.tp1) : null;
    const realTp = (executedTrade?.tp != null ? Number(executedTrade.tp) : null) ?? (sig.tp != null ? Number(sig.tp) : null);
    const realEntry = executedTrade?.entryPrice != null ? Number(executedTrade.entryPrice) : (executedTrade?.entry != null ? Number(executedTrade.entry) : ((sig as any).entryPrice != null ? Number((sig as any).entryPrice) : entry));

    if (realSl != null && realTp != null && realSl > 0 && realTp > 0) {
      const hasDualTp = realTp1 != null && Math.abs(realTp - realTp1) > 1e-6;
      return {
        entry: realEntry.toFixed(pricePrecision),
        sl: realSl.toFixed(pricePrecision),
        tp1: hasDualTp ? realTp1.toFixed(pricePrecision) : null,
        tp2: realTp.toFixed(pricePrecision),
        tp3: realTp.toFixed(pricePrecision),
        hasDualTp,
        pricePrecision,
        entryB: entryB.toFixed(pricePrecisionB),
        slB: slB.toFixed(pricePrecisionB),
      };
    }

    if (isBuy) {
      return {
        entry: realEntry.toFixed(pricePrecision),
        sl: (realEntry - slDist).toFixed(pricePrecision),
        tp1: null as string | null,
        tp2: (realEntry + tpDist).toFixed(pricePrecision),
        tp3: (realEntry + tpDist).toFixed(pricePrecision),
        hasDualTp: false,
        pricePrecision,
        entryB: entryB.toFixed(pricePrecisionB),
        slB: slB.toFixed(pricePrecisionB),
      };
    } else if (sig.action === "SELL_SPREAD" || sig.action === "SELL") {
      return {
        entry: realEntry.toFixed(pricePrecision),
        sl: (realEntry + slDist).toFixed(pricePrecision),
        tp1: null as string | null,
        tp2: (realEntry - tpDist).toFixed(pricePrecision),
        tp3: (realEntry - tpDist).toFixed(pricePrecision),
        hasDualTp: false,
        pricePrecision,
        entryB: entryB.toFixed(pricePrecisionB),
        slB: slB.toFixed(pricePrecisionB),
      };
    }
    return { entry: "—", sl: "—", tp1: null as string | null, tp2: "—", tp3: "—", hasDualTp: false, pricePrecision, entryB: "—", slB: "—" };
  };

  const getSignalOutcomeMeta = (tradesList: any[] = [], sig?: any, details?: any) => {
    const precision = details?.pricePrecision ?? 2;
    const entryNum = Number(sig?.priceA ?? details?.entry ?? 0);
    const tp2Num = sig?.tp != null ? Number(sig.tp) : null;
    const closeNum = sig?.closePrice != null ? Number(sig.closePrice) : null;
    const closeStr = closeNum != null ? closeNum.toFixed(precision) : null;
    const tp1ProfitNum = sig?.tp1Profit != null ? Number(sig.tp1Profit) : null;
    const tp2Dist = entryNum > 0 && tp2Num != null ? Math.abs(tp2Num - entryNum) : 0;
    const isBeExitAfterTp1 =
      String(sig?.signalStatus ?? "").toUpperCase() === "TP_HIT" &&
      (String(sig?.exitReason ?? "").toLowerCase().includes("be exit") ||
        (closeNum != null && tp2Num != null && tp2Dist > 0 && Math.abs(closeNum - entryNum) < tp2Dist * 0.25 && Math.abs(closeNum - tp2Num) > tp2Dist * 0.5));
    const isTp1Booked = Boolean(sig?.tp1Hit) || isBeExitAfterTp1 || (String(sig?.signalStatus ?? "").toUpperCase() === "TP_HIT" && Boolean(details?.hasDualTp));

    if (!tradesList || tradesList.length === 0) {
      const sSt = String(sig?.signalStatus ?? "").toUpperCase();
      if (sSt === "TP_HIT") {
        if (isBeExitAfterTp1) {
          return {
            isTp1Booked: true,
            isTp2Hit: false,
            badge: <Badge variant="outline" className="bg-emerald-500/15 text-emerald-300 border-emerald-500/40 rounded-sm font-mono text-[9px] px-1.5 py-0 h-4">TP1 + BE 🎯</Badge>,
            subText: closeStr ? `50% TP1 ✓ · BE ${closeStr}` : "50% TP1 ✓ + BE Exit",
          };
        }
        return {
          isTp1Booked,
          isTp2Hit: true,
          badge: <Badge variant="outline" className="bg-green-500/15 text-green-400 border-green-500/30 rounded-sm font-mono text-[9px] px-1.5 py-0 h-4">{details?.hasDualTp ? "TP2 HIT 🎯" : "HIT 🎯"}</Badge>,
          subText: closeStr ? `Closed @ ${closeStr}` : null,
        };
      }
      if (sSt === "BE_HIT") {
        return {
          isTp1Booked: false,
          isTp2Hit: false,
          badge: <Badge variant="outline" className="bg-emerald-500/15 text-emerald-400 border-emerald-500/30 rounded-sm font-mono text-[9px] px-1.5 py-0 h-4">BE 🛡️</Badge>,
          subText: closeStr ? `BE SL @ ${closeStr}` : null,
        };
      }
      if (sSt === "SL_HIT") {
        return {
          isTp1Booked: false,
          isTp2Hit: false,
          badge: <Badge variant="outline" className="bg-red-500/15 text-red-400 border-red-500/30 rounded-sm font-mono text-[9px] px-1.5 py-0 h-4">SL ⛔</Badge>,
          subText: closeStr ? `SL @ ${closeStr}` : null,
        };
      }
      if (sSt === "OPEN") {
        if (sig?.tp1Hit) {
          return {
            isTp1Booked: true,
            isTp2Hit: false,
            badge: <Badge variant="outline" className="bg-cyan-500/15 text-cyan-300 border-cyan-500/40 rounded-sm font-mono text-[9px] px-1.5 py-0 h-4">TP1 ✓ · BE RUN</Badge>,
            subText: tp1ProfitNum != null ? `50% +$${tp1ProfitNum.toFixed(2)} · -> TP2` : "50% Booked · -> TP2",
          };
        }
        return {
          isTp1Booked: false,
          isTp2Hit: false,
          badge: <Badge variant="outline" className="bg-blue-500/10 text-blue-400 border-blue-500/25 rounded-sm font-mono text-[9px] px-1.5 py-0 h-4">SIGNAL OPEN</Badge>,
          subText: null,
        };
      }
      return {
        isTp1Booked: false,
        isTp2Hit: false,
        badge: <Badge variant="outline" className="bg-amber-500/10 text-amber-400 border-amber-500/20 rounded-sm font-mono text-[9px] px-1.5 py-0 h-4">SIGNAL ONLY</Badge>,
        subText: null,
      };
    }
    const trade = tradesList[0];
    if (trade.status === "OPEN") {
      return {
        isTp1Booked: Boolean(sig?.tp1Hit),
        isTp2Hit: false,
        badge: <Badge variant="outline" className="bg-blue-500/10 text-blue-400 border-blue-500/20 rounded-sm font-mono text-[9px] px-1.5 py-0 h-4">OPEN</Badge>,
        subText: null,
      };
    }
    const profit = Number(trade.profit ?? 0);
    if (profit > 0) {
      return {
        isTp1Booked: true,
        isTp2Hit: true,
        badge: <Badge variant="outline" className="bg-green-500/10 text-green-400 border-green-500/20 rounded-sm font-mono text-[9px] px-1.5 py-0 h-4">HIT 🎯</Badge>,
        subText: null,
      };
    }
    return {
      isTp1Booked: false,
      isTp2Hit: false,
      badge: <Badge variant="outline" className="bg-red-500/15 text-red-400 border-red-500/20 rounded-sm font-mono text-[9px] px-1.5 py-0 h-4">SL ⛔</Badge>,
      subText: null,
    };
  };

  const getHedgePill = (tradesList: any[] = []) => {
    const trade = tradesList.find((t: any) => t.comment && t.comment.includes("HEDGE"));
    if (!trade) return null;
    if (trade.status === "OPEN") {
      return <Badge variant="outline" className="bg-blue-500/10 text-blue-400 border-blue-500/20 rounded-sm font-mono text-[9px] px-1 py-0 h-4">H_OPEN</Badge>;
    }
    const profit = Number(trade.profit ?? 0);
    return (
      <Badge variant="outline" className={cn(
        "rounded-sm font-mono text-[9px] px-1 py-0 h-4",
        profit >= 0 ? "bg-green-500/10 text-green-400 border-green-500/20" : "bg-red-500/15 text-red-400 border-red-500/20"
      )}>
        H_CLSD
      </Badge>
    );
  };

  const handleCopySignal = (sig: any) => {
    const isBuy = sig.action === "BUY_SPREAD" || sig.action === "BUY";
    const details = getSignalDetails(sig);
    const timeStr = formatPktDateTime(sig.timestamp);
    const tradesList = sig.trades ?? [];
    const lotStr = resolveSignalLots(sig, tradesList).toFixed(2);
    const category = getSymbolCategory(sig.symbolA);
    const isMetals = category === "metals";
    const isIndices = category === "indices";
    const isM1Mode = String(sig.executionMode ?? "").toUpperCase() === "M1_LTF";
    const condTitle = isM1Mode ? "6-CONDITION M1 LTF ENGINE" : "7-CONDITION M5 SMC ENGINE";
    const stratLabel = isM1Mode ? "6-Condition M1 LTF Pure SMC Structure" : "7-Condition M5 Pure SMC Structure";
    const bufNote = isMetals ? "Sweep High/Low + $0.75 Buffer" : isIndices ? "Sweep High/Low + Structural Index Buffer" : "Sweep High/Low + Structural Pip Buffer";
    const actStr = isBuy ? "MARKET BUY 🟢" : "MARKET SELL 🔴";
    const sigSt = String(sig.signalStatus ?? "").toUpperCase();
    const isClosedSim = sigSt === "TP_HIT" || sigSt === "SL_HIT" || sigSt === "BE_HIT";
    const isClosedReal = tradesList.length > 0 && tradesList[0].status === "CLOSED";
    const statusHeader = (isClosedReal || isClosedSim)
      ? `🏁 *[ POSITION CLOSED ]* 🏁`
      : tradesList.length > 0
      ? `🚀 *[ NEW OPEN POSITION ]* 🚀`
      : sig.tp1Hit
      ? `🎯 *[ TP1 HIT — RUNNER BE PROTECTED ]* 🎯`
      : `📢 *[ NEW PURE SMC TRADING SIGNAL ]* 📢`;
    const pnlVal = isClosedReal ? Number(tradesList[0].profit ?? 0) : (isClosedSim && sig.simulatedProfit != null ? Number(sig.simulatedProfit) : null);
    const tpLinesCopy = details.hasDualTp && details.tp1
      ? `🎯 *TP1 (50% Partial):* \`${details.tp1}\`${sig.tp1Hit ? " ✅" : ""}\n🚀 *TP2 (50% Final Target):* \`${details.tp2}\`\n`
      : `🎯 *TAKE PROFIT (TP):* \`${details.tp2}\` *(Opposing Liquidity Target)*\n`;
    const exitNote = sig.exitReason ? ` · ${sig.exitReason}` : "";
    const closeExtra = pnlVal != null
      ? `\n🏁 *RESULT:* \`${pnlVal >= 0 ? "+" : ""}$${pnlVal.toFixed(2)} USD\`${sig.closePrice != null ? ` (Exit: \`${Number(sig.closePrice).toFixed(isMetals || isIndices ? 2 : 5)}\`${exitNote})` : ""}`
      : (sig.tp1Hit && sig.tp1Profit != null ? `\n🎯 *TP1 BOOKED (50%):* \`+$${Number(sig.tp1Profit).toFixed(2)} USD\` *(Remaining 50% BE Protected -> TP2)*` : "");

    const acctTag = sig.accountLabel || activeAccount?.account_label || (selectedLogin === 649570 ? "BG-25K TITAN" : "BG-10K CORE");
    const text = `📢 *[ ${acctTag} | #${sig.mt5Login || selectedLogin} ]* 📢\n` +
      `📢 *PURE SMC / ICT ${condTitle}* 📢\n` +
      `${statusHeader}\n\n` +
      `${isBuy ? "🟢" : "🔴"} *ACTION:* \`${actStr}\` (${sig.symbolA})\n` +
      `⏱ *TIME:* \`${timeStr}\`\n` +
      `📊 *STRATEGY:* \`${stratLabel}\`\n\n` +
      `📥 *ENTRY PRICE:* \`${details.entry}\`\n` +
      `⛔ *STOP LOSS (SL):* \`${details.sl}\` *(${bufNote})*\n` +
      `${tpLinesCopy}` +
      `📦 *LOT SIZE:* \`${lotStr} Lots\`` +
      closeExtra;

    navigator.clipboard.writeText(text).then(() => {
      toast({
        title: "📋 Copied to Clipboard!",
        description: "Signal text formatted for Pure SMC Discord/WhatsApp notification copied successfully.",
      });
    }).catch(() => {
      toast({
        title: "❌ Failed to Copy",
        description: "Could not copy signal to clipboard.",
        variant: "destructive"
      });
    });
  };

  return (
    <div className="flex flex-col h-full overflow-auto bg-background p-3 sm:p-6 space-y-4 sm:space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-xl sm:text-2xl font-bold tracking-tight text-foreground">Pure SMC / ICT Signal Log</h2>
          <p className="text-xs sm:text-sm text-muted-foreground">6-Condition M1 LTF (Indices) &amp; 7-Condition M5 SMC Signal &amp; Execution Log</p>
        </div>
        <Badge
          variant="outline"
          className={cn(
            "font-mono text-xs px-3 py-1.5 font-bold",
            (Number(activeAccount?.capital_usd || 0) >= 20000 || selectedLogin === 649570)
              ? "bg-amber-500/15 text-amber-300 border-amber-500/50"
              : "bg-emerald-500/15 text-emerald-300 border-emerald-500/50"
          )}
        >
          {(Number(activeAccount?.capital_usd || 0) >= 20000 || selectedLogin === 649570) ? "💎" : "🔷"}{" "}
          {activeAccount?.account_label || (selectedLogin === 649570 ? "BG-25K TITAN" : "BG-10K CORE")} (#{selectedLogin})
        </Badge>
      </div>

      <Card className="bg-card border-border">
        <CardContent className="p-0">
          {isLoading ? (
            <div className="p-6 space-y-4">
              <Skeleton className="h-8 w-full" />
              <Skeleton className="h-8 w-full" />
              <Skeleton className="h-8 w-full" />
            </div>
          ) : !signals || signals.length === 0 ? (
            <div className="text-sm text-muted-foreground py-12 text-center">No signals recorded</div>
          ) : (
            <Table>
              <TableHeader className="bg-muted/50">
                <TableRow className="border-border hover:bg-transparent">
                  <TableHead className="font-mono text-xs">TIME</TableHead>
                  <TableHead className="font-mono text-xs">ACTION</TableHead>
                  <TableHead className="font-mono text-xs">ASSET</TableHead>
                  <TableHead className="font-mono text-xs text-right font-medium">ENTRY</TableHead>
                  <TableHead className="font-mono text-xs text-right text-red-400 font-medium">SL</TableHead>
                  <TableHead className="font-mono text-xs text-right text-green-400 font-medium">TP1 / TP2</TableHead>
                  <TableHead className="font-mono text-xs text-center">STATUS</TableHead>
                  <TableHead className="font-mono text-xs text-right">LOTS</TableHead>
                  <TableHead className="font-mono text-xs text-right">P&L</TableHead>
                  <TableHead className="font-mono text-xs text-right">SMC BIAS / STEPS</TableHead>
                  <TableHead className="font-mono text-xs text-center">ACTION</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {(() => {
                  const claimedTickets = new Set<number>();
                  const normalizedSignals = signals.map((rawSig: any) => {
                    const rawTrades = [...(rawSig.trades ?? [])].sort((a: any, b: any) => Number(b.ticket || 0) - Number(a.ticket || 0));
                    const matchedTrade = rawTrades.find((t: any) => !claimedTickets.has(Number(t.ticket)));
                    if (matchedTrade) {
                      claimedTickets.add(Number(matchedTrade.ticket));
                      const singleTrades = [matchedTrade];
                      const singleProfit = matchedTrade.profit != null ? Number(matchedTrade.profit) : rawSig.totalProfit;
                      return {
                        ...rawSig,
                        priceA: matchedTrade.entryPrice != null ? Number(matchedTrade.entryPrice) : rawSig.priceA,
                        sl: matchedTrade.sl != null ? Number(matchedTrade.sl) : rawSig.sl,
                        tp: matchedTrade.tp != null ? Number(matchedTrade.tp) : rawSig.tp,
                        trades: singleTrades,
                        totalProfit: singleProfit,
                      };
                    }
                    if (rawTrades.length > 0) {
                      return { ...rawSig, trades: [], totalProfit: null };
                    }
                    return rawSig;
                  });
                  return normalizedSignals.map((sig: any) => {
                  const details = getSignalDetails(sig);
                  const tradesList = sig.trades ?? [];
                  const outcome = getSignalOutcomeMeta(tradesList, sig, details);
                  const totalProfitVal = tradesList.length > 0 ? sig.totalProfit : (sig.simulatedProfit != null ? Number(sig.simulatedProfit) : null);
                  const isOpenTp1Booked = totalProfitVal == null && String(sig.signalStatus ?? "").toUpperCase() === "OPEN" && Boolean(sig.tp1Hit) && sig.tp1Profit != null;
                  const displayLots = resolveSignalLots(sig, tradesList).toFixed(2);
                  const isM1Row = String(sig.executionMode ?? "").toUpperCase() === "M1_LTF";
                  return (
                    <TableRow key={sig.id} className="border-border hover:bg-muted/30">
                      <TableCell className="font-mono text-xs text-muted-foreground">
                        {formatPktDateTime(sig.timestamp)}
                      </TableCell>
                      <TableCell>{getActionBadge(sig.action)}</TableCell>
                      <TableCell className="font-mono text-sm">
                        <div className="flex flex-col">
                          <span className="font-bold">{sig.symbolA}</span>
                        </div>
                      </TableCell>
                      <TableCell className="font-mono text-right text-sm">{details.entry}</TableCell>
                      <TableCell className="font-mono text-right text-sm text-red-400">{details.sl}</TableCell>
                      <TableCell className="font-mono text-right text-sm">
                        {details.hasDualTp && details.tp1 ? (
                          <div className="flex flex-col items-end leading-tight gap-0.5">
                            <span className={cn("text-[11px]", outcome.isTp1Booked ? "text-emerald-300 font-bold" : "text-green-400/90")}>
                              TP1: {details.tp1}{outcome.isTp1Booked ? " ✓" : ""}
                            </span>
                            <span className={cn("text-xs", outcome.isTp2Hit ? "text-green-400 font-bold" : "text-muted-foreground")}>
                              TP2: {details.tp2}{outcome.isTp2Hit ? " ✓" : ""}
                            </span>
                          </div>
                        ) : (
                          <span className="text-green-400">{details.tp2}</span>
                        )}
                      </TableCell>
                      <TableCell className="text-center">
                        <div className="flex flex-col items-center justify-center gap-0.5">
                          {outcome.badge}
                          {outcome.subText && (
                            <span className="font-mono text-[9px] text-muted-foreground whitespace-nowrap">
                              {outcome.subText}
                            </span>
                          )}
                        </div>
                      </TableCell>
                      <TableCell className="font-mono text-right text-sm font-semibold text-foreground">
                        {displayLots}
                      </TableCell>
                      <TableCell className={cn(
                        "font-mono text-right text-sm font-semibold",
                        totalProfitVal != null
                          ? (totalProfitVal >= 0 ? "text-green-500" : "text-red-500")
                          : isOpenTp1Booked
                          ? "text-cyan-400"
                          : "text-muted-foreground"
                      )}>
                        {totalProfitVal != null ? (
                          (totalProfitVal >= 0 ? "+" : "") + totalProfitVal.toFixed(2)
                        ) : isOpenTp1Booked ? (
                          <div className="flex flex-col items-end leading-tight">
                            <span>+{Number(sig.tp1Profit).toFixed(2)}</span>
                            <span className="text-[9px] font-normal text-cyan-300/80">50% TP1</span>
                          </div>
                        ) : (
                          "—"
                        )}
                      </TableCell>
                      <TableCell className="font-mono text-right">
                        <Badge variant="outline" className={cn(
                          "font-mono text-[10px]",
                          isM1Row ? "bg-indigo-500/15 text-indigo-300 border-indigo-500/30" : "bg-emerald-500/10 text-emerald-400 border-emerald-500/20"
                        )}>
                          {isM1Row ? "M1 LTF 6-Cond ⚡" : "M5 SMC 7-Cond 🟢"}
                        </Badge>
                      </TableCell>
                      <TableCell className="text-center">
                        <div className="flex items-center justify-center gap-1.5">
                          <Button
                            onClick={(e) => {
                              e.stopPropagation();
                              handleExecuteSignal(sig);
                            }}
                            size="sm"
                            className="bg-emerald-600 hover:bg-emerald-500 text-white font-mono text-[10px] font-bold h-7 px-2"
                            disabled={executeTrade.isPending || isReadOnly}
                          >
                            ⚡ EXECUTE
                          </Button>
                          <Button
                            onClick={(e) => {
                              e.stopPropagation();
                              handleCopySignal(sig);
                            }}
                            size="sm"
                            className="bg-zinc-800 hover:bg-zinc-700 text-zinc-300 border border-zinc-700 font-mono text-[10px] font-bold h-7 px-2"
                          >
                            📋 COPY
                          </Button>
                        </div>
                      </TableCell>
                    </TableRow>
                  );
                });
                })()}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
