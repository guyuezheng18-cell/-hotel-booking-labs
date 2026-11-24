"""数据访问层。每个请求持有一个连接和事务，各服务共用它保存订单、库存、通知及日志。"""

import sqlite3
from contextlib import contextmanager
from pathlib import Path


class Repository:
    """把两种数据库的结果统一为字典，调用处只使用参数化 SQL。"""

    def __init__(self, connection, postgres):
        """保存本次事务的连接和数据库类型。"""
        self.connection = connection
        self.postgres = postgres

    def execute(self, sql, args=()):
        """将统一的问号占位符转换为驱动语法并执行一条语句。"""
        if self.postgres:
            sql = sql.replace("?", "%s")
        return self.connection.execute(sql, tuple(args))

    def one(self, sql, args=()):
        """读取第一条记录，查无结果时返回 None。"""
        row = self.execute(sql, args).fetchone()
        return dict(row) if row is not None else None

    def all(self, sql, args=()):
        """读取完整结果集，使事务外的调用方也可以访问普通字典。"""
        return [dict(row) for row in self.execute(sql, args).fetchall()]


class Database:
    """启动时建表，运行时按读写模式开启一致性事务。"""

    def __init__(self, location):
        """识别 PostgreSQL 连接串或 SQLite 文件路径。"""
        self.location = str(location)
        self.postgres = self.location.startswith(("postgres://", "postgresql://"))

    def connect(self):
        """建立独立连接；SQLite 对每个连接都要显式打开外键。"""
        if self.postgres:
            import psycopg
            from psycopg.rows import dict_row

            return psycopg.connect(self.location, row_factory=dict_row, autocommit=True)
        connection = sqlite3.connect(self.location, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    def initialize(self):
        """启用本地并发读并按外键顺序建立两种数据库共用的表。"""
        if not self.postgres:
            Path(self.location).parent.mkdir(parents=True, exist_ok=True)
            connection = self.connect()
            try:
                connection.execute("PRAGMA journal_mode=WAL")
            finally:
                connection.close()
        schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
        with self.transaction(write=True) as db:
            for statement in schema.split(";"):
                if statement.strip():
                    db.execute(statement)

    @contextmanager
    def transaction(self, write=False):
        """写事务串行校验库存；读事务使用一致快照，异常时整体回滚。"""
        connection = self.connect()
        db = Repository(connection, self.postgres)
        started = False
        try:
            if self.postgres:
                db.execute("BEGIN" if write else "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
                started = True
                if write:
                    db.execute("SELECT pg_advisory_xact_lock(241220134)")
            else:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                started = True
            yield db
            db.execute("COMMIT")
        except BaseException:
            if started:
                db.execute("ROLLBACK")
            raise
        finally:
            connection.close()
