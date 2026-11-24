"""M05 订单读取。访问范围在读取时限定，详情将当前订单与每版方案的价格和占用历史组合。"""

import json

from .domain import CUSTOMER, STAFF, STATUSES, parse_day, require, string
from .models import User


def scoped(ctx, order_id):
    """从本人或本酒店可见的记录中查询订单，越权与不存在返回相同结果。"""
    row = ctx.db.one("SELECT * FROM orders WHERE id=?", (order_id,))
    require(
        row and User.from_record(ctx.user).may_read_order(row),
        "订单不存在或不在当前账号范围内",
        404,
    )
    ctx.hotel, ctx.target = row["hotel_id"], row["id"]
    return row


def detail(ctx, data):
    """返回当前状态、全部方案快照和各晚关联的独立占用记录。"""
    order = scoped(ctx, string(data.get("order_id"), "订单号"))
    args = (order["id"],)
    revisions = ctx.db.all("SELECT * FROM revisions WHERE order_id=? ORDER BY number", args)
    nights = ctx.db.all(
        "SELECT n.*,a.state,a.reserved,a.released,a.reason AS release_reason "
        "FROM nights n JOIN allocations a ON a.id=n.allocation_id "
        "WHERE n.order_id=? ORDER BY n.revision,n.day",
        args,
    )
    by_number = {}
    for row in nights:
        by_number.setdefault(row["revision"], []).append(row)
    for rev in revisions:
        rev["snapshot"] = json.loads(rev["snapshot"])
        rev["nights"] = by_number.get(rev["number"], [])
    events = ctx.db.all("SELECT * FROM order_events WHERE order_id=? ORDER BY version", args)
    return {**order, "revisions": revisions, "events": events}


def listing(ctx, data):
    """按角色、订单号、入住日期区间、房型和状态组合筛选当前方案。"""
    sql = (
        "SELECT o.*,v.snapshot,v.total FROM orders o JOIN revisions v ON "
        "v.order_id=o.id AND v.number=o.revision WHERE 1=1"
    )
    args = []
    if ctx.user["role"] == CUSTOMER:
        sql += " AND o.customer_id=?"
        args.append(ctx.user["id"])
    elif ctx.user["role"] == STAFF:
        sql += " AND o.hotel_id=?"
        args.append(ctx.user["hotel_id"])
    if data.get("status"):
        require(data["status"] in STATUSES, "未知订单状态")
    for key in ("start_day", "end_day"):
        if data.get(key):
            parse_day(data[key])
    if data.get("start_day") and data.get("end_day"):
        require(data["start_day"] <= data["end_day"], "日期范围无效")
    for key, condition in (
        ("status", "o.status=?"),
        ("room_id", "o.room_id=?"),
        ("order_id", "o.id=?"),
        ("hotel_id", "o.hotel_id=?"),
        ("start_day", "o.arrival>=?"),
        ("end_day", "o.arrival<=?"),
    ):
        if data.get(key):
            sql += " AND " + condition
            args.append(data[key])
    rows = ctx.db.all(sql + " ORDER BY o.created DESC,o.id", args)
    for row in rows:
        row["snapshot"] = json.loads(row["snapshot"])
    return rows


def request_result(ctx, data):
    """断网后用原请求标识查本人的处理结果，不触发新预订。"""
    key = string(data.get("key"), "原请求标识")
    row = ctx.db.one(
        "SELECT order_id FROM requests WHERE actor=? AND command=? AND key=?",
        (ctx.user["id"], data.get("command", "order.create"), key),
    )
    require(row, "尚未找到此请求的成功记录，可用同一标识和原内容重试", 404)
    return detail(ctx, row)
