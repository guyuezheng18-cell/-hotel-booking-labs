"""M09 经营统计。在同一读快照中，分别按预订入住日汇总订单，按库存所属日展示余房。"""

from . import inventory
from .domain import COMPLETED, CONFIRMED, STAFF, STATUSES, STAYING, roles


def overview(ctx, data):
    """计算六种状态数量及符合口径的预订金额，并返回可核对的库存明细。"""
    roles(ctx.user, STAFF)
    first, last = inventory.date_range(data)
    sql = (
        "SELECT o.status,COUNT(*) AS count,SUM(v.total) AS amount FROM orders o "
        "JOIN revisions v ON v.order_id=o.id AND v.number=o.revision "
        "WHERE o.hotel_id=? AND o.arrival BETWEEN ? AND ?"
    )
    args = [ctx.user["hotel_id"], first.isoformat(), last.isoformat()]
    if data.get("room_id"):
        sql += " AND o.room_id=?"
        args.append(data["room_id"])
    rows = ctx.db.all(sql + " GROUP BY o.status", args)
    counts = dict.fromkeys(STATUSES, 0)
    total = 0
    for row in rows:
        counts[row["status"]] = row["count"]
        if row["status"] in (CONFIRMED, STAYING, COMPLETED):
            total += int(row["amount"])
    return {
        "counts": counts,
        "booked_amount": total,
        "definition": "预订金额仅含已确认、已入住、已完成订单的当前方案总价，不代表实际收款。",
        "inventory": inventory.listing(ctx, data),
    }
