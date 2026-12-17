"""预订规则单元测试。用固定的日期、房价和数量检查预订输入、报价及逐晚预留。

直接调用领域函数和模型方法。金额以分断言，退房日当天不计入住宿晚数。
"""

from datetime import date

import pytest
from booking.domain import RuleError, cents, integer, interval, phone
from booking.models import (
    DailyInventory,
    InventoryAllocation,
    OrderNight,
    OrderRevision,
    RoomType,
    User,
)


@pytest.mark.parametrize(
    ("arrival", "departure", "nights"),
    [
        ("2026-11-19", "2026-11-20", 1),
        ("2026-12-31", "2027-01-02", 2),
        ("2028-02-28", "2028-03-01", 2),
    ],
)
def test_stay_length(arrival, departure, nights):
    """当日入住、跨年和闰日均按实际住宿晚数计算。"""
    assert interval(arrival, departure, date(2026, 11, 19)) == nights


@pytest.mark.parametrize(
    ("arrival", "departure", "reason"),
    [
        ("2026-11-18", "2026-11-20", "入住日期不能早于今天"),
        ("2026-11-20", "2026-11-20", "退房日期必须晚于入住日期"),
        ("2026-11-21", "2026-11-20", "退房日期必须晚于入住日期"),
    ],
)
def test_invalid_stay(arrival, departure, reason):
    """拒绝过去的入住日期、同日退房和倒序日期，并核对拒绝原因。"""
    with pytest.raises(RuleError, match=reason):
        interval(arrival, departure, date(2026, 11, 19))


@pytest.mark.parametrize(("value", "expected"), [(1, 1), ("2", 2)])
def test_guest_count(value, expected):
    """人数允许整数和十进制整数字符串。"""
    assert integer(value, "入住人数", 1) == expected


@pytest.mark.parametrize("value", [0, -1, True, "1.5"])
def test_invalid_guest_count(value):
    """零、负数、布尔值和小数均不能作为入住人数。"""
    with pytest.raises(RuleError, match="入住人数"):
        integer(value, "入住人数", 1)


def test_room_capacity():
    """双人房允许两人入住，多一人时拒绝。"""
    room = RoomType("r1", "双床房", "双床", 2)
    room.check_guests(2)
    with pytest.raises(RuleError, match="超过房型上限"):
        room.check_guests(3)


def test_contact_phone():
    """保留联系电话中的区号分隔符，拒绝含字母的号码。"""
    assert phone(" 025-88880000 ") == "025-88880000"
    with pytest.raises(RuleError, match="联系电话格式"):
        phone("025-8888ABCD")


@pytest.mark.parametrize(
    ("amount", "expected"), [("0.01", 1), ("268.50", 26850), ("21474836.47", 2147483647)]
)
def test_nightly_price_in_cents(amount, expected):
    """按整数分保存单晚房价，核对最小正值和单晚上界。"""
    assert cents(amount) == expected


@pytest.mark.parametrize("amount", ["-0.01", "0.001", "21474836.48", "NaN", "abc"])
def test_invalid_nightly_price(amount):
    """非法单晚房价必须明确拒绝，不能直接舍入。"""
    with pytest.raises(RuleError, match="金额"):
        cents(amount)


@pytest.mark.parametrize(("first", "second", "expected"), [(26800, 30800, 57600), (1, 1, 2)])
def test_quote_total(first, second, expected):
    """对应植入实验 D2，报价应同时保留两条完整明细和两晚总价。"""
    nights = (OrderNight("2026-11-20", first), OrderNight("2026-11-21", second))
    revision = OrderRevision("2026-11-20", "2026-11-22", nights)
    assert revision.prices() == [
        {"day": "2026-11-20", "price": first},
        {"day": "2026-11-21", "price": second},
    ]
    assert revision.total_price() == expected


@pytest.mark.parametrize(
    ("day", "remaining", "stopped", "reuse", "expected"),
    [
        ("2026-11-19", 2, False, False, 2),
        ("2026-11-21", 0, False, False, 0),
        ("2026-11-21", 0, False, True, 1),
        ("2026-11-21", 1, True, True, 0),
        ("2026-11-18", 1, False, True, 0),
    ],
)
def test_sellable(day, remaining, stopped, reuse, expected):
    """对应植入实验 D3，已售罄时可复用本单预留，停售和过去的日期仍不可售。"""
    inventory = DailyInventory(day, remaining, stopped)
    assert inventory.sellable("2026-11-19", reuse=reuse) == expected


@pytest.mark.parametrize(
    ("day", "state", "expected"),
    [
        ("2026-11-20", "预留", "已使用"),
        ("2026-11-21", "预留", "已释放"),
        ("2026-11-22", "预留", "已释放"),
        ("2026-11-20", "已释放", "已释放"),
    ],
)
def test_early_departure(day, state, expected):
    """提前退房只释放实际离店日起仍预留的晚数，已经释放的记录不再变动。"""
    allocation = InventoryAllocation("a1", day, state)
    assert allocation.after_departure("2026-11-21") == expected


@pytest.mark.parametrize(
    ("role", "user_id", "hotel_id", "allowed"),
    [
        ("customer", "u1", None, True),
        ("customer", "u2", None, False),
        ("staff", "s1", "h1", True),
        ("staff", "s2", "h2", False),
        ("admin", "a1", None, True),
    ],
)
def test_order_visibility(role, user_id, hotel_id, allowed):
    """顾客按本人、酒店员工按本店、管理员按平台范围读取订单。"""
    user = User(user_id, role, hotel_id)
    assert user.may_read_order({"customer_id": "u1", "hotel_id": "h1"}) is allowed
