"""M03 逐日库存与房价。维护容量、报价和独立的停售标记，按订单方案复用或释放预留。"""

from datetime import timedelta

from . import catalog
from .domain import (
    STAFF,
    cents,
    flag,
    hotel_scope,
    identifier,
    integer,
    parse_day,
    require,
    roles,
    stamp,
    string,
)
from .models import DailyInventory, InventoryAllocation


def date_range(data):
    """验证含首尾两天的库存维护或统计日期范围。"""
    first = parse_day(data.get("start_day"))
    last = parse_day(data.get("end_day", data.get("start_day")))
    require(first <= last, "结束日期不能早于开始日期")
    return first, last


def save(ctx, data):
    """批量维护本店一类房型的逐晚价格与容量，任一晚非法则整体回滚。"""
    roles(ctx.user, STAFF)
    room = catalog.room(ctx, data.get("room_id"))
    hid, rid = room["hotel_id"], room["id"]
    hotel_scope(ctx.user, hid)
    ctx.hotel, ctx.target = hid, rid
    start, end = date_range(data)
    require(start >= ctx.now.date(), "不能修改过去日期的库存")
    total = integer(data.get("total"), "房间总数")
    price = cents(data.get("price"))
    require(price > 0, "每晚房价须大于零")
    before = ctx.db.all(
        "SELECT * FROM inventory WHERE room_id=? AND day BETWEEN ? AND ? ORDER BY day",
        (rid, start.isoformat(), end.isoformat()),
    )
    previous = {row["day"]: row for row in before}
    affected = ctx.db.all(
        "SELECT start_day,end_day FROM incidents WHERE hotel_id=? "
        "AND (room_id IS NULL OR room_id=?) "
        "AND closed IS NULL AND start_day<=? AND end_day>=?",
        (hid, rid, end.isoformat(), start.isoformat()),
    )
    for offset in range((end - start).days + 1):
        day = (start + timedelta(days=offset)).isoformat()
        old = previous.get(day, {})
        stopped = flag(data.get("stopped", bool(old.get("stopped", 0))), "停售状态")
        if any(item["start_day"] <= day <= item["end_day"] for item in affected):
            require(
                data.get("stopped") is not False,
                "请先结束对应的履约异常再恢复销售",
                409,
            )
            stopped = 1
        require(total >= old.get("occupied", 0), f"{day} 的容量低于现有占用", 409)
        ctx.db.execute(
            "INSERT INTO inventory(room_id,day,total,price,stopped) VALUES (?,?,?,?,?) "
            "ON CONFLICT(room_id,day) DO UPDATE SET total=excluded.total,"
            "price=excluded.price,stopped=excluded.stopped",
            (rid, day, total, price, stopped),
        )
    after = ctx.db.all(
        "SELECT * FROM inventory WHERE room_id=? AND day BETWEEN ? AND ? ORDER BY day",
        (rid, start.isoformat(), end.isoformat()),
    )
    ctx.log("维护库存房价", rid, hotel=hid, before=before, after=after)
    return after


def choose_nights(ctx, room_id, arrival, departure, count, order_id=None):
    """逐晚核对完整区间，改订时把本单仍有效的同房型预留计回可用数。"""
    rows = ctx.db.all(
        "SELECT i.day,i.price,i.total-i.occupied AS remaining,i.stopped,a.id AS existing "
        "FROM inventory i LEFT JOIN allocations a ON a.room_id=i.room_id AND a.day=i.day "
        "AND a.order_id=? AND a.state='预留' WHERE i.room_id=? "
        "AND i.day>=? AND i.day<? ORDER BY i.day",
        (order_id, room_id, arrival, departure),
    )
    require(len(rows) == count, "住宿区间有日期尚未配置库存", 409)
    for row in rows:
        require(not row["stopped"], f"{row['day']} 已停售", 409)
        item = DailyInventory(row["day"], row["remaining"], bool(row["stopped"]))
        require(
            item.sellable(ctx.now.date().isoformat(), reuse=bool(row["existing"])) > 0,
            f"{row['day']} 已无房",
            409,
        )
    return rows


def release(ctx, allocation, reason):
    """只释放仍预留的占用并扣减同一库存行，不改动停售标记。"""
    updated = ctx.db.execute(
        "UPDATE allocations SET state='已释放',released=?,reason=? WHERE id=? AND state='预留'",
        (stamp(ctx.now), reason, allocation["id"]),
    )
    if updated.rowcount:
        ctx.db.execute(
            "UPDATE inventory SET occupied=occupied-1 WHERE room_id=? AND day=?",
            (allocation["room_id"], allocation["day"]),
        )


def settle(ctx, order_id, reason, *, keep=(), departed=None):
    """改订保留重叠预留；退房将已住晚数记为使用；其余待释放预留逐晚归还。"""
    held = ctx.db.all("SELECT * FROM allocations WHERE order_id=? AND state='预留'", (order_id,))
    for allocation in held:
        if allocation["id"] in keep:
            continue
        record = InventoryAllocation(allocation["id"], allocation["day"], allocation["state"])
        if departed and record.after_departure(departed) == "已使用":
            ctx.db.execute("UPDATE allocations SET state='已使用' WHERE id=?", (allocation["id"],))
        else:
            release(ctx, allocation, reason)


def reserve(ctx, order_id, room_id, night):
    """复用当前预留或有条件地新占一间房，返回明细要引用的占用标识。"""
    if night["existing"]:
        return night["existing"]
    day = night["day"]
    updated = ctx.db.execute(
        "UPDATE inventory SET occupied=occupied+1 WHERE room_id=? AND day=? "
        "AND stopped=0 AND occupied<total",
        (room_id, day),
    )
    require(updated.rowcount == 1, f"{day} 无可售库存", 409)
    allocation_id = identifier()
    ctx.db.execute(
        "INSERT INTO allocations(id,order_id,room_id,day,state,reserved) VALUES (?,?,?,?,'预留',?)",
        (allocation_id, order_id, room_id, day, stamp(ctx.now)),
    )
    return allocation_id


def listing(ctx, data):
    """按含首尾的日期列出本店库存，并分别展示物理余量与实际可售余量。"""
    roles(ctx.user, STAFF)
    first, last = date_range(data)
    sql = (
        "SELECT i.*,r.name AS room_name,h.enabled AS hotel_enabled,i.total-i.occupied AS remaining "
        "FROM inventory i JOIN rooms r ON r.id=i.room_id JOIN hotels h ON h.id=r.hotel_id "
        "WHERE r.hotel_id=? AND i.day BETWEEN ? AND ?"
    )
    args = [ctx.user["hotel_id"], first.isoformat(), last.isoformat()]
    if data.get("room_id"):
        sql += " AND r.id=?"
        args.append(string(data["room_id"], "房型标识"))
    rows = ctx.db.all(sql + " ORDER BY i.day,r.name", args)
    for row in rows:
        item = DailyInventory(row["day"], row["remaining"], bool(row["stopped"]))
        row["sellable"] = item.sellable(ctx.now.date().isoformat()) if row["hotel_enabled"] else 0
    return rows


def stop_sales(ctx, hotel_id, room_id, start, end):
    """按履约异常范围停售已有库存，保留原价及现有预留。"""
    scope = "day BETWEEN ? AND ? AND room_id IN (SELECT id FROM rooms WHERE hotel_id=?)"
    args = [start, end, hotel_id]
    if room_id:
        scope += " AND room_id=?"
        args.append(room_id)
    ctx.db.execute("UPDATE inventory SET stopped=1 WHERE " + scope, args)
