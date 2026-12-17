"""M01 账号与权限。密码校验、账号锁定及会话撤销在写事务内执行；权限取自当前账号。"""

import secrets
from datetime import timedelta

from werkzeug.security import check_password_hash, generate_password_hash

from .domain import (
    ADMIN,
    CUSTOMER,
    STAFF,
    RuleError,
    digest,
    flag,
    identifier,
    require,
    roles,
    stamp,
    string,
)

PUBLIC = "id,username,role,hotel_id,enabled"


def account(ctx, user_id):
    """读取允许展示的账号资料，排除密码哈希及锁定细节。"""
    return ctx.db.one(f"SELECT {PUBLIC} FROM users WHERE id=?", (user_id,))


def session_user(ctx, token):
    """以令牌摘要查会话，并即时检查账号启用状态。"""
    require(isinstance(token, str) and token, "请先登录", 401)
    user = ctx.db.one(
        "SELECT u.id,u.username,u.role,u.hotel_id,u.enabled FROM sessions s "
        "JOIN users u ON u.id=s.user_id WHERE s.token_hash=? AND u.enabled=1",
        (digest(token),),
    )
    require(user, "会话已失效，请重新登录", 401)
    return user


def membership(ctx, role, hotel):
    """校验合法角色及其酒店归属；只有工作人员归属于一家酒店。"""
    require(role in (CUSTOMER, STAFF, ADMIN), "未知角色")
    if role == STAFF:
        require(
            ctx.db.one("SELECT id FROM hotels WHERE id=?", (hotel,)),
            "工作人员须选择已有酒店",
        )
    else:
        require(hotel is None, "此角色不能绑定酒店")


def create(ctx, data, *, registration=False):
    """顾客自助注册或管理员创建账号，明文密码仅用于生成带盐哈希。"""
    role = data.get("role", CUSTOMER)
    hotel = data.get("hotel_id") or None
    if registration:
        require(role == CUSTOMER and not hotel, "自助注册仅限顾客", 403)
    else:
        roles(ctx.user, ADMIN)
    membership(ctx, role, hotel)
    name = string(data.get("username"), "登录名")
    password = data.get("password")
    require(isinstance(password, str) and password.strip(), "请填写密码")
    require(
        not ctx.db.one("SELECT id FROM users WHERE username=?", (name,)),
        "登录名已存在",
        409,
    )
    user_id = identifier()
    ctx.db.execute(
        "INSERT INTO users(id,username,password_hash,role,hotel_id,enabled) VALUES (?,?,?,?,?,1)",
        (user_id, name, generate_password_hash(password), role, hotel),
    )
    result = account(ctx, user_id)
    ctx.log("顾客注册" if registration else "创建账号", user_id, hotel=hotel, after=result)
    return result


def login(ctx, data):
    """校验密码并签发随机会话；失败计数和锁定结果也需要持久化。"""
    username = string(data.get("username"), "登录名")
    password = data.get("password")
    require(isinstance(password, str), "请填写密码")
    record = ctx.db.one("SELECT * FROM users WHERE username=?", (username,))
    message = "账号或密码错误，或账号不可用"
    require(record and record["enabled"], message, 401)
    uid = record["id"]
    now = stamp(ctx.now)
    if record["locked_until"]:
        require(record["locked_until"] <= now, "密码登录已暂停，请稍后再试", 429)
        ctx.db.execute("UPDATE users SET locked_until=NULL WHERE id=?", (uid,))
        ctx.db.execute("DELETE FROM login_failures WHERE user_id=?", (uid,))
    if not check_password_hash(record["password_hash"], password):
        cutoff = stamp(ctx.now - timedelta(minutes=10))
        ctx.db.execute("DELETE FROM login_failures WHERE user_id=? AND occurred<?", (uid, cutoff))
        ctx.db.execute("INSERT INTO login_failures VALUES (?,?)", (uid, now))
        count = ctx.db.one("SELECT COUNT(*) AS n FROM login_failures WHERE user_id=?", (uid,))["n"]
        if count >= 5:
            until = stamp(ctx.now + timedelta(minutes=10))
            ctx.db.execute("UPDATE users SET locked_until=? WHERE id=?", (until, uid))
        ctx.target = uid
        return RuleError(
            "密码登录已暂停，请稍后再试" if count >= 5 else message,
            429 if count >= 5 else 401,
        )
    ctx.db.execute("DELETE FROM login_failures WHERE user_id=?", (uid,))
    token = secrets.token_urlsafe(32)
    ctx.db.execute("INSERT INTO sessions VALUES (?,?)", (digest(token), uid))
    return {"token": token, "user": account(ctx, uid)}


def logout(ctx, token):
    """撤销当前会话，其他设备的合法登录保持有效。"""
    ctx.db.execute("DELETE FROM sessions WHERE token_hash=?", (digest(token),))
    return {"message": "已退出"}


def manage(ctx, data):
    """更新角色、归属或启用状态，并撤销该账号全部旧会话。"""
    roles(ctx.user, ADMIN)
    uid = string(data.get("user_id"), "账号标识")
    old = account(ctx, uid)
    require(old, "账号不存在", 404)
    ctx.hotel, ctx.target = old["hotel_id"], old["id"]
    role = data.get("role", old["role"])
    hotel = data.get("hotel_id", old["hotel_id"] if role == STAFF else None) or None
    enabled = flag(data.get("enabled", bool(old["enabled"])), "启用状态")
    membership(ctx, role, hotel)
    if (role, hotel, enabled) != (old["role"], old["hotel_id"], old["enabled"]):
        ctx.db.execute(
            "UPDATE users SET role=?,hotel_id=?,enabled=? WHERE id=?",
            (role, hotel, enabled, uid),
        )
        ctx.db.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
    new = account(ctx, uid)
    ctx.log("管理账号", uid, hotel=hotel or old["hotel_id"], before=old, after=new)
    return new


def accounts(ctx, data):
    """向平台管理员列出账号及其角色和归属。"""
    roles(ctx.user, ADMIN)
    return ctx.db.all(f"SELECT {PUBLIC} FROM users ORDER BY username")


def me(ctx, data):
    """刷新页面时返回当前会话的安全账号资料。"""
    return ctx.user
