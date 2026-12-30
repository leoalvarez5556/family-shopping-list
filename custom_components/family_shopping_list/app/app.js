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
  for (const key of ["auth", "items", "pending", "user", "synced", "expired"]) saved.remove(key);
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

// ---- The list: what the server last sent, plus changes still waiting ----
function currentItems() {
  const items = new Map(saved.get("items", []).map((item) => [item.id, { ...item }]));
  for (const op of saved.get("pending", [])) {
    if (op.type === "add" && !items.has(op.id)) {
      items.set(op.id, { id: op.id, name: op.name, checked: false, added_by: saved.get("user", "") });
    } else if (op.type === "check" && items.has(op.id)) {
      items.get(op.id).checked = op.checked;
    } else if (op.type === "complete") {
      for (const id of op.ids) if (items.get(id)?.checked) items.delete(id);
    }
  }
  return [...items.values()].sort(
    (a, b) => a.checked - b.checked || a.name.localeCompare(b.name, undefined, { sensitivity: "base", numeric: true }),
  );
}

function change(op) {
  try {
    saved.set("pending", [...saved.get("pending", []), { op_id: newId(), ...op }]);
    notice = "";
  } catch {
    notice = "This phone couldn't save that change. Check its free storage.";
    render();
    return false;
  }
  render();
  sync();
  return true;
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
      body: JSON.stringify({ ops }),
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
  let response = await send(await accessToken());
  if (response.status === 401) response = await send(await accessToken(true));
  if (response.status === 401) throw new SignedOut();
  if (!response.ok) throw new Error(`Sync answered ${response.status}`);
  const result = await response.json();
  if (saved.get("auth")?.refresh !== session) throw new SignedOut();

  // Save the new list before forgetting the changes it now includes.
  saved.set("items", result.items);
  const finished = new Set([...result.acked, ...result.rejected.map((r) => r.op_id)]);
  saved.set("pending", saved.get("pending", []).filter((op) => !finished.has(op.op_id)));
  saved.set("user", result.user);
  saved.set("synced", Date.now());
  if (result.rejected.length) notice = "Home Assistant couldn't accept one of your changes.";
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
  const items = currentItems();
  const pending = saved.get("pending", []);

  $("welcome").hidden = signedIn || expired;
  $("sign-in").hidden = signedIn;
  $("list").hidden = !signedIn && !expired;
  $("sign-out").hidden = !signedIn && !expired;
  $("status").textContent = statusText(pending.length);
  const text = notice || (expired ? "Please sign in again. Your list and changes are still on this phone." : "");
  $("message").textContent = text;
  $("message").hidden = !text;
  $("empty").hidden = items.length > 0;
  $("complete").hidden = !items.some((item) => item.checked);

  // Reuse rows, so a sync doesn't take focus away from the one being used.
  const rows = new Map([...$("items").children].map((row) => [row.dataset.id, row]));
  const wanted = items.map((item) => {
    const row = rows.get(item.id) ?? newRow(item.id);
    rows.delete(item.id);
    row.className = item.checked ? "checked" : "";
    row.querySelector("input").checked = item.checked;
    row.querySelector(".name").textContent = item.name;
    row.querySelector(".by").textContent = item.added_by;
    return row;
  });
  for (const row of rows.values()) row.remove();
  const focused = document.activeElement;
  wanted.forEach((row, index) => {
    if ($("items").children[index] !== row) $("items").insertBefore(row, $("items").children[index] ?? null);
  });
  if (focused?.isConnected && document.activeElement !== focused) focused.focus({ preventScroll: true });
  if ($("checks").open) renderChecks(pending.length);
}

function newRow(id) {
  const row = document.createElement("li");
  row.dataset.id = id;
  const label = document.createElement("label");
  const box = document.createElement("input");
  box.type = "checkbox";
  box.addEventListener("change", () => change({ type: "check", id, checked: box.checked }) || render());
  const name = document.createElement("span");
  name.className = "name";
  const by = document.createElement("span");
  by.className = "by";
  label.append(box, name, by);
  row.append(label);
  return row;
}

async function renderChecks(waiting) {
  const registration = await navigator.serviceWorker?.getRegistration(APP_URL);
  const synced = saved.get("synced");
  const checks = {
    "Signed in as": saved.get("auth") ? saved.get("user", "…") : "Not signed in",
    "Opened from home screen":
      navigator.standalone || matchMedia("(display-mode: standalone)").matches ? "Yes" : "No",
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
$("add").addEventListener("submit", (event) => {
  event.preventDefault();
  const name = $("name").value.trim().replace(/\s+/g, " ");
  if (name && change({ type: "add", id: newId(), name })) $("name").value = "";
});
$("complete").addEventListener("click", () =>
  change({ type: "complete", ids: currentItems().filter((item) => item.checked).map((item) => item.id) }),
);

window.addEventListener("online", sync);
window.addEventListener("storage", render);
document.addEventListener("visibilitychange", () => document.visibilityState === "visible" && sync());
setInterval(() => document.visibilityState === "visible" && sync(), SYNC_EVERY_MS);

if (!window.isSecureContext) {
  notice = "Open this page from your secure (https) Home Assistant address. Sign-in and offline use need it.";
  $("sign-in").disabled = true;
} else {
  navigator.serviceWorker?.register("/family_shopping_list/sw.js", { updateViaCache: "none" }).catch(() => {});
  navigator.storage?.persist?.().catch(() => {});
}
render();
await finishSignIn();
render();
sync();
