"""M06 入住与退房。基于订单状态与北京时间办理到店、实际离店，并独立生成工作人员提醒。"""

from datetime import timedelta

from .domain import (
    CONFIRMED,
    STAFF,
    STAYING,
    at,
    require,
    roles,
    stamp,
    string,
)
from .order_queries import scoped
from .orders import check_version, complete_stay, register_arrival


def check_in(ctx, data):
    """在入住日十四点至次日零点前登记实际到店，同一预订不再占一次房。"""
    roles(ctx.user, STAFF)
    order = scoped(ctx, data.get("order_id"))
    check_version(order, data)
    require(order["status"] == CONFIRMED, "仅已确认订单可入住", 409)
    elapsed = ctx.now - at(order["arrival"])
    require(
        timedelta(hours=14) <= elapsed < timedelta(days=1),
        "当前不在该订单的入住办理时段",
        409,
    )
    return register_arrival(ctx, order)


def check_out(ctx, data):
    """核实实际离店后结单，提前离店仅释放未住晚数，中午起延迟退房须说明原因。"""
    roles(ctx.user, STAFF)
    order = scoped(ctx, data.get("order_id"))
    check_version(order, data)
    require(order["status"] == STAYING, "仅已入住订单可办理退房", 409)
    require(data.get("departed") is True, "请核实顾客已经实际离店")
    require(stamp(ctx.now) >= order["actual_in"], "退房时间早于实际入住", 409)
    day = ctx.now.date().isoformat()
    if ctx.now >= at(order["departure"], 12):
        event = "延迟退房"
        reason = string(data.get("reason"), "延迟处理原因")
    elif day < order["departure"]:
        event, reason = "提前退房", "核实顾客提前离店"
    else:
        event, reason = "正常退房", "核实顾客实际离店"
    return complete_stay(ctx, order, event, reason)


def remind(ctx, order):
    """到预订退房日中午仍未离店时登记一次提醒，订单继续保持已入住。"""
    if order["status"] != STAYING or ctx.now < at(order["departure"], 12):
        return False
    saved = ctx.db.execute(
        "INSERT INTO reminders VALUES (?,?,?,?) ON CONFLICT DO NOTHING",
        (order["id"], order["revision"], "延迟退房提醒", stamp(ctx.now)),
    )
    if saved.rowcount:
        ctx.log(
            "延迟退房提醒",
            order["id"],
            hotel=order["hotel_id"],
            after={"status": STAYING},
            reason="请联系顾客核实实际离店时间",
            system=True,
        )
    return bool(saved.rowcount)


def reminders(ctx, data):
    """供本店前台列出尚未离店且需要联系的订单。"""
    roles(ctx.user, STAFF)
    return ctx.db.all(
        "SELECT m.*,o.contact,o.phone,o.departure FROM reminders m "
        "JOIN orders o ON o.id=m.order_id "
        "WHERE o.hotel_id=? AND o.status=? AND o.revision=m.revision ORDER BY m.occurred",
        (ctx.user["hotel_id"], STAYING),
    )
