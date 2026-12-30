# Family Shopping List

Shared shopping lists that run inside Home Assistant, open from the phone's home
screen, and keep working without a signal.

## What it does

- **Lists** such as Grocery or Hardware, up to ten. An item can be on several, and
  checking it off once clears it from all of them.
- **Categories.** Each item is filed once and remembered. New items wait under
  Uncategorized, which is always last. Typing offers the items you already have.
- **Stores.** Pick one, and its lists are shown together in that store's walking
  order. A store can keep an item under a different category than usual.
- **Shopping complete** clears checked items. Whatever is left checked is cleared
  at 3 AM.
- **Households.** Each has its own lists, items, categories and stores. An
  administrator chooses who is in which, under **Settings > Households and
  people**. People see only their own households.
- **Alexa**, described below.

## How it works

- Home Assistant serves the app at `/family_shopping_list/`.
- People sign in with their own Home Assistant account.
- Each phone keeps a copy of the list and a queue of unsent changes. The queue is
  sent when the app is open and connected.
- Each change has an id, so a change that is sent twice is applied once.
- The list is saved in Home Assistant's own storage, so its backups include it.

## Alexa

Say "Alexa, add milk to my shopping list", or name another list: "Alexa, add paint
to my Hardware list". This needs Home Assistant's own
**Alexa Devices** integration, signed in to the Amazon account your Echos use.
There is nothing to set up in this app.

- For each list besides the first, make a list in Alexa with the same name. Capitals
  don't matter. Home Assistant notices new Alexa lists once a day, or when you
  reload Alexa Devices.
- Anything on a matching Alexa list moves over, including items that were already
  there. The household's first list is fed only by Alexa's built-in shopping list.

- Open items on Alexa's built-in shopping list move to the first household, marked
  as added by Alexa. A name you already have goes to its usual lists and category. Other Alexa lists and completed items are left alone.
- An item is taken off Alexa's list only after yours is saved.
- An item that is already on your list and not checked off is not added again.
- Items added while Home Assistant was off move over when it starts.
- If the live connection to Amazon drops for a moment, an item added during the gap
  can wait until the next Alexa item or a restart. Alexa Devices does not re-read
  the list by itself.

## Install

1. In Home Assistant's Marketplace, add this repository as a custom repository
   (type: integration) and install **Family Shopping List**.
2. Go to **Settings > Devices & services > Add integration** and choose
   **Family Shopping List**.

Later updates need a Home Assistant restart. Then open the app twice: the first
time it fetches the new version, the second time it uses it.

Administrators start in a household called Home. The actions
`family_shopping_list.import_items` and `family_shopping_list.copy_household` load
a whole catalog, or start a household from another one.

## Try it on a phone

1. Open your secure (https) Home Assistant address, followed by
   `/family_shopping_list/`, in Safari on iPhone or Chrome on Android.
2. Add it to the home screen, then open it from there and sign in. Android phones get
   an **Install app** button, and iPhones get the steps.
3. Open **Phone check** at the bottom. "Opened from home screen" and "Ready for
   offline" should both say Yes.
4. Turn on airplane mode, close the app completely, and open it again. Add an
   item and check one off.
5. Turn airplane mode off. The status should return to "Up to date", and the
   changes should appear on another phone.
6. Leave it a day or more, and check that you are still signed in.

## Tests

The tests need Python 3.14 with `homeassistant` and `pytest` installed, and
Node 22 with `playwright`.

```sh
python -m pytest
```

The browser test needs a brand-new, throwaway Home Assistant with this
integration in its `custom_components` folder. It creates accounts, so never
point it at your own.

```sh
HA_URL=http://127.0.0.1:8129 node tests/e2e.cjs
```
