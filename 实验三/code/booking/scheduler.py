"""独立任务进程。只读扫描候选订单，再逐单获取写锁，按最新状态、方案和时间核实。"""

import logging
from threading import Event

from . import orders, stays
from .audit import Context
from .domain import CONFIRMED, PENDING, STAYING, stamp


def tick(database, clock):
    """获取可能到期的订单，逐单重读；多进程扫描同一订单也只执行一次。"""
    now = clock()
    with database.transaction() as db:
        candidates = db.all(
            "SELECT id FROM orders WHERE (status=? AND deadline<=?) OR (status=? AND arrival<?) "
            "OR (status=? AND departure<=? AND NOT EXISTS (SELECT 1 FROM reminders m "
            "WHERE m.order_id=orders.id AND m.revision=orders.revision)) ORDER BY id",
            (
                PENDING,
                stamp(now),
                CONFIRMED,
                now.date().isoformat(),
                STAYING,
                now.date().isoformat(),
            ),
        )
    changed = 0
    for candidate in candidates:
        with database.transaction(write=True) as db:
            ctx = Context(db, clock())
            order = db.one("SELECT * FROM orders WHERE id=?", (candidate["id"],))
            if orders.expire(ctx, order) or stays.remind(ctx, order):
                changed += 1
    return changed


def run(database, clock, stop=None):
    """每十秒检查一次，并在数据库临时不可用时于下一轮重试。"""
    stop = stop or Event()
    while not stop.is_set():
        try:
            tick(database, clock)
        except Exception:
            logging.exception("本轮订单定时检查失败")
        stop.wait(10)
