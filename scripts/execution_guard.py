"""
v6.7 실행 안전 가드 및 4단계 주문 감사 로거 (5대 영구 지침 강제 모듈).
- 원칙 1: config/approved_limits.json 승인 한도 강제 (일일 손실 한도, 1회 최대 주문금, ATR 리스크 사이징)
- 원칙 4: 장중 시세 지연 차단 + 주문 응답 불명확/타임아웃 시 체결 내역 선조회 후 미접수 확정 시에만 1회 재전송
- 원칙 5: 손실 한도 도달 시 신규 진입 차단 + 비상정지 사전 규칙 집행 + 4단계(SIGNAL/SUBMITTED/PARTIAL_FILL/FILLED) JSONL 기록
"""
import datetime as dt
import json
import pathlib

DEFAULT_APPROVED_LIMITS = {
    "version": "6.7",
    "mode": "paper",
    "live_trading_approved": False,
    "approved_by_user": True,
    "daily_loss_limit_pct": -2.5,
    "weekly_loss_limit_pct": -5.0,
    "risk_per_trade_pct": 1.5,
    "max_single_order_krw": 2_500_000,
    "max_same_sector": 2,
    "max_feed_age_minutes": 25,
    "max_positions_by_regime": {"bull": 4, "sideways": 3, "bear": 2},
    "max_weight_by_regime": {"bull": 0.22, "sideways": 0.15, "bear": 0.10},
    "gap_filter": {"min_day_change_pct": -4.0, "max_day_change_pct": 8.0},
    "emergency_stop_policy": {
        "enabled": False,
        "cancel_open_orders": True,
        "positions_action": "hold_with_stop",
    },
}


def load_approved_limits(config_path: pathlib.Path | None = None) -> dict:
    """사용자 승인 한도 파일을 로드하고, 누락·손상 시 보수적 안전 기본값으로 폴백합니다."""
    limits = json.loads(json.dumps(DEFAULT_APPROVED_LIMITS))
    if config_path and config_path.exists():
        try:
            raw = json.loads(config_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k, v in raw.items():
                    if isinstance(v, dict) and isinstance(limits.get(k), dict):
                        limits[k].update(v)
                    else:
                        limits[k] = v
        except Exception:
            # 설정 파싱 실패 시 Fail-Closed: 신규 매수 허용 불가 수준으로 비상정지 활성화
            limits["emergency_stop_policy"]["enabled"] = True
            limits["_load_error"] = "approved_limits.json parse failed"
    # 영구 안전 잠금: mode는 모의투자(paper) 강제
    limits["mode"] = "paper"
    limits["live_trading_approved"] = False
    return limits


def check_feed_freshness(updated_kst: str, now_dt: dt.datetime, max_age_minutes: int = 25) -> tuple[bool, float, str]:
    """
    장중(09:00~15:30 KST) 시세 피드 지연 여부를 판별합니다.
    반환: (is_fresh, age_minutes, reason)
    """
    if not updated_kst or max_age_minutes <= 0:
        return True, 0.0, "검증 생략"
    hhmm = (now_dt.hour, now_dt.minute)
    # 장외 시간에는 직전 마감 피드를 사용하므로 지연 차단 예외
    if not ((9, 0) <= hhmm <= (15, 30)):
        return True, 0.0, "장외 시간"
    clean = str(updated_kst).replace("KST", "").strip()
    try:
        feed_dt = dt.datetime.strptime(clean[:16], "%Y-%m-%d %H:%M")
    except Exception:
        return False, 9999.0, f"시세 시각 파싱 불가({updated_kst})"
    age_min = (now_dt - feed_dt).total_seconds() / 60.0
    if age_min > float(max_age_minutes):
        return False, round(age_min, 1), f"시세 지연 {age_min:.1f}분 (허용 {max_age_minutes}분)"
    return True, round(max(0.0, age_min), 1), "정상"


def update_daily_loss_guard(
    ledger: dict, total_equity: float, today_date: str, daily_limit_pct: float = -2.5
) -> tuple[bool, float]:
    """
    당일 개시 자산 대비 일일 손실률을 추적하고 한도 도달 시 당일 신규 매수를 차단합니다.
    반환: (daily_blocked, daily_ret_pct)
    """
    d_key = str(today_date)[:10]
    if ledger.get("daily_date") != d_key or float(ledger.get("daily_start_equity") or 0) <= 0:
        ledger["daily_date"] = d_key
        ledger["daily_start_equity"] = round(float(total_equity), 2)
        ledger["daily_loss_blocked"] = False
        return False, 0.0
    start_eq = float(ledger["daily_start_equity"])
    daily_ret_pct = ((float(total_equity) / start_eq) - 1.0) * 100.0
    if daily_ret_pct <= float(daily_limit_pct):
        ledger["daily_loss_blocked"] = True
    return bool(ledger.get("daily_loss_blocked", False)), round(daily_ret_pct, 2)


def compute_atr_risk_allocation(
    total_equity: float,
    est_cash: float,
    max_weight: float,
    max_single_order_krw: float,
    stop_loss_pct: float = -4.0,
    risk_per_trade_pct: float = 1.5,
    atr_pct: float | None = None,
) -> float:
    """
    ATR 변동성 기반 고정 리스크 사이징:
    1회 손절 시 계좌 손실이 risk_per_trade_pct(기본 1.5%)를 넘지 않도록 투입 금액을 자동 축소합니다.
    """
    weight_cap = float(total_equity) * float(max_weight)
    order_cap = float(max_single_order_krw) if float(max_single_order_krw) > 0 else weight_cap
    cash_cap = float(est_cash) * 0.98

    # 실제 예상 손절폭: 설정 손절선과 1.5*ATR% 중 큰 위험폭을 보수적으로 적용
    sl_risk_frac = max(0.02, abs(float(stop_loss_pct)) / 100.0)
    if atr_pct is not None and float(atr_pct) > 0:
        sl_risk_frac = max(sl_risk_frac, (float(atr_pct) * 1.5) / 100.0)
    risk_budget = float(total_equity) * (float(risk_per_trade_pct) / 100.0)
    risk_based_cap = risk_budget / sl_risk_frac

    return max(0.0, min(weight_cap, order_cap, cash_cap, risk_based_cap))


class OrderAuditLogger:
    """신호(SIGNAL) -> 접수(SUBMITTED) -> 부분체결(PARTIAL_FILL) -> 최종체결(FILLED) 4단계 감사 로거."""

    def __init__(self, log_path: pathlib.Path):
        self.log_path = pathlib.Path(log_path)
        self.events: list[dict] = []

    def record(self, stage: str, order: dict, detail: dict | None = None, ts_kst: str = "") -> dict:
        if not ts_kst:
            ts_kst = (dt.datetime.utcnow() + dt.timedelta(hours=9)).strftime("%Y-%m-%d %H:%M:%S KST")
        entry = {
            "ts_kst": ts_kst,
            "stage": stage,  # SIGNAL | SUBMITTED | PARTIAL_FILL | FILLED | REJECTED | EMERGENCY_STOP
            "side": order.get("side", ""),
            "code": order.get("code", ""),
            "name": order.get("name", ""),
            "qty": int(order.get("qty", 0)),
            "price": float(order.get("price", 0)),
            "reason": order.get("reason", ""),
            "detail": detail or {},
        }
        self.events.append(entry)
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except Exception:
            pass
        return entry


def _extract_fill_qty(resp: dict, requested_qty: int) -> int:
    """응답에서 체결 수량을 추출합니다. 명시되지 않은 정상 체결(rt_cd=0)은 전량 체결로 간주합니다."""
    if not isinstance(resp, dict):
        return 0
    for k in ("filled_qty", "tot_ccld_qty"):
        if k in resp and resp[k] is not None:
            try:
                return max(0, min(requested_qty, int(float(resp[k]))))
            except Exception:
                pass
    out = resp.get("output")
    if isinstance(out, dict):
        for k in ("filled_qty", "tot_ccld_qty"):
            if k in out and out[k] is not None:
                try:
                    return max(0, min(requested_qty, int(float(out[k]))))
                except Exception:
                    pass
    return requested_qty


def safe_execute_order(client, order: dict, logger: OrderAuditLogger | None = None, ts_kst: str = "") -> dict:
    """
    원칙 4·5 안전 주문 집행기:
    1) SIGNAL 기록 후 주문 전송
    2) 응답 불명확/타임아웃 시 즉시 재전송 금지 -> 증권사 체결/주문 내역(inquire_daily_orders) 선조회
    3) 이미 접수된 주문이 있으면 중복 재전송 차단, 미접수가 확정된 경우에만 최대 1회 재전송
    4) 부분체결(PARTIAL_FILL) / 최종체결(FILLED) / 거절(REJECTED) 정확히 분리 기록
    """
    req_qty = int(order["qty"])
    code = str(order["code"])
    side = str(order["side"])

    if logger:
        logger.record("SIGNAL", order, {"requested_qty": req_qty}, ts_kst=ts_kst)

    resp = None
    first_err = None
    try:
        resp = client.place_market_order(side, code, req_qty)
    except Exception as e:
        first_err = str(e)

    # 응답 불명확(예외 또는 rt_cd 누락) 시 증권사 주문·체결 내역 선조회
    if resp is None or not isinstance(resp, dict) or "rt_cd" not in resp:
        existing_orders = []
        inquiry_ok = False
        if hasattr(client, "inquire_daily_orders"):
            try:
                existing_orders = client.inquire_daily_orders(code=code, side=side) or []
                inquiry_ok = True
            except Exception as ie:
                if logger:
                    logger.record("REJECTED", order, {"error": f"선조회 실패 — 재전송 차단: {ie}", "first_error": first_err}, ts_kst=ts_kst)
                return {"status": "UNCERTAIN_BLOCKED", "filled_qty": 0, "order": order}

        if not inquiry_ok:
            if logger:
                logger.record("REJECTED", order, {"error": f"선조회 불가 — 재전송 차단: {first_err}"}, ts_kst=ts_kst)
            return {"status": "UNCERTAIN_BLOCKED", "filled_qty": 0, "order": order}

        if existing_orders:
            # 이미 접수/체결된 주문 존재 -> 중복 재전송 절대 금지
            matched = existing_orders[0]
            filled_q = _extract_fill_qty(matched, req_qty)
            ord_no = str(matched.get("odno") or matched.get("ODNO") or "")
            if logger:
                logger.record("SUBMITTED", order, {"odno": ord_no, "recovered_via_inquiry": True}, ts_kst=ts_kst)
                if 0 < filled_q < req_qty:
                    logger.record("PARTIAL_FILL", order, {"filled_qty": filled_q, "remaining_qty": req_qty - filled_q, "odno": ord_no}, ts_kst=ts_kst)
                elif filled_q >= req_qty:
                    logger.record("FILLED", order, {"filled_qty": filled_q, "odno": ord_no}, ts_kst=ts_kst)
            out_ord = dict(order)
            out_ord["qty"] = filled_q
            return {"status": "PARTIAL_FILL" if 0 < filled_q < req_qty else ("FILLED" if filled_q > 0 else "SUBMITTED"), "filled_qty": filled_q, "order": out_ord}

        # 미접수 확정 -> 1회만 안전 재전송
        try:
            resp = client.place_market_order(side, code, req_qty)
        except Exception as retry_err:
            if logger:
                logger.record("REJECTED", order, {"error": f"미접수 확인 후 재시도 실패: {retry_err}", "first_error": first_err}, ts_kst=ts_kst)
            return {"status": "REJECTED", "filled_qty": 0, "order": order}

    # 정상 응답 해석
    rt_cd = str(resp.get("rt_cd", ""))
    if rt_cd != "0":
        msg = str(resp.get("msg1") or resp.get("msg_cd") or "주문 거절")
        if logger:
            logger.record("REJECTED", order, {"rt_cd": rt_cd, "msg": msg}, ts_kst=ts_kst)
        return {"status": "REJECTED", "filled_qty": 0, "order": order}

    out_block = resp.get("output") if isinstance(resp.get("output"), dict) else {}
    ord_no = str(out_block.get("ODNO") or resp.get("odno") or "")
    filled_q = _extract_fill_qty(resp, req_qty)

    if logger:
        logger.record("SUBMITTED", order, {"odno": ord_no, "retried": first_err is not None}, ts_kst=ts_kst)
        if 0 < filled_q < req_qty:
            logger.record("PARTIAL_FILL", order, {"filled_qty": filled_q, "remaining_qty": req_qty - filled_q, "odno": ord_no}, ts_kst=ts_kst)
        elif filled_q >= req_qty:
            logger.record("FILLED", order, {"filled_qty": filled_q, "odno": ord_no}, ts_kst=ts_kst)

    out_ord = dict(order)
    out_ord["qty"] = filled_q
    status = "PARTIAL_FILL" if 0 < filled_q < req_qty else ("FILLED" if filled_q > 0 else "SUBMITTED")
    return {"status": status, "filled_qty": filled_q, "order": out_ord}


def handle_emergency_stop(
    client,
    positions: dict,
    price_map: dict,
    policy: dict,
    logger: OrderAuditLogger | None = None,
    ts_kst: str = "",
) -> dict:
    """
    원칙 5 비상정지 처리기:
    - cancel_open_orders=True 이면 미체결 주문 취소 시도
    - positions_action == "liquidate_all" 이면 보유 전량 시장가 청산 주문 생성/집행
    - positions_action == "hold_with_stop" 이면 신규 진입만 차단하고 기존 보유분 유지
    """
    cancelled = 0
    if policy.get("cancel_open_orders", True) and client is not None and hasattr(client, "cancel_open_orders"):
        try:
            cancelled = int(client.cancel_open_orders() or 0)
        except Exception:
            cancelled = 0

    action = str(policy.get("positions_action", "hold_with_stop"))
    liquidate_orders = []
    if action == "liquidate_all":
        for code, pos in (positions or {}).items():
            qty = int(pos.get("qty", 0))
            cur = float(price_map.get(code) or pos.get("cur_price") or pos.get("avg_price") or 0)
            if qty > 0 and cur > 0:
                od = {
                    "side": "SELL",
                    "code": code,
                    "name": pos.get("name", code),
                    "qty": qty,
                    "price": cur,
                    "reason": "비상정지 전량 청산(사전 규칙)",
                    "full_exit": True,
                }
                if client is not None:
                    res = safe_execute_order(client, od, logger=logger, ts_kst=ts_kst)
                    if res["filled_qty"] > 0:
                        liquidate_orders.append(res["order"])
                else:
                    liquidate_orders.append(od)

    if logger:
        logger.record(
            "EMERGENCY_STOP",
            {"side": "STOP", "code": "ALL", "name": "EMERGENCY_STOP", "qty": 0, "price": 0, "reason": action},
            {"cancelled_open_orders": cancelled, "liquidated_count": len(liquidate_orders), "positions_action": action},
            ts_kst=ts_kst,
        )
    return {
        "cancelled_open_orders": cancelled,
        "positions_action": action,
        "executed_orders": liquidate_orders,
    }
