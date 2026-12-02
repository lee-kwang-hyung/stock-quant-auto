"""
v6.6 모의 자동매매 엔진(scripts/kis_paper_trader.py) 전용 자체 검증 스크립트.
- 기존 scripts/self_test.py(23개 통합 검증)를 덮어쓰지 않고 독립 실행할 수 있습니다.
- 실행 방법: python scripts/test_kis_paper_trader.py
"""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import kis_paper_trader as kpt


def test_safety_locks():
    """1. 실계좌 주문 원천 차단 및 모의투자 도메인·TR_ID 고정 검증."""
    assert kpt.PAPER_BASE_URL == "https://openapivts.koreainvestment.com:29443"
    assert ":9443" not in kpt.PAPER_BASE_URL
    assert kpt.TR_BUY_PAPER == "VTTC0012U"
    assert kpt.TR_SELL_PAPER == "VTTC0011U"
    assert kpt.TR_BALANCE_PAPER == "VTTC8434R"
    for tr in (kpt.TR_BUY_PAPER, kpt.TR_SELL_PAPER, kpt.TR_BALANCE_PAPER):
        assert tr.startswith("VTTC") and not tr.startswith("TTTC")


def test_dynamic_regime_buying():
    """2. [v6.6] 국면별 엄격 진입 문턱(상승 72+/혼조 76+/약세 82+)·혼조장 비중 45%·급등/주의 차단 검증."""
    cands = [
        {"market": "KR", "symbol": "005930.KS", "name": "삼성전자", "status": "buy", "score": 84, "price_num": 60000, "change_pct": 1.2, "trust_label": "우량"},
        {"market": "KR", "symbol": "000660.KS", "name": "SK하이닉스", "status": "watch", "score": 86, "price_num": 180000, "change_pct": 2.0, "trust_label": "우량"},
        {"market": "KR", "symbol": "035420.KS", "name": "NAVER", "status": "buy", "score": 77, "price_num": 200000, "change_pct": 0.8, "trust_label": "우량"},
        {"market": "KR", "symbol": "051910.KS", "name": "LG화학", "status": "buy", "score": 73, "price_num": 300000, "change_pct": 0.5, "trust_label": "우량"},
        {"market": "KR", "symbol": "005380.KS", "name": "현대차", "status": "buy", "score": 88, "price_num": 240000, "change_pct": 1.0, "trust_label": "주의"},
        {"market": "KR", "symbol": "035720.KS", "name": "카카오", "status": "buy", "score": 88, "price_num": 40000, "change_pct": 9.5, "trust_label": "우량"},
    ]
    prices = {"005930": 60000, "000660": 180000, "035420": 200000, "051910": 300000, "005380": 240000, "035720": 40000}

    bear_orders = kpt.plan_paper_orders(10_000_000, {}, cands, prices, kr_regime="약세 주의", today_date="2026-11-27")
    assert len(bear_orders) == 2
    assert {o["code"] for o in bear_orders} == {"005930", "000660"}
    assert all(o["qty"] * o["price"] <= 1_000_000 for o in bear_orders)

    side_orders = kpt.plan_paper_orders(10_000_000, {}, cands, prices, kr_regime="혼조세", today_date="2026-11-27")
    assert len(side_orders) == 3
    assert {o["code"] for o in side_orders} == {"005930", "000660", "035420"}
    assert all(o["qty"] * o["price"] <= 1_500_000 for o in side_orders)

    bull_orders = kpt.plan_paper_orders(10_000_000, {}, cands, prices, kr_regime="강세장", today_date="2026-11-27")
    assert len(bull_orders) == 4
    assert {o["code"] for o in bull_orders} == {"005930", "000660", "035420", "051910"}
    assert all(o["qty"] * o["price"] <= 2_200_000 for o in bull_orders)


def test_stop_loss_normal_and_bear():
    """3. [v6.6] 타이트 원금 방어 손절(-4.0% 일반 / -3.5% 약세장) 검증."""
    pos = {"005930": {"name": "삼성전자", "qty": 20, "avg_price": 100000, "cur_price": 96400, "entry_date": "2026-11-25"}}
    o_bear = kpt.plan_paper_orders(5_000_000, dict(pos), [], {"005930": 96400}, kr_regime="약세 주의", today_date="2026-11-27")
    assert len(o_bear) == 1 and o_bear[0]["side"] == "SELL" and "손절" in o_bear[0]["reason"]

    o_side_hold = kpt.plan_paper_orders(5_000_000, dict(pos), [], {"005930": 96400}, kr_regime="혼조세", today_date="2026-11-27")
    assert len(o_side_hold) == 0

    o_side_sl = kpt.plan_paper_orders(5_000_000, dict(pos), [], {"005930": 95900}, kr_regime="혼조세", today_date="2026-11-27")
    assert len(o_side_sl) == 1 and o_side_sl[0]["side"] == "SELL" and "손절" in o_side_sl[0]["reason"]


def test_take_profit_and_trailing_lock():
    """4. [v6.6] +7% 절반 익절, +15% 전량 익절, +6%/-3%p 트레일링, 1차 익절 후 +2.5% 방어 검증."""
    p1 = {"005930": {"name": "삼성전자", "qty": 20, "avg_price": 100000, "cur_price": 107200, "entry_date": "2026-11-25"}}
    o1 = kpt.plan_paper_orders(5_000_000, p1, [], {"005930": 107200}, kr_regime="혼조세", today_date="2026-11-27")
    assert len(o1) == 1 and o1[0]["qty"] == 10 and "1차 목표 절반 익절" in o1[0]["reason"]

    p2 = {"005930": {"name": "삼성전자", "qty": 10, "avg_price": 100000, "cur_price": 115200, "half_sold": True, "entry_date": "2026-11-25"}}
    o2 = kpt.plan_paper_orders(5_000_000, p2, [], {"005930": 115200}, kr_regime="혼조세", today_date="2026-11-27")
    assert len(o2) == 1 and o2[0]["qty"] == 10 and "2차 목표 전량 익절" in o2[0]["reason"]

    p3 = {"005930": {"name": "삼성전자", "qty": 20, "avg_price": 100000, "cur_price": 103500, "peak_ret_pct": 6.8, "entry_date": "2026-11-25"}}
    o3 = kpt.plan_paper_orders(5_000_000, p3, [], {"005930": 103500}, kr_regime="혼조세", today_date="2026-11-27")
    assert len(o3) == 1 and o3[0]["qty"] == 20 and "수익 잠금 트레일링" in o3[0]["reason"]

    p4 = {"005930": {"name": "삼성전자", "qty": 10, "avg_price": 100000, "cur_price": 102400, "half_sold": True, "entry_date": "2026-11-25"}}
    o4 = kpt.plan_paper_orders(5_000_000, p4, [], {"005930": 102400}, kr_regime="혼조세", today_date="2026-11-27")
    assert len(o4) == 1 and o4[0]["qty"] == 10 and "1차 익절 후 수익 방어" in o4[0]["reason"]


def test_stagnant_rotation_and_signal_exit():
    """5. [v6.6] 15일 이상 정체 종목 교체 및 추세 붕괴(38점 미만 & +0.5%+) 선제 방어 검증."""
    p_12d = {"005930": {"name": "삼성전자", "qty": 20, "avg_price": 100000, "cur_price": 100500, "entry_date": "2026-11-15"}}
    o_12d = kpt.plan_paper_orders(5_000_000, p_12d, [], {"005930": 100500}, kr_regime="혼조세", today_date="2026-11-27")
    assert len(o_12d) == 0

    p_stag = {"005930": {"name": "삼성전자", "qty": 20, "avg_price": 100000, "cur_price": 100500, "entry_date": "2026-11-11"}}
    o_stag = kpt.plan_paper_orders(5_000_000, p_stag, [], {"005930": 100500}, kr_regime="혼조세", today_date="2026-11-27")
    assert len(o_stag) == 1 and "정체 종목 자금 회전" in o_stag[0]["reason"]

    p_weak = {"005930": {"name": "삼성전자", "qty": 20, "avg_price": 100000, "cur_price": 100800, "entry_date": "2026-11-25"}}
    c_weak = [{"market": "KR", "symbol": "005930.KS", "name": "삼성전자", "status": "sell", "score": 35, "price_num": 100800}]
    o_weak = kpt.plan_paper_orders(5_000_000, p_weak, c_weak, {"005930": 100800}, kr_regime="혼조세", today_date="2026-11-27")
    assert len(o_weak) == 1 and "신호 약화 선제 방어" in o_weak[0]["reason"]


def test_local_ledger_accounting():
    """6. 로컬 원장 수수료·세금 공제, 승률 계산, 보유일·최고수익률 기록 검증."""
    ledger = {"initial_cash": 10_000_000, "cash": 10_000_000, "positions": {}, "trades": [], "wins": 0, "losses": 0}
    buy_orders = [{"side": "BUY", "code": "005930", "name": "삼성전자", "qty": 20, "price": 100000, "reason": "테스트 매수"}]
    ledger, summary = kpt.apply_orders_to_local_ledger(ledger, buy_orders, {"005930": 100000}, "2026-11-27 10:00 KST")
    assert "005930" in ledger["positions"]
    assert ledger["positions"]["005930"]["entry_date"] == "2026-11-27"
    assert ledger["cash"] < 8_000_000

    sell_orders = [{"side": "SELL", "code": "005930", "name": "삼성전자", "qty": 20, "price": 108000, "reason": "테스트 익절"}]
    ledger, summary = kpt.apply_orders_to_local_ledger(ledger, sell_orders, {"005930": 108000}, "2026-11-28 10:00 KST")
    assert len(ledger["positions"]) == 0
    assert summary["closed_trades"] == 1
    assert summary["win_rate"] == 100.0
    assert summary["total_return_pct"] > 0


def test_opening_window_blocks_buy_allows_sell():
    """7. [v6.3] 09:00~09:15 장 초반 신규 매수 차단 및 손절/익절 매도 허용 검증."""
    cands = [
        {"market": "KR", "symbol": "005930.KS", "name": "삼성전자", "status": "buy", "score": 80, "price_num": 60000, "change_pct": 1.0, "trust_label": "우량", "sector": "반도체"},
    ]
    pos_sl = {"000660": {"name": "SK하이닉스", "qty": 10, "avg_price": 100000, "cur_price": 95000, "entry_date": "2026-11-25"}}
    prices = {"005930": 60000, "000660": 95000}

    o_0905 = kpt.plan_paper_orders(10_000_000, dict(pos_sl), cands, prices, kr_regime="혼조세", today_date="2026-11-27", now_hhmm="09:05")
    assert len(o_0905) == 1 and o_0905[0]["side"] == "SELL" and o_0905[0]["code"] == "000660"

    o_0915 = kpt.plan_paper_orders(10_000_000, dict(pos_sl), cands, prices, kr_regime="혼조세", today_date="2026-11-27", now_hhmm="09:15")
    sides = {o["side"] for o in o_0915}
    assert sides == {"SELL", "BUY"}


def test_sector_diversification_limit():
    """8. [v6.3] 동일 섹터 최대 2종목 분산 제한 검증."""
    cands = [
        {"market": "KR", "symbol": "005930.KS", "name": "삼성전자", "status": "buy", "score": 85, "price_num": 60000, "change_pct": 1.0, "trust_label": "우량", "sector": "반도체"},
        {"market": "KR", "symbol": "000660.KS", "name": "SK하이닉스", "status": "buy", "score": 82, "price_num": 180000, "change_pct": 1.2, "trust_label": "우량", "sector": "반도체"},
        {"market": "KR", "symbol": "042700.KS", "name": "한미반도체", "status": "buy", "score": 80, "price_num": 100000, "change_pct": 1.5, "trust_label": "우량", "sector": "반도체"},
        {"market": "KR", "symbol": "005380.KS", "name": "현대차", "status": "buy", "score": 78, "price_num": 240000, "change_pct": 0.9, "trust_label": "우량", "sector": "자동차"},
    ]
    prices = {"005930": 60000, "000660": 180000, "042700": 100000, "005380": 240000}
    orders = kpt.plan_paper_orders(10_000_000, {}, cands, prices, kr_regime="혼조세", today_date="2026-11-27", now_hhmm="10:05")
    codes = {o["code"] for o in orders}
    assert codes == {"005930", "000660", "005380"}


def test_weekly_circuit_breaker():
    """9. [v6.3] 주간 누적 손실 -5% 서킷브레이커 발동 및 차주 자동 해제 검증."""
    ledger = {"initial_cash": 10_000_000, "cash": 10_000_000, "positions": {}, "trades": []}
    cb1, ret1 = kpt._update_weekly_circuit_breaker(ledger, 10_000_000, "2026-11-23")
    assert cb1 is False and ret1 == 0.0

    cb2, ret2 = kpt._update_weekly_circuit_breaker(ledger, 9_450_000, "2026-11-25")
    assert cb2 is True and ret2 == -5.5

    cands = [{"market": "KR", "symbol": "005930.KS", "name": "삼성전자", "status": "buy", "score": 85, "price_num": 60000, "change_pct": 1.0, "trust_label": "우량"}]
    orders_blocked = kpt.plan_paper_orders(9_450_000, {}, cands, {"005930": 60000}, kr_regime="혼조세", today_date="2026-11-25", now_hhmm="10:05", allow_new_buys=not cb2)
    assert len(orders_blocked) == 0

    cb3, ret3 = kpt._update_weekly_circuit_breaker(ledger, 9_450_000, "2026-11-30")
    assert cb3 is False and ret3 == 0.0


def test_intraday_crash_filter_and_daily_idempotency():
    """10. [v6.4] 당일 -4% 이하 급락주 진입 차단 및 당일 동일 종목 중복 매수 방지(멱등성) 검증."""
    cands = [
        {"market": "KR", "symbol": "005930.KS", "name": "급락악재주", "status": "buy", "score": 88, "price_num": 60000, "change_pct": -5.2, "trust_label": "우량"},
        {"market": "KR", "symbol": "000660.KS", "name": "중복매수대상", "status": "buy", "score": 85, "price_num": 150000, "change_pct": 1.1, "trust_label": "우량"},
        {"market": "KR", "symbol": "005380.KS", "name": "정상우량주", "status": "buy", "score": 80, "price_num": 240000, "change_pct": 0.8, "trust_label": "우량"},
    ]
    prices = {"005930": 60000, "000660": 150000, "005380": 240000}
    orders = kpt.plan_paper_orders(
        10_000_000, {}, cands, prices, kr_regime="혼조세",
        today_date="2026-11-28", now_hhmm="10:05", blocked_buy_codes={"000660"},
    )
    codes = {o["code"] for o in orders}
    assert codes == {"005380"}, f"Expected only 005380, got {codes}"


def test_krx_holiday_guard():
    """11. [v6.5] 한국 증시 휴장일(주말·법정공휴일·연말 휴장일) 사전 차단 검증."""
    assert kpt.is_krx_holiday("2026-12-25")[0] is True
    assert kpt.is_krx_holiday("2026-12-31")[0] is True
    assert kpt.is_krx_holiday("2026-11-29")[0] is True
    assert kpt.is_krx_holiday("2026-11-30")[0] is False


def test_fail_closed_blocks_fallback_orders():
    """12. [v6.5] KIS API 연결/잔고 조회 실패 시 로컬 폴백 매매 전면 차단(Fail-Closed) 검증."""
    import json, os, tempfile
    with tempfile.TemporaryDirectory() as td:
        td_p = pathlib.Path(td)
        feed_p = td_p / "live_feed.json"
        ledger_p = td_p / "paper_ledger.json"
        summary_p = td_p / "paper_summary.json"
        feed_p.write_text(json.dumps({
            "encrypted": False,
            "payload": {
                "market_regime": {"KR": {"regime": "강세장"}},
                "watchlist": [{"market": "KR", "symbol": "005930.KS", "name": "삼성전자", "price_num": 60000, "sector": "반도체"}],
                "recommendations": [{"market": "KR", "symbol": "005930.KS", "name": "삼성전자", "status": "buy", "score": 88, "price_num": 60000, "ret_1d": 1.0, "trust_label": "우량", "sector": "반도체"}],
            },
        }), encoding="utf-8")

        orig_client = kpt.KisPaperClient
        class FailingClient:
            def __init__(self, *a, **kw): pass
            def authenticate(self): raise RuntimeError("KIS API 500 timeout")

        prev_env = {k: os.environ.get(k) for k in ("KIS_PAPER_APP_KEY", "KIS_PAPER_APP_SECRET", "KIS_PAPER_ACCOUNT_NO", "FORCE_RUN_HOLIDAY")}
        try:
            kpt.KisPaperClient = FailingClient
            os.environ["KIS_PAPER_APP_KEY"] = "dummy_key"
            os.environ["KIS_PAPER_APP_SECRET"] = "dummy_secret"
            os.environ["KIS_PAPER_ACCOUNT_NO"] = "50012345-01"
            os.environ["FORCE_RUN_HOLIDAY"] = "1"
            kpt.run_paper_autotrader(feed_path=feed_p, ledger_path=ledger_p, summary_path=summary_p)
            ledger = json.loads(ledger_p.read_text(encoding="utf-8"))
            assert len(ledger["positions"]) == 0, "Fail-Closed must execute 0 orders on API failure"
            assert len(ledger["trades"]) == 0
            assert "Fail-Closed" in ledger["mode"]
        finally:
            kpt.KisPaperClient = orig_client
            for k, v in prev_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


def test_live_feed_ret_1d_filter():
    """13. [v6.6] live_feed.json 스키마의 ret_1d 키 기반 급등(+8%+)·급락(-4%-) 차단 검증."""
    cands = [
        {"market": "KR", "symbol": "005930.KS", "name": "급등추격주", "status": "buy", "score": 90, "price_num": 60000, "ret_1d": 8.4, "trust_label": "우량"},
        {"market": "KR", "symbol": "000660.KS", "name": "급락악재주", "status": "buy", "score": 90, "price_num": 150000, "ret_1d": -4.5, "trust_label": "우량"},
        {"market": "KR", "symbol": "005380.KS", "name": "정상우량주", "status": "buy", "score": 82, "price_num": 240000, "ret_1d": 1.3, "trust_label": "우량"},
    ]
    prices = {"005930": 60000, "000660": 150000, "005380": 240000}
    orders = kpt.plan_paper_orders(10_000_000, {}, cands, prices, kr_regime="혼조세", today_date="2026-12-02", now_hhmm="10:30")
    assert {o["code"] for o in orders} == {"005380"}


def run_all():
    tests = [
        test_safety_locks,
        test_dynamic_regime_buying,
        test_stop_loss_normal_and_bear,
        test_take_profit_and_trailing_lock,
        test_stagnant_rotation_and_signal_exit,
        test_local_ledger_accounting,
        test_opening_window_blocks_buy_allows_sell,
        test_sector_diversification_limit,
        test_weekly_circuit_breaker,
        test_intraday_crash_filter_and_daily_idempotency,
        test_krx_holiday_guard,
        test_fail_closed_blocks_fallback_orders,
        test_live_feed_ret_1d_filter,
    ]
    for fn in tests:
        fn()
        print(f"[PASS] {fn.__name__}")
    print(f"ALL {len(tests)}/{len(tests)} KIS PAPER TRADER v6.6 TESTS PASSED")


if __name__ == "__main__":
    run_all()
