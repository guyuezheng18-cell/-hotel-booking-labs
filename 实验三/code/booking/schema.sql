-- 领域对象使用主外键关联。时间以统一的北京时间 ISO 字符串保存，金额单位为分。
CREATE TABLE IF NOT EXISTS hotels (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, city TEXT NOT NULL,
    address TEXT NOT NULL, phone TEXT NOT NULL, enabled INTEGER NOT NULL CHECK(enabled IN (0,1))
);
CREATE TABLE IF NOT EXISTS rooms (
    id TEXT PRIMARY KEY, hotel_id TEXT NOT NULL REFERENCES hotels(id),
    name TEXT NOT NULL, bed TEXT NOT NULL, capacity INTEGER NOT NULL CHECK(capacity>0),
    UNIQUE(hotel_id,name)
);
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('customer','staff','admin')),
    hotel_id TEXT REFERENCES hotels(id), enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
    locked_until TEXT, CHECK((role='staff')=(hotel_id IS NOT NULL))
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS login_failures (
    user_id TEXT NOT NULL REFERENCES users(id), occurred TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS inventory (
    room_id TEXT NOT NULL REFERENCES rooms(id), day TEXT NOT NULL,
    total INTEGER NOT NULL CHECK(total>=0), occupied INTEGER NOT NULL DEFAULT 0,
    price INTEGER NOT NULL CHECK(price>0), stopped INTEGER NOT NULL CHECK(stopped IN (0,1)),
    PRIMARY KEY(room_id,day), CHECK(occupied>=0 AND occupied<=total)
);
CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY, customer_id TEXT NOT NULL REFERENCES users(id),
    hotel_id TEXT NOT NULL REFERENCES hotels(id), room_id TEXT NOT NULL REFERENCES rooms(id),
    arrival TEXT NOT NULL, departure TEXT NOT NULL CHECK(departure>arrival),
    guests INTEGER NOT NULL CHECK(guests>0), contact TEXT NOT NULL, phone TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('待确认','已确认','已拒绝','已取消','已入住','已完成')),
    version INTEGER NOT NULL, revision INTEGER NOT NULL, deadline TEXT NOT NULL,
    created TEXT NOT NULL, actual_in TEXT, actual_out TEXT, reason TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS active_booking ON orders(customer_id,hotel_id,room_id,arrival,departure)
    WHERE status IN ('待确认','已确认','已入住');
CREATE INDEX IF NOT EXISTS orders_by_status ON orders(status,deadline,arrival);
CREATE INDEX IF NOT EXISTS orders_by_hotel ON orders(hotel_id,arrival);
CREATE TABLE IF NOT EXISTS revisions (
    order_id TEXT NOT NULL REFERENCES orders(id), number INTEGER NOT NULL,
    room_id TEXT NOT NULL REFERENCES rooms(id), arrival TEXT NOT NULL, departure TEXT NOT NULL,
    saved TEXT NOT NULL, snapshot TEXT NOT NULL, total BIGINT NOT NULL,
    PRIMARY KEY(order_id,number)
);
CREATE TABLE IF NOT EXISTS allocations (
    id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(id),
    room_id TEXT NOT NULL, day TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('预留','已使用','已释放')),
    reserved TEXT NOT NULL, released TEXT, reason TEXT,
    FOREIGN KEY(room_id,day) REFERENCES inventory(room_id,day)
);
CREATE UNIQUE INDEX IF NOT EXISTS live_allocation ON allocations(order_id,room_id,day)
    WHERE state IN ('预留','已使用');
CREATE INDEX IF NOT EXISTS impact_range ON allocations(room_id,day,state);
CREATE TABLE IF NOT EXISTS nights (
    order_id TEXT NOT NULL, revision INTEGER NOT NULL, day TEXT NOT NULL,
    price INTEGER NOT NULL, allocation_id TEXT NOT NULL REFERENCES allocations(id),
    PRIMARY KEY(order_id,revision,day), FOREIGN KEY(order_id,revision) REFERENCES revisions(order_id,number)
);
CREATE TABLE IF NOT EXISTS order_events (
    order_id TEXT NOT NULL REFERENCES orders(id), version INTEGER NOT NULL, revision INTEGER NOT NULL,
    event TEXT NOT NULL, status TEXT NOT NULL, occurred TEXT NOT NULL, reason TEXT NOT NULL,
    PRIMARY KEY(order_id,version)
);
CREATE INDEX IF NOT EXISTS hotel_city ON hotels(city,enabled);
CREATE INDEX IF NOT EXISTS customer_orders ON orders(customer_id,created);
CREATE TABLE IF NOT EXISTS requests (
    actor TEXT NOT NULL REFERENCES users(id), key TEXT NOT NULL, command TEXT NOT NULL,
    fingerprint TEXT NOT NULL, order_id TEXT NOT NULL REFERENCES orders(id), version INTEGER NOT NULL,
    PRIMARY KEY(actor,command,key), FOREIGN KEY(order_id,version) REFERENCES order_events(order_id,version)
);
CREATE TABLE IF NOT EXISTS quotes (
    id TEXT PRIMARY KEY, customer_id TEXT NOT NULL REFERENCES users(id), order_id TEXT REFERENCES orders(id),
    signature TEXT NOT NULL, issued TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS incidents (
    id TEXT PRIMARY KEY, hotel_id TEXT NOT NULL REFERENCES hotels(id), room_id TEXT REFERENCES rooms(id),
    start_day TEXT NOT NULL, end_day TEXT NOT NULL, cause TEXT NOT NULL, created TEXT NOT NULL, closed TEXT
);
CREATE TABLE IF NOT EXISTS communications (
    id TEXT PRIMARY KEY, incident_id TEXT NOT NULL REFERENCES incidents(id), order_id TEXT NOT NULL REFERENCES orders(id),
    actor TEXT NOT NULL REFERENCES users(id), occurred TEXT NOT NULL, message TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS notices (
    id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(id), recipient TEXT NOT NULL REFERENCES users(id),
    occurred TEXT NOT NULL, event TEXT NOT NULL, status TEXT NOT NULL, reason TEXT NOT NULL,
    read_at TEXT
);
CREATE INDEX IF NOT EXISTS recipient_notices ON notices(recipient,occurred);
CREATE TABLE IF NOT EXISTS reminders (
    order_id TEXT NOT NULL REFERENCES orders(id), revision INTEGER NOT NULL, event TEXT NOT NULL,
    occurred TEXT NOT NULL, PRIMARY KEY(order_id,revision,event)
);
CREATE TABLE IF NOT EXISTS audit (
    id TEXT PRIMARY KEY, occurred TEXT NOT NULL, actor TEXT, hotel_id TEXT,
    command TEXT NOT NULL, target TEXT, before_value TEXT, after_value TEXT, result TEXT NOT NULL, reason TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_by_hotel ON audit(hotel_id,occurred);
