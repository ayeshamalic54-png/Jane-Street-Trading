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

    def test_send_order_rejects_10016_without_naked_sl_zero(self):
        import execution_bot as eb

        self.assertFalse(eb.is_retcode_success(0))
        self.assertFalse(eb.is_retcode_success(10008))
        self.assertTrue(eb.is_retcode_success(10009))

        sent_requests = []
        mock_info = types.SimpleNamespace(
            digits=2, volume_min=0.01, volume_step=0.01, filling_mode=1, trade_tick_size=0.01, trade_tick_value=0.01
        )
        mock_tick = types.SimpleNamespace(bid=3800.00, ask=3800.30, time=1765180000)

        def fake_order_send(req):
            sent_requests.append(dict(req))
            return types.SimpleNamespace(retcode=10016, comment="Invalid stops")

        with patch.object(eb.mt5, "symbol_info", return_value=mock_info), \
             patch.object(eb.mt5, "symbol_info_tick", return_value=mock_tick), \
             patch.object(eb.mt5, "order_send", side_effect=fake_order_send), \
             patch.object(eb.mt5, "last_error", return_value=(10016, "Invalid stops")):
            res = eb.send_order("XAUUSD", 0, 3800.30, 0.05, 3795.00, 3820.00, "JS_TP1", max_risk_usd=None)

        self.assertIsNone(res)
        self.assertTrue(len(sent_requests) >= 1)
        self.assertTrue(all(r.get("sl", 0.0) > 0.0 for r in sent_requests), "Must never retry with sl=0.0 on retcode 10016")

    def test_broker_today_date_and_spread_guard_hardening(self):
        import risk_safeguards as rs

        # 2026-12-08 21:30:00 UTC pseudo-epoch on broker clock (e.g. UTC+2 -> Dec 8 23:30)
        broker_pseudo_ts = datetime.datetime(2026, 12, 8, 23, 30, 0, tzinfo=datetime.timezone.utc).timestamp()
        with patch.object(rs.mt5, "symbol_info_tick", return_value=types.SimpleNamespace(time=broker_pseudo_ts)):
            self.assertEqual(rs.get_broker_today_date(), datetime.date(2026, 12, 8))

        # Missing symbol_info must fail safe (False), crossed quotes (ask < bid) must fail, NQ100 must use index pip_size=1.0
        with patch.object(rs.mt5, "symbol_info", return_value=None):
            self.assertFalse(rs.is_spread_valid("NQ100"))

        ok_info = types.SimpleNamespace(trade_mode=getattr(rs.mt5, "SYMBOL_TRADE_MODE_FULL", 4))
        with patch.object(rs.mt5, "symbol_info", return_value=ok_info):
            with patch.object(rs.mt5, "symbol_info_tick", return_value=types.SimpleNamespace(bid=26000.0, ask=25999.0)):
                self.assertFalse(rs.is_spread_valid("NQ100"))
            with patch.object(rs.mt5, "symbol_info_tick", return_value=types.SimpleNamespace(bid=26000.0, ask=26003.5)):
                self.assertTrue(rs.is_spread_valid("NQ100"))
            with patch.object(rs.mt5, "symbol_info_tick", return_value=types.SimpleNamespace(bid=26000.0, ask=26012.0)):
                self.assertFalse(rs.is_spread_valid("NQ100"))

    def test_cooldown_aggregates_split_leg_losses_and_matches_suffixes(self):
        import main

        main.GLOBAL_PAIR_COOLDOWNS.clear()
        now_naive = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        # Split TP1 + TP2 under signal_id=77 each lose -$4.50 (total -$9.00 <= -$5.00), closing 15m ago on non-dotted US30m
        rows = [
            (1001, 77, "US30m", -4.50, now_naive - datetime.timedelta(minutes=15), now_naive - datetime.timedelta(minutes=30), "CLOSED"),
            (1002, 77, "US30m", -4.50, now_naive - datetime.timedelta(minutes=15), now_naive - datetime.timedelta(minutes=30), "CLOSED"),
        ]
        fake_conn = unittest.mock.MagicMock()
        fake_conn.cursor.return_value.fetchall.return_value = rows
        with patch.object(main, "resolve_active_login", return_value=530316), \
             patch.object(main, "get_connection", return_value=fake_conn), \
             patch.object(main, "get_recent_closed_signal_outcomes", return_value=[]):
            in_cd, rsn = main.is_pair_in_cooldown("NAS100.a", "NAS100.a")
        self.assertTrue(in_cd)
        self.assertIn("45m Post-SL Correlated Lock", rsn)

    def test_hydrate_netting_tp1_targets_from_db(self):
        import execution_bot as eb

        eb._NETTING_TP1_TARGETS.clear()
        eb._HYDRATED_NETTING_TICKETS.clear()
        pos_net = types.SimpleNamespace(ticket=9901, symbol="XAUUSD", volume=0.06, price_open=3770.0, type=0)
        pos_done = types.SimpleNamespace(ticket=9902, symbol="US30", volume=0.50, price_open=50400.0, type=1)
        fake_conn = unittest.mock.MagicMock()
        fake_cur = fake_conn.cursor.return_value
        fake_cur.fetchone.side_effect = [
            ("XAUUSD", "BUY", 3770.0, "JS_SMC_NETTED", 3790.0),
            ("US30", "SELL", 50400.0, "JS_TP2_NETTING", 50250.0),
        ]
        sym_info = types.SimpleNamespace(volume_min=0.01, volume_step=0.01)
        acc_net = types.SimpleNamespace(margin_mode=0)
        with patch.object(eb, "resolve_active_login", return_value=530316), \
             patch.object(eb, "get_connection", return_value=fake_conn), \
             patch.object(eb.mt5, "account_info", return_value=acc_net), \
             patch.object(eb.mt5, "symbol_info", return_value=sym_info):
            added = eb.hydrate_netting_tp1_targets_from_db([pos_net, pos_done], login_id=530316)

        self.assertEqual(added, 1)
        self.assertIn(9901, eb._NETTING_TP1_TARGETS)
        self.assertAlmostEqual(eb._NETTING_TP1_TARGETS[9901]["tp1_price"], 3790.0)
        self.assertAlmostEqual(eb._NETTING_TP1_TARGETS[9901]["tp1_lots"], 0.03)
        self.assertNotIn(9902, eb._NETTING_TP1_TARGETS)

    def test_detect_smc_zones_uses_silver_profile_margin(self):
        import smc_indicators as si

        # 5-bar Silver DF where bull FVG low_b=32.45 (i=4: lows[4]=32.55, highs[2]=32.45) sits 0.25 below sweep_low=32.70.
        # Under silver profile (sweep_margin=0.05), 32.45 < 32.70 - 0.05 = 32.65 -> MUST NOT attach FVG!
        df = pd.DataFrame({
            "open":  [32.40, 32.42, 32.43, 32.50, 32.56],
            "high":  [32.44, 32.46, 32.45, 32.60, 32.68],
            "low":   [32.38, 32.40, 32.41, 32.46, 32.55],
            "close": [32.42, 32.44, 32.44, 32.58, 32.65],
        })
        zones = si.detect_smc_zones(df, min_idx=0, sweep_low=32.70, symbol="XAGUSD", category="metals")
        self.assertEqual(zones["bullish_fvg"], [])

    def test_compute_impulse_retracement_rejects_weak_or_short_legs(self):
        import smc_indicators as si

        df = pd.DataFrame({
            "high":  [3800.0, 3800.4, 3800.5, 3800.3, 3800.4],
            "low":   [3799.5, 3799.9, 3800.0, 3799.8, 3800.0],
            "close": [3800.0, 3800.3, 3800.4, 3800.1, 3800.3],
        })
        ok_short, r_short, _, _ = si.compute_impulse_retracement(df, 1, 3799.9, 2, 3800.5, 3800.0, is_bullish=True, min_structural_depth=2.5)
        self.assertFalse(ok_short)
        self.assertEqual(r_short, 0.0)

        ok_weak, r_weak, _, _ = si.compute_impulse_retracement(df, 0, 3799.5, 4, 3800.4, 3800.0, is_bullish=True, min_structural_depth=2.5)
        self.assertFalse(ok_weak)
        self.assertEqual(r_weak, 0.0)

    def test_market_structure_hl_break_and_no_zero_amplitude_noise(self):
        import smc_indicators as si

        # Micro $0.20 oscillations on Gold (min_amp=$3.0 -> 0.40 floor=$1.20) must return NEUTRAL
        micro_prices = [3800.0 + (0.15 if i % 2 == 0 else -0.15) for i in range(25)]
        df_micro = pd.DataFrame({
            "open": micro_prices,
            "high": [p + 0.1 for p in micro_prices],
            "low": [p - 0.1 for p in micro_prices],
            "close": micro_prices,
        })
        self.assertEqual(si.detect_market_structure(df_micro, symbol="XAUUSD", category="metals"), "NEUTRAL")

        # HL with close below key_support must flip BEARISH
        df_break = pd.DataFrame({"open": [3800.0] * 10, "high": [3805.0] * 10, "low": [3795.0] * 10, "close": [3780.0] * 10})
        sh_hl = [(3810.0, 2), (3810.0, 6)]
        sl_hl = [(3790.0, 1), (3798.0, 5)]
        with patch.object(si, "get_swing_points", return_value=(sh_hl, sl_hl)):
            self.assertEqual(si.detect_market_structure(df_break, symbol="XAUUSD", category="metals"), "BEARISH")

    def test_evaluate_smc_strategy_live_slices_unclosed_bars_identically(self):
        import smc_strategy_engine as se

        # Build closed M15 and M5 series and append extreme forming dummy bars at the end
        t15 = pd.date_range("2026-12-08 00:00", periods=30, freq="15min")
        c15 = [3800.0 + (i * 0.4) for i in range(30)]
        df15_closed = pd.DataFrame({"time": t15, "open": c15, "high": [x + 1.0 for x in c15], "low": [x - 1.0 for x in c15], "close": c15})
        df15_live = pd.concat([df15_closed, pd.DataFrame({"time": [t15[-1] + pd.Timedelta(minutes=15)], "open": [3812.0], "high": [3950.0], "low": [3650.0], "close": [3660.0]})], ignore_index=True)

        t5 = pd.date_range("2026-12-08 04:00", periods=20, freq="5min")
        c5 = [3810.0 + ((-1) ** i) * 0.3 for i in range(20)]
        df5_closed = pd.DataFrame({"time": t5, "open": c5, "high": [x + 0.8 for x in c5], "low": [x - 0.8 for x in c5], "close": c5})
        df5_live = pd.concat([df5_closed, pd.DataFrame({"time": [t5[-1] + pd.Timedelta(minutes=5)], "open": [3810.0], "high": [3999.0], "low": [3500.0], "close": [3510.0]})], ignore_index=True)

        with patch.object(se, "detect_market_structure", side_effect=lambda df, **kw: "BEARISH" if float(df["close"].iloc[-1]) < 3700 else "BULLISH") as mock_ms:
            res_closed = se.evaluate_smc_strategy_signal(df15_closed, df5_closed, category="metals", symbol="XAUUSD", live_price=3812.0, is_already_closed=True)
            res_live = se.evaluate_smc_strategy_signal(df15_live, df5_live, category="metals", symbol="XAUUSD", live_price=3812.0, is_already_closed=False)

        self.assertEqual(res_closed[0], res_live[0])
        self.assertEqual(res_closed[1], res_live[1])
        self.assertEqual(res_closed[2], res_live[2])
        self.assertEqual(mock_ms.call_count, 2)
        # Neither call saw the extreme 3660 unclosed M15 bar!
        self.assertEqual(len(mock_ms.call_args_list[0][0][0]), 30)
        self.assertEqual(len(mock_ms.call_args_list[1][0][0]), 30)

    def test_h1_countertrend_block_and_closed_bar_slicing(self):
        import smc_strategy_engine as se

        # Build 65 bearish H1 bars sloping down so Close < EMA20 < EMA50 < EMA200
        closes_dn = [51000.0 - i * 10.0 for i in range(65)]
        df_h1_dn = pd.DataFrame({
            "open": [c + 4.0 for c in closes_dn],
            "high": [c + 12.0 for c in closes_dn],
            "low": [c - 12.0 for c in closes_dn],
            "close": closes_dn,
        })
        # Append huge bullish unclosed forming bar that should be ignored when is_already_closed=False
        df_h1_live = pd.concat([
            df_h1_dn,
            pd.DataFrame({"open": [50360.0], "high": [53000.0], "low": [50350.0], "close": [52900.0]}),
        ], ignore_index=True)

        with patch.object(se, "detect_market_structure", return_value="BEARISH"):
            blk_closed, msg_closed = se._is_h1_countertrend_blocked("BUY", df_h1_dn, is_already_closed=True, symbol="US30", category="indices")
            blk_live, _ = se._is_h1_countertrend_blocked("BUY", df_h1_live, is_already_closed=False, symbol="US30", category="indices")
            blk_sell, _ = se._is_h1_countertrend_blocked("SELL", df_h1_dn, is_already_closed=True, symbol="US30", category="indices")

        self.assertTrue(blk_closed)
        self.assertIn("Downtrend", msg_closed)
        self.assertTrue(blk_live)
        self.assertFalse(blk_sell)

    def test_protected_anchor_rejects_shallow_retrace_without_burning_sweep(self):
        import smc_indicators as si
        import smc_strategy_engine as se

        # Protected anchor low=50463.0 at idx=2, sweep_low=50505.0 at idx=8, high=50578.0 at idx=10,
        # current pullback low=50535.0 -> 37.4% of (50463..50578=115) < 38.2% while SL=50456.5 is within 105pt cap
        rows = [{"open": 50520.0, "high": 50530.0, "low": 50510.0, "close": 50520.0} for _ in range(13)]
        rows[2] = {"open": 50490.0, "high": 50510.0, "low": 50463.0, "close": 50495.0}
        rows[8] = {"open": 50530.0, "high": 50545.0, "low": 50505.0, "close": 50540.0}
        rows[10] = {"open": 50550.0, "high": 50578.0, "low": 50545.0, "close": 50570.0}
        rows[11] = {"open": 50570.0, "high": 50572.0, "low": 50540.0, "close": 50545.0}
        rows[12] = {"open": 50545.0, "high": 50552.0, "low": 50535.0, "close": 50546.0}
        eval_df = pd.DataFrame(rows)
        df_m15 = pd.DataFrame({"open": [50500.0]*15, "high": [50800.0]*15, "low": [50450.0]*15, "close": [50550.0]*15})
        prof = si.get_smc_asset_profile(symbol="US30", category="indices")
        used = set()

        sig_out, step8_s, _, _, _ = se._evaluate_m5_directional_entry(
            is_bull=True, eval_df=eval_df, df_m15=df_m15,
            sweep_idx=8, sweep_extreme=50505.0, choch_lvl=50545.0,
            candles_since_choch=2, matched_fvg=(50530.0, 50550.0),
            poi_kind="FVG", retrace_ratio=0.59,
            closed_open=50545.0, closed_close=50546.0, closed_low=50535.0, closed_high=50552.0,
            prev_closed_row=eval_df.iloc[11], candle_range=17.0, wick_val=10.0,
            is_dir_close=True, price=50546.0, profile=prof, is_metals=False,
            bypass_filters=False, sweep_already_used=False, sweep_key="BUY_SWEEP_TEST",
            used_m5_sweeps=used, sl_prefix="", sl_suffix="pts",
            cap_lbl="105.0pts", front_run_lbl="4.00pts", min_target_rrr=1.60,
        )
        self.assertIsNone(sig_out)
        self.assertIn("Shallow Protected Anchor", step8_s)
        self.assertNotIn("BUY_SWEEP_TEST", used)

    def test_xag_retired_from_candidate_pairs_and_expected_beta(self):
        import main

        self.assertEqual(main.CANDIDATE_PAIRS["metals"], [("XAUUSD", "XAUUSD")])
        for cat_pairs in main.CANDIDATE_PAIRS.values():
            for a, b in cat_pairs:
                self.assertNotIn("XAG", a.upper())
                self.assertNotIn("XAG", b.upper())
                self.assertNotIn("SILVER", a.upper())
                self.assertNotIn("SILVER", b.upper())
        for pk in main.EXPECTED_BETA_SIGN:
            self.assertNotIn("XAG", pk.upper())
            self.assertNotIn("SILVER", pk.upper())

    def test_market_structure_broken_hl_retest_stays_neutral(self):
        import smc_indicators as si

        # US30 Dec 8 scenario: HH (50606 -> 50627) + HL (50383 -> 50513), then 10:30 closes 50499 (< 50513 HL),
        # and subsequent M15 bars weakly bounce back to 50536 (>= 50513, <= 50627 SH). Must NOT snap back to BULLISH!
        closes = [50500.0] * 12
        closes[8] = 50499.0   # closes below last_sl_val=50513 after last_sh_idx=5
        closes[9] = 50492.0
        closes[10] = 50531.0
        closes[11] = 50536.0  # retest above 50513 without breaking 50627 SH
        df_retest = pd.DataFrame({
            "open": closes,
            "high": [c + 10.0 for c in closes],
            "low": [c - 10.0 for c in closes],
            "close": closes,
        })
        sh = [(50606.0, 2), (50627.0, 5)]
        sl = [(50383.0, 1), (50513.0, 4)]
        with patch.object(si, "get_swing_points", return_value=(sh, sl)):
            self.assertEqual(si.detect_market_structure(df_retest, symbol="US30", category="indices"), "NEUTRAL")
            # While actually closed below 50513 HL, remains BEARISH
            self.assertEqual(si.detect_market_structure(df_retest.iloc[:10].reset_index(drop=True), symbol="US30", category="indices"), "BEARISH")

    def test_rejects_opposite_color_pinbar_and_naked_ob_only(self):
        import smc_strategy_engine as se

        # Opposite-color green candle inside bearish FVG/OTE (#1085 pattern) must NEVER trigger SELL
        closes = [50510.0 - i * 0.5 for i in range(25)]
        eval_rows = [
            {"open": c + 2.0, "high": c + 6.0, "low": c - 6.0, "close": c}
            for c in closes
        ]
        # Closed candle is GREEN (open=50493, high=50517, low=50487, close=50498)
        eval_rows[-1] = {"open": 50493.0, "high": 50517.0, "low": 50487.0, "close": 50498.0}
        df_m5 = pd.DataFrame(eval_rows)
        df_m15 = pd.DataFrame({
            "open": [50600.0] * 15,
            "high": [50650.0] * 15,
            "low": [50300.0] * 15,
            "close": [50450.0] * 15,
        })
        bear_zones = {
            "bullish_fvg": [],
            "bearish_fvg_meta": [(50490.0, 50520.0, 18)],
            "bullish_ob": [],
            "bearish_ob_meta": [(3770.0, 3785.0, 18)],
        }
        with patch.object(se, "detect_market_structure", return_value="BEARISH"), \
             patch.object(se, "detect_liquidity_sweep", return_value=((False, 0.0, 0.0, -1), (True, 50536.0, 50531.0, 15))), \
             patch.object(se, "detect_choch_bos", return_value=(True, 50472.0, 20)), \
             patch.object(se, "detect_smc_zones", return_value=bear_zones), \
             patch.object(se, "compute_impulse_retracement", return_value=(True, 0.65, 50536.0, 50442.0)):
            sig, _, _, _, rsn = se.evaluate_smc_strategy_signal(
                df_m15, df_m5, category="indices", symbol="US30", live_price=50498.0, is_already_closed=True, m1_ltf_override=False
            )
        self.assertEqual(sig, "NONE")
        self.assertIn("Awaiting Rejection Candle", rsn)

        # Naked OB-only (no FVG) on XAUUSD must ALSO be rejected now (allow_ob_only=False)
        gold_rows = [{"open": 3790.0, "high": 3794.0, "low": 3786.0, "close": 3789.0} for _ in range(25)]
        gold_rows[-1] = {"open": 3785.0, "high": 3786.0, "low": 3779.0, "close": 3780.0}
        df_gold_m5 = pd.DataFrame(gold_rows)
        gold_ob_only = {
            "bullish_fvg": [],
            "bearish_fvg_meta": [],
            "bullish_ob": [],
            "bearish_ob_meta": [(3782.0, 3788.0, 18)],
        }
        with patch.object(se, "detect_market_structure", return_value="BEARISH"), \
             patch.object(se, "detect_liquidity_sweep", return_value=((False, 0.0, 0.0, -1), (True, 3791.0, 3789.0, 15))), \
             patch.object(se, "detect_choch_bos", return_value=(True, 3782.0, 20)), \
             patch.object(se, "detect_smc_zones", return_value=gold_ob_only):
            sig_g, _, _, _, _ = se.evaluate_smc_strategy_signal(
                df_m15, df_gold_m5, category="metals", symbol="XAUUSD", live_price=3780.0, is_already_closed=True, m1_ltf_override=False
            )
        self.assertEqual(sig_g, "NONE")

    def test_atr_choch_disp_and_sweep_age_cap(self):
        import smc_indicators as si

        # 25 M5 bars with avg range = 25 pts -> min_choch_disp = 0.08 * 25 = 2.0 pts
        rows = [{"open": 50500.0, "high": 50512.5, "low": 50487.5, "close": 50500.0} for _ in range(25)]
        df = pd.DataFrame(rows)
        # Swing low = 50472.0 at idx=12 (before sweep_idx=18); idx=22 closes 50471.0 (-1.0pt < 2.0pt disp) -> REJECT!
        # Even if idx=23 later closes 50469.5, weak first-break CHoCH must abort immediately on idx=22.
        df.loc[22, "close"] = 50471.0
        df.loc[23, "close"] = 50469.5
        with patch.object(si, "get_swing_points", return_value=([(50530.0, 10)], [(50472.0, 12)])):
            ok_weak, _, _ = si.detect_choch_bos(df, sweep_idx=18, is_bullish=False)
        self.assertFalse(ok_weak)

        # Clean impulse first break at idx=23 (-2.5pt >= 2.0pt disp) -> PASS!
        df_clean = pd.DataFrame(rows)
        df_clean.loc[23, "close"] = 50469.5
        with patch.object(si, "get_swing_points", return_value=([(50530.0, 10)], [(50472.0, 12)])):
            ok_strong, lvl, b_idx = si.detect_choch_bos(df_clean, sweep_idx=18, is_bullish=False)
        self.assertTrue(ok_strong)
        self.assertAlmostEqual(lvl, 50472.0)
        self.assertEqual(b_idx, 23)

        # Stale swing previously closed above (stale_close_check=True) must NOT trigger buy sweep,
        # while untouched 95-bar older swing with >= 0.04*ATR penetration CAN still sweep cleanly.
        df_stale = pd.DataFrame([{"open": 50500.0, "high": 50512.0, "low": 50488.0, "close": 50500.0} for _ in range(95)])
        df_stale.loc[10, "low"] = 50450.0  # prior trough
        df_stale.loc[40, "close"] = 50565.0  # stale close above 50560
        df_stale.loc[92, "high"] = 50570.0  # later wick above 50560
        df_stale.loc[92, "close"] = 50550.0
        with patch.object(si, "get_swing_points", return_value=([(50560.0, 12)], [(50450.0, 10)])):
            _, buy_sw = si.detect_liquidity_sweep(df_stale, symbol="US30", category="indices", stale_close_check=True)
        self.assertFalse(buy_sw[0])

    def test_microstructure_blackout_windows(self):
        import risk_safeguards as rs

        # 08:15 UTC -> EU/London open drive blackout
        b_ldn, _ = rs.is_market_microstructure_blackout("GER40", utc_now=datetime.datetime(2026, 12, 8, 8, 15, tzinfo=datetime.timezone.utc))
        self.assertTrue(b_ldn)
        # 14:20 UTC (EST) AND 13:35 UTC (Oct EDT = 09:35 ET) -> Blocked on US30/NAS100/XAUUSD, Allowed on GER40
        for dt_ny in (
            datetime.datetime(2026, 12, 8, 14, 20, tzinfo=datetime.timezone.utc),
            datetime.datetime(2026, 10, 26, 13, 35, tzinfo=datetime.timezone.utc),
        ):
            self.assertTrue(rs.is_market_microstructure_blackout("US30", utc_now=dt_ny)[0])
            self.assertTrue(rs.is_market_microstructure_blackout("XAUUSD", utc_now=dt_ny)[0])
            self.assertFalse(rs.is_market_microstructure_blackout("GER40", utc_now=dt_ny)[0])
        # Final 15m before Session 1 (10:50 UTC) & Session 2 (16:50 UTC) close -> Blocked
        self.assertTrue(rs.is_market_microstructure_blackout("US30", utc_now=datetime.datetime(2026, 12, 8, 10, 50, tzinfo=datetime.timezone.utc))[0])
        self.assertTrue(rs.is_market_microstructure_blackout("GER40", utc_now=datetime.datetime(2026, 12, 8, 16, 50, tzinfo=datetime.timezone.utc))[0])
        # Core institutional sweet spot (09:15 UTC / 13:40 UTC) -> Allowed
        self.assertFalse(rs.is_market_microstructure_blackout("US30", utc_now=datetime.datetime(2026, 12, 8, 9, 15, tzinfo=datetime.timezone.utc))[0])
        self.assertFalse(rs.is_market_microstructure_blackout("GER40", utc_now=datetime.datetime(2026, 12, 8, 13, 40, tzinfo=datetime.timezone.utc))[0])

    def test_signals_only_drawdown_halt_and_no_initial_balance_override(self):
        import risk_safeguards as rs

        # Today start_equity=$9,800 must NOT be overwritten upward to $10,000 db_initial_balance
        fake_conn = unittest.mock.MagicMock()
        fake_cur = fake_conn.cursor.return_value
        fake_cur.fetchone.side_effect = [
            (10000.0,),      # bot_state.initial_balance
            (9800.0, 0.0),   # daily_metrics start_equity=$9,800
        ]
        with patch.object(rs, "get_broker_today_date", return_value=datetime.date(2026, 12, 8)), \
             patch.object(rs, "resolve_active_login", return_value=530316), \
             patch.object(rs, "get_connection", return_value=fake_conn):
            se_eq = rs.get_or_create_daily_start_equity(9800.0)
        self.assertAlmostEqual(se_eq, 9800.0)

        # Signals-Only / Risk Limits OFF (enforce_limits=False) must NEVER breach or halt even at >3% DD,
        # while Auto-Execute + Risk Limits ON (enforce_limits=True) still breaches cleanly.
        rs._PEAK_DAILY_DRAWDOWN_DATE = datetime.date(2026, 12, 8)
        rs._PEAK_DAILY_DRAWDOWN_LOGIN = 649570
        rs._PEAK_DAILY_DRAWDOWN_PCT = 0.0
        with patch.object(rs, "get_or_create_daily_start_equity", return_value=25000.0), \
             patch.object(rs, "resolve_active_login", return_value=649570), \
             patch.object(rs, "get_broker_today_date", return_value=datetime.date(2026, 12, 8)), \
             patch.object(rs, "get_signals_only_daily_realized_pnl", return_value=-762.63), \
             patch.object(rs, "get_trades_count_today", return_value=0), \
             patch.object(rs, "update_daily_metrics"):
            breached_sig, dd_sig, _ = rs.check_drawdown_limit(25000.0, include_signals_only=True, enforce_limits=False)
            breached_live, dd_live, _ = rs.check_drawdown_limit(24237.37, include_signals_only=False, enforce_limits=True)
        self.assertFalse(breached_sig)
        self.assertGreater(dd_sig, 2.5)
        self.assertTrue(breached_live)
        self.assertGreater(dd_live, 2.5)

    def test_dynamic_r_multiple_be_trigger_and_hedging_single_tp1(self):
        import execution_bot as eb

        # Lot-floored XAUUSD (#1081): 0.05 lots * $9.35 SL = $46.75 actual risk -> 1.40R = $65.45 (< flat $72)!
        pos = types.SimpleNamespace(ticket=5001, symbol="XAUUSD", type=0, volume=0.05, price_open=3780.0, sl=3770.65, profit=66.0)
        modified = []
        mock_info = types.SimpleNamespace(digits=2, volume_min=0.01, volume_step=0.01, trade_tick_size=0.01, trade_tick_value=1.0)
        with patch.object(eb, "_get_ticket_role", return_value="SINGLE"), \
             patch.object(eb.mt5, "symbol_info", return_value=mock_info), \
             patch.object(eb, "estimate_sl_loss_usd", return_value=46.75), \
             patch.object(eb, "send_discord_message"):
            be_ok = eb.apply_pure_breakeven_guard(
                [pos],
                floating_profit=66.0,
                peak_floating_profit=66.0,
                modify_fn=lambda tid, s, sl: modified.append((tid, s, sl)) or True,
                login_id=530316,
            )
        self.assertTrue(be_ok)
        self.assertEqual(len(modified), 1)
        self.assertAlmostEqual(modified[0][2], 3780.25)

        # Hedging account JS_SMC_STRUCTURE fallback with lots >= 2*min_vol MUST also hydrate TP1 partial target
        eb._NETTING_TP1_TARGETS.clear()
        eb._HYDRATED_NETTING_TICKETS.clear()
        pos_hedge_single = types.SimpleNamespace(ticket=9903, symbol="US30", volume=0.50, price_open=50400.0, type=1)
        fake_conn = unittest.mock.MagicMock()
        fake_conn.cursor.return_value.fetchone.return_value = ("US30", "SELL", 50400.0, "JS_SMC_STRUCTURE", 50250.0)
        with patch.object(eb, "resolve_active_login", return_value=530316), \
             patch.object(eb, "get_connection", return_value=fake_conn), \
             patch.object(eb.mt5, "account_info", return_value=types.SimpleNamespace(margin_mode=2)), \
             patch.object(eb.mt5, "symbol_info", return_value=mock_info):
            added = eb.hydrate_netting_tp1_targets_from_db([pos_hedge_single], login_id=530316)
        self.assertEqual(added, 1)
        self.assertIn(9903, eb._NETTING_TP1_TARGETS)

    def test_detect_order_blocks_breaker_side_invariance(self):
        import smc_indicators as si

        # Bullish OB [50470, 50510] at idx=2, displaced by bullish candle at idx=3, broken (< 50470) at idx=5.
        rows = [{"open": 50520.0, "high": 50535.0, "low": 50505.0, "close": 50520.0} for _ in range(9)]
        rows[2] = {"open": 50495.0, "high": 50510.0, "low": 50470.0, "close": 50475.0}
        rows[3] = {"open": 50475.0, "high": 50620.0, "low": 50474.0, "close": 50610.0}
        rows[4] = {"open": 50590.0, "high": 50600.0, "low": 50520.0, "close": 50530.0}
        rows[5] = {"open": 50530.0, "high": 50535.0, "low": 50440.0, "close": 50450.0}
        # Price at or below breaker ceiling (50510) -> valid overhead Bearish Breaker
        rows[-1] = {"open": 50480.0, "high": 50505.0, "low": 50475.0, "close": 50495.0}
        zones_valid = si.detect_smc_zones(pd.DataFrame(rows), min_idx=0, symbol="US30", category="indices")
        self.assertEqual(zones_valid["bullish_ob"], [])
        self.assertIn((50470.0, 50510.0), zones_valid["bearish_breaker"])

        # Price closes back ABOVE breaker ceiling (50540 > 50510) -> MUST NOT classify as Bearish Breaker
        rows_above = [dict(r) for r in rows]
        rows_above[-1] = {"open": 50515.0, "high": 50545.0, "low": 50512.0, "close": 50540.0}
        zones_invalid = si.detect_smc_zones(pd.DataFrame(rows_above), min_idx=0, symbol="US30", category="indices")
        self.assertNotIn((50470.0, 50510.0), zones_invalid["bearish_breaker"])

        # Mirror: Bearish OB [50500, 50540] at idx=2, displaced down at idx=3, broken (> 50540) at idx=5.
        rows_b = [{"open": 50490.0, "high": 50505.0, "low": 50475.0, "close": 50490.0} for _ in range(9)]
        rows_b[2] = {"open": 50505.0, "high": 50540.0, "low": 50500.0, "close": 50535.0}
        rows_b[3] = {"open": 50535.0, "high": 50536.0, "low": 50380.0, "close": 50390.0}
        rows_b[4] = {"open": 50400.0, "high": 50480.0, "low": 50395.0, "close": 50470.0}
        rows_b[5] = {"open": 50470.0, "high": 50570.0, "low": 50465.0, "close": 50560.0}
        # Price holds at/above breaker floor (50500) -> valid Bullish Breaker support
        rows_b[-1] = {"open": 50525.0, "high": 50535.0, "low": 50505.0, "close": 50515.0}
        zones_b_valid = si.detect_smc_zones(pd.DataFrame(rows_b), min_idx=0, symbol="US30", category="indices")
        self.assertEqual(zones_b_valid["bearish_ob"], [])
        self.assertIn((50500.0, 50540.0), zones_b_valid["bullish_breaker"])

        # Price closes BELOW breaker floor (50470 < 50500) -> MUST NOT classify as Bullish Breaker
        rows_b_below = [dict(r) for r in rows_b]
        rows_b_below[-1] = {"open": 50495.0, "high": 50498.0, "low": 50465.0, "close": 50470.0}
        zones_b_invalid = si.detect_smc_zones(pd.DataFrame(rows_b_below), min_idx=0, symbol="US30", category="indices")
        self.assertNotIn((50500.0, 50540.0), zones_b_invalid["bullish_breaker"])

    def test_fast_bounce_m5_chase_rescue_2x_limit(self):
        import smc_indicators as si
        import smc_strategy_engine as se

        prof = dict(si.get_smc_asset_profile(symbol="GER40", category="indices"))
        mc = float(prof["max_chase_dist"])
        max_cap = float(prof["max_sl_cap"])
        fvg = (24400.0, 24430.0)

        # Sweep extreme places raw SL above max_cap (within 2.2x raw rescue limit) so FVG-refined rescue triggers on GER40
        sweep_ex = fvg[0] - 0.8 * max_cap
        rows = [{"open": 24450.0, "high": 24460.0, "low": 24440.0, "close": 24450.0} for _ in range(13)]
        rows[2] = {"open": 24420.0, "high": 24430.0, "low": sweep_ex + 5.0, "close": 24425.0}
        rows[8] = {"open": 24430.0, "high": 24445.0, "low": sweep_ex, "close": 24440.0}
        rows[10] = {"open": 24440.0, "high": 24480.0, "low": 24435.0, "close": 24475.0}
        rows[11] = {"open": 24475.0, "high": 24478.0, "low": 24408.0, "close": 24415.0}
        df_m15 = pd.DataFrame({"open": [24450.0]*15, "high": [25200.0]*15, "low": [24200.0]*15, "close": [24460.0]*15})

        def _make_bar_and_eval(px, use_prof, key):
            c_open = fvg[1] + 2.0
            c_low = fvg[1] - 3.0
            c_high = px + 2.0
            r_copy = [dict(r) for r in rows]
            r_copy[12] = {"open": c_open, "high": c_high, "low": c_low, "close": px}
            ev_df = pd.DataFrame(r_copy)
            return se._evaluate_m5_directional_entry(
                is_bull=True, eval_df=ev_df, df_m15=df_m15,
                sweep_idx=8, sweep_extreme=sweep_ex, choch_lvl=24445.0,
                candles_since_choch=2, matched_fvg=fvg, poi_kind="FVG", retrace_ratio=0.55,
                closed_open=c_open, closed_close=px, closed_low=c_low, closed_high=c_high,
                prev_closed_row=ev_df.iloc[11], candle_range=c_high - c_low, wick_val=c_open - c_low,
                is_dir_close=True, price=px, profile=use_prof, is_metals=False,
                bypass_filters=False, sweep_already_used=False, sweep_key=key,
                used_m5_sweeps=set(), sl_prefix="", sl_suffix="pts",
                cap_lbl=f"{max_cap:.1f}pts", front_run_lbl="4.00pts", min_target_rrr=1.60,
            )

        # 1) Fast-bounce price at fvg_high + 1.5*max_chase_dist (< 2.0x) rescues and passes
        px_15 = fvg[1] + 1.5 * mc
        sig_ok, step8_ok, _, _, _ = _make_bar_and_eval(px_15, prof, "CHASE_TEST_15")
        self.assertIsNotNone(sig_ok, f"Expected FVG rescue signal, got step8={step8_ok}")
        self.assertEqual(sig_ok[0], "BUY")

        # 2) Beyond 2.0x max_chase_dist must NOT rescue oversized SL
        sig_no, _, _, _, _ = _make_bar_and_eval(fvg[1] + 2.5 * mc, prof, "CHASE_TEST_25")
        self.assertIsNone(sig_no)

        # 3) Explicit late_chasing_guard_enabled=True still blocks > 1.0x max_chase_dist
        prof_guard = dict(prof, late_chasing_guard_enabled=True)
        sig_guard, s8_guard, _, _, _ = _make_bar_and_eval(px_15, prof_guard, "CHASE_TEST_GUARD")
        self.assertIsNone(sig_guard)
        self.assertIn("Late Chasing", s8_guard)

    def test_signals_only_cross_asset_allowed_and_live_global_lock(self):
        import main

        # When GER40 is OPEN in Signals-Only Mode (auto_execute=False):
        # 1) Unrelated asset XAUUSD MUST NOT be locked out
        locked_xau_sig, _ = main._is_entry_locked_by_active_trade(
            auto_execute=False,
            active_pairs_cnt=1,
            active_pairs_set=set(),
            active_symbols_set={"GER40"},
            sym_a="XAUUSD",
            sym_b="XAUUSD",
            smc_enabled=True,
            require_confluence=False,
            max_concurrent=1,
        )
        self.assertFalse(locked_xau_sig)

        # 2) Pure SMC single-asset mode must NOT falsely lock GER40/US30 when only US30 is open
        locked_ger_sig, _ = main._is_entry_locked_by_active_trade(
            auto_execute=False,
            active_pairs_cnt=1,
            active_pairs_set=set(),
            active_symbols_set={"US30"},
            sym_a="GER40",
            sym_b="US30",
            smc_enabled=True,
            require_confluence=False,
            max_concurrent=1,
        )
        self.assertFalse(locked_ger_sig)

        # 3) Same-asset duplicate GER40 in Signals-Only Mode MUST still be blocked
        locked_dup_sig, dup_reason = main._is_entry_locked_by_active_trade(
            auto_execute=False,
            active_pairs_cnt=1,
            active_pairs_set=set(),
            active_symbols_set={"GER40"},
            sym_a="GER40",
            sym_b="US30",
            smc_enabled=True,
            require_confluence=False,
            max_concurrent=1,
        )
        self.assertTrue(locked_dup_sig)
        self.assertIn("SAME-ASSET", dup_reason)

        # 4) Live Auto-Execute Mode (auto_execute=True) MUST strictly enforce global Single-Trade Lock across all assets
        locked_live, live_reason = main._is_entry_locked_by_active_trade(
            auto_execute=True,
            active_pairs_cnt=1,
            active_pairs_set=set(),
            active_symbols_set={"GER40"},
            sym_a="XAUUSD",
            sym_b="XAUUSD",
            smc_enabled=True,
            require_confluence=False,
            max_concurrent=1,
        )
        self.assertTrue(locked_live)
        self.assertIn("SINGLE TRADE LOCK ACTIVE", live_reason)

    def test_tp1_50pct_partial_capped_at_2r_when_target_is_far(self):
        import smc_strategy_engine as se
        import smc_indicators as si

        # GER40 SELL scenario matching 25880.20 entry, 78.50pt SL, opposing target at ~3.41R (25612.27)
        df_m15 = pd.DataFrame({
            "open": [25850.0] * 12,
            "high": [25920.0] * 12,
            "low": [25800.0] * 12,
            "close": [25860.0] * 12,
        })
        prof = si.get_smc_asset_profile(df_m15, symbol="GER40", category="indices")
        # Case 1: Nearest structural M15 low sits 3.41R away -> TP1 MUST cap at 2.00R while TP2 keeps ~3.41R
        far_lvl = 25612.27 - float(prof["ob_buf"])
        with patch.object(se, "get_swing_points", return_value=([], [(far_lvl, 4)])), \
             patch.object(se, "detect_smc_zones", return_value={"bullish_ob": [], "bullish_breaker": []}):
            tp1_p, tp1_r, tp2_p, tp2_r = se._compute_m15_opposing_targets(
                is_buy=False, df_m15=df_m15, entry_p=25880.20, sl_d=78.50,
                is_metals=False, profile=prof, min_tp1_rrr=1.60,
            )
        self.assertAlmostEqual(tp1_r, 2.00, places=2)
        self.assertAlmostEqual(tp1_p, 25723.20, places=2)
        self.assertGreaterEqual(tp2_r, 3.00)

        # Case 2: Nearest structural M15 low sits at 1.88R (<= 2.00R) + 2nd at 3.20R -> preserves 1.88R TP1
        near_lvl = round(25880.20 - 1.88 * 78.50 - float(prof["ob_buf"]), 2)
        runner_lvl = round(25880.20 - 3.20 * 78.50 - float(prof["ob_buf"]), 2)
        with patch.object(se, "get_swing_points", return_value=([], [(near_lvl, 3), (runner_lvl, 6)])), \
             patch.object(se, "detect_smc_zones", return_value={"bullish_ob": [], "bullish_breaker": []}):
            tp1_n, tp1_nr, tp2_n, tp2_nr = se._compute_m15_opposing_targets(
                is_buy=False, df_m15=df_m15, entry_p=25880.20, sl_d=78.50,
                is_metals=False, profile=prof, min_tp1_rrr=1.60,
            )
        self.assertAlmostEqual(tp1_nr, 1.88, places=2)
        self.assertAlmostEqual(tp2_nr, 3.20, places=2)

    def test_per_instrument_asset_filters_and_leg_a_normalization(self):
        import database
        import main

        # 1) Canonical Leg-A normalization must not let Leg-B ("US30" in "GER40/US30") hijack Leg-A
        self.assertEqual(database.normalize_asset_symbol_key("GER40/US30"), "GER40")
        self.assertEqual(database.normalize_asset_symbol_key("DAX40.m"), "GER40")
        self.assertEqual(database.normalize_asset_symbol_key("US30/NAS100"), "US30")
        self.assertEqual(database.normalize_asset_symbol_key("USTEC.cash"), "NAS100")
        self.assertEqual(database.normalize_asset_symbol_key("GOLD+"), "XAUUSD")

        # 2) Parsing enabled_symbols preserves empty list vs None semantics and drops retired symbols
        self.assertIsNone(database.parse_enabled_symbols_filter(None))
        self.assertIsNone(database.parse_enabled_symbols_filter(""))
        self.assertEqual(database.parse_enabled_symbols_filter("[]"), set())
        self.assertEqual(
            database.parse_enabled_symbols_filter('["GOLD", "DAX40", "XAGUSD", "US500"]'),
            {"XAUUSD", "GER40"},
        )

        # 3) Category + per-instrument allowlist gating in main.py
        flt = {"XAUUSD", "GER40"}
        self.assertTrue(
            main._is_pair_allowed_by_filters("XAUUSD/XAUUSD", enabled_filter=flt, forex_on=False, metals_on=True, indices_on=True, stocks_on=False, crypto_on=False)
        )
        self.assertTrue(
            main._is_pair_allowed_by_filters("GER40/US30", enabled_filter=flt, forex_on=False, metals_on=True, indices_on=True, stocks_on=False, crypto_on=False)
        )
        self.assertFalse(
            main._is_pair_allowed_by_filters("US30/NAS100", enabled_filter=flt, forex_on=False, metals_on=True, indices_on=True, stocks_on=False, crypto_on=False)
        )
        self.assertFalse(
            main._is_pair_allowed_by_filters("NAS100/US30", enabled_filter=flt, forex_on=False, metals_on=True, indices_on=True, stocks_on=False, crypto_on=False)
        )
        self.assertFalse(
            main._is_pair_allowed_by_filters("EURUSD/USDCHF", enabled_filter=flt, forex_on=True, metals_on=True, indices_on=True, stocks_on=False, crypto_on=False)
        )

        # Fallback pair respects per-instrument allowlist (picks GER40/US30 instead of US30/NAS100)
        picked = main._pick_first_allowed_pair(False, False, True, False, False, {"GER40"})
        self.assertEqual(picked, "GER40/US30")

    def test_purge_disabled_category_zones_respects_enabled_symbols(self):
        import database

        executed = []

        class FakeCursor:
            def __init__(self):
                self._rows = []

            def execute(self, sql_str, params=()):
                executed.append((sql_str, params))
                low = sql_str.lower()
                if "select distinct symbol from fvg_zones" in low:
                    self._rows = [("XAUUSD",), ("US30",), ("NAS100",), ("GER40",)]
                elif "select distinct symbol_pair from scanned_assets" in low:
                    self._rows = [("XAUUSD/XAUUSD",), ("GER40/US30",), ("US30/NAS100",), ("NAS100/US30",)]
                elif "select distinct symbol_pair from smc_telemetry" in low:
                    self._rows = [("XAUUSD/XAUUSD",), ("GER40/US30",), ("US30/NAS100",), ("NAS100/US30",)]
                else:
                    self._rows = []

            def fetchall(self):
                return self._rows

            def close(self):
                pass

        class FakeConn:
            def cursor(self):
                return FakeCursor()

            def commit(self):
                pass

            def close(self):
                pass

        with patch.object(database, "get_connection", return_value=FakeConn()), \
             patch.object(database, "resolve_active_login", return_value=649570):
            database.purge_disabled_category_zones(
                forex_enabled=False,
                metals_enabled=True,
                indices_enabled=True,
                stocks_enabled=False,
                login_id=649570,
                enabled_symbols={"XAUUSD", "GER40"},
            )

        fvg_del = {p[1] for q, p in executed if q.strip().upper().startswith("DELETE FROM FVG_ZONES WHERE MT5_LOGIN = %S AND SYMBOL = %S")}
        scan_del = {p[1] for q, p in executed if q.strip().upper().startswith("DELETE FROM SCANNED_ASSETS WHERE MT5_LOGIN = %S AND SYMBOL_PAIR = %S")}
        tel_del = {p[1] for q, p in executed if q.strip().upper().startswith("DELETE FROM SMC_TELEMETRY WHERE MT5_LOGIN = %S AND SYMBOL_PAIR = %S")}

        self.assertEqual(fvg_del, {"US30", "NAS100"})
        self.assertEqual(scan_del, {"US30/NAS100", "NAS100/US30"})
        self.assertEqual(tel_del, {"US30/NAS100", "NAS100/US30"})
        self.assertNotIn("GER40/US30", scan_del)
        self.assertNotIn("XAUUSD/XAUUSD", scan_del)

    def test_signal_only_live_tp1_progress_state_and_us30_tp1_plus_be_reason(self):
        import database
        import main

        open_t = datetime.datetime(2026, 12, 11, 7, 25, 4)
        # Replicate Dec 11 US30 SELL (#1093): entry 48987.00, SL 49052.50, TP1 48865.45, TP2 48800.95, 0.79 lots (0.40 + 0.39)
        bar_tp1 = [
            {"time": int(datetime.datetime(2026, 12, 11, 8, 25, 0, tzinfo=datetime.timezone.utc).timestamp()), "low": 48837.0, "high": 48894.0},
        ]
        sim_state_open = {}
        with patch.object(main, "mt5_epoch_to_utc_naive", side_effect=lambda ts, sym: datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).replace(tzinfo=None)), \
             patch.object(main, "_compute_signal_mode_profit", side_effect=lambda sym, is_long, vol, ep, cp: round(vol * ((cp - ep) if is_long else (ep - cp)), 2)):
            st1, px1, pnl1, rsn1 = main._simulate_signal_only_lifecycle(
                sym_resolved="US30",
                is_long=False,
                lots_val=0.79,
                entry_val=48987.00,
                sl_val=49052.50,
                tp1_val=48865.45,
                tp_val=48800.95,
                rates=bar_tp1,
                sig_open_utc=open_t,
                tick=None,
                be_trigger_usd=72.0,
                is_be_enabled=True,
                be_buf=2.00,
                digits=2,
                can_split=True,
                lots_tp1=0.40,
                lots_tp2=0.39,
                state_out=sim_state_open,
            )
        self.assertIsNone(st1)
        self.assertTrue(sim_state_open["tp1_booked"])
        self.assertTrue(sim_state_open["be_locked"])
        self.assertAlmostEqual(sim_state_open["tp1_pnl_usd"], 48.62, places=2)
        self.assertAlmostEqual(sim_state_open["active_sl"], 48985.00, places=2)

        # Bar 2 hits BE at 48985.00 -> exits with combined +49.40 and explicit TP1 + BE Exit reason
        bars_closed = bar_tp1 + [
            {"time": int(datetime.datetime(2026, 12, 11, 8, 36, 0, tzinfo=datetime.timezone.utc).timestamp()), "low": 48968.0, "high": 48985.0},
        ]
        sim_state_closed = {}
        with patch.object(main, "mt5_epoch_to_utc_naive", side_effect=lambda ts, sym: datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).replace(tzinfo=None)), \
             patch.object(main, "_compute_signal_mode_profit", side_effect=lambda sym, is_long, vol, ep, cp: round(vol * ((cp - ep) if is_long else (ep - cp)), 2)):
            st2, px2, pnl2, rsn2 = main._simulate_signal_only_lifecycle(
                sym_resolved="US30",
                is_long=False,
                lots_val=0.79,
                entry_val=48987.00,
                sl_val=49052.50,
                tp1_val=48865.45,
                tp_val=48800.95,
                rates=bars_closed,
                sig_open_utc=open_t,
                tick=None,
                be_trigger_usd=72.0,
                is_be_enabled=True,
                be_buf=2.00,
                digits=2,
                can_split=True,
                lots_tp1=0.40,
                lots_tp2=0.39,
                state_out=sim_state_closed,
            )
        self.assertEqual(st2, "TP_HIT")
        self.assertAlmostEqual(px2, 48985.00, places=2)
        self.assertAlmostEqual(pnl2, 49.40, places=2)
        self.assertIn("48865.45", rsn2)
        self.assertIn("48985.00", rsn2)

        # Verify record_signal_tp1_hit SQL fires atomically once
        queries = []

        class CurMock:
            rowcount = 1
            def execute(self, q, p=()):
                queries.append((q, p))
            def close(self):
                pass

        class ConnMock:
            def cursor(self):
                return CurMock()
            def commit(self):
                pass
            def close(self):
                pass

        with patch.object(database, "get_connection", return_value=ConnMock()):
            ok = database.record_signal_tp1_hit(1093, 48.62)
        self.assertTrue(ok)
        self.assertTrue(any("tp1_hit = TRUE" in q and "COALESCE(tp1_hit, FALSE) = FALSE" in q for q, _ in queries))

    def test_live_price_ticker_batch_dedup_and_pause(self):
        import main
        import data_ingestion

        # 1. Verify nested mt5_lifecycle_pause pauses and cleanly unpauses
        self.assertFalse(data_ingestion.is_mt5_lifecycle_paused())
        with data_ingestion.mt5_lifecycle_pause():
            self.assertTrue(data_ingestion.is_mt5_lifecycle_paused())
            with data_ingestion.mt5_lifecycle_pause():
                self.assertTrue(data_ingestion.is_mt5_lifecycle_paused())
            self.assertTrue(data_ingestion.is_mt5_lifecycle_paused())
        self.assertFalse(data_ingestion.is_mt5_lifecycle_paused())

        # 2. Verify collect_mt5_live_ticks ignores paused/mismatched login & crypto, deduplicates symbols
        targets = {
            "XAUUSD/XAUUSD": ("XAUUSD.x", "XAUUSD.x", "metals", "metals"),
            "GER40/GER40": ("GER40", "GER40", "indices", "indices"),
            "BTCUSD/ETHUSD": ("BTCUSD", "ETHUSD", "crypto", "crypto"),
        }
        tick_calls = []

        def fake_tick(sym):
            tick_calls.append(sym)
            if sym == "XAUUSD.x":
                return types.SimpleNamespace(bid=2650.10, ask=2650.30, last=0.0)
            if sym == "GER40":
                return types.SimpleNamespace(bid=26750.0, ask=26752.0, last=0.0)
            return None

        with patch.object(main.mt5, "account_info", return_value=types.SimpleNamespace(login=530316)), \
             patch.object(main.mt5, "symbol_info_tick", side_effect=fake_tick):
            with data_ingestion.mt5_lifecycle_pause():
                self.assertEqual(main.collect_mt5_live_ticks(530316, targets), {})
            self.assertEqual(main.collect_mt5_live_ticks(649570, targets), {})
            tick_calls.clear()
            got = main.collect_mt5_live_ticks(530316, targets)
        self.assertEqual(sorted(tick_calls), ["GER40", "XAUUSD.x"])
        self.assertEqual(got, {"GER40/GER40": (26751.0, 26751.0), "XAUUSD/XAUUSD": (2650.2, 2650.2)})

        # 3. Verify _flush_live_price_ticks sends 1 ordered batch, skips unchanged, throttles missing rows
        executed = []

        class TickCur:
            def execute(self, q, params=()):
                executed.append((q, list(params)))
            def fetchall(self):
                return [("XAUUSD/XAUUSD",)]  # Simulate GER40/GER40 row not yet inserted
            def close(self):
                pass

        class TickConn:
            autocommit = True
            def cursor(self):
                return TickCur()

        last_sent = {}
        retry_after = {}
        count1 = main._flush_live_price_ticks(TickConn(), 530316, got, last_sent, retry_after, now_ts=100.0)
        self.assertEqual(count1, 1)
        self.assertEqual(len(executed), 1)
        self.assertIn("RETURNING sa.symbol_pair", executed[0][0])
        self.assertEqual(last_sent[(530316, "XAUUSD/XAUUSD")], (2650.2, 2650.2))
        self.assertEqual(retry_after[(530316, "GER40/GER40")], 102.0)

        # Unchanged prices & throttled missing row -> 0 DB queries!
        count2 = main._flush_live_price_ticks(TickConn(), 530316, got, last_sent, retry_after, now_ts=100.5)
        self.assertEqual(count2, 0)
        self.assertEqual(len(executed), 1)

        # 4. Verify _open_autocommit_tick_connection commits open setup tx before enabling autocommit
        class InTxConn:
            def __init__(self):
                self.in_tx = True
                self._autocommit = False

            def commit(self):
                self.in_tx = False

            @property
            def autocommit(self):
                return self._autocommit

            @autocommit.setter
            def autocommit(self, val):
                if self.in_tx:
                    raise RuntimeError("set_session cannot be used inside a transaction")
                self._autocommit = val

        opened = main._open_autocommit_tick_connection(InTxConn)
        self.assertFalse(opened.in_tx)
        self.assertTrue(opened.autocommit)


if __name__ == "__main__":
    unittest.main(verbosity=2)
