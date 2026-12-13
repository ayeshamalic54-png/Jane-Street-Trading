import { Router } from "express";
import { db } from "@workspace/db";
import { signalsTable, tradesTable } from "@workspace/db";
import { desc, eq } from "drizzle-orm";
import { GetSignalsQueryParams } from "@workspace/api-zod";
import { extractRequestLogin, getAccountBrandingMeta, resolveScopedBotState } from "../lib/accountScope";
import { ensureSignalTrackingColumns } from "../lib/signalTracking";

const router = Router();

router.get("/signals", async (req, res) => {
  try {
    await ensureSignalTrackingColumns();
    const parsed = GetSignalsQueryParams.safeParse(req.query);
    const limit = parsed.success ? (parsed.data.limit ?? 30) : 30;
    const { botState, effectiveLogin } = await resolveScopedBotState(extractRequestLogin(req));
    const brandMeta = await getAccountBrandingMeta(effectiveLogin, botState);

    const rows = await db
      .select()
      .from(signalsTable)
      .where(eq(signalsTable.mt5Login, effectiveLogin))
      .orderBy(desc(signalsTable.timestamp))
      .limit(limit);

    const trades = await db
      .select()
      .from(tradesTable)
      .where(eq(tradesTable.mt5Login, effectiveLogin));

    res.json(
      rows.map((s) => {
        const symBaseA = (s.symbolA ?? "").toUpperCase().split('.')[0];
        const tradesForSignal = trades.filter((t) => {
          if (t.signalId != null) return Number(t.signalId) === Number(s.id);
          const tSymBase = (t.symbol ?? "").toUpperCase().split(".")[0];
          if (tSymBase === symBaseA && t.entryTime && s.timestamp) {
            const sigTime = new Date(s.timestamp).getTime();
            const tradeTime = new Date(t.entryTime).getTime();
            if (Math.abs(sigTime - tradeTime) <= 45000) return true;
          }
          return false;
        });
        const totalLots = tradesForSignal.reduce((sum, t) => sum + Number(t.lots), 0);
        const hasProfitVal = tradesForSignal.some(t => t.profit != null);
        const totalProfit = hasProfitVal 
          ? tradesForSignal.reduce((sum, t) => sum + Number(t.profit ?? 0), 0)
          : null;

        const symA = (s.symbolA ?? "").toUpperCase();
        const acctScale = brandMeta.scale;
        let defaultCatLots = Number((0.51 * acctScale).toFixed(2)); // proportional forex fallback
        if (["XAU", "XAG", "XPT", "XPD", "GOLD", "SILVER"].some(x => symA.includes(x))) {
          defaultCatLots = Number((0.07 * acctScale).toFixed(2)); // proportional Metals
        } else if (["US500", "US30", "NAS100", "GER40", "GER30", "DAX", "DE40", "DE30", "UK100", "USTEC"].some(x => symA.includes(x))) {
          defaultCatLots = Number((0.60 * acctScale).toFixed(2)); // proportional Indices
        } else if (["AAPL", "MSFT", "GOOGL", "TSLA", "NVDA", "AMD", "META", "AMZN"].some(x => symA.includes(x))) {
          defaultCatLots = 0.10;
        } else if (symA.includes("BTC") || symA.includes("ETH") || symA.includes("SOL") || symA.includes("USDT")) {
          defaultCatLots = 0.01;
        }

        const executedTrade = tradesForSignal.find(t => t.sl != null) || tradesForSignal[0];
        const actualSl = (executedTrade?.sl != null ? Number(executedTrade.sl) : null) ?? (s.sl != null ? Number(s.sl) : null);
        const actualTp1 = (s as any).tp1 != null ? Number((s as any).tp1) : null;
        const actualTp = (executedTrade?.tp != null ? Number(executedTrade.tp) : null) ?? (s.tp != null ? Number(s.tp) : null);
        const actualEntry = (executedTrade?.entryPrice != null ? Number(executedTrade.entryPrice) : null) ?? (s.entryPrice != null ? Number(s.entryPrice) : Number(s.priceA));
        const recordedSigLots = s.signalLots != null ? Number(s.signalLots) : null;
        const simProfit = s.simulatedProfit != null ? Number(s.simulatedProfit) : null;
        const tp1Profit = (s as any).tp1Profit != null ? Number((s as any).tp1Profit) : null;
        const tp1Hit = Boolean((s as any).tp1Hit ?? false);
        const effectiveTotalProfit = totalProfit !== null ? totalProfit : simProfit;

        return {
          id: s.id,
          mt5Login: Number(s.mt5Login ?? effectiveLogin),
          accountLabel: s.accountLabel ?? brandMeta.accountLabel,
          timestamp: s.timestamp?.toISOString() ?? new Date().toISOString(),
          symbolA: s.symbolA,
          symbolB: s.symbolB,
          priceA: actualEntry,
          priceB: Number(s.priceB),
          beta: Number(s.beta),
          alpha: Number(s.alpha),
          zScore: Number(s.zScore),
          obi: Number(s.obi),
          action: s.action,
          totalLots: totalLots > 0 ? totalLots : (recordedSigLots != null && recordedSigLots > 0 ? recordedSigLots : defaultCatLots),
          totalProfit: effectiveTotalProfit,
          sl: actualSl,
          tp1: actualTp1,
          tp: actualTp,
          signalLots: recordedSigLots,
          executionMode: s.executionMode ?? null,
          signalStatus: s.signalStatus ?? null,
          tp1Hit,
          tp1Profit,
          tp1HitAt: (s as any).tp1HitAt ? new Date((s as any).tp1HitAt).toISOString() : null,
          exitReason: (s as any).exitReason ?? null,
          closePrice: s.closePrice != null ? Number(s.closePrice) : null,
          simulatedProfit: simProfit,
          closedAt: s.closedAt ? s.closedAt.toISOString() : null,
          trades: tradesForSignal.map((t) => ({
            ticket: Number(t.ticket),
            symbol: t.symbol,
            lots: Number(t.lots),
            status: t.status,
            profit: t.profit != null ? Number(t.profit) : null,
            comment: t.comment,
            entryPrice: t.entryPrice != null ? Number(t.entryPrice) : null,
            sl: t.sl != null ? Number(t.sl) : null,
            tp: t.tp != null ? Number(t.tp) : null,
          })),
        };
      })
    );
  } catch (err) {
    req.log.error({ err }, "Failed to get signals");
    res.status(500).json({ error: "Failed to get signals" });
  }
});

export default router;
