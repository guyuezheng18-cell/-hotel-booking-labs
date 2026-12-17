"""M10 操作日志。业务服务提交领域变更时记录前后值；入口在业务回滚后保存失败原因。"""

from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from .database import Repository
from .domain import ADMIN, STAFF, encode, identifier, roles, stamp


@dataclass
class Context:
    """携带本次操作的数据库、受信任时钟和从会话查得的身份。"""

    db: Repository
    now: datetime
    user: dict | None = None
    target: str | None = None
    hotel: str | None = None
    server_clock: Callable[[], datetime] | None = None

    def refresh_time(self):
        """在方案保存完成时重读同一服务端时钟，固定时间的上下文保持原值。"""
        if self.server_clock is not None:
            self.now = self.server_clock()

    def log(
        self,
        command,
        target=None,
        *,
        hotel=None,
        before=None,
        after=None,
        reason="",
        result="成功",
        system=False,
    ):
        """把本次操作的业务快照写入当前事务，调用者只传可留存的字段。"""
        actor = "系统" if system else self.user["id"] if self.user else None
        self.db.execute(
            "INSERT INTO audit VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                identifier(),
                stamp(self.now),
                actor,
                hotel,
                command,
                target,
                encode(before),
                encode(after),
                result,
                reason,
            ),
        )


def query(ctx, data):
    """按酒店权限、操作时间、操作人和业务对象组合查询日志。"""
    roles(ctx.user, STAFF, ADMIN)
    sql = "SELECT * FROM audit WHERE 1=1"
    args = []
    if ctx.user["role"] == STAFF:
        sql += " AND hotel_id=?"
        args.append(ctx.user["hotel_id"])
    for key, expression in (
        ("actor", "actor=?"),
        ("target", "target=?"),
        ("start_time", "occurred>=?"),
        ("end_time", "occurred<=?"),
        ("hotel_id", "hotel_id=?"),
    ):
        if data.get(key):
            sql += " AND " + expression
            args.append(data[key])
    return ctx.db.all(sql + " ORDER BY occurred DESC,id", args)
