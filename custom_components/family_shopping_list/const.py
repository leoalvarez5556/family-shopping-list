"""Constants for the Family Shopping List."""

DOMAIN = "family_shopping_list"

STORAGE_KEY = DOMAIN
STORAGE_VERSION = 2

APP_PATH = "/family_shopping_list"
SYNC_PATH = "/api/family_shopping_list/sync"

MAX_NAME_LENGTH = 200
MAX_NOTES_LENGTH = 1000
MAX_ID_LENGTH = 64
MAX_OPS_PER_SYNC = 500
MAX_ITEMS = 5000
MAX_LISTS = 10
MAX_CATEGORIES = 300
MAX_STORES = 50
# How many finished change ids are remembered, so a phone that resends a
# change after losing its connection does not apply it twice.
MAX_REMEMBERED_OPS = 5000
MAX_ALIASES = 1000

# Checked items are cleared at this hour, local time.
CLEAR_HOUR = 3

# Used only until the household gets its own lists.
FIRST_HOUSEHOLD = "Home"
FIRST_LIST = "Grocery"
