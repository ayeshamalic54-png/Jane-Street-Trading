import datetime
import types
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd


class SignalParityAndGuardTests(unittest.TestCase):
    def test_signal_only_high_r_breakeven_protects_nas100_winner(self):
        import main

        open_t = datetime.datetime(2026, 12, 7, 19, 15, 0)
        # Replicate Dec 7 NAS100 SELL: entry 26430.97, SL 26494.47, TP2 26248.52, lots 0.08
        # Drops to 26338.97 (+92 pts = +$73.60 >= $72 BE trigger) before spiking through original SL 26494.47 at 23:00Z!
        bars = [
            {"time": int(datetime.datetime(2026, 12, 7, 19, 20, 0, tzinfo=datetime.timezone.utc).timestamp()), "low": 26396.97, "high": 26431.22},
            {"time": int(datetime.datetime(2026, 12, 7, 19, 55, 0, tzinfo=datetime.timezone.utc).timestamp()), "low": 26338.97, "high": 26380.22},
            {"time": int(datetime.datetime(2026, 12, 7, 20, 15, 0, tzinfo=datetime.timezone.utc).timestamp()), "low": 26410.00, "high": 26440.00},
            {"time": int(datetime.datetime(2026, 12, 7, 23, 0, 0, tzinfo=datetime.timezone.utc).timestamp()), "low": 26445.00, "high": 26500.00},
        ]
        with patch.object(main, "mt5_epoch_to_utc_naive", side_effect=lambda ts, sym: datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).replace(tzinfo=None)), \
             patch.object(main, "_compute_signal_mode_profit", side_effect=lambda sym, is_long, vol, ep, cp: round(vol * ((cp - ep) if is_long else (ep - cp)) * 10.0, 2)):
            st, exit_px, pnl, reason = main._simulate_signal_only_lifecycle(
                sym_resolved="NAS100",
                is_long=False,
                lots_val=0.08,
                entry_val=26430.97,
                sl_val=26494.47,
                tp1_val=26310.32,  # 1.90R (not hit, only +1.45R hit)
                tp_val=26248.52,
                rates=bars,
                sig_open_utc=open_t,
                tick=None,
                be_trigger_usd=72.0,
                is_be_enabled=True,
                be_buf=2.15,
                digits=2,
                can_split=True,
                lots_tp1=0.04,
                lots_tp2=0.04,
            )
        self.assertEqual(st, "BE_HIT")
        self.assertAlmostEqual(exit_px, 26428.82, places=2)
        self.assertGreater(pnl, 0.0)

    def test_signal_only_tp1_partial_plus_be_exit(self):
        import main

        open_t = datetime.datetime(2026, 12, 8, 8, 0, 0)
        bars = [
            {"time": int(datetime.datetime(2026, 12, 8, 8, 5, 0, tzinfo=datetime.timezone.utc).timestamp()), "low": 50250.0, "high": 50420.0},
            {"time": int(datetime.datetime(2026, 8, 12, 8, 15, 0, tzinfo=datetime.timezone.utc).timestamp()), "low": 50350.0, "high": 50410.0},
        ]
        # Fix date typo on bar 2
        bars[1]["time"] = int(datetime.datetime(2026, 12, 8, 8, 15, 0, tzinfo=datetime.timezone.utc).timestamp())
        with patch.object(main, "mt5_epoch_to_utc_naive", side_effect=lambda ts, sym: datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).replace(tzinfo=None)), \
             patch.object(main, "_compute_signal_mode_profit", side_effect=lambda sym, is_long, vol, ep, cp: round(vol * ((cp - ep) if is_long else (ep - cp)), 2)):
            st, exit_px, pnl, _ = main._simulate_signal_only_lifecycle(
                sym_resolved="US30",
                is_long=False,
                lots_val=1.00,
                entry_val=50400.0,
                sl_val=50460.0,
                tp1_val=50280.0,
                tp_val=50200.0,
                rates=bars,
                sig_open_utc=open_t,
                tick=None,
                be_trigger_usd=72.0,
                is_be_enabled=True,
                be_buf=2.15,
                digits=2,
                can_split=True,
                lots_tp1=0.50,
                lots_tp2=0.50,
            )
        self.assertEqual(st, "TP_HIT")
        self.assertAlmostEqual(exit_px, 50397.85, places=2)
        self.assertAlmostEqual(pnl, 61.08, places=2)

    def test_conservative_intrabar_sl_checked_before_tp(self):
        import main

        open_t = datetime.datetime(2026, 12, 8, 8, 0, 0)
        bars = [
            # Single bar spikes past SL AND drops past TP -> conservative must stop out at SL!
            {"time": int(datetime.datetime(2026, 12, 8, 8, 1, 0, tzinfo=datetime.timezone.utc).timestamp()), "low": 3740.0, "high": 3790.0},
        ]
        with patch.object(main, "mt5_epoch_to_utc_naive", side_effect=lambda ts, sym: datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).replace(tzinfo=None)), \
             patch.object(main, "_compute_signal_mode_profit", side_effect=lambda sym, is_long, vol, ep, cp: round(vol * ((cp - ep) if is_long else (ep - cp)) * 100.0, 2)):
            st, exit_px, pnl, _ = main._simulate_signal_only_lifecycle(
                sym_resolved="XAUUSD",
                is_long=False,
                lots_val=0.05,
                entry_val=3774.21,
                sl_val=3784.20,
                tp1_val=3758.0,
                tp_val=3748.0,
                rates=bars,
                sig_open_utc=open_t,
                tick=None,
                be_trigger_usd=72.0,
                is_be_enabled=True,
                be_buf=0.25,
                digits=2,
                can_split=True,
                lots_tp1=0.03,
                lots_tp2=0.02,
            )
        self.assertEqual(st, "SL_HIT")
        self.assertLess(pnl, 0.0)

    def test_spread_guard_metals_decimal_precision(self):
        import risk_safeguards as rs

        mock_info = types.SimpleNamespace(trade_mode=getattr(rs.mt5, "SYMBOL_TRADE_MODE_FULL", 4))
        with patch.object(rs.mt5, "symbol_info", return_value=mock_info):
            # Gold $0.45 spread must pass, $2.20 spread must FAIL (was buggy 60.0 = $60!)
            with patch.object(rs.mt5, "symbol_info_tick", return_value=types.SimpleNamespace(bid=3780.00, ask=3780.45)):
                self.assertTrue(rs.is_spread_valid("XAUUSD"))
            with patch.object(rs.mt5, "symbol_info_tick", return_value=types.SimpleNamespace(bid=3780.00, ask=3782.20)):
                self.assertFalse(rs.is_spread_valid("XAUUSD"))
            # Silver $0.05 spread must pass, $0.35 spread must FAIL (was buggy 80.0 = $8.00!)
            with patch.object(rs.mt5, "symbol_info_tick", return_value=types.SimpleNamespace(bid=32.00, ask=32.05)):
                self.assertTrue(rs.is_spread_valid("XAGUSD"))
            with patch.object(rs.mt5, "symbol_info_tick", return_value=types.SimpleNamespace(bid=32.00, ask=32.35)):
                self.assertFalse(rs.is_spread_valid("XAGUSD"))

    def test_signals_only_single_trade_lock_and_post_sl_cooldown(self):
        import risk_safeguards as rs
        import main

        with patch.object(rs, "get_active_signal_only_symbols", return_value={"US30"}), \
             patch("MetaTrader5.positions_get", return_value=[]), \
             patch("MetaTrader5.orders_get", return_value=[]):
            cnt, _, syms = rs.get_active_pairs_and_symbols(include_signal_only=True, login_id=530316)
            self.assertEqual(cnt, 1)
            self.assertIn("US30", syms)
            # Live mode default ignores signal-only table
            cnt_live, _, syms_live = rs.get_active_pairs_and_symbols(include_signal_only=False, login_id=530316)
            self.assertEqual(cnt_live, 0)
            self.assertEqual(syms_live, set())

        # Correlated 45m Post-SL signal cooldown: US30 SL_HIT blocks NAS100!
        main.GLOBAL_PAIR_COOLDOWNS.clear()
        now_naive = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        recent_closed_sig = [("US30", "SL_HIT", -51.77, now_naive - datetime.timedelta(minutes=12), now_naive - datetime.timedelta(minutes=40))]
        fake_conn = unittest.mock.MagicMock()
        fake_conn.cursor.return_value.fetchall.return_value = []
        with patch.object(main, "resolve_active_login", return_value=530316), \
             patch.object(main, "get_connection", return_value=fake_conn), \
             patch.object(main, "get_recent_closed_signal_outcomes", return_value=recent_closed_sig):
            in_cd, rsn = main.is_pair_in_cooldown("NAS100", "NAS100")
            self.assertTrue(in_cd)
            self.assertIn("45m Signal Post-SL Lock", rsn)

    def test_market_structure_broadening_hh_vs_minor_ll_guard(self):
        import smc_indicators as si

        dummy_df = pd.DataFrame({"open": [3800.0] * 10, "high": [3805.0] * 10, "low": [3795.0] * 10, "close": [3805.3] * 10})
        # Case A: XAUUSD Dec 8 broadening uptrend (+$12.70 HH vs -$1.70 minor pullback low < $3 min_amp) must NOT be BEARISH
        gold_sh = [(3793.0, 2), (3808.2, 4), (3820.9, 6)]
        gold_sl = [(3771.6, 1), (3800.8, 5), (3799.1, 7)]
        with patch.object(si, "get_swing_points", return_value=(gold_sh, gold_sl)):
            bias_gold = si.detect_market_structure(dummy_df, symbol="XAUUSD", category="metals")
        self.assertEqual(bias_gold, "NEUTRAL")

        # Case B: US30 real sweep-and-dump (+13pt < 25.5 min_amp HH followed by -58pt dump after SH) MUST still be BEARISH
        us_df = pd.DataFrame({"open": [50600.0] * 10, "high": [50650.0] * 10, "low": [50500.0] * 10, "close": [50567.0] * 10})
        us_sh = [(50638.0, 3), (50651.0, 5)]
        us_sl = [(50555.0, 4), (50497.0, 7)]
        with patch.object(si, "get_swing_points", return_value=(us_sh, us_sl)):
            bias_us30 = si.detect_market_structure(us_df, symbol="US30", category="indices")
        self.assertEqual(bias_us30, "BEARISH")


if __name__ == "__main__":
    unittest.main(verbosity=2)
