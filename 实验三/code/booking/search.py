"""M04 房源查询。一次读取符合组合条件的逐晚行，按房型核对连续性、总价和整段余房。"""

from itertools import groupby
from operator import itemgetter

from .domain import CUSTOMER, MAX_TOTAL_CENTS, cents, integer, interval, require, roles, string


def search(ctx, data):
    """组合城市、酒店、日期、人数、房型及总价范围，返回逐晚价格和最小余房。"""
    roles(ctx.user, CUSTOMER)
    city = string(data.get("city"), "目的地城市")
    arrival, departure = data.get("arrival"), data.get("departure")
    duration = interval(arrival, departure, ctx.now.date())
    guests = integer(data.get("guests"), "入住人数", 1)
    low = cents(data.get("min_price", 0), maximum=MAX_TOTAL_CENTS)
    high = None
    if data.get("max_price") is not None:
        high = cents(data["max_price"], maximum=MAX_TOTAL_CENTS)
    require(high is None or low <= high, "总价下限不能超过上限")
    sort = data.get("sort", "asc")
    require(sort in ("asc", "desc"), "请选择升序或降序")
    sql = (
        "SELECT r.id AS room_id,r.name AS room_name,r.bed,r.capacity,"
        "h.id AS hotel_id,h.name AS hotel_name,h.address,i.day,i.price,"
        "i.total-i.occupied AS remaining FROM hotels h JOIN rooms r ON h.id=r.hotel_id "
        "JOIN inventory i ON i.room_id=r.id WHERE h.enabled=1 AND h.city=? AND r.capacity>=? "
        "AND i.day>=? AND i.day<? AND i.stopped=0 AND i.total>i.occupied"
    )
    args = [city, guests, arrival, departure]
    for key, field in (
        ("hotel_id", "h.id"),
        ("room_id", "r.id"),
        ("room_name", "r.name"),
    ):
        if data.get(key):
            sql += f" AND {field}=?"
            args.append(data[key])
    results = []
    for _, group in groupby(
        ctx.db.all(sql + " ORDER BY r.id,i.day", args), key=itemgetter("room_id")
    ):
        nights = list(group)
        if len(nights) != duration:
            continue
        total = sum(row["price"] for row in nights)
        if total < low or high is not None and total > high:
            continue
        first = nights[0]
        item = {
            key: first[key]
            for key in (
                "room_id",
                "room_name",
                "bed",
                "capacity",
                "hotel_id",
                "hotel_name",
                "address",
            )
        }
        item.update(
            total=total,
            available=min(row["remaining"] for row in nights),
            nights=[{"day": row["day"], "price": row["price"]} for row in nights],
        )
        results.append(item)
    ranked = sorted(results, key=itemgetter("total"), reverse=sort == "desc")
    size = integer(data.get("page_size", 20), "每页结果数", 1)
    page = integer(data.get("page", 1), "页码", 1)
    offset = (page - 1) * size
    return ranked[offset : offset + size]
