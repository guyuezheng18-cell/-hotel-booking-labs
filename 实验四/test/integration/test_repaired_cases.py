"""缺陷修复回归测试。用临时 SQLite 核对保存时间、整段预算和可追溯的失败记录。"""

from datetime import datetime, timedelta

import pytest
from booking.database import Repository
from booking.domain import RuleError, identifier, stamp
from booking.scheduler import tick
from tests import test_workflows


@pytest.fixture
def hotel(monkeypatch):
    """隔离工作流数据，避免读取开发库或外部测试库。"""
    monkeypatch.delenv("HOTEL_TEST_POSTGRES", raising=False)
    w = test_workflows.Workflows()
    try:
        w.setUp()
        yield w
    finally:
        w.doCleanups()


def delay_last_night(w, monkeypatch):
    """在两晚方案的最后一条明细写入后推进时钟，模拟保存耗时八秒。"""
    execute = Repository.execute
    count = 0

    def delayed(repo, sql, args=()):
        """只对本次保存生效，不改变后续读取和超时扫描的时钟。"""
        nonlocal count
        result = execute(repo, sql, args)
        if sql.startswith("INSERT INTO nights"):
            count += 1
            if count == 2:
                w.now += timedelta(seconds=8)
        return result

    monkeypatch.setattr(Repository, "execute", delayed)


def shift_request(w, old):
    """取得顺延一天的新报价，保留原订单版本与请求标识。"""
    plan = dict(
        w.plan,
        order_id=old["id"],
        version=old["version"],
        arrival="2026-11-21",
        departure="2026-11-23",
    )
    quote = w.call(w.alice, "quote", **plan)
    return dict(plan, quote_id=quote["quote_id"], key=identifier(), accepted=True)


def test_late_creation_uses_save_time_and_midnight(hotel, monkeypatch):
    """首次下单保存跨过 23:30，创建、首版、事件时间相同，截止取次日零点。"""
    w = hotel
    w.now = w.now.replace(day=20, hour=23, minute=29, second=58)
    delay_last_night(w, monkeypatch)
    order = w.book()
    detail = w.call(w.alice, "order", order_id=order["id"])
    assert w.now.strftime("%H:%M:%S") == "23:30:06"
    assert order["created"] == detail["revisions"][0]["saved"] == stamp(w.now)
    assert detail["events"][0]["occurred"] == stamp(w.now)
    assert order["deadline"] == "2026-11-21T00:00:00.000000+08:00"


def test_saved_amendment_keeps_full_window_on_replay(hotel, monkeypatch):
    """保存后的三十分钟内重试不延时，旧截止不生效，新截止只释放一次。"""
    w = hotel
    old = w.book()
    w.now += timedelta(minutes=5)
    req = shift_request(w, old)
    delay_last_night(w, monkeypatch)
    new = w.call(w.alice, "order.amend", **req)
    saved = w.now
    assert saved.strftime("%H:%M:%S") == "10:05:08"
    detail = w.call(w.alice, "order", order_id=old["id"])
    assert [r["saved"] for r in detail["revisions"]] == [old["created"], stamp(saved)]
    assert detail["events"][-1]["occurred"] == stamp(saved)
    audit = w.call(w.admin, "audit", target=old["id"])
    assert [a["occurred"] for a in audit if a["command"] == "修改预订方案"] == [stamp(saved)]
    assert new["deadline"] == stamp(saved + timedelta(minutes=30))
    w.now = saved + timedelta(minutes=30, microseconds=-1)
    assert tick(w.db, w.current_time) == 0
    assert w.call(w.alice, "order.amend", **req)["deadline"] == new["deadline"]
    assert w.quantities() == [0, 1, 1]
    w.now += timedelta(microseconds=1)
    assert tick(w.db, w.current_time) == 1
    assert tick(w.db, w.current_time) == 0
    assert w.quantities() == [0, 0, 0]


def test_expired_during_amendment_rolls_back_before_timeout(hotel, monkeypatch):
    """写入过程中原方案到期，回滚新明细和预留，再按原版本取消。"""
    w = hotel
    old = w.book()
    w.now = datetime.fromisoformat(old["deadline"]) - timedelta(seconds=1)
    req = shift_request(w, old)
    delay_last_night(w, monkeypatch)
    with pytest.raises(RuleError) as caught:
        w.call(w.alice, "order.amend", **req)
    assert caught.value.details["reason"] == "酒店确认超时"
    detail = w.call(w.alice, "order", order_id=old["id"])
    assert detail["status"] == "已取消"
    assert detail["deadline"] == old["deadline"]
    assert [r["total"] for r in detail["revisions"]] == [57600]
    assert [e["event"] for e in detail["events"]] == ["提交预订", "确认超时"]
    assert w.quantities() == [0, 0, 0]
    assert tick(w.db, w.current_time) == 0
    assert len(w.call(w.alice, "notices")) == 1


def test_three_night_budget_preserves_single_night_limit(hotel):
    """三晚均取最高单价，核对预算两端、精度限制和单晚限额。"""
    w = hotel
    w.stock(price="21474836.47")
    query = dict(w.plan, city="南京", departure="2026-11-23")
    total = "64424509.41"
    result = w.call(w.alice, "search", **query, min_price=total, max_price=total)
    assert [(r["room_id"], r["total"]) for r in result] == [(w.room, 6442450941)]
    assert w.call(w.alice, "search", **query, min_price="64424509.42") == []
    assert w.call(w.alice, "search", **query, max_price="64424509.40") == []
    for invalid in ("-1", "0.001", "NaN", "92233720368547758.08"):
        with pytest.raises(RuleError, match="金额"):
            w.call(w.alice, "search", **query, max_price=invalid)
    with pytest.raises(RuleError, match="总价下限"):
        w.call(w.alice, "search", **query, min_price=total, max_price="64424509.40")
    with pytest.raises(RuleError, match="金额超出范围"):
        w.stock(price="21474836.48")


def test_invalid_edits_keep_verified_target(hotel):
    """已授权的资料修改失败后可按对象查到原因，不接受额外传入的订单号作为日志对象。"""
    w = hotel
    staff = w.call(w.staff, "me")["id"]
    for actor, command, target, data, reason in (
        (w.staff, "room.save", w.room, dict(room_id=w.room, order_id=w.room, bed=""), "床型"),
        (w.admin, "hotel.save", w.hotel, dict(hotel_id=w.hotel, phone="x"), "联系电话"),
        (w.admin, "account.update", staff, dict(user_id=staff, enabled="true"), "启用状态"),
    ):
        with pytest.raises(RuleError, match=reason):
            w.call(actor, command, **data)
        logs = w.call(w.admin, "audit", target=target, hotel_id=w.hotel)
        failed = [r for r in logs if r["command"] == command and r["result"] == "失败"]
        assert len(failed) == 1
        assert failed[0]["target"] == target and reason in failed[0]["reason"]


def test_cross_hotel_and_missing_room_do_not_attach_target(hotel):
    """外店工作人员和不存在的房型均不能让失败记录挂到未授权对象名下。"""
    w = hotel
    other = w.call(
        w.admin, "hotel.save", name="湖畔酒店", city="南京", address="湖路2号", phone="1234567"
    )
    w.call(
        w.admin,
        "account.create",
        username="otherstaff",
        password="lab-secret",
        role="staff",
        hotel_id=other["id"],
    )
    token = w.login("otherstaff")
    for rid, status in ((w.room, 403), ("missing", 404)):
        with pytest.raises(RuleError) as caught:
            w.call(token, "room.save", room_id=rid, capacity=0)
        assert caught.value.status == status
        assert w.call(token, "audit", target=rid) == []
    failed = [r for r in w.call(token, "audit") if r["command"] == "room.save"]
    assert len(failed) == 2
    assert all(r["result"] == "失败" and r["target"] is None for r in failed)
    assert all(r["hotel_id"] == other["id"] for r in failed)
