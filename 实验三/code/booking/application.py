"""系统总入口：请求名 → 当前会话与角色 → 业务规则 → 事务提交 → 返回结果。

先读 ACTIONS 对照组件图，再看 dispatch 中的锁后时间校验和幂等处理。M05 的
创建、改订、取消共用事务。M06 与 M07 也在该事务调用 M05、M03、M08、M10。
独立工作进程从 scheduler 进入，和网页请求复用同一套订单到期规则。
"""

import logging
from dataclasses import dataclass
from functools import partial
from typing import Callable

from . import (
    audit,
    auth,
    catalog,
    incidents,
    inventory,
    notifications,
    order_queries,
    orders,
    search,
    statistics,
    stays,
)
from .audit import Context
from .domain import (
    ADMIN,
    CUSTOMER,
    STAFF,
    QuoteChanged,
    RuleError,
    clock,
    digest,
    encode,
    require,
    roles,
    string,
)

ALL = (CUSTOMER, STAFF, ADMIN)


@dataclass(frozen=True)
class Action:
    """注册一条可用指令，并声明角色、事务类型和订单幂等要求。"""

    handler: Callable
    roles: tuple
    write: bool = False
    order_command: bool = False


ACTIONS = {
    "me": Action(auth.me, ALL),
    "register": Action(partial(auth.create, registration=True), (), True),
    "login": Action(auth.login, (), True),
    "accounts": Action(auth.accounts, (ADMIN,)),
    "account.create": Action(auth.create, (ADMIN,), True),
    "account.update": Action(auth.manage, (ADMIN,), True),
    "hotels": Action(catalog.hotels, ALL),
    "hotel.save": Action(catalog.save_hotel, (STAFF, ADMIN), True),
    "rooms": Action(catalog.rooms, ALL),
    "room.save": Action(catalog.save_room, (STAFF,), True),
    "inventory.save": Action(inventory.save, (STAFF,), True),
    "inventory": Action(inventory.listing, (STAFF,)),
    "search": Action(search.search, (CUSTOMER,)),
    "quote": Action(orders.quote, (CUSTOMER,), True),
    "order.create": Action(orders.create, (CUSTOMER,), True, True),
    "orders": Action(order_queries.listing, ALL),
    "order": Action(order_queries.detail, ALL),
    "request.result": Action(order_queries.request_result, ALL),
    "order.info": Action(orders.amend_info, (CUSTOMER,), True, True),
    "order.amend": Action(orders.amend_plan, (CUSTOMER,), True, True),
    "order.cancel": Action(orders.cancel, (CUSTOMER,), True, True),
    "order.confirm": Action(partial(orders.decide, confirm=True), (STAFF,), True, True),
    "order.reject": Action(partial(orders.decide, confirm=False), (STAFF,), True, True),
    "stay.in": Action(stays.check_in, (STAFF,), True, True),
    "stay.out": Action(stays.check_out, (STAFF,), True, True),
    "stay.reminders": Action(stays.reminders, (STAFF,)),
    "incidents": Action(incidents.listing, (STAFF, ADMIN)),
    "incident.open": Action(incidents.open_incident, (STAFF,), True),
    "incident": Action(incidents.details, (STAFF, ADMIN)),
    "incident.contact": Action(incidents.communicate, (STAFF, ADMIN), True),
    "incident.resolve": Action(incidents.resolve_order, (STAFF,), True, True),
    "incident.close": Action(incidents.close, (STAFF,), True),
    "notices": Action(notifications.inbox, (CUSTOMER,)),
    "notice.read": Action(notifications.read, (CUSTOMER,), True),
    "statistics": Action(statistics.overview, (STAFF,)),
    "audit": Action(audit.query, (STAFF, ADMIN)),
}


class Application:
    """业务入口既供 Flask 使用，也允许测试使用隔离数据库和可控制的北京时间。"""

    def __init__(self, database, server_clock=clock):
        """提供锁后校验和方案保存共用的服务器时钟。"""
        self.database = database
        self.clock = server_clock

    def bootstrap(self, username, password):
        """在尚无平台管理员时创建首个管理员，之后通过管理员账号创建其他角色。"""
        with self.database.transaction(write=True) as db:
            require(
                not db.one("SELECT id FROM users WHERE role=? AND enabled=1", (ADMIN,)),
                "已有启用的管理员，请登录后管理账号",
                409,
            )
            ctx = Context(db, self.clock(), {"id": "本机初始化", "role": ADMIN})
            return auth.create(ctx, {"username": username, "password": password, "role": ADMIN})

    def dispatch(self, command, data, token=None):
        """在一条事务内完成身份校验、到期裁决、业务指令和成功或失败日志。"""
        require(isinstance(data, dict), "请求体必须为 JSON 对象")
        require(
            all(isinstance(v, (str, int, float, bool, type(None))) for v in data.values()),
            "参数必须为单个文本、数字或布尔值",
        )
        if command == "logout":
            with self.database.transaction(write=True) as db:
                ctx = Context(db, self.clock())
                ctx.user = auth.session_user(ctx, token)
                return auth.logout(ctx, token)
        action = ACTIONS.get(command)
        require(action, "未知操作", 404)
        with self.database.transaction(write=action.write) as db:
            ctx = Context(db, self.clock(), server_clock=self.clock)
            if action.roles:
                ctx.user = auth.session_user(ctx, token)
            if not action.write:
                roles(ctx.user, *action.roles)
                return action.handler(ctx, data)
            outcome = self.write(ctx, command, action, data)
        if isinstance(outcome, RuleError):
            try:
                with self.database.transaction(write=True) as log_db:
                    failure = Context(log_db, ctx.now, ctx.user)
                    failure.log(
                        command,
                        ctx.target,
                        hotel=ctx.hotel,
                        result="失败",
                        reason=str(outcome),
                    )
            except Exception:
                logging.exception("业务操作失败，写入独立失败日志时发生错误")
            raise outcome
        return outcome

    def write(self, ctx, command, action, data):
        """先独立裁决已到期订单，再用保存点隔离人工操作；人工失败也保留合法超时结果。"""
        uses_order = action.order_command or command in ("quote", "incident.contact")
        try:
            if action.roles:
                roles(ctx.user, *action.roles)
            if ctx.user:
                ctx.hotel = ctx.user.get("hotel_id")
            if uses_order and data.get("order_id"):
                order = order_queries.scoped(ctx, data["order_id"])
                orders.expire(ctx, order)
            ctx.db.execute("SAVEPOINT business_command")
            try:
                if action.order_command:
                    outcome = self.idempotent(ctx, command, action, data)
                else:
                    outcome = action.handler(ctx, data)
            except RuleError:
                ctx.db.execute("ROLLBACK TO SAVEPOINT business_command")
                ctx.db.execute("RELEASE SAVEPOINT business_command")
                raise
            else:
                ctx.db.execute("RELEASE SAVEPOINT business_command")
            return outcome
        except RuleError as error:
            if isinstance(error, QuoteChanged):
                error.details["quote"] = orders.quote(ctx, data)
            if uses_order and ctx.target and data.get("order_id") == ctx.target:
                current = order_queries.scoped(ctx, ctx.target)
                if command == "order.amend":
                    # 若写入期间越过原截止时间，先回滚新方案，再裁决原方案的超时。
                    current = orders.expire(ctx, current) or current
                error.details.update(
                    status=current["status"],
                    version=current["version"],
                    reason=current["reason"],
                )
            return error

    def idempotent(self, ctx, command, action, data):
        """原请求重放返回当前订单；同一标识换内容则拒绝，业务写入与请求结果一起提交。"""
        key = string(data.get("key"), "请求标识")
        actor = ctx.user["id"]
        fingerprint = digest(encode(data))
        prior = ctx.db.one(
            "SELECT * FROM requests WHERE actor=? AND command=? AND key=?",
            (actor, command, key),
        )
        if prior:
            require(
                prior["fingerprint"] == fingerprint,
                "请求标识已用于其他内容，请刷新后发起新操作",
                409,
            )
            order = order_queries.scoped(ctx, prior["order_id"])
            return orders.expire(ctx, order) or order
        result = action.handler(ctx, data)
        ctx.db.execute(
            "INSERT INTO requests VALUES (?,?,?,?,?,?)",
            (actor, key, command, fingerprint, result["id"], result["version"]),
        )
        return result
