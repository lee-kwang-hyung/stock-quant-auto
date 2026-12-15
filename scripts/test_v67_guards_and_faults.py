"""
v6.7 5대 영구 지침(승인 한도 · Walk-Forward 분할 · 장애/예외 시험 · 선조회 재시도 · 4단계 감사 로그) 전용 검증 스위트.
실행 방법: python scripts/test_v67_guards_and_faults.py
"""
import datetime as dt
import json
import pathlib
import sys
import tempfile

import numpy as np
import pandas as pd

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import execution_guard as eg
import kis_paper_trader as kpt
import backtester as bt


def test_1_approved_limits_and_atr_sizing():
    """1. [원칙 1] 승인 한도 로드·모의모드 강제 및 ATR 변동성 사이징 검증."""
    limits = eg.load_approved_limits(ROOT / "config/approved_limits.json")
    assert limits["mode"] == "paper" and limits["live_trading_approved"] is False
    assert limits["daily_loss_limit_pct"] == -2.5
    # 변동성이 큰 종목(ATR 6%)은 안정 종목(ATR 2%)보다 투입 금액이 작아야 함
    alloc_low_vol = eg.compute_atr_risk_allocation(10_000_000, 10_000_000, 0.22, 2_500_000, -4.0, 1.5, atr_pct=2.0)
    alloc_high_vol = eg.compute_atr_risk_allocation(10_000_000, 10_000_000, 0.22, 2_500_000, -4.0, 1.5, atr_pct=6.0)
    assert alloc_high_vol < alloc_low_vol <= 2_200_000


def test_2_daily_loss_limit_blocks_new_buys():
    """2. [원칙 1·5] 일일 손실 한도(-2.5%) 도달 시 당일 신규 매수 차단 검증."""
    ledger = {"initial_cash": 10_000_000, "cash": 10_000_000, "positions": {}, "trades": []}
    b1, r1 = eg.update_daily_loss_guard(ledger, 10_000_000, "2026-12-11", -2.5)
    assert b1 is False and r1 == 0.0
    b2, r2 = eg.update_daily_loss_guard(ledger, 9_700_000, "2026-12-11", -2.5)
    assert b2 is True and r2 == -3.0
    # 다음 영업일 자동 해제
    b3, r3 = eg.update_daily_loss_guard(ledger, 9_700_000, "2026-12-14", -2.5)
    assert b3 is False and r3 == 0.0


def test_3_stale_feed_blocks_during_market_hours():
    """3. [원칙 4] 장중 시세 지연(25분 초과) 감지 및 신규 매수 차단 검증."""
    now_dt = dt.datetime(2026, 12, 11, 10, 30)
    ok_fresh, age1, _ = eg.check_feed_freshness("2026-12-11 10:20 KST", now_dt, max_age_minutes=25)
    assert ok_fresh is True and age1 == 10.0
    ok_stale, age2, _ = eg.check_feed_freshness("2026-12-11 09:50 KST", now_dt, max_age_minutes=25)
    assert ok_stale is False and age2 == 40.0


def test_4_partial_fill_and_4stage_audit_log():
    """4. [원칙 3·5] 부분체결(PARTIAL_FILL) 및 4단계 감사 로그(JSONL) 기록 검증."""
    class PartialClient:
        def place_market_order(self, side, code, qty):
            return {"rt_cd": "0", "output": {"ODNO": "00012345", "tot_ccld_qty": "4"}}

    with tempfile.TemporaryDirectory() as td:
        log_p = pathlib.Path(td) / "order_audit_log.jsonl"
        logger = eg.OrderAuditLogger(log_p)
        od = {"side": "BUY", "code": "005930", "name": "삼성전자", "qty": 10, "price": 60000, "reason": "테스트"}
        res = eg.safe_execute_order(PartialClient(), od, logger=logger, ts_kst="2026-12-11 10:00:00 KST")
        assert res["status"] == "PARTIAL_FILL" and res["filled_qty"] == 4
        lines = [json.loads(x) for x in log_p.read_text(encoding="utf-8").splitlines()]
        stages = [x["stage"] for x in lines]
        assert stages == ["SIGNAL", "SUBMITTED", "PARTIAL_FILL"]


def test_5_order_rejected_handling():
    """5. [원칙 3] 주문 거절(rt_cd != 0) 시 체결 0건 및 REJECTED 기록 검증."""
    class RejectClient:
        def place_market_order(self, side, code, qty):
            return {"rt_cd": "1", "msg_cd": "APBK0952", "msg1": "주문가능금액 초과"}

    with tempfile.TemporaryDirectory() as td:
        log_p = pathlib.Path(td) / "order_audit_log.jsonl"
        logger = eg.OrderAuditLogger(log_p)
        od = {"side": "BUY", "code": "005930", "name": "삼성전자", "qty": 10, "price": 60000, "reason": "테스트"}
        res = eg.safe_execute_order(RejectClient(), od, logger=logger)
        assert res["status"] == "REJECTED" and res["filled_qty"] == 0
        stages = [e["stage"] for e in logger.events]
        assert stages == ["SIGNAL", "REJECTED"]


def test_6_timeout_inquiry_blocks_duplicate_retry():
    """6. [원칙 3·4] 응답 지연/타임아웃 시 선조회로 이미 접수 확인 -> 중복 재전송 원천 차단 검증."""
    class TimeoutAlreadyAcceptedClient:
        def __init__(self):
            self.place_calls = 0
            self.inquire_calls = 0
        def place_market_order(self, side, code, qty):
            self.place_calls += 1
            raise TimeoutError("Read timed out")
        def inquire_daily_orders(self, code="", side=""):
            self.inquire_calls += 1
            return [{"pdno": code, "odno": "00099999", "tot_ccld_qty": "10"}]

    c = TimeoutAlreadyAcceptedClient()
    with tempfile.TemporaryDirectory() as td:
        logger = eg.OrderAuditLogger(pathlib.Path(td) / "audit.jsonl")
        od = {"side": "BUY", "code": "005930", "name": "삼성전자", "qty": 10, "price": 60000, "reason": "타임아웃"}
        res = eg.safe_execute_order(c, od, logger=logger)
        assert c.place_calls == 1, "이미 접수된 주문은 절대 재전송하면 안 됨"
        assert c.inquire_calls == 1
        assert res["status"] == "FILLED" and res["filled_qty"] == 10


def test_7_timeout_inquiry_confirmed_missing_retries_once():
    """7. [원칙 3·4] 응답 지연 후 선조회로 미접수 확정 -> 1회만 안전 재전송 검증."""
    class TimeoutMissingThenSuccessClient:
        def __init__(self):
            self.place_calls = 0
            self.inquire_calls = 0
        def place_market_order(self, side, code, qty):
            self.place_calls += 1
            if self.place_calls == 1:
                raise TimeoutError("Read timed out")
            return {"rt_cd": "0", "output": {"ODNO": "00077777", "tot_ccld_qty": str(qty)}}
        def inquire_daily_orders(self, code="", side=""):
            self.inquire_calls += 1
            return []  # 미접수 확정

    c = TimeoutMissingThenSuccessClient()
    with tempfile.TemporaryDirectory() as td:
        logger = eg.OrderAuditLogger(pathlib.Path(td) / "audit.jsonl")
        od = {"side": "BUY", "code": "005930", "name": "삼성전자", "qty": 10, "price": 60000, "reason": "미접수재시도"}
        res = eg.safe_execute_order(c, od, logger=logger)
        assert c.inquire_calls == 1 and c.place_calls == 2
        assert res["status"] == "FILLED" and res["filled_qty"] == 10


def test_8_emergency_stop_policies():
    """8. [원칙 5] 비상정지 시 미체결 취소 및 사전 규칙(hold_with_stop / liquidate_all) 집행 검증."""
    class MockClient:
        def __init__(self):
            self.cancelled = False
            self.sold = []
        def cancel_open_orders(self):
            self.cancelled = True
            return 2
        def place_market_order(self, side, code, qty):
            self.sold.append((side, code, qty))
            return {"rt_cd": "0", "output": {"ODNO": "EM01", "tot_ccld_qty": str(qty)}}

    positions = {"005930": {"name": "삼성전자", "qty": 10, "avg_price": 60000, "cur_price": 59000}}
    prices = {"005930": 59000}

    c1 = MockClient()
    r1 = eg.handle_emergency_stop(c1, positions, prices, {"enabled": True, "cancel_open_orders": True, "positions_action": "hold_with_stop"})
    assert c1.cancelled is True and r1["cancelled_open_orders"] == 2 and len(r1["executed_orders"]) == 0

    c2 = MockClient()
    r2 = eg.handle_emergency_stop(c2, positions, prices, {"enabled": True, "cancel_open_orders": True, "positions_action": "liquidate_all"})
    assert c2.cancelled is True and len(r2["executed_orders"]) == 1 and c2.sold == [("SELL", "005930", 10)]


def test_9_restart_recovery_idempotency():
    """9. [원칙 3] 프로세스 재시작 후 원장 복원 및 당일 동일 종목 중복 매수 차단 검증."""
    ledger = {"initial_cash": 10_000_000, "cash": 10_000_000, "positions": {}, "trades": [], "wins": 0, "losses": 0}
    od = [{"side": "BUY", "code": "005930", "name": "삼성전자", "qty": 10, "price": 60000, "reason": "1차 매수"}]
    ledger, _ = kpt.apply_orders_to_local_ledger(ledger, od, {"005930": 60000}, "2026-12-11 09:30 KST")
    # 재시작 시 저장된 ledger에서 bought_today_codes 복원
    restarted_blocked = set(ledger.get("bought_today_codes") or [])
    assert "005930" in restarted_blocked
    cands = [{"market": "KR", "symbol": "005930.KS", "name": "삼성전자", "status": "buy", "score": 88, "price_num": 60000, "ret_1d": 1.0, "trust_label": "우량"}]
    orders_after_restart = kpt.plan_paper_orders(
        ledger["cash"], {}, cands, {"005930": 60000},
        kr_regime="강세장", today_date="2026-12-11", now_hhmm="10:00",
        blocked_buy_codes=restarted_blocked,
    )
    assert len(orders_after_restart) == 0


def test_10_walk_forward_train_test_split():
    """10. [원칙 2] Walk-Forward 학습(60%) / 미노출 검증(40%) 분할 백테스트 검증."""
    rng = np.random.default_rng(2026)
    dates = pd.bdate_range("2024-01-01", periods=320)
    kr_items = [
        {"symbol": "005930.KS", "name": "삼성전자", "sector": "반도체"},
        {"symbol": "000660.KS", "name": "SK하이닉스", "sector": "반도체"},
        {"symbol": "005380.KS", "name": "현대차", "sector": "자동차"},
    ]
    kr_dfs = {}
    for item in kr_items:
        rets = rng.normal(0.0005, 0.015, size=len(dates))
        close = 50000.0 * np.cumprod(1.0 + rets)
        kr_dfs[item["symbol"]] = pd.DataFrame({
            "Open": close * 0.998,
            "High": close * 1.012,
            "Low": close * 0.988,
            "Close": close,
            "Volume": np.full(len(dates), 1_000_000.0),
        }, index=dates)
    res = bt.backtest_walk_forward_split(kr_items, kr_dfs, {}, train_ratio=0.60)
    assert "train_in_sample" in res and "test_out_of_sample" in res
    assert res["train_in_sample"]["end_date"] < res["test_out_of_sample"]["start_date"]
    assert res["slippage_pct"] == 0.3




def test_11_exit_only_blocks_afternoon_buys():
    """11. [v6.7 저회전] EXIT_ONLY=1 오후 점검 시 신규 매수 차단 및 보유 손절 매도 허용 검증."""
    import os
    with tempfile.TemporaryDirectory() as td:
        td_p = pathlib.Path(td)
        feed_p = td_p / "live_feed.json"
        ledger_p = td_p / "paper_ledger.json"
        summary_p = td_p / "paper_summary.json"
        ledger_p.write_text(json.dumps({
            "initial_cash": 10_000_000,
            "cash": 8_000_000,
            "positions": {
                "000660": {"code": "000660", "name": "SK하이닉스", "qty": 10, "avg_price": 200000, "cur_price": 190000, "entry_date": "2026-12-10", "peak_ret_pct": 0.0, "half_sold": False}
            },
            "trades": [], "wins": 0, "losses": 0,
        }), encoding="utf-8")
        feed_p.write_text(json.dumps({
            "encrypted": False,
            "payload": {
                "updated_kst": "2026-12-15 14:45 KST",
                "market_regime": {"KR": {"regime": "강세장"}},
                "watchlist": [
                    {"market": "KR", "symbol": "005930.KS", "name": "삼성전자", "price_num": 60000, "sector": "반도체"},
                    {"market": "KR", "symbol": "000660.KS", "name": "SK하이닉스", "price_num": 190000, "sector": "반도체"},
                ],
                "recommendations": [
                    {"market": "KR", "symbol": "005930.KS", "name": "삼성전자", "status": "buy", "score": 90, "price_num": 60000, "ret_1d": 1.2, "trust_label": "우량", "sector": "반도체"},
                ],
            },
        }), encoding="utf-8")

        prev_env = {k: os.environ.get(k) for k in ("EXIT_ONLY", "FORCE_RUN_HOLIDAY", "KIS_PAPER_APP_KEY", "KIS_PAPER_APP_SECRET", "KIS_PAPER_ACCOUNT_NO")}
        try:
            os.environ["EXIT_ONLY"] = "1"
            os.environ["FORCE_RUN_HOLIDAY"] = "1"
            for k in ("KIS_PAPER_APP_KEY", "KIS_PAPER_APP_SECRET", "KIS_PAPER_ACCOUNT_NO"):
                os.environ.pop(k, None)
            kpt.run_paper_autotrader(feed_path=feed_p, ledger_path=ledger_p, summary_path=summary_p)
            after = json.loads(ledger_p.read_text(encoding="utf-8"))
            assert "000660" not in after["positions"], "손절(-5%) 매도는 EXIT_ONLY=1에서도 실행되어야 함"
            assert "005930" not in after["positions"], "신규 매수는 EXIT_ONLY=1에서 차단되어야 함"
        finally:
            for k, v in prev_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


def run_all():
    tests = [
        test_1_approved_limits_and_atr_sizing,
        test_2_daily_loss_limit_blocks_new_buys,
        test_3_stale_feed_blocks_during_market_hours,
        test_4_partial_fill_and_4stage_audit_log,
        test_5_order_rejected_handling,
        test_6_timeout_inquiry_blocks_duplicate_retry,
        test_7_timeout_inquiry_confirmed_missing_retries_once,
        test_8_emergency_stop_policies,
        test_9_restart_recovery_idempotency,
        test_10_walk_forward_train_test_split,
        test_11_exit_only_blocks_afternoon_buys,
    ]
    for fn in tests:
        fn()
        print(f"[PASS] {fn.__name__}")
    print(f"ALL {len(tests)}/{len(tests)} V6.7 GUARDS & FAULT-INJECTION TESTS PASSED")


if __name__ == "__main__":
    run_all()
