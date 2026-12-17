"""共用领域约束。HTTP 输入在此转换为日期、整数和金额，订单状态和时间规则在此定义。"""

import hashlib
import json
import re
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from uuid import uuid4

BEIJING = timezone(timedelta(hours=8))
PENDING, CONFIRMED, REJECTED, CANCELLED, STAYING, COMPLETED = (
    "待确认",
    "已确认",
    "已拒绝",
    "已取消",
    "已入住",
    "已完成",
)
STATUSES = (PENDING, CONFIRMED, REJECTED, CANCELLED, STAYING, COMPLETED)
CUSTOMER, STAFF, ADMIN = "customer", "staff", "admin"
# inventory.price 和 revisions.total 分别按 INTEGER、BIGINT 存储整数分。
MAX_NIGHTLY_CENTS = 2**31 - 1
MAX_TOTAL_CENTS = 2**63 - 1


class RuleError(Exception):
    """可向用户说明的业务错误，携带 HTTP 状态码和纠正操作所需的信息。"""

    def __init__(self, message, status=400, **details):
        """记录错误说明、状态码以及最新订单或报价。"""
        super().__init__(message)
        self.status = status
        self.details = details


def require(condition, message, status=400):
    """条件不成立时终止当前操作，并让调用层回滚变更。"""
    if not condition:
        raise RuleError(message, status)


class QuoteChanged(RuleError):
    """原报价归属有效，但与当前方案或逐晚价格不同，需要再次确认。"""


def identifier():
    """生成可跨进程分配的实体标识。"""
    return uuid4().hex


def clock():
    """获取带北京时间时区的服务器当前时间。"""
    return datetime.now(BEIJING)


def stamp(moment):
    """将时刻统一为可直接比较的北京时间字符串。"""
    return moment.astimezone(BEIJING).isoformat(timespec="microseconds")


def at(day, hour=0):
    """将营业日期和本地整点组合为可比较的时刻。"""
    return datetime.combine(parse_day(day), time(hour), BEIJING)


def parse_day(value):
    """严格解析四位年份、两位月份和两位日期。"""
    try:
        parsed = date.fromisoformat(value)
        require(parsed.isoformat() == value, "日期格式应为 YYYY-MM-DD")
        return parsed
    except (ValueError, TypeError):
        raise RuleError("日期格式应为 YYYY-MM-DD") from None


def interval(start, end, today=None):
    """验证含起日、不含终日的住宿区间，并返回晚数。"""
    first, last = parse_day(start), parse_day(end)
    require(first < last, "退房日期必须晚于入住日期")
    require(today is None or first >= today, "入住日期不能早于今天")
    return (last - first).days


def deadline(now, arrival):
    """先比较距两个时限的时长，只构造较早的截止时刻。"""
    start = at(arrival)
    try:
        submitted = now.astimezone(BEIJING)
        # 入住日可能已经是日历最后一天，不能先构造次日零点。
        until_midnight = timedelta(days=1) - (submitted - start)
        return stamp(submitted + min(timedelta(minutes=30), until_midnight))
    except OverflowError:
        raise RuleError("确认截止时间超出支持的日期范围") from None


def string(value, label):
    """读取必填文本，去掉两端空白。"""
    require(isinstance(value, str) and bool(value.strip()), f"请填写{label}")
    return value.strip()


def phone(value):
    """校验顾客或酒店联系电话，允许国际前缀和常见分隔符。"""
    value = string(value, "联系电话")
    require(
        re.fullmatch(r"[+()\d -]+", value) and 5 <= len(re.sub(r"\D", "", value)) <= 18,
        "联系电话格式不正确",
    )
    return value


def integer(value, label, minimum=0):
    """验证非负或正整数，避免小数和布尔值被隐式截断。"""
    require(
        type(value) is int or isinstance(value, str) and re.fullmatch(r"[0-9]+", value),
        f"{label}必须为整数",
    )
    try:
        number = int(value)
    except ValueError:
        raise RuleError(f"{label}超出范围") from None
    require(minimum <= number <= 2147483647, f"{label}超出允许范围")
    return number


def flag(value, label):
    """只接受明确的布尔选择，防止字符串 false 被解释为真。"""
    require(type(value) is bool, f"{label}必须为布尔值")
    return int(value)


def cents(value, *, maximum=MAX_NIGHTLY_CENTS):
    """把元精确转为分，默认按单晚房价限额校验，整段预算可指定总价限额。"""
    try:
        amount = Decimal(str(value))
        require(amount.is_finite() and 0 <= amount <= Decimal(maximum) / 100, "金额超出范围")
        require(amount == amount.quantize(Decimal("0.01")), "金额最多保留两位小数")
        return int(amount * 100)
    except (InvalidOperation, ValueError, TypeError):
        raise RuleError("金额格式不正确") from None


def encode(value):
    """用确定性的 JSON 表示保存快照和计算请求指纹。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    """生成会话凭据或幂等输入的摘要，数据库不保存原始令牌。"""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def roles(user, *allowed):
    """在访问业务数据前验证当前账号角色。"""
    require(user and user["role"] in allowed, "当前账号无此操作权限", 403)


def hotel_scope(user, hotel_id):
    """平台管理员可跨酒店查询，工作人员仅能访问所属酒店。"""
    roles(user, STAFF, ADMIN)
    require(user["role"] == ADMIN or user["hotel_id"] == hotel_id, "无权访问该酒店", 403)
