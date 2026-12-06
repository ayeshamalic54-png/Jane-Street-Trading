import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { getSelectedMt5Login, setSelectedMt5Login } from "@workspace/api-client-react";

export interface ManagedAccount {
  id?: number;
  login: number;
  server: string;
  account_name?: string;
  account_label?: string;
  account_type?: string;
  is_active?: boolean;
  is_bot_online?: boolean;
  auto_execute?: boolean;
  system_status?: string;
  balance?: number;
  equity?: number;
  capital_usd?: number;
  has_password?: boolean;
  currency?: string;
  company?: string;
  updated_at?: string;
}

interface AccountContextValue {
  selectedLogin: number;
  accounts: ManagedAccount[];
  activeAccount: ManagedAccount | null;
  isLoadingAccounts: boolean;
  selectAccount: (login: number, switchTerminal?: boolean) => Promise<void>;
  refreshAccounts: () => Promise<void>;
}

const DEFAULT_PRIMARY_LOGIN = 530316;

const AccountContext = createContext<AccountContextValue>({
  selectedLogin: DEFAULT_PRIMARY_LOGIN,
  accounts: [],
  activeAccount: null,
  isLoadingAccounts: false,
  selectAccount: async () => {},
  refreshAccounts: async () => {},
});

export function withAccountLogin(url: string, login?: number | null): string {
  const target = login && login > 0 ? login : (getSelectedMt5Login() ?? DEFAULT_PRIMARY_LOGIN);
  if (!target || /[?&]login=/.test(url)) return url;
  const sep = url.includes("?") ? "&" : "?";
  return `${url}${sep}login=${encodeURIComponent(String(target))}`;
}

export function AccountProvider({ children }: { children: React.ReactNode }) {
  const queryClient = useQueryClient();
  const [selectedLogin, setSelectedLoginState] = useState<number>(() => {
    return getSelectedMt5Login() ?? DEFAULT_PRIMARY_LOGIN;
  });
  const [accounts, setAccounts] = useState<ManagedAccount[]>([]);
  const [isLoadingAccounts, setIsLoadingAccounts] = useState(false);

  const refreshAccounts = useCallback(async () => {
    try {
      setIsLoadingAccounts(true);
      const res = await fetch("/api/mt5/accounts");
      if (res.ok) {
        const json = await res.json();
        const list: ManagedAccount[] = Array.isArray(json?.accounts) ? json.accounts : [];
        setAccounts(list);
        const curSaved = getSelectedMt5Login();
        if (!curSaved && list.length > 0) {
          const preferred = list.find((a) => Number(a.login) === DEFAULT_PRIMARY_LOGIN) ?? list[0]!;
          const pLogin = Number(preferred.login);
          setSelectedMt5Login(pLogin);
          setSelectedLoginState(pLogin);
        }
      }
    } catch {
      // silent retry on next poll
    } finally {
      setIsLoadingAccounts(false);
    }
  }, []);

  useEffect(() => {
    if (!getSelectedMt5Login()) {
      setSelectedMt5Login(DEFAULT_PRIMARY_LOGIN);
    }
    void refreshAccounts();
    const timer = setInterval(() => {
      void refreshAccounts();
    }, 8000);
    return () => clearInterval(timer);
  }, [refreshAccounts]);

  const selectAccount = useCallback(
    async (login: number, switchTerminal = false) => {
      const target = Number(login);
      if (!Number.isInteger(target) || target <= 0) return;

      setSelectedMt5Login(target);
      setSelectedLoginState(target);
      window.dispatchEvent(new CustomEvent("mt5-account-changed", { detail: { login: target } }));

      try {
        await fetch("/api/mt5/switch", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ login: target, switchTerminal }),
        });
      } catch {
        // view switch still applies client-side immediately
      }

      await queryClient.invalidateQueries();
      void refreshAccounts();
    },
    [queryClient, refreshAccounts],
  );

  const activeAccount = useMemo(() => {
    return accounts.find((a) => Number(a.login) === Number(selectedLogin)) ?? accounts[0] ?? null;
  }, [accounts, selectedLogin]);

  return (
    <AccountContext.Provider
      value={{
        selectedLogin,
        accounts,
        activeAccount,
        isLoadingAccounts,
        selectAccount,
        refreshAccounts,
      }}
    >
      {children}
    </AccountContext.Provider>
  );
}

export function useAccount() {
  return useContext(AccountContext);
}
