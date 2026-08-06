"""Find one person in a directory snapshot, fast, without touching AD.

Looking someone up is the most frequent thing anyone does in this console, and
until now every keystroke of it opened an LDAPS bind, searched the subtree and
then asked Microsoft Graph — three round trips to type three letters. The
snapshot already holds both directories with every field a search needs, so this
module searches that instead. See `docs/design/QUICK-SEARCH.md`.

Two rules bound what this is allowed to be.

**Finding is not evidence.** A snapshot is a dated observation, so a match here
says "this account existed under this name when the snapshot was taken" and
nothing more. Callers open a result by re-reading it live. Nothing in this
module is a basis for a write, which is why it deliberately does not rank on
`enabled` — that is a fact about an account *now*.

**The ranking is calibrated against the real directory, not a tidy one.** Every
threshold below came from measuring a production snapshot of 12,659 AD accounts
and 7,042 Entra objects, and most of them are the opposite of the obvious
choice. The comments say which measurement forced which rule, because a future
reader looking at `_ID_SUFFIX_MIN` will otherwise assume it is arbitrary and
"simplify" it.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Iterable

from app.ad.user_record import ADUserRecord, is_under_ou, normalize_key

# ---------------------------------------------------------------------------
# folding
# ---------------------------------------------------------------------------


def fold(value: Any) -> str:
    """Case- and accent-insensitive key. `Muñoz` and `munoz` are one person."""
    text = str(value or "").strip()
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()


_LEADING_V = re.compile(r"^v", re.IGNORECASE)


def id_digits(campus_id: str) -> str:
    """The comparable form of a campus ID.

    Two formats are in use: 9,815 accounts in the measured snapshot carry nine
    bare digits and 2,192 carry a `V` and eight. Stripping a leading `V` makes
    them one space, and it is safe to do so — no `V`-form ID shares its digits
    with an existing all-numeric one, so the merge cannot invent a collision.
    IDs that are neither (`VENDOR:`/`SERVICE:` prefixed, or `123456789@XX`)
    return "" here and are matched literally instead.
    """
    stripped = _LEADING_V.sub("", str(campus_id or "").strip(), count=1)
    return stripped if stripped.isdigit() else ""


# ---------------------------------------------------------------------------
# the searchable form of an account
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SearchableAccount:
    """One account, pre-folded once so matching never re-normalises it.

    Measured on the production snapshot: 14,987 searchable accounts fold in
    ~280 ms, after which a typical query is ~3 ms and the worst realistic one (a
    single letter, matching 6,220 accounts) is ~41 ms. Folding per query instead
    would pay that 280 ms on every keystroke.
    """

    source: str  # "ad" or "cloud"
    label: str
    display_name: str
    sam_account_name: str
    user_principal_name: str
    mail: str
    campus_id: str
    distinguished_name: str
    ou: str
    cloud_id: str

    # folded
    haystack: str  # every searchable field joined — the cheap first reject
    given: str
    surname: str
    display: str
    sam: str
    upn: str
    mail_key: str
    digits: str
    id_literal: str

    def as_row(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "display_name": self.display_name,
            "sam_account_name": self.sam_account_name,
            "user_principal_name": self.user_principal_name,
            "mail": self.mail,
            "extension_attribute3": self.campus_id,
            "distinguished_name": self.distinguished_name,
            "ou": self.ou,
            "cloud_id": self.cloud_id,
            "source": self.source,
        }


def _label(display_name: str, given: str, surname: str, sam: str) -> str:
    """What a result row calls this person.

    `display_name` is populated on only 69.9% of accounts in the measured
    snapshot — 3,809 have none, and 3,804 of those do have a given name or a
    surname. Falling straight through to `sam_account_name` would leave a third
    of results reading like login names.
    """
    if display_name.strip():
        return display_name.strip()
    both = " ".join(part for part in (given.strip(), surname.strip()) if part)
    return both or sam.strip()


def _searchable(
    *,
    source: str,
    display_name: str,
    given: str,
    surname: str,
    sam: str,
    upn: str,
    mail: str,
    campus_id: str = "",
    dn: str = "",
    ou: str = "",
    cloud_id: str = "",
) -> SearchableAccount:
    folded = {
        "given": fold(given),
        "surname": fold(surname),
        "display": fold(display_name),
        "sam": fold(sam),
        "upn": fold(upn),
        "mail_key": fold(mail),
    }
    literal_id = fold(campus_id)
    return SearchableAccount(
        source=source,
        label=_label(display_name, given, surname, sam),
        display_name=display_name,
        sam_account_name=sam,
        user_principal_name=upn,
        mail=mail,
        campus_id=campus_id,
        distinguished_name=dn,
        ou=ou,
        cloud_id=cloud_id,
        haystack=" ".join(v for v in (*folded.values(), literal_id) if v),
        digits=id_digits(campus_id),
        id_literal=literal_id,
        **folded,
    )


def account_from_ad(user: ADUserRecord) -> SearchableAccount:
    return _searchable(
        source="ad",
        display_name=user.display_name,
        given=user.given_name,
        surname=user.surname,
        sam=user.sam_account_name,
        upn=user.user_principal_name,
        mail=user.mail,
        campus_id=user.extension_attribute3,
        dn=user.dn,
        ou=user.ou,
    )


def account_from_cloud(cloud: dict[str, Any]) -> SearchableAccount:
    return _searchable(
        source="cloud",
        display_name=str(cloud.get("displayName") or ""),
        given=str(cloud.get("givenName") or ""),
        surname=str(cloud.get("surname") or ""),
        sam=str(cloud.get("onPremisesSamAccountName") or ""),
        upn=str(cloud.get("userPrincipalName") or ""),
        mail=str(cloud.get("mail") or ""),
        cloud_id=str(cloud.get("id") or ""),
    )


def build_index(
    ad_users: Iterable[ADUserRecord], cloud_users: Iterable[dict[str, Any]]
) -> list[SearchableAccount]:
    """Fold every account once.

    Cloud objects that are already in AD are dropped rather than listed twice —
    but the ones that are not are kept, and there are a lot of them: 2,328 of
    7,042 in the measured snapshot exist only in Entra, which is exactly the
    kind of drift someone is hunting when a lookup surprises them.
    """
    accounts = [account_from_ad(user) for user in ad_users]

    seen_dns = {normalize_key(account.distinguished_name) for account in accounts}
    seen_identities = {
        key
        for account in accounts
        for key in (account.upn, account.mail_key)
        if key
    }

    for cloud in cloud_users:
        on_prem_dn = normalize_key(str(cloud.get("onPremisesDistinguishedName") or ""))
        if on_prem_dn and on_prem_dn in seen_dns:
            continue
        candidate = account_from_cloud(cloud)
        if candidate.upn and candidate.upn in seen_identities:
            continue
        if candidate.mail_key and candidate.mail_key in seen_identities:
            continue
        accounts.append(candidate)

    return accounts


# ---------------------------------------------------------------------------
# the query
# ---------------------------------------------------------------------------

#: Below four digits a number is not treated as an ID at all. A three-digit
#: suffix still averages 11 accounts; four averages 1.9.
_ID_SUFFIX_MIN = 4

#: A prefix has to be this long before it means anything. The numeric IDs are
#: year-stamped — 7,728 of them begin `202` — so four leading digits average 205
#: accounts and at worst 2,007, while seven average 6.
_ID_PREFIX_MIN = 7


@dataclass(frozen=True, slots=True)
class Query:
    text: str
    tokens: tuple[str, ...]
    digits: str


def parse_query(raw: str) -> Query:
    text = fold(raw)
    tokens = tuple(part for part in re.split(r"[\s,]+", text) if part)
    candidate = _LEADING_V.sub("", text, count=1)
    return Query(text=text, tokens=tokens, digits=candidate if candidate.isdigit() else "")


# ---------------------------------------------------------------------------
# ranking
# ---------------------------------------------------------------------------

EXACT_ID = 0
EXACT_IDENTITY = 1
ID_SUFFIX = 2
TWO_TOKEN_NAME = 3
NAME_PREFIX = 4
ID_PREFIX = 5
SUBSTRING = 6

TIER_NAMES = {
    EXACT_ID: "campus id",
    EXACT_IDENTITY: "account name",
    ID_SUFFIX: "campus id ending",
    TWO_TOKEN_NAME: "full name",
    NAME_PREFIX: "name",
    ID_PREFIX: "campus id starting",
    SUBSTRING: "contains",
}


def score(account: SearchableAccount, query: Query) -> int | None:
    """Which tier this account matches in, or None. Lower is better."""
    if not query.text:
        return None

    if query.digits:
        if account.digits and account.digits == query.digits:
            return EXACT_ID
    if account.id_literal and account.id_literal == query.text:
        return EXACT_ID

    if query.text in (account.sam, account.upn, account.mail_key) and query.text:
        return EXACT_IDENTITY

    # The ID's informative end. Deliberately checked before any name match: a
    # query that looks like the tail of an ID almost always is one.
    if query.digits and len(query.digits) >= _ID_SUFFIX_MIN:
        if account.digits and account.digits.endswith(query.digits):
            return ID_SUFFIX

    if len(query.tokens) == 2:
        first, second = query.tokens
        if (account.given.startswith(first) and account.surname.startswith(second)) or (
            account.given.startswith(second) and account.surname.startswith(first)
        ):
            return TWO_TOKEN_NAME

    if any(
        field.startswith(query.text)
        for field in (account.surname, account.given, account.display, account.sam)
        if field
    ):
        return NAME_PREFIX

    if query.digits and len(query.digits) >= _ID_PREFIX_MIN:
        if account.digits and account.digits.startswith(query.digits):
            return ID_PREFIX

    # Names and mail only. Never the campus ID: `v001` is a substring of the
    # entire V-prefixed population, 2,193 accounts, so letting substring reach
    # the ID turns the sharpest signal in the ranking into the noisiest.
    if any(
        query.text in field
        for field in (account.surname, account.given, account.display, account.sam, account.mail_key)
        if field
    ):
        return SUBSTRING

    return None


def _plausible(account: SearchableAccount, query: Query) -> bool:
    """One cheap test that rejects almost everything before tiering runs.

    Three shapes of query, three rejects. It has to be token-aware, because
    "Smith, John" is not a substring of anything and dropping it here would
    silently defeat the two-token rule. And digit queries need their own, or
    they fall through to a full scoring pass over every account — measured at
    25 ms against 3 ms for a name.
    """
    if query.digits:
        # Exact, suffix and prefix are all substrings of the ID, so one test
        # covers the three ID tiers; the haystack covers a literal ID and a
        # name that happens to contain digits.
        return (
            (account.digits and query.digits in account.digits)
            or query.text in account.haystack
        )
    if len(query.tokens) > 1:
        return all(token in account.haystack for token in query.tokens)
    return query.text in account.haystack


def _sort_key(scored: tuple[int, SearchableAccount]) -> tuple:
    tier, account = scored
    # AD before cloud-only at the same tier: the on-prem object is the one an
    # operator can act on. Then alphabetical, so the order never wobbles between
    # two identical searches.
    return (tier, 0 if account.source == "ad" else 1, fold(account.label), account.sam)


def search(
    index: Iterable[SearchableAccount],
    raw_query: str,
    *,
    limit: int = 25,
    exclude_ous: Iterable[str] = (),
    include_excluded_ous: bool = False,
) -> tuple[list[SearchableAccount], list[int], int, int]:
    """Rank the index against a query.

    Returns the page of accounts, their tiers, the total that matched, and how
    many matches were held back by the OU exclusions — that last number is what
    lets a caller offer "N more in excluded OUs" instead of silently hiding the
    account someone is looking for.
    """
    query = parse_query(raw_query)
    if not query.text:
        return [], [], 0, 0

    excluded = [ou for ou in exclude_ous if str(ou).strip()]
    hits: list[tuple[int, SearchableAccount]] = []
    withheld = 0

    for account in index:
        # A cheap reject before any tiering runs. It has to be token-aware:
        # "Smith, John" is not a substring of anything, and dropping it here
        # would silently defeat the two-token rule below.
        if not _plausible(account, query):
            continue
        tier = score(account, query)
        if tier is None:
            continue
        if (
            not include_excluded_ous
            and account.source == "ad"
            and excluded
            and any(is_under_ou(account.distinguished_name, ou) for ou in excluded)
        ):
            withheld += 1
            continue
        hits.append((tier, account))

    hits.sort(key=_sort_key)
    page = hits[: max(1, limit)]
    return [account for _, account in page], [tier for tier, _ in page], len(hits), withheld
