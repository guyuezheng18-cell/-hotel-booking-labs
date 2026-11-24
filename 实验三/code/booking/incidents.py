"""M07 履约异常。工作人员先按房型或全店停售，平台和本店可协调，订单处理权仍属于本店。"""

from . import catalog, inventory, notifications, orders
from .domain import (
    ADMIN,
    CANCELLED,
    CONFIRMED,
    PENDING,
    REJECTED,
    STAFF,
    STAYING,
    hotel_scope,
    identifier,
    require,
    roles,
    stamp,
    string,
)
from .order_queries import scoped


def get(ctx, incident_id):
    """按酒店权限读取异常事件及其覆盖范围。"""
    roles(ctx.user, STAFF, ADMIN)
    item = ctx.db.one("SELECT * FROM incidents WHERE id=?", (incident_id,))
    require(item, "异常记录不存在", 404)
    hotel_scope(ctx.user, item["hotel_id"])
    return item


def listing(ctx, data):
    """供酒店或平台查询权限范围内的历史与进行中异常。"""
    roles(ctx.user, STAFF, ADMIN)
    if ctx.user["role"] == STAFF:
        return ctx.db.all(
            "SELECT * FROM incidents WHERE hotel_id=? ORDER BY created DESC",
            (ctx.user["hotel_id"],),
        )
    return ctx.db.all("SELECT * FROM incidents ORDER BY created DESC")


def open_incident(ctx, data):
    """登记故障或停业原因，并在同一事务停售全部受影响的已有库存。"""
    roles(ctx.user, STAFF)
    hid = ctx.user["hotel_id"]
    hotel_scope(ctx.user, data.get("hotel_id", hid))
    rid = data.get("room_id") or None
    if rid:
        hotel_scope(ctx.user, catalog.room(ctx, rid)["hotel_id"])
    first, last = inventory.date_range(data)
    start, end = first.isoformat(), last.isoformat()
    reason = string(data.get("reason"), "无法履约原因")
    incident_id = identifier()
    ctx.db.execute(
        "INSERT INTO incidents VALUES (?,?,?,?,?,?,?,NULL)",
        (incident_id, hid, rid, start, end, reason, stamp(ctx.now)),
    )
    inventory.stop_sales(ctx, hid, rid, start, end)
    result = get(ctx, incident_id)
    ctx.log("履约异常停售", incident_id, hotel=hid, after=result, reason=reason)
    return result


def impacted(ctx, incident):
    """通过当前有效预留与停售范围的交集找受影响订单，排除改订后已释放的晚数。"""
    sql = (
        "SELECT DISTINCT o.* FROM orders o JOIN allocations a ON a.order_id=o.id "
        "WHERE o.hotel_id=? AND o.status IN (?,?,?) AND a.state='预留' AND a.day BETWEEN ? AND ?"
    )
    args = [
        incident["hotel_id"],
        PENDING,
        CONFIRMED,
        STAYING,
        incident["start_day"],
        incident["end_day"],
    ]
    if incident["room_id"]:
        sql += " AND a.room_id=?"
        args.append(incident["room_id"])
    return ctx.db.all(sql + " ORDER BY o.id", args)


def details(ctx, data):
    """展示异常影响的当前订单及已留存的历史沟通内容。"""
    incident = get(ctx, data.get("incident_id"))
    return {
        **incident,
        "orders": impacted(ctx, incident),
        "communications": ctx.db.all(
            "SELECT * FROM communications WHERE incident_id=? ORDER BY occurred,id",
            (incident["id"],),
        ),
    }


def affected_order(ctx, data):
    """确认本次协调针对仍在处理的异常，以及当前仍受影响的具体订单。"""
    incident = get(ctx, data.get("incident_id"))
    require(not incident["closed"], "该异常已结束", 409)
    order = scoped(ctx, data.get("order_id"))
    require(
        any(r["id"] == order["id"] for r in impacted(ctx, incident)),
        "订单不在当前影响范围内",
        409,
    )
    return incident, order


def communicate(ctx, data):
    """将本店或平台的联系内容留档，同时通知受影响顾客。"""
    incident, order = affected_order(ctx, data)
    message = string(data.get("message"), "沟通情况")
    cid = identifier()
    ctx.db.execute(
        "INSERT INTO communications VALUES (?,?,?,?,?,?)",
        (cid, incident["id"], order["id"], ctx.user["id"], stamp(ctx.now), message),
    )
    notifications.publish(ctx, order, "履约异常沟通", message)
    ctx.log(
        "履约异常沟通",
        order["id"],
        hotel=order["hotel_id"],
        after={"incident_id": incident["id"]},
        reason=message,
    )
    return {"id": cid, "order_id": order["id"], "message": message}


def resolve_order(ctx, data):
    """本店在停售、沟通并核验版本后处理待确认或已确认订单；已入住仅允许协调。"""
    roles(ctx.user, STAFF)
    incident, order = affected_order(ctx, data)
    orders.check_version(order, data)
    require(order["status"] in (PENDING, CONFIRMED), "已入住订单须人工协调", 409)
    logged = ctx.db.one(
        "SELECT id FROM communications WHERE incident_id=? AND order_id=?",
        (incident["id"], order["id"]),
    )
    require(logged, "请先通知顾客并记录沟通情况", 409)
    reason = string(data.get("reason"), "处理原因")
    if order["status"] == PENDING:
        require(stamp(ctx.now) < order["deadline"], "已到确认截止", 409)
        return orders.transition(ctx, order, REJECTED, "酒店拒绝", reason)
    return orders.transition(ctx, order, CANCELLED, "无法履约取消", reason)


def close(ctx, data):
    """标记异常已结束；由工作人员核实容量后在库存页明确恢复销售。"""
    roles(ctx.user, STAFF)
    incident = get(ctx, data.get("incident_id"))
    require(not incident["closed"], "异常已结束", 409)
    reason = string(data.get("reason"), "结束原因")
    ctx.db.execute("UPDATE incidents SET closed=? WHERE id=?", (stamp(ctx.now), incident["id"]))
    result = get(ctx, incident["id"])
    ctx.log(
        "结束履约异常",
        incident["id"],
        hotel=incident["hotel_id"],
        before=incident,
        after=result,
        reason=reason,
    )
    return result
