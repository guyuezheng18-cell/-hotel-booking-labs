// 在真实浏览器中操作 Flask 的表单，拦截业务响应以确定性地复现延迟及断网。
const { test, before, after, beforeEach, afterEach } = require("node:test");
const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const path = require("node:path");
const { chromium } = require("playwright");

const root = path.resolve(__dirname, "..");
const origin = "https://hotel.test";
let browser, page, html;

before(async () => {
  html = execFileSync(
    process.env.PYTHON || "python",
    [
      "-X",
      "utf8",
      "-c",
      "from booking.web import create_app; print(create_app(None).test_client().get('/').get_data(as_text=True))",
    ],
    { cwd: root, encoding: "utf8" },
  );
  browser = await chromium.launch({ executablePath: process.env.CHROME_PATH });
});
after(async () => {
  await browser?.close();
});
beforeEach(async () => {
  page = await browser.newPage();
  page.setDefaultTimeout(5000);
  await page.route(origin + "/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname === "/")
      return route.fulfill({
        contentType: "text/html; charset=utf-8",
        body: html,
      });
    if (url.pathname.startsWith("/static/"))
      return route.fulfill({
        path: path.join(root, "booking", url.pathname.slice(1)),
      });
    if (url.pathname === "/api/me")
      return route.fulfill({
        json: { id: "alice", username: "Alice", role: "customer" },
      });
    return route.fulfill({ status: 404, json: { error: "未找到" } });
  });
  await page.goto(origin);
  await page.locator("#workspace").waitFor();
});
afterEach(async () => {
  await page?.close();
});

async function openForm(title, fields) {
  // 使用实际菜单切换页面，逐项填写上方业务表单。
  await page
    .locator("nav")
    .getByRole("button", { name: title, exact: true })
    .click();
  for (const [name, value] of Object.entries(fields)) {
    await page.locator('#operation [name="' + name + '"]').fill(value);
  }
}
function plan(data, id = "报价") {
  // 生成与服务端结构一致的逐晚报价，供浏览器确认。
  return {
    quote_id: id,
    new: {
      ...data,
      snapshot: { hotel_name: "测试酒店", name: "大床房" },
      nights: [{ day: data.arrival, price: 28800 }],
      total: 28800,
    },
  };
}
const dates = {
  room_id: "001",
  arrival: "2026-12-20",
  departure: "2026-12-23",
  guests: "2",
};
const submit = () => page.locator("#operation button").click();
async function fillConfirmation() {
  // 联系信息单独填写，应当保持已有报价有效。
  await page.locator('#result [name="contact"]').fill("顾客甲");
  await page.locator('#result [name="phone"]').fill("13800000000");
  await page.locator('#result [type="checkbox"]').check();
}

test("旧报价晚到及日期改回时均须重新询价", async () => {
  let firstResponse;
  await page.route("**/api/quote", (route) => {
    const data = route.request().postDataJSON();
    if (!firstResponse) {
      firstResponse = () => route.fulfill({ json: plan(data, "旧报价") });
      return;
    }
    return route.fulfill({ json: plan(data, "新报价") });
  });
  const sent = [];
  await page.route("**/api/order.create", (route) => {
    sent.push(route.request().postDataJSON());
    return route.fulfill({ json: { id: "已提交订单" } });
  });
  await openForm("核对预订报价", dates);
  await Promise.all([page.waitForRequest("**/api/quote"), submit()]);
  const arrival = page.locator('#operation [name="arrival"]');
  await arrival.fill("2026-12-21");
  await submit();
  await fillConfirmation();
  await firstResponse();
  await page
    .locator("#result")
    .getByText(/2026-12-21 至/)
    .waitFor();
  await arrival.fill("2026-12-20");
  await arrival.fill("2026-12-21");
  assert.equal(await page.locator("#result form").count(), 0);
  await submit();
  await fillConfirmation();
  await page.locator("#result button").click();
  await page
    .locator("#result")
    .getByText(/已提交订单/)
    .first()
    .waitFor();
  assert.equal(sent.length, 1);
  assert.equal(sent[0].arrival, "2026-12-21");
  assert.equal(sent[0].quote_id, "新报价");
});

test("改订确认前重新读取表单，未经输入事件修改的版本也不能提交", async () => {
  await page.route("**/api/quote", (route) =>
    route.fulfill({ json: plan(route.request().postDataJSON()) }),
  );
  let writes = 0;
  await page.route("**/api/order.amend", (route) => {
    writes++;
    return route.fulfill({ json: { id: "错误提交" } });
  });
  await openForm("核对预订报价", {
    ...dates,
    order_id: "原订单",
    version: "1",
  });
  await submit();
  await fillConfirmation();
  await page.locator('#operation [name="version"]').evaluate((field) => {
    field.value = "2";
  });
  await page.locator("#result button").click();
  await page.getByText("预订条件已变更，请重新获取报价。").waitFor();
  assert.equal(writes, 0);
});

test("服务器改价后重新核对并确认，新操作使用新的请求标识", async () => {
  await page.route("**/api/quote", (route) =>
    route.fulfill({ json: plan(route.request().postDataJSON()) }),
  );
  const sent = [];
  await page.route("**/api/order.create", (route) => {
    const data = route.request().postDataJSON();
    sent.push(data);
    if (sent.length === 1) {
      const fresh = plan(data, "重报");
      fresh.new.total = fresh.new.nights[0].price = 30800;
      return route.fulfill({
        status: 409,
        json: { error: "请核对新报价", quote: fresh },
      });
    }
    return route.fulfill({ json: { id: "新价订单" } });
  });
  await openForm("核对预订报价", dates);
  await submit();
  await fillConfirmation();
  await page.locator("#result button").click();
  await page.getByText("住宿总价 ¥308.00").waitFor();
  const consent = page.locator('#result [type="checkbox"]');
  assert.equal(await consent.isChecked(), false);
  assert.equal(
    await page.locator('#result [name="phone"]').inputValue(),
    "13800000000",
  );
  await consent.check();
  await page.locator("#result button").click();
  await page.locator("#result .card").waitFor();
  assert.equal(sent[1].quote_id, "重报");
  assert.notEqual(sent[0].key, sent[1].key);
});

test("两个请求交错完成，刷新和会话恢复后仍能按原内容重试另一笔", async () => {
  const sent = [];
  let finishA;
  await page.route("**/api/order.info", (route) => {
    const data = route.request().postDataJSON();
    sent.push(data);
    if (data.order_id === "A") {
      finishA = () => route.fulfill({ json: { id: "A" } });
      return;
    }
    if (sent.length === 2) return route.abort("connectionreset");
    if (sent.length === 3)
      return route.fulfill({ status: 401, json: { error: "请重新登录" } });
    return route.fulfill({ json: { id: "B" } });
  });
  for (const order of ["A", "B"]) {
    await openForm("修改入住信息", {
      order_id: order,
      version: "1",
      contact: "联系人" + order,
    });
    await Promise.all([page.waitForRequest("**/api/order.info"), submit()]);
  }
  await page
    .locator("#feedback")
    .getByText(/原请求已保留/)
    .waitFor();
  assert.equal(
    await page.getByRole("button", { name: "重试原请求" }).count(),
    2,
  );
  await finishA();
  await page.locator("#result .card").waitFor();
  await page.reload();
  const pending = page.locator("#recovery");
  await pending.getByText(new RegExp(sent[1].key)).waitFor();
  assert.equal(
    await pending.getByRole("button", { name: "重试原请求" }).count(),
    1,
  );
  let lookup;
  await page.route("**/api/request.result", (route) => {
    lookup = route.request().postDataJSON();
    return route.fulfill({ status: 404, json: { error: "暂无成功记录" } });
  });
  await pending.getByRole("button", { name: "查询本次结果" }).click();
  await page.getByText("暂无成功记录").waitFor();
  assert.deepEqual(lookup, { key: sent[1].key, command: "order.info" });
  await pending.getByRole("button", { name: "重试原请求" }).click();
  await page
    .locator("#feedback")
    .getByText(/请重新登录/)
    .waitFor();
  await page.reload(); // me 再次返回同一账号的有效会话。
  await pending.getByRole("button", { name: "重试原请求" }).click();
  await page.locator("#result .card").waitFor();
  assert.deepEqual(sent.slice(2), [sent[1], sent[1]]);
  assert.notEqual(sent[0].key, sent[1].key);
  assert.equal(await pending.textContent(), "");
});

test("旧版待核实记录升级后按用户和操作隔离", async () => {
  await page.evaluate(() => {
    sessionStorage.setItem(
      "hotel.pending.alice",
      JSON.stringify({ command: "order.create", data: { key: "same" } }),
    );
    sessionStorage.setItem(
      "hotel.pending.bob",
      JSON.stringify({ command: "order.create", data: { key: "other" } }),
    );
    sessionStorage.setItem(
      "hotel.pending.alice:order.amend:same",
      JSON.stringify({ command: "order.amend", data: { key: "same" } }),
    );
  });
  await page.reload();
  const create = page
    .locator("#recovery section")
    .filter({ hasText: "提交预订" });
  await create.waitFor();
  assert.equal(await page.locator("#recovery section").count(), 2);
  await page.route("**/api/request.result", (route) =>
    route.fulfill({ json: { id: "原订单" } }),
  );
  await create.getByRole("button", { name: "查询本次结果" }).click();
  await page.locator("#result .card").waitFor();
  assert.match(await page.locator("#recovery").innerText(), /修改预订方案/);
  assert.equal(await page.locator("#recovery section").count(), 1);
  assert.ok(
    await page.evaluate(() => sessionStorage.getItem("hotel.pending.bob")),
  );
});
