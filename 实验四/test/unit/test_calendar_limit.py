"""入住日靠近日历上限时，核对确认截止、未到店和前台办理时段。"""

from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from booking import stays
from booking.domain import CONFIRMED, STAFF, RuleError, deadline, interval
from booking.models import Order

LAST_DAY = date.max.isoformat()


@pytest.mark.parametrize(
    ("submitted", "arrival", "expected"),
    [
        ("2026-11-19T00:00:00+08:00", LAST_DAY, "2026-11-19T00:30:00.000000+08:00"),
        ("9999-12-30T23:50:00+08:00", LAST_DAY, "9999-12-31T00:20:00.000000+08:00"),
        ("9999-12-30T23:50:00+08:00", "9999-12-30", "9999-12-31T00:00:00.000000+08:00"),
        ("9999-12-31T15:29:59.999999+00:00", LAST_DAY, "9999-12-31T23:59:59.999999+08:00"),
    ],
)
def test_representable_deadline(submitted, arrival, expected):
    """只要较早的时限可以表示，就要返回正确的北京时间。"""
    assert deadline(datetime.fromisoformat(submitted), arrival) == expected


def test_deadline_beyond_calendar_is_rule_error():
    """最后一天 23:30 的两个候选时限都超出日历，应明确拒绝。"""
    with pytest.raises(RuleError, match="确认截止时间超出"):
        deadline(datetime.fromisoformat("9999-12-31T23:30:00+08:00"), LAST_DAY)


def test_last_day_allows_departure_but_not_another_night():
    """修正截止计算后，退房日期仍须有效且严格晚于入住日。"""
    assert interval("9999-12-30", LAST_DAY) == 1
    with pytest.raises(RuleError, match="退房日期必须晚于入住日期"):
        interval(LAST_DAY, LAST_DAY)
    with pytest.raises(RuleError, match="日期格式"):
        interval(LAST_DAY, "10000-01-01")


def test_no_show_near_calendar_limit():
    """按北京时间跨过入住日才算未到店，最后一天最后一微秒仍在当日。"""
    midnight = datetime.fromisoformat("9999-12-30T16:00:00+00:00")
    assert Order(CONFIRMED, "9999-12-30", "").due_event(midnight) == "未到店取消"
    last_instant = datetime.fromisoformat("9999-12-31T23:59:59.999999+08:00")
    assert Order(CONFIRMED, LAST_DAY, "").due_event(last_instant) is None


@pytest.mark.parametrize(
    ("arrival", "moment", "allowed"),
    [
        (LAST_DAY, "9999-12-31T13:59:59.999999+08:00", False),
        (LAST_DAY, "9999-12-31T06:00:00+00:00", True),
        (LAST_DAY, "9999-12-31T23:59:59.999999+08:00", True),
        ("9999-12-30", "9999-12-31T00:00:00+08:00", False),
    ],
)
def test_check_in_window(monkeypatch, arrival, moment, allowed):
    """隔离订单读写，直接验证前台的入住时间判断。"""
    ctx = SimpleNamespace(now=datetime.fromisoformat(moment), user={"role": STAFF})
    order = {"arrival": arrival, "status": CONFIRMED, "version": 1}
    data = {"order_id": "o1", "version": 1}
    register = Mock()
    monkeypatch.setattr(stays, "scoped", Mock(return_value=order))
    monkeypatch.setattr(stays, "register_arrival", register)
    if allowed:
        stays.check_in(ctx, data)
        register.assert_called_once_with(ctx, order)
    else:
        with pytest.raises(RuleError, match="入住办理时段"):
            stays.check_in(ctx, data)
        register.assert_not_called()
