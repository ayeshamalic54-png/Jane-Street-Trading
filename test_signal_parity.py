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


if __name__ == "__main__":
    unittest.main(verbosity=2)
