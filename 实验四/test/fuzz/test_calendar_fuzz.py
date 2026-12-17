"""复测日历最后两天的酒店确认截止时间，覆盖北京时间和 UTC 输入。"""

from collections import Counter
from datetime import datetime, timedelta, timezone

from booking.domain import BEIJING, RuleError, deadline
from hypothesis import given, seed, settings
from hypothesis import strategies as st

BASE = datetime(9999, 12, 30, tzinfo=BEIJING)
DAY_US = 86_400_000_000
HALF_HOUR_US = 1_800_000_000
SAMPLES = 500


def test_calendar_limit_fuzz():
    """在全天和 23:30 前后 100 微秒内取样，分别核对可表示和越界的结果。"""
    times = st.one_of(
        st.integers(0, DAY_US - 1),
        st.integers(-100, 100).map(lambda n: DAY_US - HALF_HOUR_US + n),
    )
    counts = Counter()

    @seed(241220134)
    @settings(database=None, deadline=None, max_examples=SAMPLES)
    @given(st.sampled_from([(0, 0), (0, 1), (1, 1)]), times, st.booleans())
    def check(days, micros, utc):
        """通过整数微秒独立计算预期时限，避免构造超出日历的时间戳。"""
        submitted, arrival = days
        offset = submitted * DAY_US + micros
        now = BASE + timedelta(microseconds=offset)
        if utc:
            now = now.astimezone(timezone.utc)
        expected = min(offset + HALF_HOUR_US, (arrival + 1) * DAY_US)
        try:
            actual = deadline(now, "9999-12-31" if arrival else "9999-12-30")
        except RuleError as error:
            assert expected >= 2 * DAY_US and "确认截止时间超出" in str(error)
            counts["rejected"] += 1
        else:
            assert expected < 2 * DAY_US
            assert actual == (BASE + timedelta(microseconds=expected)).isoformat(
                timespec="microseconds"
            )
            counts["ok"] += 1

    check()
    assert counts.total() == SAMPLES and counts["rejected"] and counts["ok"]
    print(
        f"日期样例 {counts.total()} 组，正常返回 {counts['ok']} 组，"
        f"按预期拒绝 {counts['rejected']} 组"
    )
