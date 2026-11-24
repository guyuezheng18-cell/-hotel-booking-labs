/* 浏览器只组织表单、确认步骤和结果展示，业务授权、报价及时间均由服务器判定。 */
"use strict";
const config = JSON.parse(document.getElementById("config").textContent);
const label = config.labels,
  forms = config.forms;
const roleNames = {
  customer: "顾客",
  staff: "酒店工作人员",
  admin: "平台管理员",
};
const byId = (id) => document.getElementById(id);
let user,
  current,
  activeQuote,
  defaults = {};
const options = {
  sort: { asc: "总价从低到高", desc: "总价从高到低" },
  role: roleNames,
  status: Object.fromEntries(config.statuses.map((s) => [s, s])),
  enabled: { true: "启用", false: "停用" },
  stopped: { true: "停售", false: "在售" },
};
const notes = {
  quote: "首次预订请选择房型和日期。改订还需填写原订单号和当前版本。",
  "hotel.save":
    "新建时填写名称、城市、地址及电话。更新已有酒店时填写酒店标识。",
  "room.save":
    "新建时填写名称、床型和最多入住人数。更新已有房型时填写房型标识。",
  "incident.open": "留空房型表示整家酒店停售，起止日期均包含在内。",
  "stay.out": "预订退房日中午十二点起办理退房，需要填写延迟原因。",
  search: "酒店默认查询全部。可在酒店目录按城市和名称查找，再选定一家酒店。",
  "incident.close": "结束异常后，请核实容量，再到库存页恢复销售。",
};
function element(tag, text, css) {
  // 创建文本节点显示业务数据，避免将用户输入解释为 HTML。
  const e = document.createElement(tag);
  if (text !== undefined) e.textContent = text;
  if (css) e.className = css;
  return e;
}
async function call(command, data) {
  // 所有操作均经 JSON 入口，保留服务器报告的错误和到期结果。
  const response = await fetch("/api/" + command, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
  const result = await response.json();
  if (!response.ok) {
    const error = Error(
      [result.error, result.status, result.reason].filter(Boolean).join(" · "),
    );
    error.status = response.status;
    error.quote = result.quote;
    throw error;
  }
  return result;
}
function actionButton(box, title, callback) {
  // 为上下文操作建立按钮，禁用期间避免误点重复发起请求。
  const button = element("button", title, "secondary");
  button.type = "button";
  box.append(button);
  button.onclick = async () => {
    button.disabled = true;
    try {
      await callback();
    } catch (e) {
      feedback(e.message);
    } finally {
      button.disabled = false;
    }
  };
}
function feedback(message) {
  // 将操作反馈显示在当前工作区并告知辅助技术。
  byId("feedback").textContent = message;
}
function showUser(account) {
  // 按当前角色建立菜单；服务器仍独立验证每次请求。
  user = account;
  byId("auth").hidden = true;
  byId("workspace").hidden = false;
  byId("logout").hidden = false;
  byId("identity").textContent =
    account.username + " · " + roleNames[account.role];
  const menu = byId("menu");
  menu.replaceChildren();
  for (const [key, [title]] of Object.entries(forms)) {
    if (config.roles[key].includes(account.role))
      actionButton(menu, title, () => openForm(key));
  }
  openForm(
    account.role === "customer"
      ? "search"
      : account.role === "staff"
        ? "orders"
        : "hotels",
  );
}
function makeField(spec, values) {
  // 根据字段定义创建日期、金额、枚举或显式确认控件。
  const key = spec.replace(/[?+]$/, ""),
    optional = spec.endsWith("?"),
    checkbox = spec.endsWith("+");
  const wrap = element("label", label[key] + (optional ? "（可选）" : ""));
  let input;
  if (options[key]) {
    input = element("select");
    if (optional) input.append(new Option("请选择", ""));
    for (const [value, text] of Object.entries(options[key]))
      input.append(new Option(text, value));
  } else {
    input = element("input");
    if (checkbox) input.type = "checkbox";
    else if (["arrival", "departure", "start_day", "end_day"].includes(key))
      input.type = "date";
    else if (["start_time", "end_time"].includes(key))
      input.type = "datetime-local";
    else if (
      [
        "price",
        "min_price",
        "max_price",
        "capacity",
        "guests",
        "total",
        "version",
      ].includes(key)
    ) {
      input.type = "number";
      input.step = ["price", "min_price", "max_price"].includes(key)
        ? ".01"
        : "1";
    } else if (key === "password") input.type = "password";
  }
  input.name = key;
  input.required = !optional;
  if (values[key] !== undefined && !checkbox) input.value = String(values[key]);
  wrap.append(input);
  return wrap;
}
function readForm(form) {
  // 将可选空值省略，将显式选择的布尔值还原为 JSON 布尔值。
  const data = {};
  for (const field of form.elements) {
    if (!field.name || field.value === "") continue;
    const key = field.name;
    if (field.type === "checkbox") data[key] = field.checked;
    else if (["enabled", "stopped"].includes(key))
      data[key] = field.value === "true";
    else if (["start_time", "end_time"].includes(key))
      data[key] =
        field.value +
        (key === "end_time" ? ":59.999999" : ":00.000000") +
        "+08:00";
    else data[key] = field.value;
  }
  return data;
}
function openForm(key, values = {}) {
  // 切换业务操作并使用调用处传入的主键、日期及订单版本预填表单。
  current = key;
  activeQuote = null;
  defaults = values;
  feedback("");
  byId("result").replaceChildren();
  byId("title").textContent = forms[key][0];
  byId("help").textContent = notes[key] || "";
  for (const button of byId("menu").children)
    button.setAttribute(
      "aria-current",
      String(button.textContent === forms[key][0]),
    );
  const form = byId("operation");
  form.replaceChildren();
  for (const spec of forms[key][1].split(" ").filter(Boolean)) {
    if (key === "hotel.save" && user.role === "staff" && spec === "enabled?")
      continue;
    form.append(makeField(spec, values));
  }
  if (key === "search") attachHotelSearch(form, values);
  const submit = element(
    "button",
    key === "order.cancel" ? "核对待取消订单" : forms[key][0],
  );
  submit.type = "submit";
  form.append(submit);
  if (key === "order.cancel" && values.order_id)
    previewCancel(values.order_id).catch((err) => feedback(err.message));
  showRecovery();
}
function attachHotelSearch(form, values) {
  // 酒店名称在当前城市内即时筛选；切换城市时清除之前选定的酒店标识。
  const old = form.elements.hotel_id,
    select = element("select");
  select.name = "hotel_id";
  const wrapper = old.parentElement;
  wrapper.textContent = "酒店（可选）";
  wrapper.append(select);
  const filter = element("input");
  filter.type = "search";
  filter.placeholder = "按酒店名称查找";
  filter.setAttribute("aria-label", "按酒店名称查找");
  wrapper.prepend(filter);
  let serial = 0;
  async function refresh(preferred) {
    // 只显示最新一次城市或名称查询的结果，防止慢请求覆盖新的选择。
    const requestNo = ++serial,
      city = form.elements.city.value.trim();
    select.replaceChildren(new Option("全部酒店", ""));
    if (!city) return;
    try {
      const items = await call("hotels", { city, name: filter.value.trim() });
      if (serial !== requestNo) return;
      for (const hotel of items)
        select.append(new Option(hotel.name, hotel.id));
      if (preferred && items.some((item) => item.id === preferred))
        select.value = preferred;
    } catch (error) {
      if (serial === requestNo) feedback(error.message);
    }
  }
  form.elements.city.addEventListener("input", () => {
    filter.value = "";
    refresh();
  });
  filter.addEventListener("input", () => refresh());
  refresh(values.hotel_id);
}
function pendingKey(owner, command, key) {
  // 每条记录独占一个键，操作类型和请求标识都参与定位。
  return (
    pendingPrefix(owner) +
    encodeURIComponent(command) +
    ":" +
    encodeURIComponent(key)
  );
}
function pendingPrefix(owner) {
  // 用分隔符限定当前用户的记录范围。
  return "hotel.pending." + encodeURIComponent(owner) + ":";
}
function remember(command, data) {
  // 首次发送前冻结原请求；重试必须沿用相同内容。
  const key = pendingKey(user.id, command, data.key);
  const serialized = JSON.stringify({ command, data });
  const previous = sessionStorage.getItem(key);
  if (previous !== null && previous !== serialized)
    throw Error("此请求标识已有待核实内容，请从原恢复入口重试。");
  if (previous === null) sessionStorage.setItem(key, serialized);
  showRecovery();
  return key;
}
function showRecovery() {
  // 升级旧版单条记录，然后为当前用户的每个请求分别提供查询和重试。
  const box = byId("recovery");
  box.replaceChildren();
  const owner = user.id;
  const legacyKey = "hotel.pending." + owner;
  const legacy = sessionStorage.getItem(legacyKey);
  if (legacy !== null) {
    const { command, data } = JSON.parse(legacy);
    const key = pendingKey(owner, command, data.key);
    if (sessionStorage.getItem(key) === null)
      sessionStorage.setItem(key, legacy);
    sessionStorage.removeItem(legacyKey);
  }
  for (const key of Object.keys(sessionStorage)) {
    if (!key.startsWith(pendingPrefix(owner))) continue;
    const { command, data } = JSON.parse(sessionStorage.getItem(key));
    const item = element("section");
    const title =
      forms[command]?.[0] ||
      (command === "order.create" ? "提交预订" : "修改预订方案");
    item.append(element("p", title + " · 待核实请求 · " + data.key));
    actionButton(item, "查询本次结果", async () => {
      const result = await call("request.result", { key: data.key, command });
      forget(key);
      if (user.id === owner) render("order", result, {});
    });
    actionButton(item, "重试原请求", async () => {
      try {
        await submitData(command, data);
      } catch (error) {
        if (!error.quote) throw error;
        feedback(error.message);
        actionButton(byId("feedback"), "按原条件重新报价", () => {
          openForm("quote", data);
          return requestQuote(readForm(byId("operation")));
        });
      }
    });
    box.append(item);
  }
}
function forget(key) {
  // 异步响应只清理发出请求时保存的那一条记录。
  sessionStorage.removeItem(key);
  showRecovery();
}
function recordView(box, item) {
  // 展示常用业务字段，完整方案和逐晚明细可展开核对。
  for (const [key, value] of Object.entries(item)) {
    if (
      value === null ||
      value === "" ||
      typeof value === "object" ||
      !label[key]
    )
      continue;
    const title =
      key === "total" && ("nights" in item || "snapshot" in item)
        ? "住宿总价（分）"
        : label[key];
    box.append(
      element(
        "p",
        title + " · " + (key === "price" ? (value / 100).toFixed(2) : value),
      ),
    );
  }
  const detail = element("details");
  detail.append(
    element("summary", "查看完整记录"),
    element("pre", JSON.stringify(item, null, 2)),
  );
  box.append(detail);
}
function render(command, result, data) {
  // 按结果类别连接选房、核价、订单决策、沟通和通知等后续操作。
  activeQuote = null;
  const root = byId("result");
  root.replaceChildren();
  feedback("");
  const items = Array.isArray(result) ? result : [result];
  if (command === "search") {
    const page = data.page || 1,
      pager = element("div", undefined, "actions");
    if (page > 1)
      actionButton(pager, "上一页", () =>
        submitData("search", { ...data, page: page - 1 }),
      );
    if (items.length === 20)
      actionButton(pager, "下一页", () =>
        submitData("search", { ...data, page: page + 1 }),
      );
    root.append(pager);
  }
  if (!items.length) {
    root.append(element("p", "没有符合条件的记录。"));
    return;
  }
  for (const row of items) {
    const card = element("section", undefined, "card");
    root.append(card);
    recordView(card, row);
    const actions = element("div", undefined, "actions");
    card.append(actions);
    if (command === "hotels" && user.role === "customer")
      actionButton(actions, "在这家酒店查房", () =>
        openForm("search", { hotel_id: row.id, city: row.city }),
      );
    if (command === "search")
      actionButton(actions, "选择房型", () =>
        openForm("quote", { ...data, room_id: row.room_id }),
      );
    if (command === "notices")
      actionButton(actions, "阅读并查看订单", async () => {
        await call("notice.read", { notice_id: row.id });
        render("order", await call("order", { order_id: row.order_id }), {});
      });
    if (command === "incidents")
      actionButton(actions, "查看影响和沟通", async () =>
        render("incident", await call("incident", { incident_id: row.id }), {}),
      );
    if (command === "incident") {
      for (const order of row.orders) {
        const seed = {
          incident_id: row.id,
          order_id: order.id,
          version: order.version,
        };
        actionButton(actions, "联系 " + order.contact, () =>
          openForm("incident.contact", seed),
        );
        if (user.role === "staff")
          actionButton(actions, "处理 " + order.contact + " 的订单", () =>
            openForm("incident.resolve", seed),
          );
      }
    }
    if (row.version && row.customer_id) {
      const seed = { ...row, order_id: row.id };
      actionButton(actions, "订单详情", async () =>
        render("order", await call("order", { order_id: row.id }), {}),
      );
      if (
        user.role === "customer" &&
        ["待确认", "已确认"].includes(row.status)
      ) {
        actionButton(actions, "修改联系信息", () =>
          openForm("order.info", seed),
        );
        actionButton(actions, "修改房型或日期", () => openForm("quote", seed));
        actionButton(actions, "取消预订", () => openForm("order.cancel", seed));
      }
      if (user.role === "staff") {
        const next = {
          待确认: ["order.confirm", "order.reject"],
          已确认: ["stay.in"],
          已入住: ["stay.out"],
        };
        for (const key of next[row.status] || [])
          actionButton(actions, forms[key][0], () => openForm(key, seed));
      }
    }
    if (command === "statistics") {
      card.prepend(
        element("p", "预订金额 · ¥" + (row.booked_amount / 100).toFixed(2)),
      );
      for (const [status, count] of Object.entries(row.counts))
        card.append(element("p", status + " · " + count));
    }
  }
}
async function previewCancel(orderId) {
  // 展示锁定版本的订单摘要，顾客返回或关闭页面时不会执行取消。
  const order = await call("order", { order_id: orderId }),
    plan = order.revisions.at(-1);
  if (
    current !== "order.cancel" ||
    byId("operation").elements.order_id.value !== orderId
  )
    return;
  const root = byId("result");
  root.replaceChildren();
  root.append(
    element("h2", plan.snapshot.hotel_name + " · " + plan.snapshot.name),
    element(
      "p",
      order.arrival + " 至 " + order.departure + " · " + order.status,
    ),
    element("p", "取消后无法恢复，如需住宿须重新预订。"),
  );
  const form = element("form");
  form.append(makeField("accepted+", {}), element("button", "确认取消"));
  root.append(form);
  form.onsubmit = async (event) => {
    event.preventDefault();
    try {
      await submitData("order.cancel", {
        order_id: orderId,
        version: order.version,
        accepted: true,
      });
    } catch (error) {
      feedback(error.message);
    }
  };
}
function matchesQuote(preview) {
  // 同时校验预览身份与上方表单，覆盖慢响应及没有触发输入事件的字段变动。
  return (
    activeQuote === preview &&
    current === "quote" &&
    JSON.stringify(readForm(byId("operation"))) ===
      JSON.stringify(preview.fields)
  );
}
function invalidateQuote() {
  // 丢弃确认表单及凭据。即使把日期改回原值，也要重新取得报价。
  if (!activeQuote) return;
  activeQuote = null;
  byId("result").replaceChildren();
  feedback("预订条件已变更，请重新获取报价。");
}
async function requestQuote(fields) {
  // 每次询价绑定独立的表单快照，只有当前这次响应可以显示确认入口。
  const preview = { fields };
  activeQuote = preview;
  byId("result").replaceChildren();
  feedback("");
  try {
    const result = await call("quote", fields);
    if (matchesQuote(preview)) showQuote(result, preview, defaults);
  } catch (error) {
    if (matchesQuote(preview)) {
      activeQuote = null;
      throw error;
    }
  }
}
function showQuote(result, preview, contacts) {
  // 展示新旧方案、逐晚价格和处理规则，要求用户核对联系人并主动确认。
  const root = byId("result");
  root.replaceChildren();
  for (const [heading, plan] of [
    ["原方案", result.old],
    ["本次报价", result.new],
  ]) {
    if (!plan) continue;
    root.append(
      element("h2", heading),
      element(
        "p",
        plan.snapshot.hotel_name +
          " · " +
          plan.snapshot.name +
          " · " +
          plan.arrival +
          " 至 " +
          plan.departure,
      ),
    );
    for (const night of plan.nights)
      root.append(
        element("p", night.day + " · ¥" + (night.price / 100).toFixed(2)),
      );
    root.append(
      element("strong", "住宿总价 ¥" + (plan.total / 100).toFixed(2)),
    );
  }
  if (result.rule) root.append(element("p", result.rule));
  const form = element("form");
  form.append(makeField("contact", contacts), makeField("phone", contacts));
  const check = element("label", "我已核对日期、逐晚价格及处理规则");
  const input = element("input");
  input.type = "checkbox";
  input.required = true;
  check.append(input);
  form.append(check, element("button", "确认并提交"));
  root.append(form);
  form.onsubmit = async (event) => {
    event.preventDefault();
    if (!matchesQuote(preview)) {
      if (activeQuote === preview) invalidateQuote();
      return;
    }
    const button = form.querySelector("button");
    button.disabled = true;
    const data = preview.fields;
    const contactData = readForm(form);
    try {
      await submitData(data.order_id ? "order.amend" : "order.create", {
        ...data,
        ...contactData,
        accepted: true,
        quote_id: result.quote_id,
      });
    } catch (e) {
      if (matchesQuote(preview) && e.quote) {
        activeQuote = { fields: data };
        showQuote(e.quote, activeQuote, contactData);
      }
      if (matchesQuote(preview) && e.pending) {
        activeQuote = null;
        root.replaceChildren();
      }
      feedback(e.message);
    } finally {
      button.disabled = false;
    }
  };
}
async function submitData(command, data) {
  // 只为新的订单写操作分配请求标识，查询和重放不产生第二次提交。
  const tracked = config.tracked.includes(command);
  const retrying = Boolean(data.key);
  if (tracked && !retrying) data = { ...data, key: crypto.randomUUID() };
  const owner = user.id;
  const initialPreview = activeQuote;
  const storageKey = tracked ? remember(command, data) : null;
  let result;
  try {
    result = await call(command, data);
  } catch (error) {
    if (tracked) {
      // 重试时身份或可见范围变化，不能据此断定上一次请求失败。
      const rejected =
        [400, 409].includes(error.status) ||
        (!retrying && [401, 403, 404].includes(error.status));
      if (rejected) forget(storageKey);
      else if (sessionStorage.getItem(storageKey) !== null) {
        error.pending = true;
        error.message += "。原请求已保留，请查询本次结果或重试原请求。";
      }
    }
    throw error;
  }
  if (tracked) forget(storageKey);
  if (user.id !== owner) return;
  if (activeQuote && activeQuote !== initialPreview) {
    if (tracked) feedback("先前请求已完成，订单号：" + result.id);
    return;
  }
  render(command, result, data);
}
byId("login").onsubmit = async (event) => {
  // 自助注册成功后以同一凭据登录；账号资料只用于显示导航。
  event.preventDefault();
  const command = event.submitter.value,
    data = readForm(event.target);
  try {
    if (command === "register") await call("register", data);
    showUser(await call("login", data));
    event.target.reset();
  } catch (e) {
    feedback(e.message);
  }
};
byId("operation").addEventListener("input", invalidateQuote);
byId("operation").addEventListener("change", invalidateQuote);
byId("operation").onsubmit = async (event) => {
  // 提交当前表单，保留错误上下文供用户修正。
  event.preventDefault();
  const button = event.target.querySelector("button");
  button.disabled = current !== "quote";
  try {
    const data = readForm(event.target);
    if (current === "quote") await requestQuote(data);
    else if (current === "order.cancel") await previewCancel(data.order_id);
    else await submitData(current, data);
  } catch (e) {
    feedback(e.message);
  } finally {
    button.disabled = false;
  }
};
byId("logout").onclick = async () => {
  // 服务端撤销会话后返回登录页面。
  try {
    await call("logout", {});
    location.reload();
  } catch (e) {
    feedback(e.message);
  }
};
call("me", {})
  .then(showUser)
  .catch(() => {});
