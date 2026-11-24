"""M08 系统内通知。按事件记录当时的结果，订单后来变化时仍能追溯当时通知的内容。"""

from .domain import CUSTOMER, identifier, require, roles, stamp


def publish(ctx, order, event, reason):
    """在订单事务内给所属顾客写入一条持久化事件。"""
    ctx.db.execute(
        "INSERT INTO notices(id,order_id,recipient,occurred,event,status,reason) "
        "VALUES (?,?,?,?,?,?,?)",
        (
            identifier(),
            order["id"],
            order["customer_id"],
            stamp(ctx.now),
            event,
            order["status"],
            reason,
        ),
    )


def inbox(ctx, data):
    """只列出本人的通知，附带当前订单状态以区别于历史事件。"""
    roles(ctx.user, CUSTOMER)
    return ctx.db.all(
        "SELECT n.*,o.status AS current_status FROM notices n JOIN orders o ON o.id=n.order_id "
        "WHERE n.recipient=? ORDER BY n.occurred DESC,n.id",
        (ctx.user["id"],),
    )


def read(ctx, data):
    """在收件人核验成功后标记已读，重复打开保留首次阅读时间。"""
    roles(ctx.user, CUSTOMER)
    notice_id = data.get("notice_id")
    row = ctx.db.one(
        "SELECT * FROM notices WHERE id=? AND recipient=?", (notice_id, ctx.user["id"])
    )
    require(row, "通知不存在", 404)
    ctx.db.execute(
        "UPDATE notices SET read_at=COALESCE(read_at,?) WHERE id=?",
        (stamp(ctx.now), notice_id),
    )
    return ctx.db.one("SELECT * FROM notices WHERE id=?", (notice_id,))
