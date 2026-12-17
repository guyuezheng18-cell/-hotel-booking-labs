"""M02 酒店与房型。管理员维护酒店，酒店工作人员维护本店资料；预订时另存历史快照。"""

from .domain import (
    ADMIN,
    STAFF,
    flag,
    hotel_scope,
    identifier,
    integer,
    phone,
    require,
    roles,
    string,
)


def hotel(ctx, hotel_id):
    """按主键读取酒店，供维护、权限校验及方案快照使用。"""
    record = ctx.db.one("SELECT * FROM hotels WHERE id=?", (hotel_id,))
    require(record, "酒店不存在", 404)
    return record


def room(ctx, room_id):
    """取得房型和酒店当前资料，供库存、搜索和订单共享。"""
    row = ctx.db.one(
        "SELECT r.*,h.name AS hotel_name,h.city,h.address,h.phone AS hotel_phone,h.enabled "
        "FROM rooms r JOIN hotels h ON h.id=r.hotel_id WHERE r.id=?",
        (room_id,),
    )
    require(row, "房型不存在", 404)
    return row


def hotels(ctx, data):
    """列出当前角色可见的酒店，支持城市和酒店名称搜索。"""
    sql = "SELECT * FROM hotels WHERE 1=1"
    args = []
    if ctx.user["role"] == STAFF:
        sql += " AND id=?"
        args.append(ctx.user["hotel_id"])
    elif ctx.user["role"] != ADMIN:
        sql += " AND enabled=1"
    if data.get("city"):
        sql += " AND city=?"
        args.append(data["city"])
    if data.get("name"):
        sql += " AND name LIKE ?"
        args.append("%" + string(data["name"], "酒店名称") + "%")
    return ctx.db.all(sql + " ORDER BY city,name,id", args)


def save_hotel(ctx, data):
    """新增或更新酒店，保留已有订单中独立保存的酒店快照。"""
    roles(ctx.user, ADMIN, STAFF)
    hid = data.get("hotel_id")
    old = {}
    if hid:
        hotel_scope(ctx.user, hid)
        old = hotel(ctx, hid)
        ctx.hotel = ctx.target = old["id"]
    else:
        roles(ctx.user, ADMIN)
        hid = identifier()
    if "enabled" in data:
        roles(ctx.user, ADMIN)
    merged = {**old, **data}
    name = string(merged.get("name"), "酒店名称")
    city = string(merged.get("city"), "城市")
    address = string(merged.get("address"), "地址")
    number = phone(merged.get("phone"))
    enabled = flag(data.get("enabled", bool(old.get("enabled", 1))), "启用状态")
    ctx.db.execute(
        "INSERT INTO hotels VALUES (?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
        "name=excluded.name,city=excluded.city,address=excluded.address,phone=excluded.phone,enabled=excluded.enabled",
        (hid, name, city, address, number, enabled),
    )
    new = hotel(ctx, hid)
    ctx.log("保存酒店", hid, hotel=hid, before=old, after=new)
    return new


def rooms(ctx, data):
    """按权限和酒店筛选房型，供录入库存和顾客选择。"""
    records = hotels(ctx, data)
    visible = {item["id"] for item in records}
    return [
        item
        for item in ctx.db.all("SELECT * FROM rooms ORDER BY name,id")
        if item["hotel_id"] in visible
        and data.get("hotel_id", item["hotel_id"]) == item["hotel_id"]
    ]


def save_room(ctx, data):
    """所属酒店工作人员维护名称、床型及人数上限。"""
    roles(ctx.user, STAFF)
    hid = ctx.user["hotel_id"]
    hotel_scope(ctx.user, data.get("hotel_id", hid))
    rid = data.get("room_id")
    old = room(ctx, rid) if rid else {}
    if old:
        hotel_scope(ctx.user, old["hotel_id"])
        ctx.hotel, ctx.target = old["hotel_id"], old["id"]
    rid = rid or identifier()
    merged = {**old, **data}
    name = string(merged.get("name"), "房型名称")
    bed = string(merged.get("bed"), "床型")
    capacity = integer(merged.get("capacity"), "最多入住人数", 1)
    duplicate = ctx.db.one(
        "SELECT id FROM rooms WHERE hotel_id=? AND name=? AND id<>?", (hid, name, rid)
    )
    require(not duplicate, "该酒店已有同名房型", 409)
    ctx.db.execute(
        "INSERT INTO rooms VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
        "name=excluded.name,bed=excluded.bed,capacity=excluded.capacity",
        (rid, hid, name, bed, capacity),
    )
    new = room(ctx, rid)
    ctx.log("保存房型", rid, hotel=hid, before=old, after=new)
    return new
