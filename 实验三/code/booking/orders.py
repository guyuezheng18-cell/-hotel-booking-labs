"""M05 订单写入。先核对身份、方案版本和报价，再一次性保存订单、逐晚库存及操作结果。

首次预订和改订共用 make_plan 与 save_revision。方案通过 nights 引用 allocations，
因此同一晚在两版方案中可以有两种历史价格，通过同一个占用标识仍只保留一间房。
"""

from . import catalog, inventory, notifications
from .domain import (
    CANCELLED,
    COMPLETED,
    CONFIRMED,
    CUSTOMER,
    PENDING,
    REJECTED,
    STAFF,
    STAYING,
    QuoteChanged,
    deadline,
    digest,
    encode,
    identifier,
    integer,
    interval,
    phone,
    require,
    roles,
    stamp,
    string,
)
from .models import Hotel, Order, OrderNight, OrderRevision, RoomType
from .order_queries import detail, scoped


def check_version(order, data):
    """拒绝过时的修改、确认或入住指令，并让界面刷新当前订单。"""
    supplied = integer(data.get("version"), "订单版本", 1)
    require(order["version"] == supplied, "订单已变化，请刷新订单后重新核对", 409)


def editable(ctx, order):
    """只允许在原入住日零点前修改仍待确认或已确认的订单。"""
    require(
        Order.from_record(order).can_amend(ctx.now),
        "当前状态或原入住日期不允许修改",
        409,
    )


def guest_info(data, room, previous=None):
    """校验人数和联系资料，部分修改时沿用省略的原字段。"""
    source = {**(previous or {}), **data}
    guests = integer(source.get("guests"), "入住人数", 1)
    RoomType.from_record(room).check_guests(guests)
    return guests, string(source.get("contact"), "联系人"), phone(source.get("phone"))


def make_plan(ctx, data, order=None):
    """按现价计算整段住宿报价，改订还须校验同店限制和原预留复用。"""
    room = catalog.room(ctx, data.get("room_id"))
    ctx.hotel = room["hotel_id"]
    hotel = Hotel.from_room(room)
    hotel.check_bookable()
    room_type = RoomType.from_record(room)
    arrival, departure = data.get("arrival"), data.get("departure")
    guests = integer(data.get("guests"), "入住人数", 1)
    room_type.check_guests(guests)
    count = interval(arrival, departure, ctx.now.date())
    if order:
        editable(ctx, order)
        require(room["hotel_id"] == order["hotel_id"], "不能跨酒店改订")
        require(arrival > ctx.now.date().isoformat(), "新方案的入住日须晚于今天")
        require(
            (room["id"], arrival, departure)
            != (order["room_id"], order["arrival"], order["departure"]),
            "仅改人数或联系方式请使用信息修改",
        )
    rows = inventory.choose_nights(
        ctx, room["id"], arrival, departure, count, order["id"] if order else None
    )
    snapshot = room_type.snapshot(hotel)
    proposal = OrderRevision(
        arrival, departure, tuple(OrderNight(r["day"], r["price"]) for r in rows)
    )
    plan = {
        "room_id": room["id"],
        "hotel_id": room["hotel_id"],
        "arrival": arrival,
        "departure": departure,
        "guests": guests,
        "snapshot": snapshot,
        "nights": proposal.prices(),
        "total": proposal.total_price(),
    }
    return plan, rows


def signature(plan, order):
    """把被确认的方案内容与原订单版本绑定，逐晚改价即使总额相同也要求重报。"""
    return digest(encode({"plan": plan, "version": order["version"] if order else None}))


def quote(ctx, data):
    """生成顾客专用报价，改订时同时返回旧方案和不恢复旧方案的说明。"""
    roles(ctx.user, CUSTOMER)
    order = scoped(ctx, data["order_id"]) if data.get("order_id") else None
    if order:
        check_version(order, data)
    plan, _ = make_plan(ctx, data, order)
    quote_id = identifier()
    ctx.db.execute(
        "INSERT INTO quotes VALUES (?,?,?,?,?)",
        (
            quote_id,
            ctx.user["id"],
            order["id"] if order else None,
            signature(plan, order),
            stamp(ctx.now),
        ),
    )
    result = {"quote_id": quote_id, "new": plan}
    if order:
        result["old"] = detail(ctx, data)["revisions"][-1]
        result["rule"] = "提交后重新等待酒店确认；被拒绝或超时后不恢复旧方案。"
    return result


def accepted(ctx, data, plan, order):
    """核对主动确认和服务器保存的报价；发现改价时要求重新取得并确认报价。"""
    require(data.get("accepted") is True, "请先核对并主动确认报价")
    saved = ctx.db.one(
        "SELECT * FROM quotes WHERE id=? AND customer_id=?",
        (data.get("quote_id"), ctx.user["id"]),
    )
    require(
        saved and saved["order_id"] == (order["id"] if order else None),
        "请先获取本次预订的有效报价",
        409,
    )
    if saved["signature"] != signature(plan, order):
        raise QuoteChanged("报价或方案已变化，请核对新报价后重新确认", 409)


def unique_booking(ctx, plan, exclude=""):
    """阻止同一顾客对同一酒店、房型及相同日期重复持有有效订单。"""
    duplicate = ctx.db.one(
        "SELECT id FROM orders WHERE customer_id=? AND hotel_id=? AND room_id=? AND arrival=? "
        "AND departure=? AND id<>? AND status IN (?,?,?)",
        (
            ctx.user["id"],
            plan["hotel_id"],
            plan["room_id"],
            plan["arrival"],
            plan["departure"],
            exclude,
            PENDING,
            CONFIRMED,
            STAYING,
        ),
    )
    require(not duplicate, "已有相同日期和房型的有效预订", 409)


def save_revision(ctx, order_id, number, plan, rows):
    """写入方案、库存和逐晚价格，全部写完后确定本版的保存时刻。"""
    ctx.db.execute(
        "INSERT INTO revisions VALUES (?,?,?,?,?,?,?,?)",
        (
            order_id,
            number,
            plan["room_id"],
            plan["arrival"],
            plan["departure"],
            stamp(ctx.now),
            encode(plan["snapshot"]),
            plan["total"],
        ),
    )
    held = {r["existing"] for r in rows if r["existing"]}
    inventory.settle(ctx, order_id, "调整预订方案", keep=held)
    for night in rows:
        allocation = inventory.reserve(ctx, order_id, plan["room_id"], night)
        ctx.db.execute(
            "INSERT INTO nights VALUES (?,?,?,?,?)",
            (order_id, number, night["day"], night["price"], allocation),
        )

    # 逐晚记录依赖方案外键。先插入方案，再在同一事务内确定本版的最终时间。
    ctx.refresh_time()
    ctx.db.execute(
        "UPDATE revisions SET saved=? WHERE order_id=? AND number=?",
        (stamp(ctx.now), order_id, number),
    )


def create(ctx, data):
    """按已确认报价创建待确认订单，预留每一晚并写入首版方案。"""
    roles(ctx.user, CUSTOMER)
    plan, rows = make_plan(ctx, data)
    accepted(ctx, data, plan, None)
    unique_booking(ctx, plan)
    guests, contact, number = guest_info(data, plan["snapshot"])
    oid = identifier()
    ctx.target = oid
    ctx.db.execute(
        "INSERT INTO orders(id,customer_id,hotel_id,room_id,arrival,departure,"
        "guests,contact,phone,status,"
        "version,revision,deadline,created) VALUES (?,?,?,?,?,?,?,?,?,?,1,1,?,?)",
        (
            oid,
            ctx.user["id"],
            plan["hotel_id"],
            plan["room_id"],
            plan["arrival"],
            plan["departure"],
            guests,
            contact,
            number,
            PENDING,
            deadline(ctx.now, plan["arrival"]),
            stamp(ctx.now),
        ),
    )
    save_revision(ctx, oid, 1, plan, rows)
    require(plan["arrival"] >= ctx.now.date().isoformat(), "入住日期不能早于今天")
    ctx.db.execute(
        "UPDATE orders SET created=?,deadline=? WHERE id=?",
        (stamp(ctx.now), deadline(ctx.now, plan["arrival"]), oid),
    )
    result = scoped(ctx, oid)
    record_event(ctx, result, "提交预订")
    return result


def amend_info(ctx, data):
    """只改人数或联系方式，即使后来改价、停售或售罄也沿用原预留和截止。"""
    roles(ctx.user, CUSTOMER)
    order = scoped(ctx, data.get("order_id"))
    check_version(order, data)
    editable(ctx, order)
    for field in ("room_id", "arrival", "departure"):
        require(
            data.get(field, order[field]) == order[field],
            "房型和日期变化须走重新报价流程",
        )
    room = catalog.room(ctx, order["room_id"])
    guests, contact, number = guest_info(data, room, order)
    ctx.db.execute(
        "UPDATE orders SET guests=?,contact=?,phone=?,version=version+1 WHERE id=?",
        (guests, contact, number, order["id"]),
    )
    result = scoped(ctx, order["id"])
    record_event(ctx, result, "修改入住信息", previous=order)
    return result


def amend_plan(ctx, data):
    """切换到经确认的新方案，复用重合预留并以成功保存时刻重算确认截止。"""
    roles(ctx.user, CUSTOMER)
    order = scoped(ctx, data.get("order_id"))
    check_version(order, data)
    plan, rows = make_plan(ctx, data, order)
    accepted(ctx, data, plan, order)
    unique_booking(ctx, plan, exclude=order["id"])
    guests, contact, number = guest_info(data, plan["snapshot"], order)
    revision = order["revision"] + 1
    save_revision(ctx, order["id"], revision, plan, rows)
    editable(ctx, order)
    require(plan["arrival"] > ctx.now.date().isoformat(), "新方案的入住日须晚于今天")
    ctx.db.execute(
        "UPDATE orders SET room_id=?,arrival=?,departure=?,guests=?,contact=?,phone=?,status=?,"
        "version=version+1,revision=?,deadline=? WHERE id=?",
        (
            plan["room_id"],
            plan["arrival"],
            plan["departure"],
            guests,
            contact,
            number,
            PENDING,
            revision,
            deadline(ctx.now, plan["arrival"]),
            order["id"],
        ),
    )
    result = scoped(ctx, order["id"])
    record_event(ctx, result, "修改预订方案", previous=order)
    return result


def record_event(ctx, result, event, *, previous=None, reason="", system=False):
    """将变更与唯一订单版本关联，并在同一事务内保留可追溯的成功日志。"""
    ctx.db.execute(
        "INSERT INTO order_events VALUES (?,?,?,?,?,?,?)",
        (
            result["id"],
            result["version"],
            result["revision"],
            event,
            result["status"],
            stamp(ctx.now),
            reason,
        ),
    )
    ctx.log(
        event,
        result["id"],
        hotel=result["hotel_id"],
        before=previous,
        after=result,
        reason=reason,
        system=system,
    )


def transition(ctx, order, status, event, reason="", *, system=False):
    """保存已通过业务校验的状态变化，并同步释放终止订单的库存、记日志和通知。"""
    if status in (CANCELLED, REJECTED):
        inventory.settle(ctx, order["id"], reason)
    ctx.db.execute(
        "UPDATE orders SET status=?,reason=?,version=version+1 WHERE id=?",
        (status, reason, order["id"]),
    )
    result = ctx.db.one("SELECT * FROM orders WHERE id=?", (order["id"],))
    notifications.publish(ctx, result, event, reason)
    record_event(ctx, result, event, previous=order, reason=reason, system=system)
    return result


def expire(ctx, order):
    """以实际执行时刻处理确认超时和未到店；每种取消只从其唯一允许的状态触发。"""
    event = Order.from_record(order).due_event(ctx.now)
    if event == "确认超时":
        return transition(ctx, order, CANCELLED, "确认超时", "酒店确认超时", system=True)
    if event == "未到店取消":
        return transition(ctx, order, CANCELLED, "未到店取消", "未到店", system=True)
    return None


def register_arrival(ctx, order):
    """接受入住服务已核实的到店登记，写实际入住时间并记录订单事件。"""
    ctx.db.execute(
        "UPDATE orders SET status=?,actual_in=?,version=version+1 WHERE id=?",
        (STAYING, stamp(ctx.now), order["id"]),
    )
    result = scoped(ctx, order["id"])
    record_event(ctx, result, "办理入住", previous=order)
    return result


def complete_stay(ctx, order, event, reason):
    """按实际离店日结算原预留，保留历史方案和总价并把订单标为已完成。"""
    inventory.settle(ctx, order["id"], reason, departed=ctx.now.date().isoformat())
    ctx.db.execute(
        "UPDATE orders SET status=?,actual_out=?,reason=?,version=version+1 WHERE id=?",
        (COMPLETED, stamp(ctx.now), reason, order["id"]),
    )
    result = scoped(ctx, order["id"])
    record_event(ctx, result, event, previous=order, reason=reason)
    return result


def decide(ctx, data, *, confirm):
    """本店工作人员在有效截止前确认或填写拒绝原因，始终沿用原方案价格。"""
    roles(ctx.user, STAFF)
    order = scoped(ctx, data.get("order_id"))
    check_version(order, data)
    require(
        order["status"] == PENDING and stamp(ctx.now) < order["deadline"],
        "订单已不在可确认时段",
        409,
    )
    if confirm:
        return transition(ctx, order, CONFIRMED, "酒店确认")
    return transition(ctx, order, REJECTED, "酒店拒绝", string(data.get("reason"), "拒绝原因"))


def cancel(ctx, data):
    """在顾客主动确认且符合当前状态对应时限时取消，并保留不可恢复的历史。"""
    roles(ctx.user, CUSTOMER)
    order = scoped(ctx, data.get("order_id"))
    check_version(order, data)
    require(data.get("accepted") is True, "请确认取消后无法恢复，重新预订须另行下单")
    allowed = Order.from_record(order).can_cancel(ctx.now)
    require(allowed, "该订单当前不能由顾客取消", 409)
    return transition(ctx, order, CANCELLED, "顾客取消", "顾客主动取消")
