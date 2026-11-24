"""从真实应用和 HTTP 入口验证 UML 的状态、时序、权限及事务。

默认使用隔离的 SQLite 临时文件。设置 HOTEL_TEST_POSTGRES 为专用测试库连接串时，
每个用例在新建的随机 schema 中运行同一套断言，结束时只清理该用例创建的 schema。
"""

import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from booking import inventory
from booking.application import Application
from booking.database import Database
from booking.domain import BEIJING, RuleError, identifier
from booking.scheduler import tick
from booking.web import create_app


class Workflows(unittest.TestCase):
    """每个场景通过服务正常入口操作，并在必要时检查数据库结构不变量。"""

    def setUp(self):
        """创建独立数据库、三种角色、两名顾客及跨三晚的测试库存。"""
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        location = Path(self.temp.name) / "hotel.db"
        if os.environ.get("HOTEL_TEST_POSTGRES"):
            location = self.postgres_schema(os.environ["HOTEL_TEST_POSTGRES"])
        self.db = Database(location)
        self.db.initialize()
        self.now = datetime(2026, 11, 19, 10, tzinfo=BEIJING)
        self.app = Application(self.db, self.current_time)
        self.app.bootstrap("manager", "lab-secret")
        self.admin = self.login("manager")
        hotel = self.call(
            self.admin,
            "hotel.save",
            name="南京栖岸酒店",
            city="南京",
            address="中山路1号",
            phone="025-88880000",
        )
        self.hotel = hotel["id"]
        self.call(
            self.admin,
            "account.create",
            username="front",
            password="lab-secret",
            role="staff",
            hotel_id=self.hotel,
        )
        self.staff = self.login("front")
        self.room = self.call(self.staff, "room.save", name="江景大床房", bed="大床", capacity=2)[
            "id"
        ]
        self.stock()
        self.alice = self.register("alice")
        self.bob = self.register("bob")
        self.plan = {
            "room_id": self.room,
            "arrival": "2026-11-20",
            "departure": "2026-11-22",
            "guests": 2,
        }

    def postgres_schema(self, url):
        """在明确指定的测试库创建独占的随机模式，并注册本用例的清理操作。"""
        import psycopg
        from psycopg import sql

        name = "test_" + identifier()
        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))
        self.addCleanup(self.drop_schema, url, name)
        parts = urlsplit(url)
        query = dict(parse_qsl(parts.query))
        query["options"] = f"-csearch_path={name}"
        return urlunsplit(parts._replace(query=urlencode(query)))

    @staticmethod
    def drop_schema(url, name):
        """删除本用例创建的隔离模式，保留测试数据库其他模式。"""
        import psycopg
        from psycopg import sql

        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(name)))

    def current_time(self):
        """提供可确定重现边界时刻的北京时间。"""
        return self.now

    def call(self, token, command, **data):
        """以指定账号会话调用真实应用指令。"""
        return self.app.dispatch(command, data, token)

    def login(self, name):
        """返回该测试账号的实际登录令牌。"""
        return self.call(None, "login", username=name, password="lab-secret")["token"]

    def register(self, name):
        """通过顾客公开注册和登录入口获得会话。"""
        self.call(None, "register", username=name, password="lab-secret")
        return self.login(name)

    def stock(
        self,
        start="2026-11-20",
        end="2026-11-22",
        total=1,
        price="288.00",
        stopped=False,
    ):
        """按工作人员权限设置房型库存。"""
        return self.call(
            self.staff,
            "inventory.save",
            room_id=self.room,
            start_day=start,
            end_day=end,
            total=total,
            price=price,
            stopped=stopped,
        )

    def request(self, token=None, **changes):
        """以当前方案获取报价，构造尚未提交的顾客预订。"""
        plan = {**self.plan, **changes}
        quote = self.call(token or self.alice, "quote", **plan)
        return {
            **plan,
            "key": identifier(),
            "quote_id": quote["quote_id"],
            "accepted": True,
            "contact": "测试顾客",
            "phone": "13800000000",
        }

    def book(self, **changes):
        """通过询价、确认报价、提交三个步骤创建一笔订单。"""
        return self.call(self.alice, "order.create", **self.request(**changes))

    def act(self, token, command, order, **fields):
        """携带页面读取的版本和新的请求标识执行订单动作。"""
        return self.call(
            token,
            command,
            order_id=order["id"],
            version=order["version"],
            key=identifier(),
            **fields,
        )

    def quantities(self):
        """读取全部测试库存的当前占用数，用于核对跨日一致性。"""
        with self.db.transaction() as db:
            return [
                r["occupied"]
                for r in db.all(
                    "SELECT occupied FROM inventory WHERE room_id=? ORDER BY day",
                    (self.room,),
                )
            ]

    def test_search_price_and_blocked_night(self):
        """组合城市、酒店、容量及预算查询，中间一晚停售后整段房源消失。"""
        self.stock("2026-11-20", "2026-11-20", total=4, price=268)
        query = {**self.plan, "city": "南京", "hotel_id": self.hotel}
        results = self.call(self.alice, "search", **query)
        self.assertEqual((results[0]["total"], results[0]["available"]), (55600, 1))
        self.assertEqual(self.call(self.alice, "search", **query, max_price=500), [])
        self.assertEqual(
            self.call(self.alice, "hotels", city="南京", name="栖岸")[0]["id"],
            self.hotel,
        )
        self.stock("2026-11-21", "2026-11-21", stopped=True)
        self.assertEqual(self.call(self.alice, "search", **query), [])
        with self.assertRaises(RuleError):
            self.stock(price=0)

    def test_requote_replay_and_recovery(self):
        """验证改价后的重新同意、业务重复屏障、断网查询及取消后重放。"""
        original = self.request()
        self.stock(total=2, price=308)
        with self.assertRaises(RuleError) as caught:
            self.call(self.alice, "order.create", **original)
        fresh = caught.exception.details["quote"]
        self.assertEqual(fresh["new"]["total"], 61600)
        self.assertEqual(self.quantities(), [0, 0, 0])
        original["quote_id"] = fresh["quote_id"]
        order = self.call(self.alice, "order.create", **original)
        with self.assertRaises(RuleError):
            self.call(self.alice, "order.create", **{**original, "key": identifier()})
        with self.assertRaises(RuleError):
            self.call(self.alice, "order.create", **{**original, "phone": "13900000000"})
        self.assertEqual(
            self.call(self.alice, "request.result", key=original["key"])["id"],
            order["id"],
        )
        with self.assertRaises(RuleError):
            self.call(self.bob, "request.result", key=original["key"])
        self.act(self.alice, "order.cancel", order, accepted=True)
        self.app = Application(Database(self.db.location), self.current_time)
        self.assertEqual(self.call(self.alice, "order.create", **original)["status"], "已取消")
        self.assertEqual(self.quantities(), [0, 0, 0])
        self.assertEqual(len(self.call(self.alice, "notices")), 1)

    def test_modify_reuses_allocation_with_distinct_prices(self):
        """两版报价共享21日同一占用，并验证旧截止不能取消新方案。"""
        old = self.book()
        self.now += timedelta(minutes=5)
        self.stock(price=308)
        fields = {
            **self.plan,
            "order_id": old["id"],
            "version": old["version"],
            "arrival": "2026-11-21",
            "departure": "2026-11-23",
        }
        quote = self.call(self.alice, "quote", **fields)
        self.assertEqual(quote["old"]["total"], 57600)
        new = self.call(
            self.alice,
            "order.amend",
            **fields,
            quote_id=quote["quote_id"],
            key=identifier(),
            accepted=True,
        )
        revs = self.call(self.alice, "order", order_id=old["id"])["revisions"]
        past, present = revs[0]["nights"][1], revs[1]["nights"][0]
        self.assertEqual((past["price"], present["price"]), (28800, 30800))
        self.assertEqual(past["allocation_id"], present["allocation_id"])
        self.assertEqual(self.quantities(), [0, 1, 1])
        self.now += timedelta(minutes=25)
        self.assertEqual(tick(self.db, self.current_time), 0)
        self.assertNotEqual(old["deadline"], new["deadline"])
        with self.assertRaises(RuleError):
            self.act(self.staff, "order.confirm", old)
        self.act(self.staff, "order.reject", new, reason="无力履约")
        self.assertEqual(self.quantities(), [0, 0, 0])

    def test_contact_only_retains_snapshot_and_deadline(self):
        """售罄又停售后只改联系人仍成功，原快照、截止及预留保持一致。"""
        old = self.book()
        self.stock(price=398, stopped=True)
        self.call(self.staff, "hotel.save", hotel_id=self.hotel, address="新地址")
        new = self.act(self.alice, "order.info", old, contact="新联系人")
        self.assertEqual(
            (new["deadline"], new["revision"], new["status"]),
            (old["deadline"], 1, "待确认"),
        )
        detail = self.call(self.alice, "order", order_id=old["id"])
        self.assertEqual(detail["revisions"][0]["snapshot"]["address"], "中山路1号")
        self.assertEqual(detail["revisions"][0]["total"], 57600)
        self.assertEqual(self.quantities(), [1, 1, 0])
        with self.assertRaises(RuleError):
            self.act(self.alice, "order.info", new, guests=3)

    def test_customer_and_worker_timeout_at_deadline(self):
        """顾客恰在确认截止时提交，与定时器竞争也只产生一条超时通知。"""
        order = self.book()
        self.now += timedelta(minutes=30)
        with self.assertRaises(RuleError) as caught:
            self.act(self.alice, "order.cancel", order, accepted=True)
        self.assertEqual(caught.exception.details["reason"], "酒店确认超时")
        self.assertEqual(tick(self.db, self.current_time), 0)
        with self.assertRaises(RuleError):
            self.act(self.staff, "order.confirm", order)
        self.assertEqual(self.quantities(), [0, 0, 0])
        notices = self.call(self.alice, "notices")
        self.assertEqual([n["event"] for n in notices], ["确认超时"])
        audit = self.call(self.staff, "audit", target=order["id"])
        self.assertTrue(any(a["actor"] == "系统" and a["result"] == "成功" for a in audit))
        self.assertTrue(any(a["result"] == "失败" for a in audit))

    def test_early_departure_and_amount(self):
        """核对入住边界和提前退房的实际日期、已使用晚数与原预订金额。"""
        order = self.book()
        order = self.act(self.staff, "order.confirm", order)
        self.now = datetime(2026, 11, 20, 13, 59, tzinfo=BEIJING)
        with self.assertRaises(RuleError):
            self.act(self.staff, "stay.in", order)
        self.now += timedelta(minutes=1)
        order = self.act(self.staff, "stay.in", order)
        self.now += timedelta(hours=20)
        result = self.act(self.staff, "stay.out", order, departed=True)
        self.assertEqual(result["status"], "已完成")
        self.assertEqual(self.quantities(), [1, 0, 0])
        details = self.call(self.alice, "order", order_id=order["id"])
        self.assertEqual(
            [n["state"] for n in details["revisions"][0]["nights"]],
            ["已使用", "已释放"],
        )
        stats = self.call(self.staff, "statistics", start_day="2026-11-20", end_day="2026-11-22")
        self.assertEqual((stats["booked_amount"], stats["counts"]["已完成"]), (57600, 1))

    def test_no_show_and_late_departure(self):
        """分开验证次日零点未到店取消和退房日中午提醒，后者不能自动完成。"""
        self.stock(total=2)
        booked = self.book()
        absent = self.call(self.bob, "order.create", **self.request(self.bob))
        booked = self.act(self.staff, "order.confirm", booked)
        absent = self.act(self.staff, "order.confirm", absent)
        self.now = datetime(2026, 11, 20, 23, 59, tzinfo=BEIJING)
        booked = self.act(self.staff, "stay.in", booked)
        self.now += timedelta(minutes=1)
        self.assertEqual(tick(self.db, self.current_time), 1)
        self.assertEqual(self.call(self.bob, "order", order_id=absent["id"])["reason"], "未到店")
        self.now = datetime(2026, 11, 22, 12, tzinfo=BEIJING)
        self.assertEqual(tick(self.db, self.current_time), 1)
        self.assertEqual(tick(self.db, self.current_time), 0)
        self.assertEqual(len(self.call(self.staff, "stay.reminders")), 1)
        with self.assertRaises(RuleError):
            self.act(self.staff, "stay.out", booked, departed=True)
        self.act(self.staff, "stay.out", booked, departed=True, reason="顾客已联系并离店")
        self.assertEqual(self.call(self.staff, "stay.reminders"), [])

    def test_fulfilment_roles_and_notification_history(self):
        """平台参与通知沟通，本店工作人员执行无法履约取消，库存释放仍停售。"""
        order = self.act(self.staff, "order.confirm", self.book())
        incident = self.call(
            self.staff,
            "incident.open",
            start_day="2026-11-20",
            end_day="2026-11-21",
            reason="水管检修",
        )
        fields = {"incident_id": incident["id"], "order_id": order["id"]}
        self.assertEqual(
            self.call(self.admin, "incident", incident_id=incident["id"])["orders"][0]["id"],
            order["id"],
        )
        with self.assertRaises(RuleError):
            self.act(
                self.staff,
                "incident.resolve",
                order,
                incident_id=incident["id"],
                reason="停业",
            )
        self.call(
            self.admin,
            "incident.contact",
            **fields,
            message="已联系顾客，说明原订单处理方案",
        )
        with self.assertRaises(RuleError):
            self.act(
                self.admin,
                "incident.resolve",
                order,
                incident_id=incident["id"],
                reason="停业",
            )
        self.act(
            self.staff,
            "incident.resolve",
            order,
            incident_id=incident["id"],
            reason="停业",
        )
        notices = self.call(self.alice, "notices")
        self.assertEqual(
            {n["event"] for n in notices}, {"酒店确认", "履约异常沟通", "无法履约取消"}
        )
        self.assertTrue(all(n["current_status"] == "已取消" for n in notices))
        self.assertEqual(self.call(self.bob, "notices"), [])
        self.assertEqual(self.quantities(), [0, 0, 0])
        self.assertEqual(self.call(self.alice, "search", **self.plan, city="南京"), [])
        with self.assertRaises(RuleError):
            self.stock()
        self.call(self.staff, "incident.close", incident_id=incident["id"], reason="检修完成")
        self.stock()

    def test_concurrent_last_room(self):
        """真实并发连接竞争最后一间房，两晚要同时成功或同时不占用。"""
        barrier = Barrier(2)
        pairs = [(token, self.request(token)) for token in (self.alice, self.bob)]

        def compete(pair):
            """等待两个顾客同时进入入口，记录服务最终裁决。"""
            token, data = pair
            barrier.wait(timeout=10)
            try:
                return self.call(token, "order.create", **data)["status"]
            except RuleError as error:
                return error.status

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(compete, pairs))
        self.assertCountEqual(results, ["待确认", 409])
        self.assertEqual(self.quantities(), [1, 1, 0])

    def test_mid_transaction_failure_and_retry(self):
        """第二晚写入时中断，重新打开应用后只有重试会留下完整订单。"""
        original = self.request()
        reserve = inventory.reserve

        def interrupt(ctx, order_id, room_id, night):
            """在第一晚已写入、第二晚尚未写入的时刻模拟意外中断。"""
            if night["day"] == "2026-11-21":
                raise RuntimeError("模拟应用中断")
            return reserve(ctx, order_id, room_id, night)

        with (
            patch.object(inventory, "reserve", interrupt),
            self.assertRaises(RuntimeError),
        ):
            self.call(self.alice, "order.create", **original)
        self.app = Application(Database(self.db.location), self.current_time)
        self.assertEqual(self.quantities(), [0, 0, 0])
        self.assertEqual(self.call(self.alice, "orders"), [])
        self.call(self.alice, "order.create", **original)
        self.assertEqual(self.quantities(), [1, 1, 0])

    def test_auth_lock_revoke_and_isolation(self):
        """五次密码失败触发限时锁定；停用或变更权限使全部历史会话失效。"""
        order = self.book()
        with self.assertRaises(RuleError):
            self.call(self.bob, "order", order_id=order["id"])
        other = self.call(
            self.admin,
            "hotel.save",
            name="另一家",
            city="北京",
            address="测试路",
            phone="010-12345678",
        )
        self.call(
            self.admin,
            "account.create",
            username="other",
            password="lab-secret",
            role="staff",
            hotel_id=other["id"],
        )
        foreign = self.login("other")
        with self.assertRaises(RuleError):
            self.act(foreign, "order.confirm", order)
        self.assertEqual(self.call(foreign, "audit", target=order["id"]), [])
        for _ in range(5):
            with self.assertRaises(RuleError):
                self.call(None, "login", username="alice", password="wrong")
        with self.assertRaises(RuleError) as error:
            self.login("alice")
        self.assertEqual(error.exception.status, 429)
        self.now += timedelta(minutes=10)
        second = self.login("alice")
        uid = self.call(second, "me")["id"]
        self.call(self.admin, "account.update", user_id=uid, enabled=False)
        for token in (second, self.alice):
            with self.assertRaises(RuleError):
                self.call(token, "orders")
        self.assertEqual(self.call(self.staff, "order", order_id=order["id"])["id"], order["id"])

    def test_web_entrypoints(self):
        """从浏览器入口验证模板、登录 Cookie、授权、退出及无效请求提示。"""
        client = create_app(self.app).test_client()
        self.assertEqual(client.get("/").status_code, 200)
        with client.get("/static/workspace.js") as asset:
            self.assertEqual(asset.status_code, 200)
        self.assertEqual(client.post("/api/orders", json={}).status_code, 401)
        response = client.post("/api/login", json={"username": "alice", "password": "lab-secret"})
        self.assertIn("HttpOnly", response.headers["Set-Cookie"])
        self.assertNotIn("token", response.json)
        self.assertEqual(
            client.post("/api/search", json={**self.plan, "city": "南京"}).json[0]["total"],
            57600,
        )
        self.assertEqual(client.post("/api/inventory.save", json={}).status_code, 403)
        self.assertEqual(client.post("/api/logout", json={}).status_code, 200)
        self.assertEqual(client.post("/api/me", json={}).status_code, 401)

    def test_midnight_deadline_and_competing_timeout(self):
        """当晚临近午夜下单，截止取次日零点，人工处理与任务竞争只能取消一次。"""
        self.now = datetime(2026, 11, 20, 23, 51, tzinfo=BEIJING)
        order = self.book()
        self.assertEqual(datetime.fromisoformat(order["deadline"]).hour, 0)
        self.now += timedelta(minutes=9)
        barrier = Barrier(2)

        def timeout_task():
            """与前台约在同一时间进入定时检查。"""
            barrier.wait(timeout=10)
            return tick(self.db, self.current_time)

        with ThreadPoolExecutor(max_workers=1) as pool:
            background = pool.submit(timeout_task)
            barrier.wait(timeout=10)
            with self.assertRaises(RuleError):
                self.act(self.staff, "order.confirm", order)
            background.result(timeout=15)
        events = self.call(self.alice, "order", order_id=order["id"])["events"]
        self.assertEqual([event["event"] for event in events], ["提交预订", "确认超时"])
        self.assertEqual(len(self.call(self.alice, "notices")), 1)
        self.assertEqual(self.quantities(), [0, 0, 0])

    def test_failed_amendment_keeps_confirmed_plan(self):
        """新方案确认前一晚被停售，失败后检查旧状态、版本、价格和占用均完整。"""
        order = self.act(self.staff, "order.confirm", self.book())
        fields = {
            **self.plan,
            "arrival": "2026-11-21",
            "departure": "2026-11-23",
            "order_id": order["id"],
            "version": order["version"],
        }
        quote = self.call(self.alice, "quote", **fields)
        self.stock("2026-11-22", "2026-11-22", stopped=True)
        with self.assertRaises(RuleError):
            self.call(
                self.alice,
                "order.amend",
                **fields,
                key=identifier(),
                quote_id=quote["quote_id"],
                accepted=True,
            )
        current = self.call(self.alice, "order", order_id=order["id"])
        for key, value in order.items():
            self.assertEqual(current[key], value)
        self.assertEqual(len(current["revisions"]), 1)
        self.assertEqual(self.quantities(), [1, 1, 0])

    def test_logout_role_change_and_disabled_hotel(self):
        """退出只撤销一个会话；酒店停用与人员角色变化分别影响销售范围和会话权限。"""
        order = self.book()
        second = self.login("front")
        self.call(self.staff, "logout")
        with self.assertRaises(RuleError):
            self.call(self.staff, "orders")
        self.call(self.admin, "hotel.save", hotel_id=self.hotel, enabled=False)
        self.assertEqual(self.call(self.alice, "search", **self.plan, city="南京"), [])
        self.assertEqual(self.call(second, "order", order_id=order["id"])["id"], order["id"])
        stock = self.call(second, "inventory", start_day="2026-11-22")
        self.assertEqual((stock[0]["remaining"], stock[0]["sellable"]), (1, 0))
        uid = self.call(second, "me")["id"]
        self.call(self.admin, "account.update", user_id=uid, role="customer")
        with self.assertRaises(RuleError):
            self.call(second, "orders")
        self.assertEqual(self.call(self.login("front"), "orders"), [])
