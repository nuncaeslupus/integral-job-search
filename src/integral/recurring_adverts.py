"""An advert listed in three or more different months is flagged `recurring`.

Sourcing records, per employer and normalised title, the first and last month
the pair was seen and which distinct months it appeared in. The flag is shown
on the ranking card and never hides or demotes an offer. A pair with no
employer cannot be matched, so it is not tracked (sourcing already counts
those per board as `no_employer`).
"""

from __future__ import annotations

import re
import unicodedata
import warnings
from typing import Any

from integral.identity import IdentityError, ProfileStore
from integral.offers import Offer, names_an_employer

#: Distinct months at which a pair counts as recurring.
RECURRING_MONTHS = 3
_FILE = "recurring_adverts.json"


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[\W_]+", " ", text).strip()


def pair_key(company: str, title: str) -> str:
    return f"{_fold(company)}|{_fold(title)}"


def _load(store: ProfileStore, *, set_aside: bool = False) -> dict[str, Any]:
    """The record, or empty when there is none or it is unreadable.

    An unreadable record never aborts a run. When about to write (`set_aside`),
    it is moved to `<file>.corrupt` with one warning, so it is not overwritten.
    """
    if not store.exists(_FILE):
        return {}
    try:
        data = store.read_json(_FILE)
        if isinstance(data, dict):
            return data
    except (IdentityError, OSError, UnicodeDecodeError):
        pass
    if set_aside:
        path = store.path(_FILE)
        path.replace(path.with_name(path.name + ".corrupt"))
        warnings.warn(f"{_FILE} was unreadable; moved aside as .corrupt", stacklevel=3)
    return {}


def record_sighting(store: ProfileStore, offer: Offer, at: str) -> bool:
    """Note that `offer`'s pair was seen in the month of `at` (`YYYY-MM...`).

    Returns False, recording nothing, when the offer names no employer.
    """
    if not names_an_employer(offer.company):
        return False
    seen = _load(store, set_aside=True)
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
