# 酒店预订系统 · 实验三代码

建议先读 `run.py` 的文件说明，再从 `booking/application.py` 的 `ACTIONS` 指令表选一个动作，沿着处理函数往下看。每个 Python 文件开头说明职责，每个函数首条语句为中文文档字符串。业务时间统一为北京时间，住宿区间含入住日、不含退房日。录入价格用元，数据库与业务接口的价格快照用整数分。

## 启动与首次使用

在本目录打开 PowerShell。工作区已有 Python 3.10 虚拟环境，可直接运行以下命令。首条命令会提示设置管理员密码，一个数据库只需初始化一次。

```powershell
..\.venv\Scripts\python.exe run.py admin
..\.venv\Scripts\python.exe run.py serve
```

浏览器访问 `http://127.0.0.1:5000/`。管理员依次使用“维护酒店资料”和“创建账号”建立酒店及所属工作人员。工作人员登录后用“维护房型资料”和“设置库存和房价”配置未来几晚的库存。顾客可在登录页注册，按城市和日期查房，选择房型，查看逐晚报价并提交。酒店标识、房型标识和订单版本均可在相应目录或详情查看。

默认使用 `instance/hotel.sqlite3`，方便本地检查。要使用 PostgreSQL，在同一 PowerShell 会话将 `HOTEL_DATABASE_URL` 设为已有空库的连接串，再运行上述命令。应用会建表，账号需要在该库建表及读写数据的权限。SQLite 使用写事务互斥，PostgreSQL 使用事务级 advisory lock 串行处理本原型的写操作，并以一致快照读取统计。这样可以复现并发抢房，写吞吐量取决于单笔事务时长。

`serve` 默认同时启动独立的定时任务子进程，每十秒扫描一次。需要单独启停网页和任务时，在两个终端分别运行 `run.py worker` 和 `run.py serve --web-only`，并使用同一数据库配置。在新环境可先用 `python -m venv ..\.venv` 建立环境，再用其中的 Python 运行 `-m pip install -r requirements.txt`。

## 从 UML 找到实现

| 组件 | 源文件 | 检查重点 |
| --- | --- | --- |
| M01 账号与权限 | `booking/auth.py` | 三种身份、登录失败锁定、账号停用和会话撤销 |
| M02 酒店与房型 | `booking/catalog.py` | 工作人员所属酒店、房型人数上限、历史快照 |
| M03 库存与房价 | `booking/inventory.py` | 逐晚容量、房价、独立停售、复用和释放 |
| M04 房源查询 | `booking/search.py` | 连续可订晚数、整段最小可售数、预算和排序 |
| M05 预订与订单 | `booking/orders.py`、`booking/order_queries.py` | 两类修改、报价确认、有效订单唯一、状态事件和历史 |
| M06 入住与退房 | `booking/stays.py` | 入住时段、实际离店、提前退房和超时提醒 |
| M07 履约异常 | `booking/incidents.py` | 停售范围、受影响订单、顾客沟通和角色权限 |
| M08 系统内通知 | `booking/notifications.py` | 事件当时结果、当前订单状态、收件人和已读记录 |
| M09 订单与余房统计 | `booking/statistics.py` | 六种状态、预订金额口径、余房与可售量 |
| M10 操作日志 | `booking/audit.py` | 操作者、时刻、对象、前后值、成功或失败及原因 |

类图中的八个领域对象在 `booking/models.py`，对应关系表、主外键和唯一约束在 `booking/schema.sql`。浏览器与定时任务通过 `booking/database.py` 管理的事务访问相同数据。

## 跟读一次改订

1. 从 `orders.quote` 看旧方案和新报价如何返回。拿到报价时原订单仍然有效。
2. 从 `Application.idempotent` 进入 `orders.amend_plan`，看服务如何校验本人的订单、旧页面版本、时间、价格和新方案的库存。
3. 在 `orders.save_revision` 看两份逐晚明细如何分别保留各自的价格，再到 `inventory.reserve` 看重叠的那一晚如何引用同一条仍有效的预留。
4. 比较 `orders.amend_info`。只更改联系人或人数时，原价格、原截止和原预留仍然有效。
5. 在 `tests/test_workflows.py` 找 `test_modify_reuses_allocation_with_distinct_prices`，可以直接看到 288 元、308 元和相同占用标识的三个断言。

## 在隔离数据上验证

```powershell
..\.venv\Scripts\python.exe -m unittest discover -v
..\.venv\Scripts\python.exe -m compileall -q booking run.py
..\.venv\Scripts\ruff.exe check .
..\.venv\Scripts\ruff.exe format --check .
```

测试默认创建临时 SQLite 文件。设置 `HOTEL_TEST_POSTGRES` 后可在 PostgreSQL **专用测试库**运行同一套测试。每个用例使用独立的随机 schema 并在结束后清理。Ruff 用于开发检查，检查规则在 `pyproject.toml`；新环境可单独安装 `ruff`。

浏览器回归测试位于 `tests/workspace.test.cjs`。在能加载 Playwright 的 Node.js 环境中，运行 `node --test tests/workspace.test.cjs`。测试使用 Flask 渲染的真实页面，模拟延迟、改价和断网响应。可设置 `PYTHON` 指向已安装 Flask 的解释器，`CHROME_PATH` 指向本机 Chrome；省略后使用当前 Python 和 Playwright 安装的 Chromium。
