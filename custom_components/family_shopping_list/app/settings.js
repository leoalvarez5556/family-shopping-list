// The settings screens: items, categories, stores, lists and people.
import { h } from "./dom.js";
import { MAX_LISTS, categoryOf, key, sorted } from "./model.js";

const dialog = document.getElementById("settings");
let app; // What app.js lends us: { change, newId, state, household, openDetails }
let page = null; // The function that draws the current screen.
let itemSearch = "";

export function openSettings(tools) {
  app = tools;
  show(menu);
  if (!dialog.open) dialog.showModal();
}

/** Draw the current screen again after something changed. */
export function refreshSettings() {
  if (dialog.open) draw();
}

function show(next) {
  page = next;
  draw();
  dialog.scrollTop = 0;
}

function draw(problem = "") {
  const scroll = dialog.scrollTop;
  const [title, back, ...content] = page();
  dialog.replaceChildren(
    h(
      "div",
      { class: "bar" },
      back && h("button", { type: "button", onclick: () => show(back) }, "Back"),
      h("h2", { id: "settings-title" }, title),
      h("button", { type: "button", onclick: () => dialog.close() }, "Done"),
    ),
    h("p", { class: "message", role: "alert", hidden: !problem }, problem),
    ...content.filter(Boolean),
  );
  dialog.scrollTop = problem ? 0 : scroll;
}

const change = (op) => {
  const problem = app.change(op);
  draw(problem);
  return !problem;
};
const row = (label, onclick, extra = "") =>
  h("li", {}, h("button", { type: "button", onclick }, h("span", { class: "name" }, label), h("span", { class: "extra" }, extra)));

/** A small form with one text box. */
function nameForm(label, value, button, save) {
  const id = `s-${label.toLowerCase().replace(/\W+/g, "-")}`;
  const input = h("input", { id, value, maxlength: 200, autocomplete: "off" });
  const submit = (event) => {
    event.preventDefault();
    if (input.value.trim() && input.value.trim() !== value) save(input.value);
  };
  return h("form", { class: "inline", onsubmit: submit }, h("label", { for: id }, label), input, h("button", { class: "primary" }, button));
}

const deleteButton = (label, question, op, back) =>
  h(
    "button",
    { type: "button", class: "danger", onclick: () => confirm(question) && !app.change(op) && show(back) },
    label,
  );

function menu() {
  const household = app.household();
  return [
    "Settings",
    null,
    h(
      "ul",
      {},
      ...(household
        ? [
            row("Items", () => { itemSearch = ""; show(items); }, String(Object.keys(household.items).length)),
            row("Categories", () => show(categories), String(household.categories.length)),
            row("Stores", () => show(stores), String(household.stores.length)),
            row("Lists", () => show(lists), String(household.lists.length)),
          ]
        : []),
      ...(app.state().manage ? [row("Households and people", () => show(people))] : []),
    ),
  ];
}

function items() {
  const household = app.household();
  const results = h("ul");
  const fill = () => {
    const found = sorted(Object.values(household.items).filter((item) => key(item.name).includes(key(itemSearch.trim()))));
    results.replaceChildren(
      ...found.map((item) => row(item.name, () => app.openDetails(item.id), categoryOf(household, item)?.name ?? "Uncategorized")),
    );
    results.hidden = !found.length;
  };
  const search = h("input", { type: "search", id: "s-search", value: itemSearch, placeholder: "Search items", "aria-label": "Search items" });
  search.addEventListener("input", () => {
    itemSearch = search.value;
    fill();
  });
  fill();
  return ["Items", menu, search, results];
}

function categories() {
  const household = app.household();
  const count = (id) => Object.values(household.items).filter((item) => item.category === id).length;
  return [
    "Categories",
    menu,
    nameForm("New category", "", "Add", (name) => change({ type: "category_add", id: app.newId(), name })),
    h("ul", {}, ...sorted(household.categories).map((c) => row(c.name, () => show(() => category(c.id)), String(count(c.id))))),
  ];
}

function category(id) {
  const entry = app.household().categories.find((c) => c.id === id);
  if (!entry) return categories();
  return [
    entry.name,
    categories,
    nameForm("Name", entry.name, "Rename", (name) => change({ type: "category_rename", id, name })),
    deleteButton("Delete category", `Delete ${entry.name}? Its items move to Uncategorized.`, { type: "category_delete", id }, categories),
  ];
}

function stores() {
  const household = app.household();
  const names = (store) => household.lists.filter((l) => store.lists.includes(l.id)).map((l) => l.name).join(", ");
  return [
    "Stores",
    menu,
    nameForm("New store", "", "Add", (name) => {
      const id = app.newId();
      if (change({ type: "store_add", id, name, lists: [household.lists[0].id] })) show(() => store(id));
    }),
    h("ul", {}, ...sorted(household.stores).map((s) => row(s.name, () => show(() => store(s.id)), names(s)))),
  ];
}

function store(id) {
  const household = app.household();
  const real = household.aliases[id] ?? id;
  const entry = household.stores.find((s) => s.id === real);
  if (!entry) return stores();
  const byId = new Map(household.categories.map((c) => [c.id, c]));
  const setOrder = (order) => change({ type: "store_edit", id: real, order });
  const move = (categoryId, to) => {
    const order = entry.order.filter((c) => c !== categoryId);
    order.splice(Math.max(0, Math.min(to, order.length)), 0, categoryId);
    setOrder(order);
  };
  const rest = sorted(household.categories.filter((c) => !entry.order.includes(c.id)));
  const add = h("select", { id: "s-add-category" }, h("option", { value: "" }, "Choose…"), ...rest.map((c) => h("option", { value: c.id }, c.name)));
  add.addEventListener("change", () => add.value && setOrder([...entry.order, add.value]));
  return [
    entry.name,
    stores,
    nameForm("Name", entry.name, "Rename", (name) => change({ type: "store_edit", id: real, name })),
    h(
      "fieldset",
      {},
      h("legend", {}, "Lists to shop for here"),
      ...household.lists.map((list) => {
        const box = h("input", { type: "checkbox", checked: entry.lists.includes(list.id) });
        box.addEventListener("change", () =>
          change({ type: "store_edit", id: real, lists: box.checked ? [...entry.lists, list.id] : entry.lists.filter((l) => l !== list.id) }),
        );
        return h("label", { class: "tick" }, box, list.name);
      }),
    ),
    h("h3", {}, "Walking order"),
    h(
      "p",
      { class: "hint" },
      entry.order.length
        ? "Type a new number to move a category further. Categories that aren't here come after these, A to Z."
        : "No order yet, so categories are A to Z. Add them in the order you reach them.",
    ),
    entry.order.length > 0 &&
      h(
        "ol",
        { id: "order" },
        ...entry.order.map((categoryId, index) => {
          const { name } = byId.get(categoryId);
          const place = h("input", { type: "number", inputmode: "numeric", min: 1, max: entry.order.length, value: index + 1, "aria-label": `Place of ${name}` });
          place.addEventListener("change", () => {
            const to = Number.parseInt(place.value, 10);
            if (to >= 1) move(categoryId, to - 1);
            else draw();
          });
          const button = (text, label, onclick, disabled = false) => h("button", { type: "button", "aria-label": label, onclick, disabled }, text);
          return h(
            "li",
            {},
            place,
            h("span", { class: "name" }, name),
            button("↑", `Move ${name} up`, () => move(categoryId, index - 1), index === 0),
            button("↓", `Move ${name} down`, () => move(categoryId, index + 1), index === entry.order.length - 1),
            button("×", `Take ${name} out of the order`, () => setOrder(entry.order.filter((c) => c !== categoryId))),
          );
        }),
      ),
    rest.length > 0 && h("div", { class: "field" }, h("label", { for: "s-add-category" }, "Add a category at the end"), add),
    deleteButton("Delete store", `Delete ${entry.name} and its walking order?`, { type: "store_delete", id: real }, stores),
  ];
}

function lists() {
  const household = app.household();
  return [
    "Lists",
    menu,
    household.lists.length < MAX_LISTS &&
      nameForm("New list", "", "Add", (name) => change({ type: "list_add", id: app.newId(), name })),
    h("ul", {}, ...household.lists.map((l) => row(l.name, () => show(() => list(l.id))))),
  ];
}

function list(id) {
  const household = app.household();
  const entry = household.lists.find((l) => l.id === id);
  if (!entry) return lists();
  const next = household.lists.find((l) => l.id !== id);
  return [
    entry.name,
    lists,
    nameForm("Name", entry.name, "Rename", (name) => change({ type: "list_rename", id, name })),
    next && deleteButton("Delete list", `Delete ${entry.name}? Items that are on no other list move to ${next.name}.`, { type: "list_delete", id }, lists),
  ];
}

function people() {
  const { manage } = app.state();
  if (!manage) return menu();
  return [
    "Households and people",
    menu,
    h("p", { class: "hint" }, "People see only the households they are in. Add accounts in Home Assistant, under Settings > People."),
    h("ul", {}, ...sorted(manage.households).map((entry) => row(entry.name, () => show(() => household(entry.id)), memberNames(manage, entry)))),
  ];
}

const memberNames = (manage, entry) =>
  manage.people.filter((p) => entry.members.includes(p.id)).map((p) => p.name).join(", ") || "Nobody yet";

function household(id) {
  const manage = app.state().manage;
  const entry = manage?.households.find((h) => h.id === id);
  if (!entry) return menu();
  return [
    entry.name,
    people,
    nameForm("Name", entry.name, "Rename", (name) => change({ type: "household_edit", household: id, name: name.trim() })),
    h(
      "fieldset",
      {},
      h("legend", {}, "People"),
      ...manage.people.map((person) => {
        const box = h("input", { type: "checkbox", checked: entry.members.includes(person.id) });
        box.addEventListener("change", () =>
          change({
            type: "household_edit",
            household: id,
            members: box.checked ? [...entry.members, person.id] : entry.members.filter((m) => m !== person.id),
          }),
        );
        return h("label", { class: "tick" }, box, person.name);
      }),
    ),
  ];
}
