# Family Shopping List

A shared shopping list that runs inside Home Assistant, opens from the phone's
home screen, and keeps working without a signal.

**Status: step 2 of 5, a bare-bones trial.** It has one plain list. Its purpose
is to prove sign-in, remote access, offline use and Alexa before the full app is
built. List types, categories and stores come later.

## How it works

- Home Assistant serves the app at `/family_shopping_list/`.
- People sign in with their own Home Assistant account.
- Each phone keeps a copy of the list and a queue of unsent changes. The queue is
  sent when the app is open and connected.
- Each change has an id, so a change that is sent twice is applied once.
- The list is saved in Home Assistant's own storage, so its backups include it.

## Alexa

Say "Alexa, add milk to my shopping list". This needs Home Assistant's own
**Alexa Devices** integration, signed in to the Amazon account your Echos use.
There is nothing to set up in this app.

- Open items on Alexa's built-in shopping list move to the family list, marked as
  added by Alexa. Other Alexa lists and completed items are left alone.
- An item is taken off Alexa's list only after the family list is saved.
- An item that is already on the family list and not checked off is not added
  again.
- Items added while Home Assistant was off move over when it starts.
- If the live connection to Amazon drops for a moment, an item added during the gap
  can wait until the next Alexa item or a restart. Alexa Devices does not re-read
  the list by itself.

## Install the trial

1. In Home Assistant's Marketplace, add this repository as a custom repository
   (type: integration) and install **Family Shopping List**.
2. Go to **Settings > Devices & services > Add integration** and choose
   **Family Shopping List**.

Later updates need a Home Assistant restart.

## Try it on a phone

1. Open your secure (https) Home Assistant address, followed by
   `/family_shopping_list/`, in Safari on iPhone or Chrome on Android.
2. Add it to the home screen, then open it from there and sign in.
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
