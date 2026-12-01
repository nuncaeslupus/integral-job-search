"""An advert republished in three or more different months is flagged `recurring`.

Sourcing records, per employer and normalised title, the first and last month
the pair was seen and which distinct months it appeared in. The flag is shown
on the ranking card and never hides or demotes an offer. A pair with no
employer cannot be matched, so it is not tracked (sourcing already counts
those per board as `no_employer`).
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from integral.identity import ProfileStore
from integral.offers import Offer, names_an_employer

#: Distinct months at which a pair counts as republished.
RECURRING_MONTHS = 3
_FILE = "recurring_adverts.json"


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[\W_]+", " ", text).strip()


def pair_key(company: str, title: str) -> str:
    return f"{_fold(company)}|{_fold(title)}"


def _load(store: ProfileStore) -> dict[str, Any]:
    return dict(store.read_json(_FILE)) if store.exists(_FILE) else {}


def record_sighting(store: ProfileStore, offer: Offer, at: str) -> bool:
    """Note that `offer`'s pair was seen in the month of `at` (`YYYY-MM...`).

    Returns False, recording nothing, when the offer names no employer.
    """
    if not names_an_employer(offer.company):
        return False
    seen = _load(store)
    entry = seen.setdefault(pair_key(offer.company or "", offer.title or ""), {"months": []})
    month = at[:7]
    if month not in entry["months"]:
        entry["months"] = sorted([*entry["months"], month])
    entry["first"], entry["last"] = entry["months"][0], entry["months"][-1]
    store.write_json(seen, _FILE)
    return True


def recurring_since(store: ProfileStore, offer: Offer) -> str | None:
    """The first month of a recurring pair, or None when it is not recurring."""
    if not names_an_employer(offer.company) or not store.exists(_FILE):
        return None
    entry = _load(store).get(pair_key(offer.company or "", offer.title or ""))
    if entry is None or len(entry["months"]) < RECURRING_MONTHS:
        return None
    return str(entry["first"])
