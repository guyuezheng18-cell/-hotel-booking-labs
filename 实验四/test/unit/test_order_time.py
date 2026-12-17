"""订单时限单元测试。直接给出提交时刻和预期结果，统一使用北京时间。

REQ-010 规定确认截止，REQ-011、REQ-012 规定改订和取消时限，
REQ-013 规定未到店的处理时间。所有用例都使用固定时刻，无需等待后台任务。
"""

from datetime import datetime

import pytest
from booking.domain import (
    CANCELLED,
    COMPLETED,
    CONFIRMED,
    PENDING,
    REJECTED,
    STAYING,
    RuleError,
    deadline,
)
from booking.models import Order


@pytest.mark.parametrize(
    ("submitted", "arrival", "expected"),
    [
        # 预订未来的房间时，提交日的午夜不能截短确认期。
        ("2026-11-19T10:05:08", "2026-11-21", "2026-11-19T10:35:08.000000"),
        ("2026-11-19T23:50:00", "2026-11-20", "2026-11-20T00:20:00.000000"),
        # 当天入住时，比较提交后半小时与入住日次日零点。
        ("2026-11-20T00:00:00", "2026-11-20", "2026-11-20T00:30:00.000000"),
        ("2026-11-20T23:29:59.999999", "2026-11-20", "2026-11-20T23:59:59.999999"),
        ("2026-11-20T23:30:00", "2026-11-20", "2026-11-21T00:00:00.000000"),
        ("2026-11-20T23:30:00.000001", "2026-11-20", "2026-11-21T00:00:00.000000"),
        ("2026-11-20T23:59:59.999999", "2026-11-20", "2026-11-21T00:00:00.000000"),
        # 月末、年末、平年与闰年需要落在各自的下一个有效日期。
        ("2026-04-30T23:45:00", "2026-04-30", "2026-05-01T00:00:00.000000"),
        ("2026-12-31T23:45:00", "2026-12-31", "2027-01-01T00:00:00.000000"),
        ("2027-02-28T23:45:00", "2027-02-28", "2027-03-01T00:00:00.000000"),
        ("2028-02-28T23:45:00", "2028-02-28", "2028-02-29T00:00:00.000000"),
        ("2028-02-29T23:45:00", "2028-02-29", "2028-03-01T00:00:00.000000"),
    ],
)
def test_deadline(submitted, arrival, expected):
    """逐项核对截止时间、微秒精度和北京时间偏移。"""
    now = datetime.fromisoformat(submitted + "+08:00")
    assert deadline(now, arrival) == expected + "+08:00"


def test_deadline_uses_beijing_midnight_for_utc_instant():
    """同一时刻用 UTC 传入时，入住日的界线仍按北京时间确定。"""
    submitted = datetime.fromisoformat("2026-11-20T15:45:00+00:00")
    assert deadline(submitted, "2026-11-20") == "2026-11-21T00:00:00.000000+08:00"


@pytest.mark.parametrize("arrival", ["2027-02-29", "2026-04-31", "2026/11/20", None])
def test_deadline_rejects_invalid_arrival(arrival):
    """无效日期不能生成确认截止时间。"""
    now = datetime.fromisoformat("2026-01-01T10:00:00+08:00")
    with pytest.raises(RuleError, match="日期格式"):
        deadline(now, arrival)


@pytest.mark.parametrize(
    ("moment", "can_cancel", "can_amend", "event"),
    [
        ("2026-11-19T15:49:59.999999", True, True, None),
        ("2026-11-19T15:50:00", False, False, "确认超时"),
        ("2026-11-19T15:50:00.000001", False, False, "确认超时"),
    ],
)
def test_pending_order_at_cutoff(moment, can_cancel, can_amend, event):
    """到达确认截止的瞬间，顾客操作失效，超时事件生效。"""
    order = Order(PENDING, "2026-11-20", "2026-11-19T15:50:00.000000+08:00")
    now = datetime.fromisoformat(moment + "+08:00")
    assert order.can_cancel(now) is can_cancel
    assert order.can_amend(now) is can_amend
    assert order.due_event(now) == event


def test_pending_on_arrival_day_can_only_cancel():
    """入住当日提交后仍在确认期，可以取消，但已过改订时限。"""
    order = Order(PENDING, "2026-11-20", "2026-11-20T10:30:00.000000+08:00")
    now = datetime.fromisoformat("2026-11-20T10:15:00+08:00")
    assert order.can_cancel(now)
    assert not order.can_amend(now)
    assert order.due_event(now) is None


@pytest.mark.parametrize(
    ("moment", "editable", "event"),
    [
        ("2026-11-19T23:59:59.999999", True, None),
        ("2026-11-20T00:00:00", False, None),
        ("2026-11-20T23:59:59.999999", False, None),
        ("2026-11-21T00:00:00", False, "未到店取消"),
    ],
)
def test_confirmed_order_at_two_midnights(moment, editable, event):
    """已确认订单在入住日零点停止改退，次日零点才判定未到店。"""
    order = Order(CONFIRMED, "2026-11-20", "2026-11-19T15:50:00.000000+08:00")
    now = datetime.fromisoformat(moment + "+08:00")
    assert order.can_cancel(now) is editable
    assert order.can_amend(now) is editable
    assert order.due_event(now) == event


@pytest.mark.parametrize("status", [CANCELLED, REJECTED, STAYING, COMPLETED])
def test_other_states_never_expire_or_reopen(status):
    """已入住及终态订单不能被顾客重新改退，也不再触发这两种自动取消。"""
    order = Order(status, "2026-11-20", "2026-11-19T15:50:00.000000+08:00")
    now = datetime.fromisoformat("2026-11-21T00:00:00+08:00")
    assert not order.can_cancel(now)
    assert not order.can_amend(now)
    assert order.due_event(now) is None
