import { Link, useLocation } from "wouter";
import { useState } from "react";
import {
  Activity,
  BarChart3,
  LayoutDashboard,
  Settings,
  ListOrdered,
  TrendingUp,
  Play,
  LogOut,
  Menu,
  X,
  Database,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { useAccount } from "@/contexts/account-context";

interface LayoutProps {
  children: React.ReactNode;
}

export function Layout({ children }: LayoutProps) {
  const [location] = useLocation();
  const [isMobileMenuOpen, setIsMobileMenuOpen] = useState(false);
  const { selectedLogin, accounts, selectAccount } = useAccount();

  const quickAccounts = accounts.length > 0
    ? accounts.filter((a) => [530316, 649570, 117191147, 5060420966].includes(Number(a.login)) || a.is_bot_online)
    : [];
  const switcherAccounts = quickAccounts.length > 0 ? quickAccounts : accounts.slice(0, 5);

  const isTitanAccount = (acc: any) =>
    Number(acc.capital_usd || 0) >= 20000 || [649570, 5060420966].includes(Number(acc.login));

  const handleAccountSelect = (acc: any) => {
    const loginNum = Number(acc.login);
    const tierIsTitan = isTitanAccount(acc);
    const hasLiveSameTierPeer = accounts.some(
      (other) => Number(other.login) !== loginNum && other.is_bot_online && isTitanAccount(other) === tierIsTitan,
    );
    // If clicking an offline account (e.g. Demo) while its matching tier Real/Demo bot is LIVE, switch MT5 + view together.
    const shouldSwitchMt5 = !acc.is_bot_online && hasLiveSameTierPeer;
    void selectAccount(loginNum, shouldSwitchMt5);
  };

  const navItems = [
    { href: "/", label: "Dashboard", icon: LayoutDashboard },
    { href: "/markets", label: "Markets", icon: TrendingUp },
    { href: "/trades", label: "Trades", icon: ListOrdered },
    { href: "/signals", label: "Signals", icon: Activity },
    { href: "/metrics", label: "Metrics", icon: BarChart3 },
    { href: "/backtest", label: "Backtesting", icon: Play },
    { href: "/config", label: "Config", icon: Settings },
    { href: "/backup", label: "Backup", icon: Database },
  ];

  const handleLogout = () => {
    localStorage.removeItem("wasee_auth");
    window.location.reload();
  };

  return (
    <div className="flex flex-col lg:flex-row min-h-screen bg-background text-foreground dark overflow-x-hidden">
      
      {/* ── MOBILE HEADER (Visible only on screens < lg) ── */}
      <div className="lg:hidden flex items-center justify-between gap-2 px-4 py-3 bg-zinc-950 border-b border-zinc-900 shrink-0 sticky top-0 z-30">
        <div className="min-w-0">
          <h1 className="font-extrabold text-sm bg-gradient-to-r from-blue-400 to-indigo-500 bg-clip-text text-transparent tracking-tight">
            JANE STREET QUANT
          </h1>
          <div className="text-[8px] text-zinc-500 uppercase tracking-widest font-mono">Terminal Engine</div>
        </div>
        {switcherAccounts.length > 0 && (
          <div className="flex items-center gap-1 overflow-x-auto">
            {switcherAccounts.map((acc) => {
              const isSel = Number(acc.login) === Number(selectedLogin);
              const isTitan = Number(acc.capital_usd || 0) >= 20000 || Number(acc.login) === 649570 || Number(acc.login) === 5060420966;
              const isDemo = String(acc.account_type || "").toUpperCase() === "DEMO";
              return (
                <button
                  key={acc.login}
                  onClick={() => handleAccountSelect(acc)}
                  className={cn(
                    "px-2 py-1 rounded text-[10px] font-mono font-bold border whitespace-nowrap transition-all flex items-center gap-1",
                    isSel
                      ? isTitan
                        ? "bg-amber-500/20 text-amber-300 border-amber-500/60"
                        : "bg-emerald-500/20 text-emerald-300 border-emerald-500/60"
                      : "bg-zinc-900 text-zinc-400 border-zinc-800 hover:border-zinc-700"
                  )}
                >
                  <span className={cn("h-1.5 w-1.5 rounded-full", acc.is_bot_online ? "bg-emerald-400" : "bg-zinc-600")} />
                  {acc.account_label || `#${acc.login}`}
                  <span className={cn("text-[8px] px-1 rounded", isDemo ? "bg-blue-500/20 text-blue-300" : "bg-emerald-500/20 text-emerald-300")}>
                    {isDemo ? "DEMO" : "REAL"}
                  </span>
                </button>
              );
            })}
          </div>
        )}
        <button
          onClick={() => setIsMobileMenuOpen(true)}
          className="p-1 rounded bg-zinc-900 border border-zinc-800 text-zinc-400 hover:text-foreground shrink-0"
        >
          <Menu className="h-5 w-5" />
        </button>
      </div>

      {/* ── MOBILE SLIDE-OVER DRAWER (Visible when menu is open) ── */}
      {isMobileMenuOpen && (
        <>
          {/* Backdrop blur overlay */}
          <div
            onClick={() => setIsMobileMenuOpen(false)}
            className="fixed inset-0 bg-black/60 backdrop-blur-sm z-40 lg:hidden"
          />
          {/* Drawer panel */}
          <div className="fixed inset-y-0 left-0 w-64 bg-zinc-950 border-r border-zinc-800 z-50 flex flex-col animate-in slide-in-from-left duration-200">
            <div className="p-4 border-b border-zinc-900 flex items-center justify-between">
              <div>
                <h1 className="font-extrabold text-sm bg-gradient-to-r from-blue-400 to-indigo-500 bg-clip-text text-transparent tracking-tight">
                  JANE STREET QUANT
                </h1>
                <div className="text-[8px] text-zinc-500 uppercase tracking-widest font-mono mt-0.5">Terminal Menu</div>
              </div>
              <button
                onClick={() => setIsMobileMenuOpen(false)}
                className="p-1 rounded bg-zinc-900 border border-zinc-800 text-zinc-400 hover:text-foreground"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            
            <nav className="flex-1 p-3 space-y-1.5 overflow-y-auto">
              {navItems.map((item) => (
                <Link
                  key={item.href}
                  href={item.href}
                  onClick={() => setIsMobileMenuOpen(false)}
                  className={cn(
                    "flex items-center gap-3 px-3 py-2 text-sm font-medium transition-all duration-200 rounded-md border-l-2",
                    location === item.href
                      ? "bg-primary/10 text-primary border-l-primary shadow-[0_0_15px_rgba(59,130,246,0.1)] font-semibold"
                      : "text-zinc-400 border-l-transparent hover:text-foreground hover:bg-zinc-900/50"
                  )}
                >
                  <item.icon className="h-4 w-4" />
                  {item.label}
                </Link>
              ))}
            </nav>

            <div className="p-4 border-t border-zinc-900 bg-zinc-950/40">
              <button
                onClick={handleLogout}
                className="w-full flex items-center justify-center gap-2 px-4 py-2 text-xs font-bold font-mono tracking-wider uppercase border border-red-500/30 rounded bg-red-500/10 text-red-400 hover:bg-red-500/25 hover:text-red-300 shadow-[0_0_12px_rgba(239,68,68,0.1)] transition-all duration-300"
              >
                <LogOut className="h-3.5 w-3.5" />
                SIGN OUT TERMINAL
              </button>
            </div>
          </div>
        </>
      )}

      {/* ── DESKTOP SIDEBAR (Visible only on lg screens) ── */}
      <div className="hidden lg:flex w-64 border-r border-zinc-800 bg-gradient-to-b from-zinc-950 to-black shrink-0 flex-col">
        <div className="p-4 border-b border-zinc-900">
          <h1 className="font-extrabold text-lg bg-gradient-to-r from-blue-400 to-indigo-500 bg-clip-text text-transparent tracking-tight">
            JANE STREET QUANT
          </h1>
          <div className="text-[10px] text-zinc-500 uppercase tracking-widest font-mono mt-1">Terminal Engine</div>

          {switcherAccounts.length > 0 && (
            <div className="mt-3 space-y-1.5">
              <div className="text-[9px] text-zinc-500 uppercase tracking-wider font-mono">Active Account View</div>
              {switcherAccounts.map((acc) => {
                const isSel = Number(acc.login) === Number(selectedLogin);
                const cap = Number(acc.capital_usd || 10000);
                const isTitan = cap >= 20000 || Number(acc.login) === 649570 || Number(acc.login) === 5060420966;
                const isDemo = String(acc.account_type || "").toUpperCase() === "DEMO";
                return (
                  <button
                    key={acc.login}
                    onClick={() => handleAccountSelect(acc)}
                    title={acc.is_bot_online ? `View #${acc.login}` : `Switch MT5 & View to #${acc.login}`}
                    className={cn(
                      "w-full text-left px-2.5 py-2 rounded-md border transition-all font-mono",
                      isSel
                        ? isTitan
                          ? "bg-amber-500/15 border-amber-500/60 text-amber-200 shadow-[0_0_12px_rgba(245,158,11,0.12)]"
                          : "bg-emerald-500/15 border-emerald-500/60 text-emerald-200 shadow-[0_0_12px_rgba(16,185,129,0.12)]"
                        : "bg-zinc-900/50 border-zinc-800/80 text-zinc-400 hover:text-zinc-200 hover:border-zinc-700"
                    )}
                  >
                    <div className="flex items-center justify-between text-[11px] font-bold gap-1">
                      <span className="truncate">{isTitan ? "💎" : "🔷"} {acc.account_label || `MT5 #${acc.login}`}</span>
                      <div className="flex items-center gap-1 shrink-0">
                        <span className={cn("text-[8px] px-1 rounded", isDemo ? "bg-blue-500/20 text-blue-300" : "bg-emerald-500/20 text-emerald-300")}>
                          {isDemo ? "DEMO" : "REAL"}
                        </span>
                        <span className={cn("h-2 w-2 rounded-full shrink-0", acc.is_bot_online ? "bg-emerald-400 shadow-[0_0_6px_rgba(52,211,153,0.8)]" : "bg-zinc-600")} />
                      </div>
                    </div>
                    <div className="flex items-center justify-between text-[10px] text-zinc-400 mt-0.5">
                      <span>#{acc.login}</span>
                      <span className="text-zinc-300 font-semibold">${Number(acc.equity || cap).toLocaleString("en-US", { maximumFractionDigits: 0 })}</span>
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </div>
        <nav className="flex-1 p-3 space-y-1.5">
          {navItems.map((item) => (
            <Link
              key={item.href}
              href={item.href}
              className={cn(
                "flex items-center gap-3 px-3 py-2 text-sm font-medium transition-all duration-200 rounded-md border-l-2",
                location === item.href
                  ? "bg-primary/10 text-primary border-l-primary shadow-[0_0_15px_rgba(59,130,246,0.1)] font-semibold"
                  : "text-zinc-400 border-l-transparent hover:text-foreground hover:bg-zinc-900/50"
              )}
            >
              <item.icon className="h-4 w-4" />
              {item.label}
            </Link>
          ))}
        </nav>
        
        <div className="p-4 border-t border-zinc-900 bg-zinc-950/40">
          <button
            onClick={handleLogout}
            className="w-full flex items-center justify-center gap-2 px-4 py-2 text-xs font-bold font-mono tracking-wider uppercase border border-red-500/30 rounded bg-red-500/10 text-red-400 hover:bg-red-500/25 hover:text-red-300 shadow-[0_0_12px_rgba(239,68,68,0.1)] transition-all duration-300"
          >
            <LogOut className="h-3.5 w-3.5" />
            SIGN OUT TERMINAL
          </button>
        </div>
      </div>

      {/* ── MAIN CONTENT AREA ── */}
      <main className="flex-1 flex flex-col min-w-0 overflow-x-hidden bg-zinc-950">
        {children}
      </main>
    </div>
  );
}
