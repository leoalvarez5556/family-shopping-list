import { h } from "./dom.js";
import { Refused, apply, categoryOf, findByName, groups, sorted, suggestions } from "./model.js";
import { openSettings, refreshSettings } from "./settings.js";

const VERSION = "__VERSION__";
const APP_URL = `${location.origin}/family_shopping_list/`;
const SYNC_URL = "/api/family_shopping_list/sync";
const SYNC_EVERY_MS = 10_000;
const TIMEOUT_MS = 15_000;
const BATCH = 200;

const $ = (id) => document.getElementById(id);

// ---- Saved on this phone ----
// Home Assistant's own pages share this storage, so every key has a prefix.
const saved = {
  get(key, fallback) {
    try {
      return JSON.parse(localStorage.getItem(`fsl.${key}`)) ?? fallback;
    } catch {
      return fallback;
    }
  },
  set(key, value) {
    localStorage.setItem(`fsl.${key}`, JSON.stringify(value));
  },
  remove(key) {
    localStorage.removeItem(`fsl.${key}`);
  },
};

const newId = () =>
  Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");
const base64url = (bytes) =>
  btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");

let connection = "connecting"; // connecting | online | offline
let notice = "";

// ---- Sign-in, using Home Assistant's own sign-in page ----
class SignedOut extends Error {}

async function signIn() {
  const verifier = base64url(crypto.getRandomValues(new Uint8Array(32)));
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  const state = newId();
  saved.set("signin", { verifier, state });
  location.assign(
    `/auth/authorize?${new URLSearchParams({
      response_type: "code",
      client_id: APP_URL,
      redirect_uri: APP_URL,
      state,
      code_challenge: base64url(new Uint8Array(digest)),
      code_challenge_method: "S256",
    })}`,
  );
}

async function requestToken(fields) {
  const response = await fetch("/auth/token", {
    method: "POST",
    body: new URLSearchParams({ client_id: APP_URL, ...fields }),
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  // Only Home Assistant's own "no" ends the session. Anything else, such as an
  // error page while Home Assistant restarts, is treated as being offline.
  if (response.status === 400 || response.status === 403) {
    const body = await response.json().catch(() => null);
    if (body?.error) throw new SignedOut();
  }
  if (!response.ok) throw new Error(`Sign-in service answered ${response.status}`);
  const token = await response.json();
  return { access: token.access_token, expires: Date.now() + token.expires_in * 1000, refresh: token.refresh_token };
}

async function finishSignIn() {
  const params = new URLSearchParams(location.search);
  if (!params.has("code") && !params.has("error")) return;
  history.replaceState(null, "", APP_URL);
  const attempt = saved.get("signin");
  saved.remove("signin");
  if (!params.has("code") || !attempt || params.get("state") !== attempt.state) {
    notice = "Sign-in didn't finish. Please try again.";
    return;
  }
  try {
    saved.set(
      "auth",
      await requestToken({
        grant_type: "authorization_code",
        code: params.get("code"),
        code_verifier: attempt.verifier,
      }),
    );
    saved.remove("expired");
  } catch {
    notice = "Sign-in didn't finish. Please try again.";
  }
}

async function accessToken(force = false) {
  const auth = saved.get("auth");
  if (!auth) throw new SignedOut();
  if (!force && auth.expires - Date.now() > 60_000) return auth.access;
  const fresh = await requestToken({ grant_type: "refresh_token", refresh_token: auth.refresh });
  // The person may have signed out while this was in flight.
  if (saved.get("auth")?.refresh !== auth.refresh) throw new SignedOut();
  saved.set("auth", { ...fresh, refresh: auth.refresh });
  return fresh.access;
}

async function signOut() {
  const waiting = saved.get("pending", []).length;
  if (waiting && !confirm("Some changes haven't been sent yet and will be lost. Sign out anyway?")) return;
  const token = saved.get("auth")?.refresh;
  for (const key of ["auth", "state", "tag", "pending", "user", "synced", "expired", "household", "views"]) saved.remove(key);
  for (const dialog of document.querySelectorAll("dialog[open]")) dialog.close();
  notice = "";
  render();
  if (!token) return;
  try {
    await fetch("/auth/revoke", {
      method: "POST",
      body: new URLSearchParams({ token }),
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
  } catch {
    notice = "Signed out on this phone. It was offline, so you can also remove it from your Home Assistant profile.";
    render();
  }
}

// ---- The lists: what the server last sent, plus changes still waiting ----
function currentState() {
  const state = saved.get("state", { households: [] });
  const user = saved.get("user", "");
  for (const op of saved.get("pending", [])) {
    try {
      applyTo(state, op, user);
    } catch {
      // Someone else's change got in the way. Home Assistant will say so.
    }
  }
  return state;
}

function applyTo(state, op, user) {
  if (op.type === "household_edit") {
    const household = state.manage?.households.find((entry) => entry.id === op.household);
    if (household) Object.assign(household, "name" in op && { name: op.name }, op.members && { members: op.members });
    return;
  }
  // The trial version of this app did not name a household.
  const household = state.households.find((entry) => !op.household || entry.id === op.household);
  if (household) apply(household, op, user, new Date().toISOString());
}

function currentHousehold(state = currentState()) {
  return state.households.find((entry) => entry.id === saved.get("household")) ?? state.households[0];
}

function currentView(household) {
  const view = saved.get("views", {})[household.id];
  return [...household.lists, ...household.stores].some((entry) => entry.id === view) ? view : null;
}

/** Queue a change. Returns why it can't be made, or an empty string. */
function change(op) {
  const state = currentState();
  const household = currentHousehold(state);
  const full = { op_id: newId(), household: household?.id, ...op };
  try {
    applyTo(state, full, saved.get("user", ""));
  } catch (error) {
    if (error instanceof Refused) return error.message;
    throw error;
  }
  try {
    saved.set("pending", [...saved.get("pending", []), full]);
    notice = "";
  } catch {
    notice = "This phone couldn't save that change. Check its free storage.";
    render();
    return notice;
  }
  render();
  sync();
  return "";
}

let syncing = false;
let syncAgain = false;

async function sync() {
  if (!saved.get("auth")) return;
  if (syncing) {
    syncAgain = true;
    return;
  }
  syncing = true;
  const session = saved.get("auth").refresh;
  try {
    do {
      syncAgain = false;
      await syncOnce();
    } while (syncAgain || saved.get("pending", []).length);
    connection = "online";
  } catch (error) {
    if (error instanceof SignedOut) {
      // Keep the list and waiting changes. They are sent after signing in again.
      if (saved.get("auth")?.refresh === session) {
        saved.remove("auth");
        saved.set("expired", true);
      }
    } else {
      connection = "offline";
    }
  } finally {
    syncing = false;
    render();
  }
}

async function syncOnce() {
  const session = saved.get("auth")?.refresh;
  const ops = saved.get("pending", []).slice(0, BATCH);
  const send = async (token) =>
    fetch(SYNC_URL, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
      body: JSON.stringify({ ops, tag: saved.get("tag") }),
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
  let response = await send(await accessToken());
  if (response.status === 401) response = await send(await accessToken(true));
  if (response.status === 401) throw new SignedOut();
  if (!response.ok) throw new Error(`Sync answered ${response.status}`);
  const result = await response.json();
  if (saved.get("auth")?.refresh !== session) throw new SignedOut();

  // Save the new lists before forgetting the changes they now include.
  if (result.state) {
    saved.remove("tag");
    saved.set("state", result.state);
    saved.set("tag", result.tag);
  }
  const finished = new Set([...result.acked, ...result.rejected.map((r) => r.op_id)]);
  saved.set("pending", saved.get("pending", []).filter((op) => !finished.has(op.op_id)));
  saved.set("user", result.user);
  saved.set("synced", Date.now());
  if (result.rejected.length) notice = `A change wasn't saved. ${result.rejected[0].reason}`;
}

// ---- Screen ----
function statusText(waiting) {
  if (!saved.get("auth")) return "";
  const changes = waiting === 1 ? "1 change" : `${waiting} changes`;
  if (connection === "offline") {
    return waiting ? `Offline. ${changes} will send when you reconnect.` : "Offline. Showing the saved list.";
  }
  if (waiting) return `Sending ${changes}…`;
  return connection === "online" ? "Up to date" : "Connecting…";
}

function render() {
  const signedIn = Boolean(saved.get("auth"));
  const expired = saved.get("expired", false);
  const state = currentState();
  const household = currentHousehold(state);
  const pending = saved.get("pending", []);
  const usable = signedIn || expired;

  $("welcome").hidden = usable;
  $("sign-in").hidden = signedIn;
  $("list").hidden = !usable || !household;
  $("no-household").hidden = !usable || Boolean(household) || !saved.get("synced");
  $("sign-out").hidden = !usable;
  $("open-settings").hidden = !usable || (!household && !state.manage);
  $("status").textContent = statusText(pending.length);
  const text = notice || (expired ? "Please sign in again. Your list and changes are still on this phone." : "");
  $("message").textContent = text;
  $("message").hidden = !text;

  const choose = usable && state.households.length > 1;
  $("title").hidden = choose;
  $("household").hidden = !choose;
  if (choose) fillSelect($("household"), sorted(state.households).map(option), household.id);
  if (household) renderList(household);
  if ($("checks").open) renderChecks(pending.length);
}

const option = ({ id, name }) => h("option", { value: id }, name);

function fillSelect(select, options, value) {
  // Replacing the choices while they are open would close them on some phones.
  const holder = h("select", {}, ...options);
  if (select.innerHTML !== holder.innerHTML) select.replaceChildren(...holder.childNodes);
  select.value = value;
}

function renderList(household) {
  const view = currentView(household);
  fillSelect(
    $("view"),
    [
      h("option", { value: "" }, "All lists"),
      h("optgroup", { label: "Lists" }, ...household.lists.map(option)),
      ...(household.stores.length ? [h("optgroup", { label: "Shopping at" }, ...sorted(household.stores).map(option))] : []),
    ],
    view ?? "",
  );
  const shown = groups(household, view);
  const items = shown.flatMap((group) => group.items);
  $("empty").hidden = items.length > 0;
  $("complete").hidden = !items.some((item) => item.wanted.checked);

  // Reuse rows, so a sync doesn't take focus away from the one being used.
  const focused = document.activeElement;
  const rows = new Map([...$("items").querySelectorAll("li")].map((row) => [row.dataset.id, row]));
  const sections = new Map([...$("items").children].map((section) => [section.dataset.id, section]));
  const wanted = shown.map(({ category, items: groupItems }) => {
    const id = category?.id ?? "";
    const section = sections.get(id) ?? h("section", { "data-id": id }, h("h2"), h("ul"));
    section.querySelector("h2").textContent = category?.name ?? "Uncategorized";
    arrange(section.querySelector("ul"), groupItems.map((item) => fillRow(rows.get(item.id) ?? newRow(item.id), item, category)));
    return section;
  });
  arrange($("items"), wanted);
  if (focused?.isConnected && document.activeElement !== focused) focused.focus({ preventScroll: true });
}

function arrange(parent, children) {
  children.forEach((child, index) => {
    if (parent.children[index] !== child) parent.insertBefore(child, parent.children[index] ?? null);
  });
  while (parent.children.length > children.length) parent.lastElementChild.remove();
}

function newRow(id) {
  const box = h("input", { type: "checkbox" });
  box.addEventListener("change", () => {
    change({ type: "check", id, checked: box.checked });
    render();
  });
  const more = h("button", { type: "button", class: "more", onclick: () => openDetails(id) });
  return h(
    "li",
    { "data-id": id },
    h("label", {}, box, h("span", { class: "what" }, h("span", { class: "name" }), h("span", { class: "extra" })), h("span", { class: "by" })),
    more,
  );
}

function fillRow(row, item, category) {
  row.className = item.wanted.checked ? "checked" : "";
  row.querySelector("input").checked = item.wanted.checked;
  row.querySelector(".name").textContent = item.name;
  row.querySelector(".extra").textContent = [item.wanted.quantity, item.brand, item.notes].filter(Boolean).join(" · ");
  row.querySelector(".by").textContent = item.wanted.by;
  const more = row.querySelector(".more");
  more.textContent = category ? "Edit" : "Category";
  more.setAttribute("aria-label", category ? `Edit ${item.name}` : `Choose a category for ${item.name}`);
  return row;
}

let toastTimer;
function toast(text) {
  $("toast").textContent = text;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ($("toast").hidden = true), 4000);
}

// ---- Adding ----
/** The lists being looked at. New items go on the first of them. */
function viewLists(household) {
  const view = currentView(household);
  return household.stores.find((store) => store.id === view)?.lists ?? (view ? [view] : []);
}

function addItem(name) {
  const household = currentHousehold();
  const item = findByName(Object.values(household.items), name.trim().replace(/\s+/g, " "));
  const lists = viewLists(household);
  const missing = lists.length && !item?.lists.some((id) => lists.includes(id)) ? lists[0] : undefined;
  const already = item?.wanted && !item.wanted.checked && !missing;
  const problem = item
    ? change({ type: "want", id: item.id, ...(missing && { list: missing }) })
    : change({ type: "add", id: newId(), name, ...(missing && { list: missing }) });
  if (problem) {
    toast(problem);
    return;
  }
  const listName = household.lists.find((list) => list.id === missing)?.name;
  if (already) toast(`${item.name} is already on the list.`);
  else if (!item) toast(`Added ${name.trim()}. It's under Uncategorized until someone picks its category.`);
  else if (missing) toast(`Added ${item.name}. It's now on ${listName} too.`);
  else toast(`Added ${item.name}.`);
  $("name").value = "";
  renderSuggestions();
}

function renderSuggestions() {
  const household = currentHousehold();
  const text = $("name").value;
  const found = household ? suggestions(household, text) : [];
  const storeId = household && currentView(household);
  $("suggestions").hidden = !found.length;
  $("suggestions").replaceChildren(
    ...found.map((item) =>
      h(
        "li",
        {},
        h(
          "button",
          { type: "button", onclick: () => { addItem(item.name); $("name").focus(); } },
          h("span", { class: "name" }, item.name),
          h(
            "span",
            { class: "extra" },
            item.wanted && !item.wanted.checked ? "On the list" : (categoryOf(household, item, storeId)?.name ?? "Uncategorized"),
          ),
        ),
      ),
    ),
  );
}

// ---- One item's details ----
const NEW = "new";

function categorySelect(household, value, none, id) {
  return h(
    "select",
    { id },
    h("option", { value: "" }, none),
    ...sorted(household.categories).map(option),
    h("option", { value: NEW }, "New category…"),
  );
}

function openDetails(id) {
  const household = currentHousehold();
  const item = household.items[household.aliases[id] ?? id];
  if (!item) return;
  const dialog = $("details");
  const field = (label, input) => h("div", { class: "field" }, h("label", { for: input.id }, label), input);
  const text = (inputId, value, maxlength = 200) => h("input", { id: inputId, value, maxlength, autocomplete: "off" });

  const name = text("d-name", item.name);
  const quantity = text("d-quantity", item.wanted?.quantity ?? "");
  const brand = text("d-brand", item.brand);
  const notes = h("textarea", { id: "d-notes", maxlength: 1000, rows: 2 });
  notes.value = item.notes;
  const category = categorySelect(household, item.category, "Uncategorized", "d-category");
  category.value = item.category ?? "";
  const newCategory = text("d-new-category", "");
  const newField = field("New category's name", newCategory);
  const lists = household.lists.map((list) => ({
    id: list.id,
    box: h("input", { type: "checkbox", checked: item.lists.includes(list.id) }),
    name: list.name,
  }));
  const view = currentView(household);
  const stores = sorted(household.stores.filter((store) => store.lists.some((l) => item.lists.includes(l)))).map((store, index) => {
    const select = categorySelect(household, item.places[store.id], "Usual category", `d-store-${index}`);
    select.value = item.places[store.id] ?? "";
    return { store, select };
  });
  const showNew = () => {
    newField.hidden = ![category, ...stores.map((s) => s.select)].some((select) => select.value === NEW);
  };
  for (const select of [category, ...stores.map((s) => s.select)]) select.addEventListener("change", showNew);
  showNew();
  const problem = h("p", { class: "message", role: "alert", hidden: true });

  const save = (event) => {
    event.preventDefault();
    const complain = (reason) => {
      problem.textContent = reason;
      problem.hidden = !reason;
      problem.scrollIntoView({ block: "nearest" });
      return Boolean(reason);
    };
    let made = null;
    if (!newField.hidden) {
      const typed = newCategory.value.trim();
      made = findByName(household.categories, typed)?.id ?? newId();
      if (!household.categories.some((c) => c.id === made) && complain(change({ type: "category_add", id: made, name: typed }))) return;
    }
    const picked = (select) => (select.value === NEW ? made : select.value || null);
    const chosen = lists.filter(({ box }) => box.checked).map((list) => list.id);
    if (!chosen.length) {
      complain("Choose at least one list.");
      return;
    }
    const places = Object.fromEntries(
      stores
        .map(({ store, select }) => [store.id, picked(select)])
        .filter(([storeId, value]) => value !== (item.places[storeId] ?? null)),
    );
    // Send only what changed, so it doesn't undo someone else's edit.
    const edits = {
      ...(name.value !== item.name && { name: name.value }),
      ...(item.wanted && quantity.value !== item.wanted.quantity && { quantity: quantity.value }),
      ...(brand.value !== item.brand && { brand: brand.value }),
      ...(notes.value !== item.notes && { notes: notes.value }),
      ...(picked(category) !== item.category && { category: picked(category) }),
      ...(String([...chosen].sort()) !== String([...item.lists].sort()) && { lists: chosen }),
      ...(Object.keys(places).length && { places }),
    };
    if (Object.keys(edits).length && complain(change({ type: "edit", id: item.id, ...edits }))) return;
    dialog.close();
    refreshSettings();
  };
  const act = (op, done) => () => {
    change({ id: item.id, ...op });
    dialog.close();
    refreshSettings();
    toast(done);
  };

  dialog.replaceChildren(
    h(
      "form",
      { onsubmit: save, novalidate: true },
      h("h2", { id: "details-title" }, item.name),
      problem,
      field("Name", name),
      item.wanted && field("Quantity", quantity),
      field("Usual category", category),
      newField,
      h("fieldset", {}, h("legend", {}, "Lists"), ...lists.map(({ box, name: label }) => h("label", { class: "tick" }, box, label))),
      field("Brand", brand),
      field("Notes", notes),
      stores.length > 0 &&
        h(
          "details",
          { open: stores.some(({ store, select }) => store.id === view || select.value) },
          h("summary", {}, "In a store, it's under…"),
          ...stores.map(({ store, select }) => field(store.name, select)),
        ),
      h("div", { class: "actions" }, h("button", { class: "primary" }, "Save"), h("button", { type: "button", onclick: () => dialog.close() }, "Cancel")),
      h(
        "div",
        { class: "actions" },
        item.wanted
          ? h("button", { type: "button", onclick: act({ type: "unwant" }, `Took ${item.name} off the list.`) }, "Take off the list")
          : h("button", { type: "button", onclick: act({ type: "want" }, `Added ${item.name}.`) }, "Put on the list"),
        h(
          "button",
          {
            type: "button",
            class: "danger",
            onclick: () =>
              confirm(`Delete ${item.name} for everyone in this household? It will no longer be suggested.`) &&
              act({ type: "delete" }, `Deleted ${item.name}.`)(),
          },
          "Delete item",
        ),
      ),
    ),
  );
  dialog.showModal();
}

async function renderChecks(waiting) {
  const registration = await navigator.serviceWorker?.getRegistration(APP_URL);
  const synced = saved.get("synced");
  const checks = {
    "Signed in as": saved.get("auth") ? saved.get("user", "…") : "Not signed in",
    "Opened from home screen":
      standalone() ? "Yes" : "No",
    "Ready for offline": registration?.active ? "Yes" : "No",
    "Storage protected": (await navigator.storage?.persisted?.()) ? "Yes" : "No",
    "Changes waiting": String(waiting),
    "Last synced": synced ? new Date(synced).toLocaleString() : "Never",
    "App version": VERSION,
  };
  $("check-list").replaceChildren(
    ...Object.entries(checks).flatMap(([label, value]) => {
      const dt = document.createElement("dt");
      const dd = document.createElement("dd");
      dt.textContent = label;
      dd.textContent = value;
      return [dt, dd];
    }),
  );
}

$("sign-in").addEventListener("click", signIn);
$("sign-out").addEventListener("click", signOut);
$("checks").addEventListener("toggle", render);
$("open-settings").addEventListener("click", () =>
  openSettings({ change, newId, state: currentState, household: () => currentHousehold(), openDetails }),
);
$("household").addEventListener("change", (event) => {
  saved.set("household", event.target.value);
  renderSuggestions();
  render();
});
$("view").addEventListener("change", (event) => {
  saved.set("views", { ...saved.get("views", {}), [currentHousehold().id]: event.target.value });
  render();
});
$("name").addEventListener("input", renderSuggestions);
$("add").addEventListener("submit", (event) => {
  event.preventDefault();
  if ($("name").value.trim()) addItem($("name").value);
});
$("complete").addEventListener("click", () => {
  const household = currentHousehold();
  const items = groups(household, currentView(household)).flatMap((group) => group.items);
  change({ type: "complete", ids: items.filter((item) => item.wanted.checked).map((item) => item.id) });
});

// ---- Installing ----
const standalone = () => navigator.standalone === true || matchMedia("(display-mode: standalone)").matches;

// iPhones and iPads can't be asked to install, so show how. iPads say they are
// Macs, but Macs have no touch screen.
const isApple = /iPhone|iPad|iPod/.test(navigator.userAgent) || (/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1);
if (isApple && !standalone()) {
  $("install-steps").hidden = false;
  // Open for someone new. Someone already using it here can open it themselves.
  $("install-steps").open = !saved.get("auth") && !saved.get("expired", false);
}

// On Android, Chrome says when the app can be installed, which is never once it
// is. Each offer can be used once.
let installOffer = null;
const offerInstall = (offer) => {
  installOffer = offer;
  $("install").hidden = !offer;
};
if (/Android/.test(navigator.userAgent)) {
  window.addEventListener("beforeinstallprompt", (event) => {
    event.preventDefault(); // Our button takes the place of Chrome's own banner.
    offerInstall(event);
  });
  window.addEventListener("appinstalled", () => offerInstall(null));
}
$("install").addEventListener("click", () => {
  const offer = installOffer;
  offerInstall(null);
  offer?.prompt();
});

window.addEventListener("online", sync);
window.addEventListener("storage", render);
document.addEventListener("visibilitychange", () => document.visibilityState === "visible" && sync());
setInterval(() => document.visibilityState === "visible" && sync(), SYNC_EVERY_MS);

if (!window.isSecureContext) {
  notice = "Open this page from your secure (https) Home Assistant address. Sign-in and offline use need it.";
  $("sign-in").disabled = true;
} else {
  // When a new version arrives, start using it, but not in the middle of typing.
  let outdated = false;
  const useNewVersion = () => {
    if (outdated && !$("name").value && !document.querySelector("dialog[open]")) location.reload();
  };
  if (navigator.serviceWorker?.controller) {
    navigator.serviceWorker.addEventListener("controllerchange", () => {
      outdated = true;
      useNewVersion();
    });
    document.addEventListener("visibilitychange", useNewVersion);
  }
  navigator.serviceWorker?.register("/family_shopping_list/sw.js", { updateViaCache: "none" }).catch(() => {});
  navigator.storage?.persist?.().catch(() => {});
}
saved.remove("items"); // The trial version's list.
render();
await finishSignIn();
render();
sync();
