"""酒店预订系统运行入口。

浏览器 → Flask 路由 → Application.dispatch → M01 身份校验 → 相应业务服务。
写操作在同一事务内保存领域记录、预留库存、通知和成功日志；worker 复用相同规则
核实截止时间。默认本机 SQLite，配置 HOTEL_DATABASE_URL 可连接设计中的 PostgreSQL。
从本目录运行 python run.py admin 初始化管理员，然后 python run.py serve 启动原型。
"""

import argparse
import os
from getpass import getpass
from multiprocessing import Process
from pathlib import Path

from booking.application import Application
from booking.database import Database
from booking.domain import RuleError, clock
from booking.scheduler import run as run_worker
from booking.web import create_app


def worker_process(location):
    """在独立进程内打开自己的数据库连接，持续核实订单时限。"""
    run_worker(Database(location), clock)


def main():
    """解析本机启动方式，初始化数据库后启动网页、独立调度器或管理员引导。"""
    parser = argparse.ArgumentParser(description="酒店预订系统")
    parser.add_argument("mode", choices=("admin", "serve", "worker"), nargs="?", default="serve")
    parser.add_argument("--username", default="admin", help="初始平台管理员的登录名")
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--web-only", action="store_true", help="已有独立 worker 时只启动网页")
    args = parser.parse_args()
    location = os.environ.get("HOTEL_DATABASE_URL") or str(
        Path(__file__).resolve().parent / "instance" / "hotel.sqlite3"
    )
    database = Database(location)
    database.initialize()
    application = Application(database)
    if args.mode == "admin":
        try:
            user = application.bootstrap(args.username, getpass("请设置初始管理员密码："))
        except RuleError as error:
            parser.exit(1, str(error) + "\n")
        print("管理员已建立：", user["username"])
    elif args.mode == "worker":
        worker_process(location)
    else:
        process = None
        if not args.web_only:
            process = Process(target=worker_process, args=(location,), daemon=True)
            process.start()
        try:
            create_app(application).run(host="127.0.0.1", port=args.port, use_reloader=False)
        finally:
            if process:
                process.terminate()
                process.join()


if __name__ == "__main__":
    main()
