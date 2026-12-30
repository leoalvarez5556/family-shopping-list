// Browser test against a real, throwaway Home Assistant. See README.md.
// Never point this at your own Home Assistant: it creates accounts.
const assert = require("node:assert/strict");
const http = require("node:http");
const net = require("node:net");
const { chromium, devices } = require("playwright");

const HA = new URL(process.env.HA_URL || "http://127.0.0.1:8129");
const PORT = 8130;
const ORIGIN = `http://127.0.0.1:${PORT}`;
const APP = `${ORIGIN}/family_shopping_list/`;
const SYNC = "/api/family_shopping_list/sync";
const PASSWORD = "test-only-password";
const SHOTS = process.env.SHOTS;

// Phones connect through this relay, so the test can cut the connection.
let mode = "up"; // up | down | error
const sockets = new Set();
const relay = net.createServer((client) => {
  sockets.add(client);
  client.on("close", () => sockets.delete(client)).on("error", () => {});
  if (mode === "down") return client.destroy();
  if (mode === "error") {
    client.once("data", () => client.end("HTTP/1.1 502 Bad Gateway\r\nContent-Length: 4\r\nConnection: close\r\n\r\noops"));
    return;
  }
  const server = net.connect(Number(HA.port), HA.hostname);
  server.on("error", () => client.destroy()).on("close", () => client.destroy());
  client.on("close", () => server.destroy());
  client.pipe(server).pipe(client);
});
const setMode = (next) => {
  mode = next;
  for (const socket of sockets) socket.destroy();
};

async function api(path, { token, json, form, method = "POST" } = {}) {
  const response = await fetch(new URL(path, HA), {
    method,
    headers: { ...(token && { Authorization: `Bearer ${token}` }), ...(json && { "Content-Type": "application/json" }) },
    body: json ? JSON.stringify(json) : form && new URLSearchParams(form),
  });
  const text = await response.text();
  let body = text;
  try { body = JSON.parse(text); } catch {}
  return { status: response.status, body, headers: response.headers };
}

async function ws(token, messages) {
  const socket = new WebSocket(`ws://${HA.host}/api/websocket`);
  const results = [];
  await new Promise((resolve, reject) => {
    const next = () => (results.length < messages.length
      ? socket.send(JSON.stringify({ id: results.length + 1, ...(typeof messages[results.length] === "function" ? messages[results.length](results) : messages[results.length]) }))
      : resolve());
    socket.onerror = reject;
    socket.onmessage = ({ data }) => {
      const message = JSON.parse(data);
      if (message.type === "auth_required") socket.send(JSON.stringify({ type: "auth", access_token: token }));
      else if (message.type === "auth_ok") next();
      else if (message.type === "result") {
        if (!message.success) return reject(new Error(JSON.stringify(message.error)));
        results.push(message.result);
        next();
      }
    };
  });
  socket.close();
  return results;
}

async function setUp() {
  const client_id = `${HA.origin}/`;
  const owner = await api("/api/onboarding/users", {
    json: { client_id, name: "Owner", username: "owner", password: PASSWORD, language: "en" },
  });
  assert.equal(owner.status, 200, "needs a brand-new Home Assistant");
  const { body } = await api("/auth/token", { form: { client_id, grant_type: "authorization_code", code: owner.body.auth_code } });
  const token = body.access_token;
  for (const step of ["core_config", "analytics"]) await api(`/api/onboarding/${step}`, { token, json: {} });
  await api("/api/onboarding/integration", { token, json: { client_id, redirect_uri: client_id } });
  const flow = await api("/api/config/config_entries/flow", { token, json: { handler: "family_shopping_list" } });
  const done = await api(`/api/config/config_entries/flow/${flow.body.flow_id}`, { token, json: {} });
  assert.equal(done.body.type, "create_entry");
  const [created] = await ws(token, [
    { type: "config/auth/create", name: "Sam", group_ids: ["system-users"] },
    (r) => ({ type: "config/auth_provider/homeassistant/create", user_id: r[0].user.id, username: "sam", password: PASSWORD }),
  ]);
  return { token, samId: created.user.id, entryId: done.body.result.entry_id };
}

const serverState = async (token) => (await api(SYNC, { token, json: { ops: [] } })).body.state;
const serverList = async (token) =>
  Object.values((await serverState(token)).households[0].items).filter((i) => i.wanted).map((i) => i.name).sort();
const callAction = (token, action, json) =>
  api(`/api/services/family_shopping_list/${action}?return_response`, { token, json });
const groupsOf = (page) =>
  page.locator("#items section").evaluateAll((all) =>
    all.map((s) => [s.querySelector("h2").textContent, ...[...s.querySelectorAll(".name")].map((n) => n.textContent)].join(" | ")));
const row = (page, name) => page.locator("#items li").filter({ has: page.getByText(name, { exact: true }) });
const closeSettings = (page) => page.locator("#settings").getByRole("button", { name: "Done" }).click();
const openSetting = async (page, ...path) => {
  await page.click("#open-settings");
  for (const name of path) await page.locator("#settings ul button").filter({ hasText: name }).first().click();
};
const names = (page) => page.locator("#items .name").allTextContents();
const status = (page, text) => page.locator("#status").filter({ hasText: text }).waitFor({ timeout: 15_000 });
const addItem = async (page, name) => {
  await page.fill("#name", name);
  await page.press("#name", "Enter");
};
const syncNow = (page) => page.evaluate(() => window.dispatchEvent(new Event("online")));

async function signIn(page, username) {
  await page.click("#sign-in");
  await page.locator("input[name=username]").fill(username);
  await page.locator("input[name=password]").fill(PASSWORD);
  await page.keyboard.press("Enter");
  await page.waitForURL(APP);
  await status(page, "Up to date");
}

const CATALOG = {
  household: "Home",
  lists: ["Grocery", "Hardware store"],
  items: {
    Produce: ["Apples", "Bananas", "Green Onions"],
    Dairy: ["Butter", "Yogurt"],
    "Black Beans Aisle": ["Black Beans"],
    International: ["Tortillas"],
    Tools: [{ name: "Duct Tape", lists: ["Hardware store"] }, { name: "Batteries", lists: ["Grocery", "Hardware store"] }],
  },
  stores: {
    "Corner Market": { lists: ["Grocery"], order: ["International", "Dairy", "Produce"] },
    "Tool Barn": { lists: ["Hardware store"] },
  },
};

const results = [];
async function test(name, run) {
  // Later tests build on earlier ones, so stop at the first failure.
  if (results.includes(false)) return;
  try {
    await run();
    results.push(true);
    console.log(`ok   ${name}`);
  } catch (error) {
    results.push(false);
    console.log(`FAIL ${name}\n     ${String(error.stack).split("\n").slice(0, 6).join("\n     ")}`);
  }
}

(async () => {
  await new Promise((resolve) => relay.listen(PORT, "127.0.0.1", resolve));
  const { token, samId, entryId } = await setUp();
  const browser = await chromium.launch();
  const phone = async (device) => {
    const { defaultBrowserType, ...options } = devices[device];
    const context = await browser.newContext(options);
    context.setDefaultTimeout(10_000);
    const page = await context.newPage();
    page.problems = [];
    page.on("pageerror", (error) => page.problems.push(String(error)));
    page.on("console", (m) => /Content Security Policy/i.test(m.text()) && page.problems.push(m.text()));
    await page.goto(APP);
    return page;
  };
  const leo = await phone("iPhone 15");
  const sam = await phone("Pixel 7");
  const shot = (page, name) => SHOTS && page.screenshot({ path: `${SHOTS}/${name}.png` });

  await test("list data needs a sign-in, app files hold none", async () => {
    assert.equal((await api(SYNC, { json: { ops: [] } })).status, 401);
    assert.equal((await api(SYNC, { token: "nonsense", json: { ops: [] } })).status, 401);
    // http.get sends these paths as written. fetch would tidy up the "..".
    const getStatus = (path) =>
      new Promise((resolve, reject) =>
        http
          .get({ host: HA.hostname, port: HA.port, path: `/family_shopping_list/${path}` }, (response) => {
            response.resume();
            resolve(response.statusCode);
          })
          .on("error", reject),
      );
    assert.equal(await getStatus("app.js"), 200);
    for (const path of ["../views.py", "..%2fviews.py", "%2e%2e/const.py", "..%2fmanifest.json", "nope.js"]) {
      assert.ok([400, 404].includes(await getStatus(path)), path);
    }
  });
  await test("malformed requests are refused", async () => {
    for (const json of [[], { ops: "x" }, { ops: [1] }, { ops: [{}] }, { ops: Array(501).fill({}) }]) {
      assert.equal((await api(SYNC, { token, json })).status, 400, JSON.stringify(json).slice(0, 40));
    }
  });
  await test("Android can install the app, and gets a button for it", async () => {
    const { installabilityErrors } = await (await sam.context().newCDPSession(sam)).send("Page.getInstallabilityErrors");
    // This only lists what the test browser is, not what the app lacks.
    assert.deepEqual(installabilityErrors.filter((e) => e.errorId !== "in-incognito"), []);
    // The test browser never makes the offer itself, so make one.
    const offer = (page) =>
      page.evaluate(() => {
        window.asked = 0;
        window.dispatchEvent(Object.assign(new Event("beforeinstallprompt", { cancelable: true }), { prompt: () => window.asked++ }));
      });
    assert.equal(await sam.isVisible("#install"), false);
    await offer(sam);
    await shot(sam, "install");
    await sam.click("#install");
    assert.equal(await sam.evaluate(() => window.asked), 1);
    assert.equal(await sam.isVisible("#install"), false);
    await offer(sam);
    await sam.evaluate(() => window.dispatchEvent(new Event("appinstalled")));
    assert.equal(await sam.isVisible("#install"), false);
    await offer(leo);
    assert.equal(await leo.isVisible("#install"), false);
  });
  await test("iPhones get the steps for the home screen, until the app is on it", async () => {
    assert.equal(await leo.getByText("Add to Home Screen").isVisible(), true);
    await shot(leo, "iphone-steps");
    assert.equal(await sam.isVisible("#install-steps"), false);
    const installed = await leo.context().newPage();
    await installed.addInitScript(() => Object.defineProperty(navigator, "standalone", { value: true }));
    await installed.goto(APP);
    await installed.locator("#sign-in").waitFor();
    assert.equal(await installed.isVisible("#install-steps"), false);
    await installed.close();
  });
  await test("wrong password does not sign in", async () => {
    await leo.click("#sign-in");
    await leo.locator("input[name=username]").fill("owner");
    await leo.locator("input[name=password]").fill("wrong");
    await leo.keyboard.press("Enter");
    await leo.getByText(/invalid username or password/i).waitFor();
    await leo.goto(APP);
    assert.equal(await leo.isVisible("#sign-in"), true);
  });
  await test("a sign-in answer this phone did not ask for is refused", async () => {
    await leo.goto(`${APP}?code=abc&state=forged`);
    await leo.getByText("Sign-in didn't finish").waitFor();
    assert.equal(leo.url(), APP);
  });
  await test("administrator and regular user sign in with Home Assistant accounts", async () => {
    await signIn(leo, "owner");
    await signIn(sam, "sam");
  });
  await test("the home screen steps stay out of the way once signed in", async () => {
    await leo.reload();
    await status(leo, "Up to date");
    assert.equal(await leo.isVisible("#install-steps summary"), true);
    assert.equal(await leo.getByText("Add to Home Screen").isVisible(), false);
  });
  await test("someone who isn't in a household sees nothing until an administrator adds them", async () => {
    await sam.getByText("you aren't in a household yet").waitFor();
    assert.equal(await sam.isVisible("#list"), false);
    await openSetting(leo, "Households and people", "Home");
    await leo.getByRole("checkbox", { name: "Sam" }).check();
    await closeSettings(leo);
    await sam.locator("#list").waitFor({ timeout: 15_000 });
    await openSetting(sam);
    assert.equal(await sam.getByText("Households and people").count(), 0);
    await closeSettings(sam);
  });
  await test("an item added by one person reaches the other by itself, with their name", async () => {
    await addItem(leo, "Milk");
    await row(sam, "Milk").waitFor({ timeout: 15_000 });
    assert.equal(await sam.locator("#items .by").first().textContent(), "Owner");
  });
  await test("item names are shown as text, never run as code", async () => {
    await addItem(leo, "<img src=x onerror=alert(1)>");
    await status(leo, "Up to date");
    assert.deepEqual(await names(leo), ["<img src=x onerror=alert(1)>", "Milk"]);
    assert.equal(await leo.locator("#items img").count(), 0);
  });
  await test("the app opens and works with no connection", async () => {
    await leo.evaluate(() => navigator.serviceWorker.ready);
    setMode("down");
    await leo.reload();
    await status(leo, "Offline");
    await addItem(leo, "Bread");
    await leo.getByRole("checkbox", { name: "Milk" }).check();
    await status(leo, "2 changes will send");
    await leo.reload();
    await status(leo, "2 changes will send");
    assert.deepEqual(await names(leo), ["<img src=x onerror=alert(1)>", "Bread", "Milk"]);
    await shot(leo, "offline");
  });
  await test("two people's offline changes are both kept", async () => {
    await addItem(sam, "Eggs");
    await status(sam, "Offline");
    setMode("up");
    await syncNow(sam);
    await syncNow(leo);
    await status(leo, "Up to date");
    await syncNow(sam);
    const expected = ["<img src=x onerror=alert(1)>", "Bread", "Eggs", "Milk"];
    await row(sam, "Bread").waitFor();
    assert.deepEqual(await names(sam), expected);
    await syncNow(leo);
    await row(leo, "Eggs").waitFor();
    assert.deepEqual(await names(leo), expected);
  });
  await test("a change whose answer was lost is not applied twice", async () => {
    let lost = 0;
    await leo.route(`**${SYNC}`, async (route) => {
      if (lost++) return route.continue();
      await route.fetch(); // Home Assistant gets it, the phone hears nothing.
      await route.abort();
    });
    await addItem(leo, "Rice");
    await status(leo, "1 change will send");
    await syncNow(leo);
    await status(leo, "Up to date");
    await leo.unroute(`**${SYNC}`);
    assert.equal((await names(leo)).filter((n) => n === "Rice").length, 1);
  });
  await test("error pages while Home Assistant restarts do not sign anyone out", async () => {
    await leo.evaluate(() => {
      const auth = JSON.parse(localStorage["fsl.auth"]);
      localStorage["fsl.auth"] = JSON.stringify({ ...auth, expires: 0 });
    });
    setMode("error");
    await syncNow(leo);
    await status(leo, "Offline");
    assert.equal(await leo.isVisible("#sign-in"), false);
    setMode("up");
    await syncNow(leo);
    await status(leo, "Up to date"); // This also renews the 30 minute token.
    assert.ok(await leo.evaluate(() => JSON.parse(localStorage["fsl.auth"]).expires > Date.now()));
  });
  await test("Shopping complete clears checked items only", async () => {
    await shot(leo, "list");
    await leo.click("#complete");
    await status(leo, "Up to date");
    assert.equal((await names(leo)).includes("Milk"), false);
    assert.equal((await names(leo)).includes("Bread"), true);
  });
  await test("a catalog can be loaded, by an administrator only", async () => {
    const [samToken] = [await sam.evaluate(() => JSON.parse(localStorage["fsl.auth"]).access)];
    assert.notEqual((await callAction(samToken, "import_items", CATALOG)).status, 200);
    const loaded = await callAction(token, "import_items", CATALOG);
    assert.equal(loaded.status, 200, JSON.stringify(loaded.body));
    assert.equal(loaded.body.service_response.categories, 5);
    assert.equal((await callAction(token, "import_items", { household: "Home", items: { A: [{}] } })).status, 400);
    await syncNow(leo);
    await leo.locator("#view option", { hasText: "Corner Market" }).waitFor({ state: "attached", timeout: 15_000 });
  });
  await test("typing offers items that already have a category", async () => {
    await leo.fill("#name", "onio");
    assert.deepEqual(await leo.locator("#suggestions .name").allTextContents(), ["Green Onions"]);
    await leo.fill("#name", "b");
    await shot(leo, "suggestions");
    await leo.locator("#suggestions button").filter({ hasText: "Bananas" }).click();
    for (const name of ["green onions", "Butter", "Tortillas", "Black Beans", "Duct Tape", "Batteries"]) await addItem(leo, name);
    await status(leo, "Up to date");
    const shown = await groupsOf(leo);
    assert.deepEqual(shown.slice(0, 5), [
      "Black Beans Aisle | Black Beans", "Dairy | Butter", "International | Tortillas",
      "Produce | Bananas | Green Onions", "Tools | Batteries | Duct Tape",
    ]);
    assert.match(shown[5], /^Uncategorized \| .*Bread/);
    assert.equal(shown.length, 6);
  });
  await test("a list shows its own items, a store shows its lists in walking order", async () => {
    await leo.selectOption("#view", { label: "Hardware store" });
    assert.deepEqual(await groupsOf(leo), ["Tools | Batteries | Duct Tape"]);
    await leo.selectOption("#view", { label: "Corner Market" });
    const shown = await groupsOf(leo);
    assert.deepEqual(shown.slice(0, 5), [
      "International | Tortillas", "Dairy | Butter", "Produce | Bananas | Green Onions",
      "Black Beans Aisle | Black Beans", "Tools | Batteries",
    ]);
    assert.match(shown[5], /^Uncategorized/);
    await shot(leo, "store");
  });
  await test("one store can keep an item in a different category", async () => {
    await row(leo, "Black Beans").getByRole("button").click();
    await leo.getByLabel("Corner Market").selectOption({ label: "International" });
    await leo.getByLabel("Quantity").fill("3 cans");
    await leo.getByLabel("Brand").fill("Acme");
    await shot(leo, "details");
    await leo.locator("#details").getByRole("button", { name: "Save" }).click();
    assert.equal((await groupsOf(leo))[0], "International | Black Beans | Tortillas");
    assert.equal(await row(leo, "Black Beans").locator(".extra").textContent(), "3 cans · Acme");
    await leo.selectOption("#view", "");
    assert.equal((await groupsOf(leo))[0], "Black Beans Aisle | Black Beans");
  });
  await test("filing a new item once is remembered, for everyone and offline", async () => {
    setMode("down");
    await row(leo, "Bread").getByRole("button").click();
    await leo.getByLabel("Usual category").selectOption({ label: "New category…" });
    await leo.getByLabel("New category's name").fill("Bakery");
    await leo.locator("#details").getByRole("button", { name: "Save" }).click();
    assert.ok((await groupsOf(leo)).includes("Bakery | Bread"));
    setMode("up");
    await syncNow(leo);
    await status(leo, "Up to date");
    await sam.locator("#items h2", { hasText: "Bakery" }).waitFor({ timeout: 15_000 });
    await row(leo, "Bread").getByRole("checkbox").check();
    await leo.click("#complete");
    await addItem(leo, "bread");
    assert.ok((await groupsOf(leo)).includes("Bakery | Bread"));
  });
  await test("checked items move to the bottom of their category", async () => {
    await row(leo, "Bananas").getByRole("checkbox").check();
    assert.ok((await groupsOf(leo)).includes("Produce | Green Onions | Bananas"));
    await row(leo, "Bananas").getByRole("checkbox").uncheck();
  });
  await test("an item with two lists is checked off everywhere at once", async () => {
    await leo.selectOption("#view", { label: "Tool Barn" });
    await row(leo, "Batteries").getByRole("checkbox").check();
    await leo.selectOption("#view", { label: "Corner Market" });
    assert.equal(await row(leo, "Batteries").getByRole("checkbox").isChecked(), true);
    await leo.click("#complete");
    await leo.selectOption("#view", { label: "Hardware store" });
    assert.deepEqual(await groupsOf(leo), ["Tools | Duct Tape"]);
  });
  await test("picking an item while looking at another list puts it on that list too", async () => {
    await addItem(leo, "Apples");
    await leo.getByText("It's now on Hardware store too").waitFor();
    assert.ok((await groupsOf(leo)).includes("Produce | Apples"));
    await leo.selectOption("#view", "");
  });
  await test("a name that is taken is refused, and explained", async () => {
    await row(leo, "Butter").getByRole("button").click();
    await leo.getByLabel("Name", { exact: true }).fill("bananas");
    await leo.locator("#details").getByRole("button", { name: "Save" }).click();
    await leo.getByText("There is already one called Bananas.").waitFor();
    await leo.locator("#details").getByRole("button", { name: "Cancel" }).click();
    assert.ok((await names(leo)).includes("Butter"));
  });
  await test("stores and their walking order can be changed in the app", async () => {
    await openSetting(leo, "Stores", "Corner Market");
    await leo.getByRole("button", { name: "Move Produce up" }).click();
    await leo.getByLabel("Add a category at the end").selectOption({ label: "Tools" });
    await leo.getByLabel("Place of Tools").fill("1");
    await leo.getByLabel("Place of Tools").press("Tab");
    assert.deepEqual(await leo.locator("#order .name").allTextContents(), ["Tools", "International", "Produce", "Dairy"]);
    await shot(leo, "store-order");
    await leo.locator("#settings").getByRole("button", { name: "Back" }).click();
    await leo.getByLabel("New store").fill("Farm Stand");
    await leo.locator("#settings").getByRole("button", { name: "Add" }).click();
    await leo.getByRole("heading", { name: "Farm Stand" }).waitFor();
    await closeSettings(leo);
    await status(leo, "Up to date");
    const { households } = await serverState(token);
    assert.deepEqual(households[0].stores.map((s) => [s.name, s.order.length]), [["Corner Market", 4], ["Tool Barn", 0], ["Farm Stand", 0]]);
  });
  await test("items and categories can be found, changed and deleted in the app", async () => {
    leo.on("dialog", (dialog) => dialog.accept());
    await openSetting(leo, "Items");
    await leo.getByLabel("Search items").fill("yog");
    await leo.locator("#settings ul button").click();
    await leo.locator("#details").getByRole("button", { name: "Delete item" }).click();
    await leo.locator("#settings").getByRole("button", { name: "Back" }).click();
    await leo.locator("#settings ul button").filter({ hasText: "Categories" }).click();
    await leo.locator("#settings ul button").filter({ hasText: "International" }).click();
    await leo.getByRole("button", { name: "Delete category" }).click();
    await closeSettings(leo);
    await status(leo, "Up to date");
    const [home] = (await serverState(token)).households;
    assert.equal(Object.values(home.items).some((i) => i.name === "Yogurt"), false);
    assert.equal(home.categories.some((c) => c.name === "International"), false);
    assert.match((await groupsOf(leo)).at(-1), /^Uncategorized.*Tortillas/);
  });
  await test("two households stay apart, and someone in both can switch", async () => {
    const made = await callAction(token, "copy_household", { household: "Home", new_household: "Cabin", leave_out: ["Butter"] });
    assert.equal(made.status, 200, JSON.stringify(made.body));
    await syncNow(leo);
    await leo.waitForTimeout(500);
    await openSetting(leo, "Households and people", "Cabin");
    await leo.locator("#settings").getByRole("checkbox", { name: "Owner" }).check();
    await closeSettings(leo);
    await leo.locator("#household").waitFor({ timeout: 15_000 });
    await leo.selectOption("#household", { label: "Cabin" });
    assert.deepEqual(await names(leo), []);
    await addItem(leo, "Firewood");
    await addItem(leo, "Bananas");
    await status(leo, "Up to date");
    await shot(leo, "households");
    await syncNow(sam);
    await status(sam, "Up to date");
    assert.equal(await sam.isVisible("#household"), false);
    assert.equal((await names(sam)).includes("Firewood"), false);
    await leo.selectOption("#household", { label: "Home" });
    assert.equal((await names(leo)).includes("Firewood"), false);
  });
  await test("Home Assistant's own app in the same browser does not break offline use", async () => {
    await leo.goto(`${ORIGIN}/`);
    await leo.waitForTimeout(4000);
    await leo.goto(APP);
    await status(leo, "Up to date");
    setMode("down");
    await leo.reload();
    await status(leo, "Offline");
    setMode("up");
    await syncNow(leo);
    await status(leo, "Up to date");
  });
  await test("the list survives the integration restarting", async () => {
    const before = await serverState(token);
    await ws(token, [{ type: "config_entries/disable", entry_id: entryId, disabled_by: "user" }]);
    assert.equal((await api(SYNC, { token, json: { ops: [] } })).status, 503);
    await ws(token, [{ type: "config_entries/disable", entry_id: entryId, disabled_by: null }]);
    assert.deepEqual(await serverState(token), before);
  });
  await test("turning off an account cuts it off, and keeps its unsent changes", async () => {
    await ws(token, [{ type: "config/auth/update", user_id: samId, is_active: false }]);
    await addItem(sam, "Not sent");
    await sam.getByText("Please sign in again").waitFor();
    assert.equal((await names(sam)).includes("Not sent"), true);
    assert.equal((await serverList(token)).includes("Not sent"), false);
    await ws(token, [{ type: "config/auth/update", user_id: samId, is_active: true }]);
    await signIn(sam, "sam");
    await row(leo, "Not sent").waitFor({ timeout: 15_000 });
  });
  await test("signing out clears the phone and cancels its access", async () => {
    await sam.click("#checks summary");
    const refresh_token = await sam.evaluate(() => JSON.parse(localStorage["fsl.auth"]).refresh);
    const revoked = sam.waitForResponse("**/auth/revoke");
    await sam.click("#sign-out");
    await revoked;
    assert.equal(await sam.evaluate(() => Object.keys(localStorage).filter((k) => k.startsWith("fsl.")).length), 0);
    const reuse = await api("/auth/token", { form: { grant_type: "refresh_token", refresh_token, client_id: APP } });
    assert.equal(reuse.status, 400);
  });
  await test("no page errors or blocked content", async () => {
    assert.deepEqual([...leo.problems, ...sam.problems], []);
  });

  if (results.every(Boolean)) {
    await leo.click("#checks summary");
    await leo.waitForTimeout(300);
    await shot(leo, "phone-check");
  }
  await browser.close();
  setMode("down");
  relay.close();
  console.log(`${results.filter(Boolean).length} of ${results.length} passed`);
  process.exit(results.every(Boolean) ? 0 : 1);
})().catch((error) => {
  console.error(error);
  process.exit(1);
});
