"""UML 类图中的八个领域对象。服务从关系表读取实体，把决策交给这里的纯函数式方法。

对象描述一次读取时的领域状态；Repository 负责写入，下单服务负责提交事务。
报价、方案和占用采用不同对象，使历史价格与物理占用可以分别变化。
"""

from dataclasses import asdict, dataclass
from datetime import timedelta

from .domain import CONFIRMED, PENDING, at, require, stamp


@dataclass(frozen=True)
class User:
    """已认证的操作者，只携带授权判断所需的账号身份。"""

    id: str
    role: str
    hotel_id: str | None

    @classmethod
    def from_record(cls, row):
        """提取当前会话账号的身份，不把密码或令牌带入领域模型。"""
        return cls(row["id"], row["role"], row.get("hotel_id"))

    def may_read_order(self, order):
        """按角色判断当前账号可读的订单范围。"""
        if self.role == "customer":
            return self.id == order["customer_id"]
        if self.role == "staff":
            return self.hotel_id == order["hotel_id"]
        return self.role == "admin"


@dataclass(frozen=True)
class Hotel:
    """用于预订判断和历史快照的酒店当前资料。"""

    id: str
    name: str
    city: str
    address: str
    phone: str
    enabled: bool

    @classmethod
    def from_room(cls, row):
        """从房型与酒店的联查行中提取酒店资料。"""
        return cls(
            row["hotel_id"],
            row["hotel_name"],
            row["city"],
            row["address"],
            row["hotel_phone"],
            bool(row["enabled"]),
        )

    def check_bookable(self):
        """停用酒店只供历史查询，拒绝生成新的预订方案。"""
        require(self.enabled, "该酒店已停用", 409)


@dataclass(frozen=True)
class RoomType:
    """房型的客容量属于业务约束，后续改价不影响已有订单。"""

    id: str
    name: str
    bed: str
    capacity: int

    @classmethod
    def from_record(cls, row):
        """从房型或方案快照重建客容量规则。"""
        return cls(row["id"], row["name"], row["bed"], row["capacity"])

    def check_guests(self, count):
        """人数须为正数且不超过此房型的最大入住人数。"""
        require(0 < count <= self.capacity, "入住人数超过房型上限")

    def snapshot(self, hotel):
        """复制下单时的酒店与房型信息，避免后续资料编辑覆盖历史。"""
        return {
            **asdict(self),
            "hotel_id": hotel.id,
            "hotel_name": hotel.name,
            "city": hotel.city,
            "address": hotel.address,
            "hotel_phone": hotel.phone,
        }


@dataclass(frozen=True)
class DailyInventory:
    """一个房型一晚的可用库存及停售条件。"""

    day: str
    remaining: int
    stopped: bool

    def sellable(self, today, *, reuse=False):
        """计算当晚有效可售数；只有改订原单当前有效的同晚占用才可复用。"""
        if self.stopped or self.day < today:
            return 0
        return self.remaining + int(reuse)


@dataclass(frozen=True)
class Order:
    """订单状态、确认时限和版本构成订单可操作性的依据。"""

    status: str
    arrival: str
    deadline: str

    @classmethod
    def from_record(cls, row):
        """提取本版订单的时间边界字段。"""
        return cls(row["status"], row["arrival"], row["deadline"])

    def can_cancel(self, now):
        """按待确认截止或已确认订单的入住日零点判断顾客取消资格。"""
        if self.status == PENDING:
            return stamp(now) < self.deadline
        return self.status == CONFIRMED and now < at(self.arrival)

    def can_amend(self, now):
        """核对原入住日零点与当前订单状态两项改订条件。"""
        return now < at(self.arrival) and self.can_cancel(now)

    def due_event(self, now):
        """给出当前订单应执行的自动事件，未到期则返回空值。"""
        if self.status == PENDING and stamp(now) >= self.deadline:
            return "确认超时"
        if self.status == CONFIRMED and now >= at(self.arrival) + timedelta(days=1):
            return "未到店取消"
        return None


@dataclass(frozen=True)
class OrderNight:
    """报价或方案内不可覆盖的一晚价格快照，以人民币分计。"""

    day: str
    price: int


@dataclass(frozen=True)
class OrderRevision:
    """一次预订方案中的住宿区间及整段逐晚报价。"""

    arrival: str
    departure: str
    nights: tuple[OrderNight, ...]

    def total_price(self):
        """逐晚累加整数分，避免小数舍入误差。"""
        return sum(night.price for night in self.nights)

    def prices(self):
        """输出可冻结在报价指纹和历史方案中的逐晚记录。"""
        return [asdict(night) for night in self.nights]


@dataclass(frozen=True)
class InventoryAllocation:
    """引用同一房型和日期物理库存的一次占用。"""

    id: str
    day: str
    state: str

    def after_departure(self, departure):
        """实际离店日之前记已使用，从离店日当晚起释放。"""
        if self.state != "预留":
            return self.state
        return "已使用" if self.day < departure else "已释放"
