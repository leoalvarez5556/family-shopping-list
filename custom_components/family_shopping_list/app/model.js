// How changes apply to a household, so this phone can show them before Home
// Assistant has them. household.py applies the same changes for real, and
// tests/test_same_rules.py checks that the two agree.

export class Refused extends Error {}

export const MAX_LISTS = 10;
const LIMITS = { lists: MAX_LISTS, categories: 300, stores: 50 };

export const key = (name) => name.replaceAll("’", "'").toLowerCase();
const cleanName = (value) => {
  const name = value.trim().split(/\s+/).join(" ");
  if (!name) throw new Refused("A name is needed.");
  return name;
};
export const findByName = (entries, name) => {
  const wanted = key(name);
  return [...entries].find((entry) => key(entry.name) === wanted);
};
const unique = (values) => [...new Set(values)];

class Change {
  constructor(household, op, user, now) {
    Object.assign(this, { h: household, op, user, now });
  }

  // ---- Helpers ----
  real(id) {
    return this.h.aliases[id] ?? id;
  }
  item() {
    return this.h.items[this.real(this.op.id)];
  }
  known(kind, ids) {
    const existing = new Set(this.h[kind].map((entry) => entry.id));
    return unique(ids.map((id) => this.real(id))).filter((id) => existing.has(id));
  }
  givenList() {
    return this.op.list == null ? [] : this.known("lists", [this.op.list]);
  }
  category(id) {
    return id ? (this.known("categories", [id])[0] ?? null) : null;
  }
  putOnList(item) {
    for (const id of this.givenList()) if (!item.lists.includes(id)) item.lists.push(id);
    if (item.wanted && !item.wanted.checked) return;
    item.wanted = {
      quantity: item.wanted?.quantity ?? "",
      checked: false,
      by: this.user,
      at: this.now,
      checked_at: null,
    };
  }
  addNamed(kind, extra) {
    const name = cleanName(this.op.name);
    const existing = findByName(this.h[kind], name);
    if (existing) {
      this.h.aliases[this.op.id] = existing.id;
      return;
    }
    if (this.h[kind].length >= LIMITS[kind]) throw new Refused(`There can't be more than ${LIMITS[kind]} ${kind}.`);
    this.h[kind].push({ id: this.op.id, name, ...extra });
  }
  changeName(entries, entry) {
    const name = cleanName(this.op.name);
    const other = findByName([...entries].filter((e) => e !== entry), name);
    if (other) throw new Refused(`There is already one called ${other.name}.`);
    entry.name = name;
  }
  entry(kind) {
    const id = this.real(this.op.id);
    return this.h[kind].find((entry) => entry.id === id);
  }

  // ---- Items ----
  add() {
    const name = cleanName(this.op.name);
    const lists = this.givenList();
    const existing = findByName(Object.values(this.h.items), name);
    if (existing) {
      this.h.aliases[this.op.id] = existing.id;
      this.putOnList(existing);
      return;
    }
    const item = {
      id: this.op.id, name, category: null, lists: lists.length ? lists : [this.h.lists[0].id],
      brand: "", notes: "", places: {}, wanted: null,
    };
    this.h.items[item.id] = item;
    this.putOnList(item);
  }
  want() {
    const item = this.item();
    if (item) this.putOnList(item);
  }
  unwant() {
    const item = this.item();
    if (item) item.wanted = null;
  }
  check() {
    const wanted = this.item()?.wanted;
    if (wanted && wanted.checked !== this.op.checked) {
      wanted.checked = this.op.checked;
      wanted.checked_at = this.op.checked ? this.now : null;
    }
  }
  complete() {
    for (const id of this.op.ids) {
      const item = this.h.items[this.real(id)];
      if (item?.wanted?.checked) item.wanted = null;
    }
  }
  edit() {
    const { op } = this;
    const item = this.item();
    if (!item) return;
    const changed = {};
    if ("brand" in op) changed.brand = op.brand.trim();
    if ("notes" in op) changed.notes = op.notes.trim();
    if ("category" in op) changed.category = this.category(op.category);
    if ("lists" in op) {
      const lists = this.known("lists", op.lists);
      if (lists.length) changed.lists = lists;
    }
    if ("places" in op) {
      changed.places = { ...item.places };
      for (const [store, id] of Object.entries(op.places)) {
        for (const storeId of this.known("stores", [store])) {
          const category = this.category(id);
          delete changed.places[storeId];
          if (category) changed.places[storeId] = category;
        }
      }
    }
    if ("name" in op) this.changeName(Object.values(this.h.items), item);
    Object.assign(item, changed);
    if ("quantity" in op && item.wanted) item.wanted.quantity = op.quantity.trim();
  }
  delete() {
    delete this.h.items[this.real(this.op.id)];
  }

  // ---- Categories, stores and lists ----
  category_add() {
    this.addNamed("categories", {});
  }
  category_rename() {
    const entry = this.entry("categories");
    if (entry) this.changeName(this.h.categories, entry);
  }
  category_delete() {
    const gone = this.entry("categories")?.id;
    if (!gone) return;
    this.h.categories = this.h.categories.filter((c) => c.id !== gone);
    for (const store of this.h.stores) store.order = store.order.filter((id) => id !== gone);
    for (const item of Object.values(this.h.items)) {
      if (item.category === gone) item.category = null;
      item.places = Object.fromEntries(Object.entries(item.places).filter(([, id]) => id !== gone));
    }
  }
  store_add() {
    this.addNamed("stores", { lists: this.known("lists", this.op.lists), order: [] });
  }
  store_edit() {
    const { op } = this;
    const entry = this.entry("stores");
    if (!entry) return;
    const changed = {};
    if ("lists" in op) changed.lists = this.known("lists", op.lists);
    if ("order" in op) changed.order = this.known("categories", op.order);
    if ("name" in op) this.changeName(this.h.stores, entry);
    Object.assign(entry, changed);
  }
  store_delete() {
    const gone = this.entry("stores")?.id;
    if (!gone) return;
    this.h.stores = this.h.stores.filter((s) => s.id !== gone);
    for (const item of Object.values(this.h.items)) delete item.places[gone];
  }
  list_add() {
    this.addNamed("lists", {});
  }
  list_rename() {
    const entry = this.entry("lists");
    if (entry) this.changeName(this.h.lists, entry);
  }
  list_delete() {
    const gone = this.entry("lists")?.id;
    if (!gone) return;
    if (this.h.lists.length === 1) throw new Refused("There has to be at least one list.");
    this.h.lists = this.h.lists.filter((l) => l.id !== gone);
    for (const store of this.h.stores) store.lists = store.lists.filter((id) => id !== gone);
    for (const item of Object.values(this.h.items)) {
      item.lists = item.lists.filter((id) => id !== gone);
      if (!item.lists.length) item.lists = [this.h.lists[0].id];
    }
  }
}

export function apply(household, op, user, now) {
  new Change(household, op, user, now)[op.type]();
}

// ---- What to show ----
const byName = (a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: "base", numeric: true });
export const sorted = (entries) => [...entries].sort(byName);

/** The category an item is under, in a store if one is chosen. */
export function categoryOf(household, item, storeId) {
  const id = (storeId && item.places[storeId]) || item.category;
  return household.categories.find((category) => category.id === id);
}

/**
 * The items on the list, in groups. The view is a list id, a store id, or null
 * for everything.
 *
 * Categories are A to Z, or in the store's order with any the store's order
 * does not mention after those. Uncategorized is always last.
 */
export function groups(household, view) {
  const store = household.stores.find((s) => s.id === view);
  const list = household.lists.find((l) => l.id === view);
  const shown = store ? store.lists : list ? [list.id] : null;
  const found = new Map();
  for (const item of Object.values(household.items)) {
    if (!item.wanted || (shown && !item.lists.some((id) => shown.includes(id)))) continue;
    const category = categoryOf(household, item, store?.id) ?? null;
    if (!found.has(category)) found.set(category, []);
    found.get(category).push(item);
  }
  const place = (category) => {
    const index = store ? store.order.indexOf(category.id) : -1;
    return index < 0 ? Infinity : index;
  };
  return [...found]
    .sort(([a], [b]) => {
      if (!a || !b) return !a - !b;
      const [x, y] = [place(a), place(b)];
      return x === y ? byName(a, b) : x - y;
    })
    .map(([category, items]) => ({
      category,
      items: items.sort((a, b) => a.wanted.checked - b.wanted.checked || byName(a, b)),
    }));
}

/** Existing items that match what is being typed, best first. */
export function suggestions(household, text, limit = 8) {
  const plain = (value) => key(value).replace(/['.]/g, "").replace(/[^\p{L}\p{N}]+/gu, " ").trim();
  const typed = plain(text);
  if (!typed) return [];
  const words = typed.split(" ");
  const ranked = [];
  for (const item of Object.values(household.items)) {
    const name = plain(item.name);
    const parts = name.split(" ");
    let rank;
    if (name === typed) rank = 0;
    else if (name.startsWith(typed)) rank = 1;
    else if (words.every((word) => parts.some((part) => part.startsWith(word)))) rank = 2;
    else if (typed.length > 2 && name.includes(typed)) rank = 3;
    else continue;
    ranked.push([rank, item]);
  }
  return ranked.sort(([a, x], [b, y]) => a - b || byName(x, y)).slice(0, limit).map(([, item]) => item);
}
