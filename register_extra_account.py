"""Register or update an extra MT5 account for scalable multi-account execution."""

import argparse
import json
import os
import subprocess
import sys

import database


EXTRA_ACCOUNTS_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "extra_accounts.json"
)


def upsert_extra_account(
    login: int,
    label: str = "",
    server: str = "",
    password: str = "",
    capital: float = 10000.0,
    terminal_dir: str = "",
    disable: bool = False,
) -> dict:
    """Persist account metadata in Postgres mt5_accounts/bot_state and extra_accounts.json."""
    if login <= 0:
        raise ValueError("MT5 login must be a positive integer")
    if capital <= 0:
        raise ValueError("Capital USD must be positive")

    database.load_env()
    eff_label = (label or f"MT5 #{login}").strip()
    eff_dir = (terminal_dir or rf"C:\MT5_Accounts\MT5_{login}").strip()
    terminal_exe = os.path.join(eff_dir, "terminal64.exe")

    conn = database.get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT server, password, account_type, account_label, capital_usd "
            "FROM mt5_accounts WHERE login = %s LIMIT 1",
            (login,),
        )
        existing = cur.fetchone()
        eff_server = (server or (existing[0] if existing and existing[0] else "BlueGuardian-Server")).strip()
        eff_pw = password if password != "" else (existing[1] if existing and existing[1] else "")
        acct_type = "DEMO" if "demo" in eff_server.lower() or "demo" in eff_label.lower() else "REAL"
        if existing:
            cur.execute(
                """
                UPDATE mt5_accounts
                SET server = %s,
                    password = CASE WHEN %s <> '' THEN %s ELSE password END,
                    account_label = %s,
                    capital_usd = %s,
                    account_type = %s,
                    terminal_path = %s,
                    is_active = %s,
                    updated_at = CURRENT_TIMESTAMP
                WHERE login = %s
                """,
                (eff_server, eff_pw, eff_pw, eff_label, float(capital), acct_type, terminal_exe, not disable, login),
            )
        else:
            cur.execute(
                """
                INSERT INTO mt5_accounts
                    (login, server, password, account_name, account_type, is_active,
                     balance, equity, currency, company, account_label, capital_usd, terminal_path, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'USD', %s, %s, %s, %s, CURRENT_TIMESTAMP)
                """,
                (
                    login, eff_server, eff_pw, f"{eff_label} (#{login})", acct_type, not disable,
                    float(capital), float(capital), eff_server, eff_label, float(capital), terminal_exe,
                ),
            )
        conn.commit()
        cur.close()
    finally:
        conn.close()

    database.ensure_bot_state_for_login(login)

    entries = []
    if os.path.isfile(EXTRA_ACCOUNTS_FILE):
        try:
            with open(EXTRA_ACCOUNTS_FILE, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, list):
                    entries = loaded
        except (OSError, json.JSONDecodeError):
            entries = []

    record = {
        "login": str(login),
        "label": eff_label,
        "terminal_dir": eff_dir,
        "capital_usd": float(capital),
        "server": eff_server,
        "enabled": not disable,
    }
    updated = [e for e in entries if str(e.get("login", "")).strip() != str(login)]
    updated.append(record)
    with open(EXTRA_ACCOUNTS_FILE, "w", encoding="utf-8") as f:
        json.dump(updated, f, indent=2)
    return record


def _prompt_inputs():
    """Read account details safely via Python stdin so special characters never break batch parsing."""
    raw_login = input("Enter New MT5 Login ID (e.g. 778899): ").strip()
    if not raw_login.isdigit() or int(raw_login) <= 0:
        raise ValueError("Valid numeric MT5 Login ID is required.")
    login = int(raw_login)
    label = input(f"Enter Account Label [default: MT5 #{login}]: ").strip() or f"MT5 #{login}"
    server = input("Enter Broker Server [e.g. BlueGuardian-Server, MetaQuotes-Demo, or Enter]: ").strip()
    password = input("Enter MT5 Password [or press Enter to login inside MT5 GUI]: ").strip()
    raw_cap = input("Enter Capital USD [default 10000, or 25000]: ").strip()
    capital = float(raw_cap) if raw_cap else 10000.0
    return login, label, server, password, capital


def main() -> int:
    parser = argparse.ArgumentParser(description="Register an extra MT5 account for multi-account VPS launch.")
    parser.add_argument("--interactive", action="store_true", help="Prompt interactively for account fields")
    parser.add_argument("--launch", action="store_true", help="Launch dedicated portable MT5 and worker after registering")
    parser.add_argument("--login", type=int, default=None, help="Numeric MT5 login ID")
    parser.add_argument("--label", type=str, default="", help="Display label (e.g. BG-10K ACC3)")
    parser.add_argument("--server", type=str, default="", help="Broker server name (e.g. BlueGuardian-Server)")
    parser.add_argument("--password", type=str, default="", help="Optional MT5 password")
    parser.add_argument("--capital", type=float, default=10000.0, help="Account capital in USD (default: 10000)")
    parser.add_argument("--terminal-dir", type=str, default="", help="Dedicated portable MT5 directory")
    parser.add_argument("--disable", action="store_true", help="Mark account disabled in extra_accounts.json")
    args = parser.parse_args()

    if args.interactive:
        login, label, server, password, capital = _prompt_inputs()
    elif args.login:
        login, label, server, password, capital = args.login, args.label, args.server, args.password, args.capital
    else:
        parser.error("Either --login or --interactive is required.")

    rec = upsert_extra_account(
        login=login,
        label=label,
        server=server,
        password=password,
        capital=capital,
        terminal_dir=args.terminal_dir,
        disable=args.disable,
    )
    print(f"REGISTERED_ACCOUNT: #{rec['login']} | {rec['label']} | {rec['terminal_dir']} | enabled={rec['enabled']}")

    if args.launch and not args.disable:
        ps1_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "run_multi_accounts.ps1")
        subprocess.run(
            [
                "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", ps1_path, "-Mode", "Add",
                "-ExtraLogin", rec["login"],
                "-ExtraLabel", rec["label"],
                "-ExtraTerminalDir", rec["terminal_dir"],
            ],
            check=True,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
