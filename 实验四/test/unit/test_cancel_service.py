"""补测 REQ-012 的取消指令。隔离订单读取与状态写入，执行真实的业务校验。"""

from datetime import datetime
from unittest.mock import Mock

import pytest
from booking import orders
from booking.audit import Context
from booking.domain import CANCELLED, CUSTOMER, PENDING, RuleError


@pytest.fixture
def pending_order(monkeypatch):
    """提供截止前一微秒的订单，记录服务是否发起状态转换。"""
    ctx = Context(
        db=Mock(spec_set=[]),
        now=datetime.fromisoformat("2026-11-19T15:49:59.999999+08:00"),
        user={"id": "u1", "role": CUSTOMER},
    )
    order = {
        "id": "o1",
        "version": 3,
        "status": PENDING,
        "arrival": "2026-11-20",
        "deadline": "2026-11-19T15:50:00.000000+08:00",
    }
    transition = Mock()
    monkeypatch.setattr(orders, "scoped", Mock(return_value=order))
    monkeypatch.setattr(orders, "transition", transition)
    return ctx, order, transition


def test_cancel_before_deadline(pending_order):
    """合法取消必须准确传递目标状态、事件和原因，且只发起一次转换。"""
    ctx, order, transition = pending_order
    result = orders.cancel(ctx, {"order_id": "o1", "version": 3, "accepted": True})
    transition.assert_called_once_with(ctx, order, CANCELLED, "顾客取消", "顾客主动取消")
    assert result is transition.return_value


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"accepted": False}, "请确认取消"),
        ({"accepted": "true"}, "请确认取消"),
        ({"version": 2}, "订单已变化"),
    ],
)
def test_cancel_rejects_unconfirmed_or_stale_request(pending_order, changes, reason):
    """未明确同意及旧版本请求不得触发写入。"""
    ctx, _, transition = pending_order
    request = {"order_id": "o1", "version": 3, "accepted": True, **changes}
    with pytest.raises(RuleError, match=reason):
        orders.cancel(ctx, request)
    transition.assert_not_called()


def test_cancel_at_deadline(pending_order):
    """到达截止时，即使仍读到待确认状态，也不得以顾客主动取消的原因写入。"""
    ctx, order, transition = pending_order
    ctx.now = datetime.fromisoformat(order["deadline"])
    with pytest.raises(RuleError, match="不能由顾客取消"):
        orders.cancel(ctx, {"order_id": "o1", "version": 3, "accepted": True})
    transition.assert_not_called()
