"""A second robots.txt reader, written from RFC 9309 rather than from `robots.py`.

The connector ledger admits a fetch only when the repository's own matcher and
an **independent** parser agree, plus a negative control so a `True` is
distinguishable from a matcher that says yes to everything. Until T120 that
second parser was CPython's `urllib.robotparser`, and T116 measured what it is
worth: `Entry.allowance` iterates the rule list and returns on the **first**
`applies_to` hit, so on any file opening with `Allow: /` it answers `True` for
every path in the document. It implements none of §2.2.3's metacharacters
either, matching `Disallow: /a*` as the literal prefix `/a*`.

A reader that cannot refuse cannot disagree, and an agreement with a parser that
cannot disagree carries no information. This module is the replacement: a
longest-match matcher implementing §2.2.1's group selection, §2.2.2's
most-octets precedence and §2.2.3's `*`/`$`, with percent-encoding
canonicalisation derived from §2.2.3's text.

**Two things it deliberately is not.**

* It is not a copy of `integral.robots`. It was written by a session that had
  not read that module, from the RFC's text alone — a second reader derived
  from the same reading as the first is one matcher with two names, and the
  agreement between them is a tautology.
* It is not trusted for having been written here. `connector_policy._classify`
  measures **this** reader on **each file** it is asked about, exactly as it
  measured the stdlib, and a reader believed competent because of who wrote it
  is the assumption T116 removed.

The fixture table in `second_reader_cases.py` is not this session's either:
every `expected` was derived from RFC 9309 by a separate session that was
instructed not to read `src/` and never to settle a verdict by running code,
before this parser existed. `status/evidence/T120.json` counts the cases where
this reader's verdict differs from the one that session read off the RFC.

RFC citations here are marked RECOLLECTED, as everywhere else in this
repository: egress is blocked and `https://www.rfc-editor.org/rfc/rfc9309.txt`
answers 403, so the text is quoted from recollection rather than re-fetched.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from integral.second_reader_cases import (
    ALLOW_VERDICT,
    CASES,
    DISALLOW_VERDICT,
    FAIL_CLOSED_RISK,
    FAIL_OPEN_RISK,
    Case,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EVIDENCE_PATH = _REPO_ROOT / "status" / "evidence" / "T120.json"

#: How this reader names itself in `connectors/robots-adjudications.yaml`.
NAME = "integral.second_reader"

#: §2.2.1's fallback group. A crawler obeys the group matching its own product
#: token and, only when no group names it, this one.
WILDCARD = "*"

ALLOW = "allow"
DISALLOW = "disallow"

#: RFC 3986's unreserved set, quoted by §2.2.3 when it says which octets a
#: percent-escape may be resolved back to. An escape encoding one of these is
#: equivalent to the character itself; an escape encoding anything else is NOT
#: resolvable — `%2F` is not a path separator, and decoding it would make a rule
#: about `/a%2Fb` silently cover `/a/b`.
_UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")

_HEX = "0123456789ABCDEFabcdef"


class SecondReaderError(Exception):
    """The document could not be read — never silently an allow."""


#: RFC 3986's reserved set — gen-delims `:/?#[]@` and sub-delims `!$&\'()*+,;=`.
#: §2.2.2's requirement is stated over this set, not over an example: octets
#: "outside the range of the US-ASCII coded character set, and those in the
#: reserved range defined by RFC3986, MUST be percent-encoded ... prior to
#: comparison". The section's example table then *exercises* two of them —
#: `/foo/bar?baz=https://foo.bar` has "path to match"
#: `/foo/bar?baz=https%3A%2F%2Ffoo.bar`, showing the `:` and the two `/` encoded
#: as data inside the value of `baz` — and that is an illustration of the rule,
#: never its extent.
#:
#: **That sentence was true here and was contradicted three constants below.**
#: The encode pass ran only after the first `?`, so no reserved octet in a PATH
#: was ever encoded, and the only support for the restriction was the same
#: example table — whose two rows happen to exercise their octets inside a query.
#: An argument from the table's extent, in a module that says a table has none.
#: §2.2.2 states its requirement over "the URI and robots.txt **paths**": the
#: path is the one region the sentence names by name, and it was the one region
#: the pass never ran in. `_delimits_here` is where the region is decided now,
#: and it decides it from RFC 3986's productions rather than from the table.
_RESERVED = ":/?#[]@!$&'()*+,;="

#: The two reserved octets §2.2.3 gives a meaning to **inside a pattern**: `*`
#: "designates 0 or more instances of any character" and `$` "designates the end
#: of the match pattern". Encoding them in a rule would delete that rule's own
#: metacharacters, and `Disallow: /s?q=*` would stop matching anything.
#:
#: **The hold-out is a property of patterns, and of nothing else.** A request
#: target is a sequence of octets: there is no pattern in it for `*` to
#: designate 0 or more of, or for `$` to anchor the end of. So §2.2.2's
#: requirement over RFC 3986's reserved range reaches a target's `*` and `$`
#: like every other reserved octet, and `_carries_pattern_semantics` is what
#: says so — see it for the fail-open that reading the hold-out as two-sided
#: produced.
#:
#: **And it is a property of the position, not only of the octet** — see
#: `_carries_pattern_semantics`, which is where the two are told apart. `*`
#: designates "0 or more instances of any character" wherever it stands, so it
#: is held out throughout a pattern. `$` designates "the end of the match
#: pattern", which is a claim about one position, and `_segments` has **already
#: ruled** on the other ones: a `$` that is not final "is an ordinary octet and
#: stays in the literal run around it". An ordinary reserved octet is precisely
#: what §2.2.2 percent-encodes before comparison, so exempting a non-trailing
#: `$` from that pass contradicts a decision this module had already made, and
#: the contradiction is fail-open — see `_carries_pattern_semantics`.
_PATTERN_METACHARACTERS = "*$"

#: Reserved octets percent-encoded when they appear as **data** in a query.
#:
#: This used to be the literal string `":/"` — the two octets the example table
#: happens to exercise — which made the equivalence a description of one row
#: rather than of the rule. Every other reserved octet then escaped it in the
#: fail-open direction: `Disallow: /s?q=a%26b` did not match `/s?q=a&b`, and
#: `%3D` did not match `=`, so a rule an operator wrote in plain sight covered
#: nothing. Deriving the set from `_RESERVED` is what closes that class; adding
#: `&` and `=` to a list would have left `#`, `[`, `]`, `@`, `!`, `'`, `(`, `)`,
#: `+`, `,` and `;` still outside it.
#:
#: The query's opening `?` is not excluded here but positionally, in
#: `canonical`: it is the octet that makes "in the query" decidable at all, so
#: encoding it would leave nothing to be in. A *later* `?` is data and is
#: encoded, on both sides, like any other reserved octet.
#: There is no longer a *set* to subtract the metacharacters from. This constant
#: was `_RESERVED` minus `_PATTERN_METACHARACTERS`, and its last consumer was
#: `_decode_query_data`, which reads a **request target** — where, by this
#: module's own ruling, no octet carries pattern semantics at all. Subtracting
#: them there left `Disallow: /*a$b` unable to reach `/x?q=a%24b`: the rule's
#: `$` is a path octet (no `?` in the pattern, so §2.2.2's query pass never
#: reaches it) while the target's `%24` was excluded from the decode pass and
#: stayed encoded. Fail-open, and the same fault as the pattern-side one, one
#: function along. So the hold-out lives in exactly one place —
#: `_carries_pattern_semantics` — and `_RESERVED` is used whole everywhere else.


def _carries_pattern_semantics(text: str, index: int, *, as_pattern: bool) -> bool:
    r"""Is the octet at `index` a §2.2.3 metacharacter rather than data?

    Only a pattern has metacharacters at all, so a **request target** answers
    `False` everywhere: `_ENCODE_SET` already says why, and this function is
    where the *position* is read for the one octet whose meaning depends on it.

    §2.2.3 gives its two characters different scopes, in its own words:

    * `*` "designates 0 or more instances of any character" — a claim about the
      character, with no position attached. Every `*` in a pattern is a
      metacharacter, so every one is held out.
    * `$` "designates the end of the match pattern" — a claim about **one
      position**. A `$` that is not last designates nothing; there is no end of
      the pattern there for it to be.

    `_segments` had already taken exactly that reading, and took it for the
    fail-closed reason recorded in its docstring: a trailing `$` anchors, and a
    `$` "anywhere else is an ordinary octet and stays in the literal run around
    it". So by this module's own settled ruling a non-trailing `$` is data — and
    §2.2.2 says data in RFC 3986's reserved range "MUST be percent-encoded ...
    prior to comparison". Holding it out of that pass therefore did not resolve
    an open question; it contradicted a closed one.

    The contradiction is **fail-open**, and it is the inverse twin of the case
    the previous round fixed. That round found the hold-out wrongly applied to
    the *target* side (`Disallow: /s?q=a%2Ab` could not reach `/s?q=a*b`); this
    is the hold-out wrongly applied to the *pattern* side, with the encodings
    swapped: `Disallow: /s?q=a$b` could not reach `/s?q=a%24b`, because the
    rule's `$` stayed literal while the target's `%24` stayed encoded. Five
    shapes reproduced it, all ALLOW where §2.2.2 requires DISALLOW, and
    `integral.robots` — the matcher this reader audits — refuses all five.

    **Not an exceptions list.** The previous two rounds were closed by widening
    a literal set (`":/"` to `_RESERVED`) and then by splitting it by side;
    this round is closed by asking §2.2.3 what each character's scope actually
    is. `$` is exempt where §2.2.3 puts it and nowhere else.
    """
    if not as_pattern:
        return False
    char = text[index]
    if char == "*":
        return True
    return char == "$" and index == len(text) - 1


def _delimits_here(char: str, *, in_query: bool) -> bool:
    r"""Is this reserved octet acting as a **delimiter** at this position?

    RFC 3986 §2.2 is what makes this the question. It divides `reserved` into
    gen-delims `:/?#[]@` and sub-delims `!$&\'()*+,;=` and then says what the
    division is *for*: "If data for a URI component would conflict with a
    reserved character's purpose as a delimiter, then the conflicting data must
    be percent-encoded before the URI is formed." So a reserved octet is a
    delimiter only where the grammar gives it a delimiting role; everywhere else
    it is ordinary content that happens to be drawn from the reserved set. That
    is the distinction §2.2.2's pass turns on, and it is a fact about the
    **position**, never about the octet — which is why this is a function and
    not a second exceptions list.

    Read the roles straight off RFC 3986's own productions:

    * **§3.3, the path.** "A path consists of a sequence of path segments
      separated by a slash ('/') character", `segment = *pchar`, and
      `pchar = unreserved / pct-encoded / sub-delims / ":" / "@"`. So inside a
      path the one reserved octet with a delimiting role is `/`. Every sub-delim,
      and `:` and `@` besides, is admitted by `pchar` — it is data **within a
      segment**, exactly as the same octets are data within a query value.
    * **§3.3 again, and §3.4.** "The path is terminated by the first question
      mark ('?') or number sign ('#') character, or by the end of the URI", and
      the query "is terminated by a number sign ('#') character or by the end of
      the URI". So `?` and `#` open the next component. The first `?` is held
      out by `canonical` positionally, before this function is reached; `#` is
      held out here.
    * **§3.4, the query.** `query = *( pchar / "/" / "?" )`. A `/` after the
      query delimiter separates no path segments — the production admits it as
      ordinary content — and §2.2.2's example table encodes exactly that `/`:
      `/foo/bar?baz=https://foo.bar` has "path to match"
      `/foo/bar?baz=https%3A%2F%2Ffoo.bar`. So `/` is structure in a path and
      data in a query, and the hold-out has to be regional for it alone.

    **Why `/` MUST be held out in a path rather than merely may be.** `canonical`
    never resolves `%2F` back to `/` (see `_UNRESERVED`: doing so would let a
    rule about `/a%2Fb` cover `/a/b`). Encoding a literal `/` reaches that same
    merge from the other direction — `/a/b` and `/a%2Fb` would both canonicalise
    to `%2Fa%2Fb` — so the hold-out is what keeps two different paths two
    different strings.

    **`#` is NOT held out, and that is a departure from the obvious reading.**
    It is a gen-delim and it does open the fragment (§3.5), so "hold out the
    three structural delimiters" would list it. But neither production this
    function ranges over can contain one: §3.3 ends the path at "the first
    question mark ('?') or number sign ('#')" and §3.4 ends the query the same
    way, and §3.5's fragment "is not part of the request" — a server never
    receives it. So a `#` cannot appear in the string §2.2.2 compares, and on
    the rule side `_strip_comment` has already removed it as §2.2's comment
    marker before `canonical` is reached. The octet therefore only arrives as
    **ill-formed input**, from a caller passing a fragment to `allows`, and
    §2.2.2's sentence has no exception for it: it is in the reserved range, so
    it is encoded. That is also the fail-closed half of the choice — a rule
    written `Disallow: /a%23b` then refuses a target spelled `/a#b`, where
    holding the octet out would leave the two unequal and allow it. Adding it to
    the hold-out would buy an unreachable branch and a fail-open, so the
    structural set that survives derivation is one octet, not three.

    **The region error this closes.** The encode pass used to be gated on
    `in_query` entire, so no reserved octet in a **path** was ever encoded and
    `Disallow: /a$b` returned ALLOW on `/a%24b` — and the same for `:`, `&`,
    `=`, `+`, `,`, `@` and every other reserved octet. §2.2.2 states its
    requirement over "the URI and robots.txt **paths**": the path is the one
    region the sentence names, and it was the one region the pass never ran in.
    The gate's only support was §2.2.2's example table, whose second row happens
    to exercise the octets it encodes inside a query — and `_RESERVED`'s own
    docstring, three constants above, already calls that table "an illustration
    of the rule, never its extent". The module was contradicting a principle it
    states itself, which is why the fix is to read the grammar for the role
    rather than to widen a set again.
    """
    return char == "/" and not in_query


#: The octets §2.2.2's encoding pass runs over, on **both** sides of the
#: comparison and for **both** kinds of rule.
#:
#: §2.2.2 states its requirement over RFC 3986's whole reserved range, so
#: `_RESERVED` entire is the set; which *occurrences* are held out is decided
#: positionally by `_carries_pattern_semantics`, because `$`'s exemption is
#: positional and `*`'s is not. Keeping the set whole and the hold-out
#: positional is what stops this becoming a third literal exceptions list.
#:
#: **The set is the same for an `Allow` and for a `Disallow`, deliberately.**
#: §2.2.2 states the encoding requirement over "the URI and robots.txt paths",
#: and §2.2.3 defines that path as the value of an `allow` **or** a `disallow`
#: rule — the requirement is stated over rules, never over one kind of rule.
#: Canonicalisation is not a widening that could be pointed in a safe direction:
#: it is the *definition of the comparison* §2.2.2 says happens "prior to" it,
#: so canonicalising per kind would mean running two different comparison
#: functions where the RFC defines one, and an `Allow` an operator wrote in
#: plain sight would silently stop carving out what it says it carves out.
#: `parse` reflects that by having no per-kind branch to begin with — an
#: asymmetry here would have to be *added*. It is `spellings` that is
#: one-directional, and correctly so: the extra spellings there absorb an
#: ambiguity the RFC leaves open, and resolving an open question toward refusing
#: is a different act from performing a step the RFC mandates.
_ENCODE_SET = _RESERVED


def _percent(octet: str) -> str:
    """One character as its UTF-8 percent-encoding, upper-cased."""
    return "".join(f"%{byte:02X}" for byte in octet.encode("utf-8"))


def canonical(text: str, *, query_delimits: bool = True, as_pattern: bool = True) -> str:
    """One spelling for octet sequences §2.2.2 and §2.2.3 call equivalent.

    Comparison is octet against octet, so a rule and a request path have to be
    written the same way before they can be compared at all. §2.2.2's example
    table is the specification of what "the same way" means, and it settles
    four things, each of which this function does:

    * **An escape of an unreserved octet resolves to the octet.** `%7E` and `~`
      are the same path (RFC 3986's unreserved set is what may be resolved).
    * **Every other escape is kept, hex upper-cased.** `%2f` and `%2F` are the
      same path — and neither is `/`. Resolving an encoded slash would let a
      rule about `/a%2Fb` quietly cover `/a/b`, which is a rule matching more
      than it says.
    * **Octets outside US-ASCII are percent-encoded.** The table gives both
      `/foo/bar/☃` and `/foo/bar/%E2%98%83` the same "path to match", so a rule
      written in literal UTF-8 and a request that arrives encoded are one
      string. Encoding both sides rather than decoding both is the direction the
      table shows.
    * **Reserved octets used as data are percent-encoded, in the path as well
      as in the query** — every octet in RFC 3986's reserved set, which is what
      §2.2.2 states the requirement over, and not only the `:` and `/` its
      example table happens to exercise. `?baz=https://foo.bar` becomes
      `?baz=https%3A%2F%2Ffoo.bar`, and by the same rule `?q=a&b` becomes
      `?q=a%26b`, so a rule written `/s?q=a%26b` matches `/s?q=a&b`. §2.2.2
      states the requirement over "the URI and robots.txt **paths**", so it
      reaches a path octet first of all: `/a$b` becomes `/a%24b` and refuses the
      request `/a%24b`, which — until the fourth review round of this reader's
      own pull request — it did not, because the pass was gated on being past
      the first `?`. What is held out is decided by RFC 3986's grammar in
      `_delimits_here`, and it comes to exactly one octet: a `/` **before** the
      query, which §3.3 makes the segment separator. A `/` after it separates
      nothing (§3.4 admits it as ordinary content) and is encoded, which is what
      the example table's second row shows. The first `?` is held out on both
      sides, positionally; the
      §2.2.3 metacharacters are held out **when canonicalising a pattern and
      only then** (`as_pattern`, the default), because §2.2.3 gives them a
      meaning in a rule and gives them none in a request target. Which
      occurrences those are is `_carries_pattern_semantics`' decision and is
      positional for `$`: every `*`, but only a **trailing** `$`, since that is
      the one position §2.2.3's "the end of the match pattern" describes and the
      one `_segments` anchors on. Holding them out of a target is a fail-open,
      and holding a non-trailing `$` out of a pattern is its inverse twin —
      both are recorded there.

      This produces a canonical string that is not, octet for octet, the
      example table's printed "path to match" column — `?baz=` there keeps its
      `=`. It does not need to be. What §2.2.2 requires is that two spellings
      of one URI compare equal, and the transform runs over the rule and the
      target alike, so encoding a delimiter on both sides leaves every verdict
      the table states unchanged while merging the spellings it does not
      mention. Encoding one side only is what breaks, and that is the mistake
      the paragraph below is about.

    A `%` that begins no valid escape is a literal `%` octet, and RFC 3986 §2.1
    spells that octet `%25` — a `%` not followed by two hex digits is not an
    escape, and RFC 9309 §2.2.2 has the rule and the target compared as octets
    after percent-encoding. It is therefore encoded here, as `integral.robots`
    does, and never kept raw: kept raw it matched the `%` that heads a real
    escape in the other string, so `Disallow: /*%` refused `/x?éx` (#669).
    A decoder that raised on `/sale/100%discount` would have to answer somehow,
    and the answer such an error path reaches for is "allow" — fail-open on a
    rule the operator wrote in plain sight; encoding keeps it a literal match.

    The transform is applied to rules and to request targets alike. Applying it
    to one side only is how an encoded and a literal spelling of the same path
    come to disagree, and the disagreement is always the fail-open way round:
    the rule stops matching.
    """
    out: list[str] = []
    index = 0
    length = len(text)
    in_query = False
    while index < length:
        char = text[index]
        if char == "%":
            escape = text[index + 1 : index + 3]
            if len(escape) == 2 and escape[0] in _HEX and escape[1] in _HEX:
                octet = chr(int(escape, 16))
                out.append(octet if octet in _UNRESERVED else "%" + escape.upper())
                index += 3
                continue
            out.append("%25")
            index += 1
            continue
        if char == "?" and query_delimits and not in_query:
            # The first `?` is the query delimiter, and it is the only octet
            # this function reads positionally: without one literal `?` there
            # is no query for anything to be "in". A LATER `?` is data, and
            # falls through to the reserved-octet branch below like any other.
            in_query = True
            out.append(char)
        elif ord(char) > 127 or (
            char in _ENCODE_SET
            and not _delimits_here(char, in_query=in_query)
            and not _carries_pattern_semantics(text, index, as_pattern=as_pattern)
        ):
            out.append(_percent(char))
        else:
            out.append(char)
        index += 1
    return "".join(out)


def _widest_octets(pattern: str) -> int:
    """A `Disallow`'s weight: its LONGEST canonical spelling (D-30, reading (P)).

    A run behind a `*` may meet a path or a query (§2.2.3), where RFC 3986 §3.3
    keeps `/` literal and §3.4 makes it `%2F`; the pattern does not say which.
    `spellings` already widens a Disallow's COVERAGE toward refusing, and the
    weight resolves the same ambiguity the same way: one request-independent
    length per rule, the larger of the two. An Allow keeps its as-written length.
    Weighing the short spelling of a Disallow that matched only through its
    query spelling let a shorter-looking Allow outrank it (second reader on
    #666, F1).

    `pattern` is already canonical (`parse` canonicalises it). Each run is
    re-read with a trailing `*` held after it so a final `$` is not taken for an
    anchor, then that sentinel is subtracted.
    """
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    runs = body.split("*")
    total = len(runs) - 1 + int(anchored)
    in_query = False
    for index, run in enumerate(runs):
        path_len = len(canonical(run + "*", query_delimits=not in_query)) - 1
        if in_query:
            total += len(canonical("?" + run + "*")) - 2
        elif index == 0:
            total += path_len
        else:
            total += max(path_len, len(canonical("?" + run + "*")) - 2)
        in_query = in_query or "?" in run
    return total


@dataclass(frozen=True)
class Rule:
    """One `Allow:` or `Disallow:` line, with the pattern it matches."""

    kind: str
    pattern: str

    @property
    def octets(self) -> int:
        """§2.2.2's specificity: 'the match that has the most octets'.

        Measured on the canonicalised pattern as written. `*` and `$` are one
        octet each and are counted, which is the reading this module takes and
        records: the alternative — measuring the span of the path the pattern
        consumed — makes specificity depend on the request rather than on the
        rule, so two paths could order the same two rules differently.

        **The count runs over the canonicalised pattern, so widening the encode
        pass to the path changed it**, and that consequence is stated rather
        than discovered later. §2.2.2 orders the encoding "prior to comparison",
        and specificity ranks matches — which are comparisons — so the octets
        counted are the canonical ones. A reserved data octet in a path now
        contributes three octets where it contributed one, exactly as the same
        octet in a query always has. Two rules whose paths carry different
        numbers of such octets can therefore swap places, in **either**
        direction: a `Disallow` can overtake an `Allow` and refuse a path that
        was allowed, and an `Allow` can overtake a `Disallow` and allow one that
        was refused. `precedence_shifts_when_a_path_octet_is_encoded` pins the
        second, because it is the fail-open one.

        This is the fix removing an inconsistency rather than introducing one.
        Before it, the same octet counted three in a query and one in a path —
        a region-dependent specificity nobody derived, and a side effect of the
        region error rather than a reading of §2.2.2. Measured over the 97 rule
        patterns this module's committed table carries, six change length and no
        case's verdict moves; the three contested specificity rows are untouched
        because their patterns contain only `/` (held out) and a trailing `$`
        (§2.2.3's anchor, consumed rather than compared), so
        `dollar_specificity_readings_diverge` still weighs 5 octets against 4.

        **D-30:** an `Allow` weighs this as-written length; a `Disallow` weighs
        its LONGEST region spelling (`_widest_octets`) — still one length per
        rule, never request-dependent, and never short of a spelling it matched
        through. `integral.robots` takes the same weight.
        """
        if self.kind == ALLOW:
            return len(self.pattern)
        return _widest_octets(self.pattern)


@dataclass(frozen=True)
class Group:
    """One §2.2 group: the product tokens it names, and the rules it carries."""

    agents: tuple[str, ...]
    rules: tuple[Rule, ...]


def _strip_comment(line: str) -> str:
    """`#` begins a comment §2.2 says runs to end of line."""
    return line.split("#", 1)[0]


def parse(text: str) -> tuple[Group, ...]:
    """Read a robots.txt into §2.2's groups.

    A group opens on a `user-agent` line and stays open across every following
    `user-agent` line, so consecutive tokens name one group. The first rule line
    closes the token list; the next `user-agent` line after a rule starts a NEW
    group. Rule lines appearing before any `user-agent` line belong to no group
    and are dropped — there is no group for them to be obeyed under, and
    attaching them to the first group that happens to follow would apply another
    crawler's restrictions to us, or ours to it.

    Unknown fields (`sitemap`, `crawl-delay`, anything else) are ignored rather
    than rejected: §2.2 requires a parser to tolerate them, and refusing the
    file over one would turn an unreadable directive into a permissive result.
    """
    # A UTF-8 BOM on the first line makes `\ufeffuser-agent` not the
    # `user-agent` field, so no group opens, every rule is dropped and every
    # path is allowed — a whole robots.txt disabled by three invisible octets,
    # in the fail-open direction. Stripped rather than tolerated: a file this
    # reader cannot open must not read as a file that permits everything.
    text = text.lstrip("\ufeff")

    groups: list[Group] = []
    agents: list[str] = []
    rules: list[Rule] = []
    seen_rule = False

    def close() -> None:
        if agents:
            groups.append(Group(agents=tuple(agents), rules=tuple(rules)))

    for raw in text.splitlines():
        line = _strip_comment(raw).strip()
        if not line or ":" not in line:
            continue
        field, _, value = line.partition(":")
        field = field.strip().lower()
        value = value.strip()
        if field == "user-agent":
            if seen_rule:
                close()
                agents = []
                rules = []
                seen_rule = False
            # A `User-agent:` line with no value names no product token, and the
            # rules under it would otherwise fall through to the "no group above
            # me" branch below and be dropped — silently, and fail-open, because
            # what gets dropped is usually a `Disallow`. The line is malformed
            # under §2.2's ABNF so any handling is defensible; this module takes
            # the fail-closed one and reads it as the wildcard group, exactly as
            # it strips a BOM rather than letting three invisible octets disable
            # a whole file. A rule the operator wrote is obeyed by somebody.
            agents.append(value.lower() if value else WILDCARD)
            continue
        if field in (ALLOW, DISALLOW):
            if not agents:
                # A rule with no group above it. Dropped, per the docstring.
                continue
            seen_rule = True
            rules.append(Rule(kind=field, pattern=canonical(value)))
            continue
        # Any other field: ignored, and it does not close the token list.
    close()
    return tuple(groups)


def _tokens(agent: str) -> tuple[str, ...]:
    """The product tokens one crawler answers to.

    §2.2.1 (RECOLLECTED) matches a crawler to a group by product token,
    case-insensitively. Our user agent is `integral-job-search/0.1`; the
    `User-agent:` line carries a product token without a version, so both the
    full string and the part before the `/` are offered.

    Matching is case-folded **equality** and nothing else — no prefix rule and
    no most-specific-token rule (T102 settled that, and it must not come back).
    A prefix rule would let a group named `integral` bind a crawler called
    `integral-job-search`, which is a restriction read out of a name that was
    never written.
    """
    folded = agent.strip().lower()
    head = folded.split("/", 1)[0].strip()
    return (folded, head) if head and head != folded else (folded,)


def select(groups: tuple[Group, ...], agent: str) -> tuple[Rule, ...]:
    """§2.2.1's group selection, returning the rules the crawler must obey.

    Every group naming this crawler's token is combined — a token written twice
    in one file is one group's worth of rules, and obeying only the first would
    drop restrictions the file plainly states. The `*` group is the fallback and
    is used only when **no** group names the crawler: a file that writes rules
    for us has said what it wants from us, and reading the wildcard group as
    well would apply rules it excluded us from.
    """
    wanted = set(_tokens(agent))
    named = [rule for group in groups if wanted & set(group.agents) for rule in group.rules]
    if named:
        return tuple(named)
    # A group naming us with NO rules is still a match: it says "nothing is
    # restricted for you", which is not the same as never having been named.
    if any(wanted & set(group.agents) for group in groups):
        return ()
    return tuple(rule for group in groups if WILDCARD in group.agents for rule in group.rules)


def _segments(pattern: str) -> tuple[tuple[str, ...], bool]:
    r"""§2.2.3's pattern, split into the literal runs `*` separates.

    Returns the runs and whether the pattern is end-anchored. `$` 'designates
    the end of the match pattern', so a **trailing** `$` anchors; a `$` anywhere
    else is an ordinary octet and stays in the literal run around it.

    §2.2.3's sentence describes a character at the end of a pattern and says
    nothing about one in the middle, so two readings survive it: that `$` is
    special only in final position, or that it always anchors. The second makes
    `Disallow: /a$b` describe a path that ends and then continues — which no
    path does — so the rule would match nothing and `/a$b` would be **allowed**,
    in a file that plainly disallows it. The first is the reading under which
    the operator gets what they wrote, and it is the fail-closed one of the two;
    that decides it. (This module took the anchoring reading first, and the
    independent case table caught it: `dollar_in_middle_of_pattern`, marked LOW
    confidence and fail-open.)
    """
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    return tuple(body.split("*")), anchored


def matches(pattern: str, target: str) -> bool:
    r"""Does one rule pattern cover this request target?

    §2.2.3 gives `*` 'any sequence of characters', **including the empty
    sequence** — so `/a*b` covers `/ab`, and a matcher reading `*` as 'one or
    more' silently drops the rule, which is usually a `Disallow`. The match is
    anchored at the start of the target and is otherwise a prefix match, which
    is what makes `Disallow: /admin` cover `/admin/users`.

    An **empty** pattern matches nothing. §2.2.2's `Disallow:` with no value is
    the documented way to restrict nothing at all, and reading it as the
    zero-length prefix every path starts with would invert the one line meaning
    'everything is open' into a rule covering every path in the file.

    **Why this is not a regular expression.** The obvious implementation
    compiles `*` to `.*` and calls `re.match`, and it is correct — it passes
    every case in the table. It is also a denial of service: `re` backtracks, so
    a pattern with a run of wildcards costs exponential time in the number of
    them. Measured on this module's own regex version, `Disallow: /a*a*a*…z`
    with fourteen wildcards against a sixty-character path did not finish in
    **two minutes**. robots.txt is a document fetched from a third party, so
    that is a stranger deciding how long our permission check takes, and a
    permission check that never returns is one that never says no.

    So the pattern is matched by consuming its literal runs left to right:
    the first must sit at the start, each middle run is found at the earliest
    position at or after the last one ended, and the final run is pinned to the
    end when the pattern is anchored and found anywhere otherwise. Taking each
    run as early as possible always leaves the most target for the runs after
    it, so nothing is given back and nothing is retried — the cost is linear in
    the target for each run, with no backtracking to exploit.
    """
    if not pattern:
        return False
    segments, anchored = _segments(pattern)
    first, *rest = segments
    if not target.startswith(first):
        return False
    index = len(first)
    if not rest:
        # No wildcard at all: a plain prefix, or an exact path when anchored.
        return index == len(target) if anchored else True

    last = rest[-1]
    for segment in rest[:-1]:
        if not segment:
            # Two adjacent `*`, which together still mean 'any sequence'.
            continue
        found = target.find(segment, index)
        if found < 0:
            return False
        index = found + len(segment)

    if not last:
        # The pattern ends in `*`, so whatever remains of the target matches —
        # including nothing, since `*` covers the empty sequence.
        return True
    if anchored:
        return len(target) - len(last) >= index and target.endswith(last)
    return target.find(last, index) >= 0


def _decode_query_data(text: str) -> str:
    """The query's reserved-as-data escapes resolved back to their octets.

    The mirror of the encoding pass. A request may arrive with `://` written
    out or with `%3A%2F%2F` in its place — §2.2.2's example table says those are
    one URI — and a rule reaching the query through a wildcard carries whichever
    of the two its author typed. Encoding the target is not enough on its own:
    it maps `://` onto the encoded form, but leaves an already-encoded request
    unmatched by a rule written literally, which is the same fail-open one step
    along. So the decoded form is offered as well.

    Only octets after the first `?` are touched, and every reserved octet is:
    this reads a **target**, which has no `*` to designate 0 or more of and no
    `$` to end a pattern, so nothing is held out. A `%2F` in a **path** stays
    encoded in every spelling: resolving it would
    make a rule about `/a%2Fb` cover `/a/b`, which is the fail-open the case
    table's `pct_encoded_slash_is_not_a_separator` exists to refuse.
    """
    head, delimiter, query = text.partition("?")
    if not delimiter:
        return text
    for octet in _RESERVED:
        query = query.replace(_percent(octet), octet)
    return head + delimiter + query


def spellings(target: str) -> tuple[str, ...]:
    """Every canonical spelling a rule may legitimately be written against.

    §2.2.2's example table encodes reserved octets that appear as **data**
    inside a query value, and leaves the query's own delimiters alone. Deciding
    which octets are "in the query" needs a literal `?`, and a rule does not
    always have one: `Disallow: /*http://` reaches the query through a wildcard,
    so its `:` and `//` are canonicalised as path octets and stay literal, while
    the target's are encoded. The two then cannot match, and the rule silently
    covers nothing.

    That asymmetry is **fail-open** and it is decided by how the operator
    happened to spell a rule rather than by what they asked for:
    `Disallow: /*http://` and `Disallow: /*?*http://` are the same intent, and
    only the second one worked. So the target is offered in every spelling its
    query admits — encoded, as written, and decoded.

    **The extra spellings are offered to `Disallow` rules only**, and that
    restriction is the whole of the safety argument rather than a detail of it.
    An earlier version of this function let every rule match every spelling,
    with the justification that "comparing against more spellings can only make
    more rules apply — it never makes a `Disallow` stop matching". That was
    false, and the pre-PR review produced the witness:

        User-agent: *
        Disallow: /jobs
        Allow: /*/apply

    against `/jobs?next=%2Fapply`. The canonical path to match is
    `/jobs?next=%2Fapply`, which `Allow: /*/apply` does not match, so §2.2.2
    leaves `Disallow: /jobs` as the only matching rule and refuses. Under the
    decoded spelling the allow matches, and being eight octets to the disallow's
    five it wins — ALLOW, on a path the file refuses. Making an `Allow` apply is
    exactly how a `Disallow` stops deciding.

    So the ambiguity these spellings exist to absorb is resolved one way only:
    toward refusing. A rule whose reach into the query is uncertain can gain
    coverage when it is a `Disallow` and never when it is an `Allow`.

    **The third spelling is the target read the way the pattern was read.** A
    rule whose wildcard crosses the `?` carries no literal one, so `canonical`
    cannot tell which of ITS octets are query data and reads the whole pattern
    as a path — which is the only region it can see. The target does carry a
    `?`, so it is read in two regions. The two readings then disagree about
    exactly one octet, `/`: structure in a path (§3.3), data in a query (§3.4).
    That single disagreement is enough to make `Disallow: /*http://` — canonical
    `/*http%3A//` — miss `/out?url=http://evil.com`, whose canonical form carries
    `%2F%2F`. So the target is also offered under the pattern's own reading,
    `query_delimits=False`, with its query escapes resolved first so a request
    that arrived encoded and one that arrived literal reduce to one string. It
    is not a guess keyed on a shape: it is the same function, over the same
    string, told where the query begins — and it is offered to `Disallow` rules
    only, under the one-directional rule below.

    The second spelling is the target read **as a target**: `canonical` holds
    `*` and `$` out of the encode pass when it is canonicalising a pattern,
    because §2.2.3 gives them a meaning there, and a request target has no
    pattern semantics for them to carry. Running the pattern's hold-out over the
    target as well left `Disallow: /s?q=a%2Ab` unable to reach `/s?q=a*b` — the
    rule's `%2A` encoded, the target's `*` literal — and the `%24`/`$` twin the
    same, both ALLOW where §2.2.2 requires DISALLOW, and both refused correctly
    by `integral.robots`. It is offered to `Disallow` rules under the same
    one-directional rule as the others: it can make a refusal reach, never an
    allow.

    Found by the independent pre-PR review, not by the case table: no case in
    the table has a wildcard spanning the `?`, so the gate was green over it.
    The `*`/`$` pair was found by the second round of the same review, in the
    exemption the first round introduced.
    """
    as_target = canonical(target, as_pattern=False)
    found: list[str] = []
    candidates = (
        canonical(target),
        as_target,
        canonical(_decode_query_data(as_target), query_delimits=False, as_pattern=False),
    )
    for spelling in candidates:
        if spelling not in found:
            found.append(spelling)
    return tuple(found)


def require_request_target(target: str) -> None:
    """Refuse, by raising, any `target` that is not an origin-form request target.

    `allows` takes the **request target** RFC 9309 §2.2.2 compares rules against:
    a path with an optional query, which RFC 3986 §3.3 / RFC 9112 §3.2.1 write as
    beginning with a single `/`. Its sibling `integral.robots.Robots().allows`
    takes a full URL, with nothing in either signature to tell them apart, and a
    full URL handed here matches no rule, so it fell through to §2.2.2's
    permissive "no match is an allow" -- `True` for everything, negative
    controls included. That is a fail-open reached by a call that looks right.

    So the wrong shape is refused rather than guessed at. Anything not opening
    with `/` is refused (`https://h/p`, `h/p`, `*`, the empty string), and so is
    a value opening `//`. That last refusal is a **deliberate choice, not an RFC
    requirement**: `//admin` is a legal request target (RFC 9110 §4.1, path-abempty),
    but it is indistinguishable here from the network-path reference
    `//host/path` (RFC 3986 §4.2), and guessing wrong fails open. Refusing is
    fail-closed: callers see an error, never an allow.
    """
    if not isinstance(target, str):
        raise SecondReaderError(f"target must be text, not {type(target).__name__}")
    if not target.startswith("/") or target.startswith("//"):
        raise SecondReaderError(
            f"target {target!r} is not a request target (a path opening with a single "
            "'/', plus any query): pass the path, not a URL"
        )


def allows(text: str, agent: str, target: str) -> bool:
    """RFC 9309's verdict for `target`, for `agent`, over the document in hand.

    §2.2.2 (RECOLLECTED): 'The most specific match found MUST be used. The most
    specific match is the match that has the most octets. If an allow rule and a
    disallow rule are equivalent, then the allow rule SHOULD be used.' And a
    path no rule matches is allowed — the protocol is an exclusion protocol, so
    silence is permission.

    The target is compared as given, path **and** query: a rule may name a query
    string (`Disallow: /*?session=`), and matching only up to the `?` would
    admit exactly the endpoints such a rule exists to exclude. Paths are
    compared case-sensitively — only product tokens are not.

    A `target` that is not a request target raises `SecondReaderError`; see
    `require_request_target`.
    """
    if not isinstance(text, str):  # pragma: no cover - defensive
        raise SecondReaderError(f"robots.txt must be text, not {type(text).__name__}")
    require_request_target(target)
    rules = select(parse(text), agent)
    wanted = spellings(target)
    # An `Allow` is matched against the canonical spelling alone; a `Disallow`
    # against every spelling the query admits. See `spellings` for why the
    # widening is one-directional — it was not, and that was a fail-open.
    canonical_only = wanted[:1]
    best: Rule | None = None
    for rule in rules:
        offered = wanted if rule.kind == DISALLOW else canonical_only
        if not any(matches(rule.pattern, spelling) for spelling in offered):
            continue
        if best is None or rule.octets > best.octets:
            best = rule
        elif rule.octets == best.octets and rule.kind == ALLOW:
            # The equal-length tie §2.2.2 gives to the allow. Written as a
            # replacement rather than a `continue` so the tie is decided by the
            # rule's kind and never by which one the file happened to list
            # first — file order is exactly what the stdlib reader mistook for
            # precedence.
            best = rule
    if best is None:
        return True
    return best.kind == ALLOW


# ---------------------------------------------------------------------------
# T120's gate: `second_reader_verdicts_misread`.
# ---------------------------------------------------------------------------

#: The floor the case table is committed against. A count of the day would make
#: every added case an evidence drift (T100); a floor says what the scan
#: guaranteed without moving. Its job is to stop a clean zero resting on an
#: empty table — a reader that reads nothing misreads nothing.
#:
#: **It said "deliberately under what the table carries" and had drifted to 18
#: rows under it.** 49 was the table's size when this was written; the table is
#: 67 now and the floor never moved, so a table shrinking by more than a quarter
#: would have kept scoring `measured`. Slack under a floor is not caution, it is
#: the shrunken-table hole this constant exists to close, held open by the
#: constant itself. Raised to what `CASES` carries, and raised again whenever it
#: grows — the same rule `robots.FIXTURES_AT_LEAST` follows.
#: arsenal-floor-margin: FIXTURES_AT_LEAST value=67
FIXTURES_AT_LEAST = 67

#: Of those, how many must be cases a weak matcher would wrongly ALLOW. A table
#: made only of paths a broken reader would wrongly refuse would score a clean
#: zero while saying nothing about the direction that matters: a fail-closed
#: bug costs one skipped fetch, a fail-open bug means the check said yes to
#: something it exists to refuse. Raised from 34 to what the table carries, for
#: the reason given above: a floor 30 rows under its own population cannot catch
#: the table losing them.
#: arsenal-floor-margin: FAIL_OPEN_CASES_AT_LEAST value=64
FAIL_OPEN_CASES_AT_LEAST = 64

#: And how many paths this reader must refuse where `urllib.robotparser` does
#: not. A "longest-match" reader that happens to agree with the stdlib on every
#: committed case has demonstrated nothing at all — the stdlib's inability to
#: refuse is the whole reason this module exists, so the table has to contain
#: the disagreement rather than assert it in prose.
#:
#: **This one keeps its slack, and the reason is not the reason the other two
#: had.** It measures 23, and the two floors above were raised to their
#: populations in the same pass. This is not, because it is the only floor here
#: whose value depends on a THIRD PARTY: `urllib.robotparser` decides how many
#: of these paths it allows, and a Python release that made the stdlib refuse
#: four more of them would turn this gate red over a change in the direction
#: this module wants. A floor pinned to another project's behaviour reports that
#: project's version, not this table's health.
#: arsenal-floor-margin: STDLIB_DISAGREEMENTS_AT_LEAST value=8
STDLIB_DISAGREEMENTS_AT_LEAST = 8

#: The floor on cases derived here rather than by the independent session. It is
#: a floor for T100's reason, and it was small on purpose: this tuple exists to
#: cover branches the spec table does not reach, and if it ever grows large the
#: honest reading is that the independent table needs extending, not this one.
#:
#: It stayed at 6 while the tuple reached 18, which is a floor that could not
#: catch a table shrinking by two thirds. Raised to what the table carries when
#: `REPO_MATCHER_REGRESSION_DISAGREEMENTS` started pinning rows in it, because a
#: pin over a table that may silently shrink is the shape
#: `test_the_nine_cases_t151_closed_are_still_refused_by_the_repo_matcher` was
#: written to refuse.
#: arsenal-floor-margin: REGRESSION_CASES_AT_LEAST value=18
REGRESSION_CASES_AT_LEAST = 18


#: Cases where `integral.robots` — the repository's PRIMARY matcher, the one
#: CLAUDE.md tells every session to adjudicate a board with — answers something
#: other than what RFC 9309 requires, as measured by this table.
#:
#: There are three, and all three are **fail-open**, and all three are one bug.
#: On `Disallow: /foo/bar?baz=https%3A%2F%2Ffoo.bar` against the request
#: `/foo/bar?baz=https://foo.bar`, §2.2.2's own example table (row two) gives
#: the "path to match" as the percent-encoded form and therefore requires
#: DISALLOW. `robots.allows_text` returns True: its `_CHUNK_SAFE` allowlist
#: leaves `:` and `/` unencoded everywhere, including as data inside a query
#: value, so the rule and the request never compare equal. `_CHUNK_SAFE` also
#: carries `&` and `=`, so cases 50 and 51 fail there for the same reason and
#: by the same mechanism.
#:
#: **That defect is pre-existing and fixing it is not this task's job** — T120
#: replaces the SECOND reader. What would not be acceptable is shipping the
#: artefact that proves it and recording the proof nowhere, which is what this
#: constant and the measurement below exist to prevent: the disagreements the
#: independent table bought are the most valuable thing in it, and they were
#: invisible until the pre-PR review ran the table against both readers.
#:
#: It is pinned rather than merely counted, so a NEW disagreement appearing is a
#: test failure naming it rather than a number quietly going up. It went from
#: one to three on the review of this reader's own pull request, which is the
#: pin doing its job: the two cases the review added are the general rule that
#: the first case was one instance of, and the follow-up is scoped to the rule
#: rather than to the instance. Fixing `robots.py` is that follow-up (T151);
#: when it lands this tuple empties and the evidence drifts, which is the change
#: being visible rather than a nuisance.
#:
#: **It went from three to nine on the FOURTH round, and where that came from
#: matters more than the number.** It is not a consequence of the region fix
#: that round made: with that fix applied and the table still at its 59 rows,
#: this set was measured and was still exactly the three above. The six new
#: entries are the six new spec-derived cases (61-66), and they are the SAME
#: defect the three already named — `_CHUNK_SAFE` is an allowlist of octets
#: `robots.py` never percent-encodes, and it carries `: & = + , @ ! ; ' ( )`.
#: The three original entries caught it where those octets sit in a query; the
#: six new ones catch it where they sit in a path, which is the region the
#: reader itself was blind to until this round. One allowlist, two regions, nine
#: rows.
#:
#: So the growth is the pin working exactly as the paragraph above describes,
#: for the second time, and T151's scope is unchanged: it is already "encode
#: every reserved octet §2.2.2 requires", not "encode the three the table
#: happened to print". Nothing here was widened to accommodate the number, and
#: the number was not held down by choosing cases `robots.py` happens to pass —
#: `$` is the one reserved octet absent from `_CHUNK_SAFE`, so a table built
#: only from `$` would have kept this tuple at three while proving less.
#:
#: **T151 landed and this tuple is now empty.** `_CHUNK_SAFE` is gone: `robots.py`
#: derives its held-out octets from RFC 3986 §2.2's `reserved` production, per
#: region, so every reserved octet used as data encodes in a path and in a query
#: alike and all nine rows above now agree with the RFC. Emptying it is not
#: retiring the check — `test_the_same_table_is_run_against_the_repo_matcher_and_
#: the_gap_is_pinned` asserts both directions, so a fresh fail-open in
#: `integral.robots` fails that test by name against this empty tuple exactly as
#: a tenth entry would have failed it against the nine.
REPO_MATCHER_DISAGREEMENTS: tuple[str, ...] = ()

#: The nine cases T151 closed, kept by name so emptying the tuple above cannot be
#: achieved by deleting the cases that populated it. The pin test re-runs each
#: through `integral.robots` and requires the RFC's own verdict, which is DISALLOW
#: for every one of them: they were fail-OPEN, in the matcher that decides real
#: fetches, and a regression that reopened any of them would otherwise only show
#: up as the empty tuple staying empty.
REPO_MATCHER_CASES_CLOSED_BY_T151 = (
    "reserved_octets_stay_encoded_in_query",
    "ampersand_as_query_data_is_encoded",
    "equals_as_query_data_is_encoded",
    "colon_as_path_data_is_encoded",
    "ampersand_as_path_data_is_encoded",
    "equals_as_path_data_is_encoded",
    "comma_as_path_data_is_encoded",
    "at_sign_as_path_data_is_encoded",
    "plus_as_path_data_is_encoded",
)

#: The same comparison over the IMPLEMENTER-derived table — and the reason this
#: constant exists is that the one above never reached it.
#:
#: `repo_matcher_verdicts_against_the_rfc` is computed over `CASES` alone, which
#: is deliberate and is the whole of its authority: those verdicts were written
#: down by a session that had never seen either matcher, so a zero there is a
#: statement about an independent reading. But `REGRESSION_CASES` is a table of
#: real verdicts too, and nothing ran `integral.robots` against it — so that
#: metric read a truthful 0 while the primary matcher disagreed with **seven**
#: rows of the other table, six of them fail-open. An honest number over a
#: population it does not reach is the defect this module was built to catch,
#: met one table over.
#:
#: Pinned by id and by direction, so a new disagreement is a named failure and a
#: disappearing one has to be noticed rather than absorbed. Measured on
#: `origin/main` at 6b58be5 the set held seven ids; T151's diff closed three of
#: them (`the_same_rule_against_an_already_encoded_request`,
#: `a_later_question_mark_is_query_data`,
#: `precedence_shifts_when_a_path_octet_is_encoded`) and OPENED two, which is
#: the fact this pin exists to make visible rather than to hide: emitting a
#: region-ambiguous run in both spellings for allows as well as disallows is
#: reading (c), and these two rows are (P). **D-30 then settled (P) in
#: `integral.robots`, and these three rows left the tuple below.** See
#: `wildcard_region_spelling_readings_diverge` for both readings by name.
#:
#: `a_byte_order_mark_does_not_disable_the_file` left with #1099.
#:
#: Not this task's gate, and not folded into one. `repo_matcher_verdicts_against_
#: the_rfc == 0` is T151's committed contract over the independent table and it
#: still holds; this is the second number, reported beside it, because a metric
#: with an unmeasured population and a metric that is wrong are different
#: failures and the fix for the first is to measure, not to relabel.
REPO_MATCHER_REGRESSION_DISAGREEMENTS: tuple[str, ...] = (
    "rules_under_an_empty_user_agent_line_are_not_dropped",
    "a_fragment_marker_is_data_not_a_delimiter",
    "a_mixed_spelling_rule_matches_no_offered_spelling",
)

#: The three rows that left `REPO_MATCHER_REGRESSION_DISAGREEMENTS` when D-30
#: settled reading (P) in `integral.robots`, kept by name for the reason
#: `REPO_MATCHER_CASES_CLOSED_BY_T151` is: emptying a pin must not be achievable
#: by deleting the rows that filled it. The pin test re-runs each through
#: `integral.robots` and requires this table's own verdict, two of them being
#: fail-open before D-30 (the repo matcher permitted what the table refuses).
REPO_MATCHER_CASES_CLOSED_BY_D30 = (
    "a_wildcard_allow_does_not_outrank_a_matching_disallow",
    "a_wildcard_allow_reaching_an_encoded_query_does_not_rescue_a_refusal",
    "wildcard_region_spelling_readings_diverge",
)

#: Cases the deriving session marked LOW confidence: RFC 9309's text admits more
#: than one reading and the document says which it took and why. They gate like
#: any other case, and that is a decision rather than an oversight — each is the
#: **fail-closed** reading of its ambiguity, so a reader failing one is refusing
#: less than this repository intends to refuse. Recorded by name so that a future
#: session whose correct reader fails exactly these knows immediately it has met
#: a reading disagreement to settle in writing, not a defect to fix blind.
#:
#: The two readings this module committed to, both recorded here because nothing
#: else in the repository states them:
#:
#: * **Specificity is counted on the pattern as written** (`*` and `$` included),
#:   not on the span of the request a wildcard consumed. Otherwise a rule's
#:   precedence depends on the request, and two paths could order the same two
#:   rules differently.
#: * **`$` anchors only in final position.** A mid-pattern `$` is an ordinary
#:   octet, so `Disallow: /a$b` refuses `/a$b` rather than matching nothing —
#:   and, being ordinary and in RFC 3986's reserved range, it is percent-encoded
#:   before comparison like every other such octet (§2.2.2). That second half is
#:   a consequence of the first, not a further choice: calling the octet data
#:   and then exempting it from the pass that encodes data is a contradiction,
#:   and it was a fail-open one. Cases 54-58 measured it; case 59 pins the
#:   trailing `$`, which stays the anchor and stays one octet. Whether that one
#:   octet counts toward §2.2.2 specificity is the part still contested, and
#:   `dollar_specificity_readings_diverge` is where it is contested.
CONTESTED_CASES = tuple(case.id for case in CASES if case.confidence == "LOW")


#: Cases derived **here**, by the session that wrote this reader, for branches
#: the independent table does not reach.
#:
#: They are kept in a separate tuple, in this module rather than in
#: `second_reader_cases`, because that module's whole value is that its author
#: never saw this code — mixing these in would spend exactly what it is for. But
#: they are counted in `second_reader_verdicts_misread` alongside it, and that
#: is the pre-PR review's finding: the gate number is what
#: `status/evidence/T120.json` commits and what `verify-gates` adjudicates
#: forever after, so a branch no committed case reaches is a branch that number
#: silently passes. Two mutation rounds found three such branches.
#:
#: Every `expected` below is still read off RFC 9309's text and cites its
#: section. What they cannot claim is independence, and they say so rather than
#: borrowing it.
REGRESSION_CASES: tuple[Case, ...] = (
    Case(
        id="interior_wildcard_matches_the_empty_sequence",
        robots_txt="User-agent: *\nDisallow: /a*b*c\n",
        agent="integral-job-search/0.1",
        path="/abc",
        expected=DISALLOW_VERDICT,
        section="RFC 9309 §2.2.3 (implementer-derived)",
        why=(
            "§2.2.3's `*` is 'any sequence of characters', the empty sequence included, "
            "and that holds for EVERY wildcard in a pattern rather than for the first "
            "one. Every pattern in the spec-derived table has at most one significant "
            "wildcard, so the matcher's interior-run branch was unreached: a mutation "
            "making an interior `*` require one character survived all 49 cases."
        ),
        direction=FAIL_OPEN_RISK,
    ),
    Case(
        id="interior_wildcard_spans_real_content",
        robots_txt="User-agent: *\nDisallow: /a*b*c\n",
        agent="integral-job-search/0.1",
        path="/axxbyyc",
        expected=DISALLOW_VERDICT,
        section="RFC 9309 §2.2.3 (implementer-derived)",
        why="The same rule with both wildcards consuming content — the ordinary reading.",
        direction=FAIL_OPEN_RISK,
    ),
    Case(
        id="interior_wildcard_does_not_reorder_the_literals",
        robots_txt="User-agent: *\nDisallow: /a*b*c\n",
        agent="integral-job-search/0.1",
        path="/acb",
        expected=ALLOW_VERDICT,
        section="RFC 9309 §2.2.3 (implementer-derived)",
        why=(
            "The literal runs must appear in the order the pattern writes them, so a "
            "path carrying the same octets in another order is not matched. The "
            "fail-closed mirror of the two above: without it a matcher could pass them "
            "by ignoring order entirely."
        ),
        direction=FAIL_CLOSED_RISK,
    ),
    Case(
        id="a_rule_reaching_the_query_through_a_wildcard",
        robots_txt="User-agent: *\nDisallow: /*http://\n",
        agent="integral-job-search/0.1",
        path="/out?url=http://evil.com",
        expected=DISALLOW_VERDICT,
        section="RFC 9309 §2.2.2 (implementer-derived)",
        why=(
            "§2.2.2's example table encodes reserved octets appearing as data in a "
            "query, and deciding what is 'in the query' needs a literal `?` — which a "
            "rule reaching the query through a wildcard does not have. So this rule was "
            "canonicalised as path octets and matched nothing, while `/*?*http://` — "
            "the same intent, differently spelled — worked. Found by the independent "
            "pre-PR review; no case in the spec table has a wildcard spanning the `?`."
        ),
        direction=FAIL_OPEN_RISK,
    ),
    Case(
        id="the_same_rule_against_an_already_encoded_request",
        robots_txt="User-agent: *\nDisallow: /*http://\n",
        agent="integral-job-search/0.1",
        path="/out?url=http%3A%2F%2Fevil.com",
        expected=DISALLOW_VERDICT,
        section="RFC 9309 §2.2.2 (implementer-derived)",
        why=(
            "The same URI arriving in its encoded spelling. Encoding the target is not "
            "enough on its own — it leaves an already-encoded request unmatched by a "
            "rule written literally, which is the same fail-open one step along — so "
            "every spelling the query admits is offered."
        ),
        direction=FAIL_OPEN_RISK,
    ),
    Case(
        id="a_wildcard_allow_does_not_outrank_a_matching_disallow",
        robots_txt="User-agent: *\nDisallow: /jobs\nAllow: /*/apply\n",
        agent="integral-job-search/0.1",
        path="/jobs?next=%2Fapply",
        expected=DISALLOW_VERDICT,
        section="RFC 9309 §2.2.2 (implementer-derived)",
        why=(
            "The canonical path to match is `/jobs?next=%2Fapply` — `%2F` is a reserved "
            "octet and is not resolved — which `Allow: /*/apply` does not match. So "
            "§2.2.2 leaves `Disallow: /jobs` as the only matching rule and refuses. "
            "This reader answered ALLOW for one round: offering every query spelling to "
            "every rule let the decoded spelling match the 8-octet allow, which then "
            "outranked the 5-octet disallow. The fix that closed one fail-open opened "
            "another on the other side, and this case is the witness the pre-PR review "
            "produced for it."
        ),
        direction=FAIL_OPEN_RISK,
    ),
    Case(
        id="a_wildcard_allow_reaching_an_encoded_query_does_not_rescue_a_refusal",
        robots_txt="User-agent: *\nDisallow: /x\nAllow: /*http://\n",
        agent="integral-job-search/0.1",
        path="/x?u=http%3A%2F%2Fy",
        expected=DISALLOW_VERDICT,
        section="RFC 9309 §2.2.2 (implementer-derived)",
        why=(
            "The second witness of the same shape, kept because the two differ in which "
            "spelling does the damage. `Disallow: /x` matches the canonical path; the "
            "allow reaches the query only through a spelling offered to resolve an "
            "ambiguity, and an ambiguity must not be resolved into a permission."
        ),
        direction=FAIL_OPEN_RISK,
    ),
    Case(
        id="an_uppercase_rule_still_refuses_an_uppercase_path",
        robots_txt="User-agent: *\nDisallow: /Private/\n",
        agent="integral-job-search/0.1",
        path="/Private/notes",
        expected=DISALLOW_VERDICT,
        section="RFC 9309 §2.2.2 (implementer-derived)",
        why=(
            "The fail-open mirror of the table's `path_matching_is_case_sensitive`, "
            "which carries only the fail-closed half (`/Private/` must not refuse "
            "`/private/notes`). Without this half, a matcher that case-folds ONE side "
            "of the comparison scores a clean zero over all 55 cases while allowing "
            "`/Private/notes` on a file that plainly refuses it. The table applies the "
            "paired-mirror discipline elsewhere (4/5, 6/7, 17/18, 29/30); this is the "
            "pair it did not make, and the pre-PR review produced the surviving mutant."
        ),
        direction=FAIL_OPEN_RISK,
    ),
    Case(
        id="an_escape_of_a_reserved_octet_compares_case_insensitively",
        robots_txt="User-agent: *\nDisallow: /a%2fb\n",
        agent="integral-job-search/0.1",
        path="/a%2Fb",
        expected=DISALLOW_VERDICT,
        section="RFC 9309 §2.2.3 (implementer-derived)",
        why=(
            "A percent-escape's hex digits are case-insensitive, so `%2f` and `%2F` are "
            "the same octet and the rule covers the path. Neither is `/`: the escape is "
            "of a RESERVED octet and stays encoded, which is what keeps a rule about "
            "`/a%2Fb` from covering `/a/b`. Dropping the `.upper()` in `canonical` was "
            "caught by a unit test but not by the committed gate number, and that "
            "number is what `verify-gates` adjudicates from here on."
        ),
        direction=FAIL_OPEN_RISK,
    ),
    Case(
        id="rules_under_an_empty_user_agent_line_are_not_dropped",
        robots_txt="User-agent: foo\nDisallow: /a\nUser-agent:\nDisallow: /b\n",
        agent="integral-job-search/0.1",
        path="/b",
        expected=DISALLOW_VERDICT,
        section="RFC 9309 §2.2 (implementer-derived)",
        why=(
            "A `User-agent:` line with an empty value names no product token. Its rules "
            "used to reach the 'no group above me' branch and be dropped, so `/b` was "
            "allowed for every crawler including us — a `Disallow` the operator wrote, "
            "discarded in silence. The line is malformed under §2.2's ABNF so any "
            "handling is defensible; the fail-closed one is to read it as the wildcard "
            "group, and this case pins that choice so it cannot revert unnoticed."
        ),
        direction=FAIL_OPEN_RISK,
    ),
    Case(
        id="a_byte_order_mark_does_not_disable_the_file",
        robots_txt="\ufeffUser-agent: *\nDisallow: /admin\n",
        agent="integral-job-search/0.1",
        path="/admin",
        expected=DISALLOW_VERDICT,
        section="RFC 9309 §2.2 (implementer-derived)",
        why=(
            "A UTF-8 BOM makes the first line's field `\ufeffuser-agent` rather than "
            "`user-agent`, so no group opens, every rule is dropped, and every path in "
            "the file is allowed — a whole robots.txt disabled by three invisible "
            "octets. §2.2's grammar describes the fields; a file that cannot be opened "
            "must not read as one that permits everything. Reported by the independent "
            "pre-PR review."
        ),
        direction=FAIL_OPEN_RISK,
    ),
    # The three below pin the two decisions that generalising the encode set
    # from `":/"` to RFC 3986's reserved set (`_ENCODE_SET`) forced, and
    # they are here because a mutation round found both unreached: with the
    # 51-case spec table green, removing the first-`?` guard survived, and so
    # did emptying the metacharacter hold-out. Both surviving mutants are
    # fail-open. A generalised rule needs its exemptions pinned octet by octet
    # or the exemption list becomes the new `":/"`.
    Case(
        id="a_later_question_mark_is_query_data",
        robots_txt="User-agent: *\nDisallow: /s?q=a%3Fb\n",
        agent="integral-job-search/0.1",
        path="/s?q=a?b",
        expected=DISALLOW_VERDICT,
        section="RFC 9309 §2.2.2 (implementer-derived)",
        why=(
            "`?` is a gen-delim, so it is in RFC 3986's reserved range and §2.2.2 "
            "requires it percent-encoded before comparison like any other reserved "
            "octet. Only the FIRST `?` is exempt, and positionally rather than by "
            "class: it is the delimiter that makes 'in the query' decidable at all. A "
            "canonicaliser that treats EVERY `?` as that delimiter leaves a later one "
            "literal on the request while the rule's `%3F` stays encoded, so the two "
            "never compare equal and the rule matches nothing."
        ),
        direction=FAIL_OPEN_RISK,
    ),
    Case(
        id="a_wildcard_in_the_query_is_still_a_wildcard",
        robots_txt="User-agent: *\nDisallow: /s?q=*\n",
        agent="integral-job-search/0.1",
        path="/s?q=secret",
        expected=DISALLOW_VERDICT,
        section="RFC 9309 §2.2.3 (implementer-derived)",
        why=(
            "§2.2.3 gives `*` its pattern meaning wherever it appears in a rule, and "
            "being also an RFC 3986 sub-delim does not turn it into data. Encoding "
            "every reserved octet in the query without holding the pattern "
            "metacharacters out rewrites this rule's `*` to `%2A` — a literal run no "
            "request path carries — so the rule silently covers nothing."
        ),
        direction=FAIL_OPEN_RISK,
    ),
    Case(
        id="a_dollar_anchor_in_the_query_still_anchors",
        robots_txt="User-agent: *\nDisallow: /s?q=x$\n",
        agent="integral-job-search/0.1",
        path="/s?q=x",
        expected=DISALLOW_VERDICT,
        section="RFC 9309 §2.2.3 (implementer-derived)",
        why=(
            "The `$` half of the case above, and it needs its own row: a holdout list "
            "carrying `*` alone passes that one while rewriting this rule's `$` to "
            "`%24`, leaving an anchor no path can satisfy. §2.2.3 designates `$` 'the "
            "end of the match pattern', and a sub-delim in RFC 3986 is not that."
        ),
        direction=FAIL_OPEN_RISK,
    ),
    Case(
        id="precedence_shifts_when_a_path_octet_is_encoded",
        robots_txt="User-agent: *\nDisallow: /a*bcde\nAllow: /a*b:c\n",
        agent="integral-job-search/0.1",
        path="/axb:cbcde",
        expected=ALLOW_VERDICT,
        section="RFC 9309 §2.2.2 (implementer-derived)",
        why=(
            "The consequence of running §2.2.2's encode pass over the path, stated as a "
            "fixture rather than left to be discovered. Specificity is 'the match that has "
            "the most octets', and §2.2.2 orders the encoding 'prior to comparison', so the "
            "octets counted are the canonical ones. The `Allow`'s `:` is path data and "
            "becomes `%3A`, taking that rule from six octets to eight and past the "
            "`Disallow`'s seven — so §2.2.2's longest match is now the allow and the path "
            "is allowed, where before the pass reached the path it was refused. Pinned "
            "because it is the LOOSENING direction: a differential fuzz of 200,000 "
            "unstructured documents found none of these, and a second corpus of 200,000 "
            "shaped so an allow and a disallow both reach one target found 4,564. The zero "
            "was a fact about the first corpus, not about the change. This is not a defect "
            "to fix — it is §2.2.2 applied consistently, and the inconsistency was the old "
            "behaviour, where the same octet weighed three in a query and one in a path."
        ),
        direction=FAIL_OPEN_RISK,
    ),
    Case(
        id="a_fragment_marker_is_data_not_a_delimiter",
        robots_txt="User-agent: *\nDisallow: /a%23b\n",
        agent="integral-job-search/0.1",
        path="/a#b",
        expected=DISALLOW_VERDICT,
        section="RFC 9309 §2.2.2 (implementer-derived)",
        why=(
            "`#` is the one octet where this reader departs from 'hold out the structural "
            "delimiters', so the departure is pinned rather than argued. It does open a "
            "fragment (RFC 3986 §3.5) — but §3.3 ends the path at the first `?` or `#` and "
            "§3.4 ends the query the same way, and a fragment 'is not part of the request', "
            "so no `#` can appear in the string §2.2.2 compares. On the rule side "
            "`_strip_comment` has already removed it as §2.2's comment marker. It therefore "
            "reaches `canonical` only as ill-formed input, where §2.2.2's sentence has no "
            "exception for it: it is reserved, so it is encoded. That is also the "
            "fail-closed half — holding it out would leave this rule's `%23` and this "
            "request's `#` unequal, and allow a path the operator wrote out."
        ),
        direction=FAIL_OPEN_RISK,
    ),
    # The one finding the second-reader report on #410 **accepted rather than
    # closed**, pinned here because this repository's rule is that an accepted
    # finding becomes a fixture: a report read and waved through leaves the code
    # exactly as unprotected as it was.
    #
    # **The channel.** `spellings` offers three canonicalised readings of the
    # target and never the target **as written**. A rule whose wildcard crosses
    # the `?` carries no literal one, so `canonical` reads the whole pattern as a
    # path: its `/` stays literal (§3.3's segment separator) and its `%2F` stays
    # encoded. A rule that spells the same octet BOTH ways inside what it means
    # as one query region therefore canonicalises to a MIXED string, and no
    # offered spelling of the target is mixed — spellings one and two encode
    # every query `/` to `%2F`, spelling three decodes every `%2F` back to `/`.
    # The rule matches nothing. Measured against a `spellings` that also offered
    # the target as written: **697 verdict flips in 400,000 single-`Disallow`
    # pairs**, 152 of 300,000 on realistic shapes, every one of them in the
    # loosening direction. Neither differential corpus classifies it, which is
    # why it needed a reader rather than a fuzz.
    #
    # **Why it is accepted and not fixed.** Every flip needs that mixed rule, and
    # a rule mixing `/` and `%2F` in one region is self-inconsistent under
    # §2.2.2, which gives a URI one spelling to be compared in. All eight
    # well-spelled shapes are unchanged and the two mixed ones tighten. Closing
    # it would mean comparing an UN-canonicalised string — the pass §2.2.2 orders
    # "prior to comparison" — and would re-open the encoded/literal asymmetries
    # rows 50-53 exist to refuse, plus the allow-side widening
    # `a_wildcard_allow_does_not_outrank_a_matching_disallow` was written for.
    #
    # **What would make it matter**, so the next reader meets a decision rather
    # than an accident: a real robots.txt carrying such a rule — a wildcard
    # crossing the `?`, a literal `/` and a `%2F` in the same region, and no
    # other reserved octet in the literal run that wildcard leads into. That last
    # clause is why the channel is as narrow as it is: any `=` or `:` there
    # closes it unaided, since the pattern encodes those and the as-written
    # target does not. If one is ever found in the wild, this is the row where
    # the judgement is recorded and the row to revisit.
    Case(
        id="a_mixed_spelling_rule_matches_no_offered_spelling",
        robots_txt="User-agent: *\nDisallow: /*a/b%2Fc\n",
        agent="integral-job-search/0.1",
        path="/p?a/b%2Fc",
        expected=ALLOW_VERDICT,
        section="RFC 9309 §2.2.2 (implementer-derived)",
        why=(
            "§2.2.2 orders percent-encoding 'prior to comparison', so what is compared is "
            "the canonical rule against a canonical target. This target has one query "
            "region: the `/` there is ordinary content (RFC 3986 §3.4) and encodes to "
            "`%2F`, the `%2F` stays — `/p?a%2Fb%2Fc`. The rule carries no literal `?`, so "
            "it is canonicalised as a path: its `/` is §3.3's segment separator and stays "
            "literal, its `%2F` stays encoded — `/*a/b%2Fc`. That mixed string is no "
            "spelling of this target, so no rule matches, and a path no rule matches is "
            "allowed. The verdict follows from the canonical forms; what is a judgement "
            "rather than a reading is the decision NOT to refuse more than §2.2.2 "
            "requires by also offering the target as written, and the comment above is "
            "that decision."
        ),
        direction=FAIL_OPEN_RISK,
        confidence_note=(
            "HIGH about the verdict, which the canonical forms settle. The open question "
            "the row pins is not what the RFC requires here but whether this reader "
            "should be stricter than it — see the comment above for why it is not."
        ),
    ),
    # **The divergence between this repository's two matchers, stated by name.**
    # It is not a corner, and the scale is measured by two generators that
    # share no population: the second reader on #422 answered differently on
    # 150 of 1,836 (8.2%) over its own, and T151's own 20-pattern x 15-target
    # sweep on 239 of 5,940 (4.0%), both skewed toward `integral.robots` being
    # the more permissive side — 7:1 and 2.9:1. The rate tracks how
    # wildcard-heavy the generator is, so the two bracket it rather than
    # disagreeing. A third figure, 91 of 4,830, was reported by an earlier
    # session that was killed with its generator lost; it could NOT be
    # reproduced here, so it is not recorded as measured — see
    # `arsenal/tasks/t-f0f2b642.md`. This row is the archetype, committed so
    # the gap is measured while it waits rather than deferred to a task with
    # nothing observing it.
    #
    # Two readings of §2.2.2's canonicalisation clause, both admissible:
    #
    # * **(P)** — the one THIS module takes. A rule is canonicalised once, as
    #   written, and it is the TARGET that is offered in more than one spelling;
    #   the widening is deliberately one-directional (`Disallow` only), because
    #   an ambiguity resolved into a permission is a fail-open. So specificity
    #   has a single well-defined pattern length, and `Allow: /*/x` never
    #   reaches a `%2F` in a query at all.
    # * **(c)** — the one `integral.robots` took from T151 until D-30 replaced it.
    #   A run behind a `*`
    #   whose region the pattern leaves open is emitted in BOTH canonical
    #   spellings, for allows and disallows alike, and precedence is scored on
    #   whichever one matched. So `Allow: /*/x` does reach the query, weighing 6
    #   octets there and 4 in a path.
    #
    # §2.2.2's own example table returns **Undefined** for a contest involving a
    # wildcard rule, so its text does not choose between them — but it is
    # entirely un-silent that a crawler must choose: "The most specific match
    # found MUST be used." A repository whose two matchers choose differently
    # has no single such rule, which is why this is pinned rather than left to
    # the task that settles it.
    #
    # This table keeps (P), which is the FAIL-CLOSED side here, per the same
    # rule cases 24 and 25 follow. **D-30 settled it: `integral.robots` now takes
    # (P) as well**, so the two matchers agree on this row and it is no longer in
    # `REPO_MATCHER_REGRESSION_DISAGREEMENTS`.
    Case(
        id="wildcard_region_spelling_readings_diverge",
        robots_txt="User-agent: *\nDisallow: /a*\nAllow: /*/x\n",
        agent="integral-job-search/0.1",
        path="/a?b=/x",
        expected=DISALLOW_VERDICT,
        section="RFC 9309 §2.2.2 (implementer-derived, contested)",
        why=(
            "Under **(P)** the canonical target is `/a?b%3D%2Fx` and the canonical rule "
            "`Allow: /*/x` carries RFC 3986 §3.3's segment separator, which stays "
            "literal — so the allow matches no spelling this reader offers it, "
            "`Disallow: /a*` is the only matching rule, and the verdict is DISALLOW. "
            "Under **(c)** the `*` may span the delimiter (§2.2.3 makes it any "
            "sequence), so the run `/x` is admissible as query octets `%2Fx` (§3.4 "
            "makes `/` data there), the allow matches at 6 octets against the "
            "disallow's 3, and the verdict flips to ALLOW. §2.2.2 canonicalises "
            "'prior to comparison' and does not say which of the two spellings a rule "
            "denotes when its own text does not decide; its example table returns "
            "Undefined for wildcard contests. This table takes (P), the fail-closed "
            "reading: DISALLOW."
        ),
        direction=FAIL_OPEN_RISK,
        confidence="LOW",
        confidence_note=(
            "D-30 settled this: the repository takes (P) and both matchers answer "
            "DISALLOW here (`REPO_MATCHER_CASES_CLOSED_BY_D30`). The row stays LOW because "
            "§2.2.2's own text is Undefined for it, and a matcher answering ALLOW has "
            "taken reading (c) — the fail-open one, rejected on that ground. See "
            "`integral.matcher_readings` for the derivation and the recorded cost."
        ),
    ),
)


def _repo_matcher_allows(text: str, agent: str, target: str) -> bool:
    """`integral.robots`' verdict, for the comparison only.

    Imported inside the function, like the stdlib reader below and for the same
    reason: this module's verdicts are derived from RFC 9309, and a second
    reader that consults the first is not a second opinion. Nothing above this
    line can reach it.
    """
    from integral import robots

    return bool(robots.allows_text(text, agent, target))


def _stdlib_allows(text: str, agent: str, target: str) -> bool:
    """`urllib.robotparser`'s verdict, for the comparison only.

    Imported here rather than at module scope so nothing in the matcher above
    can reach it: this module's verdicts are derived from RFC 9309, and a
    reader that consults the parser it replaces is not a second opinion.
    """
    import urllib.robotparser

    parser = urllib.robotparser.RobotFileParser()
    parser.parse(text.splitlines())
    return parser.can_fetch(agent, target)


def measure(cases: tuple[Case, ...] | None = None) -> dict[str, Any]:
    """Read every spec-derived case, and report where this reader disagrees.

    `second_reader_verdicts_misread` counts the cases where this module's
    verdict differs from the one RFC 9309's text requires — T70's
    `robots_verdicts_misread` one module over, and for the same reason: a
    reader is trusted for exactly the cases somebody wrote down, and those
    cases were written down by a session that had not seen this code.

    Each misread is recorded with its direction, because the two are not the
    same finding. `fail_open` means the RFC refuses a path and this reader
    allowed it: the check said yes to something it exists to refuse.
    """
    table = (CASES + REGRESSION_CASES) if cases is None else cases
    misread: list[dict[str, Any]] = []
    stdlib_disagreements: list[dict[str, str]] = []
    for case in table:
        verdict = (
            ALLOW_VERDICT if allows(case.robots_txt, case.agent, case.path) else DISALLOW_VERDICT
        )
        if verdict != case.expected:
            misread.append(
                {
                    "id": case.id,
                    "path": case.path,
                    "section": case.section,
                    "expected": case.expected,
                    "actual": verdict,
                    "direction": ("fail_open" if verdict == ALLOW_VERDICT else "fail_closed"),
                    "why": case.why,
                }
            )
        if verdict == DISALLOW_VERDICT and _stdlib_allows(case.robots_txt, case.agent, case.path):
            stdlib_disagreements.append({"id": case.id, "path": case.path})

    # The comparison the table was bought for and this module did not originally
    # make: the spec-derived cases through the matcher that decides real fetches.
    spec_derived = [case for case in table if case in CASES]
    repo_disagreements = [
        {
            "id": case.id,
            "section": case.section,
            "expected": case.expected,
            "repo_matcher": (
                ALLOW_VERDICT
                if _repo_matcher_allows(case.robots_txt, case.agent, case.path)
                else DISALLOW_VERDICT
            ),
        }
        for case in spec_derived
        if (
            ALLOW_VERDICT
            if _repo_matcher_allows(case.robots_txt, case.agent, case.path)
            else DISALLOW_VERDICT
        )
        != case.expected
    ]

    regression = [case for case in table if case not in CASES]
    # And the same comparison over the implementer-derived rows. Kept apart in
    # the record rather than added to the number above, because the two say
    # different things: that one is what an INDEPENDENT reading finds the
    # primary matcher doing, this one is what a table written alongside the
    # readers finds. Reported because it was not reported at all, which let a
    # true zero stand over a population of seven disagreements.
    repo_regression_disagreements = [
        {
            "id": case.id,
            "section": case.section,
            "expected": case.expected,
            "confidence": case.confidence,
            "repo_matcher": verdict,
            "direction": ("fail_open" if verdict == ALLOW_VERDICT else "fail_closed"),
        }
        for case in regression
        if (
            verdict := (
                ALLOW_VERDICT
                if _repo_matcher_allows(case.robots_txt, case.agent, case.path)
                else DISALLOW_VERDICT
            )
        )
        != case.expected
    ]
    fail_open_cases = [case for case in table if case.direction == FAIL_OPEN_RISK]
    floored = (
        len(spec_derived) >= FIXTURES_AT_LEAST
        and len(regression) >= REGRESSION_CASES_AT_LEAST
        and len(fail_open_cases) >= FAIL_OPEN_CASES_AT_LEAST
        and len(stdlib_disagreements) >= STDLIB_DISAGREEMENTS_AT_LEAST
    )
    return {
        "second_reader_verdicts_misread": len(misread),
        "second_reader_fixtures_checked": len(table),
        "second_reader_fixtures_at_least": FIXTURES_AT_LEAST,
        # Kept apart in the record, because where a case came from is the whole
        # argument for trusting it. The gate counts both; only the first is
        # independent of the session that wrote the reader.
        "spec_derived_cases_checked": len(spec_derived),
        "implementer_regression_cases_checked": len(regression),
        "implementer_regression_cases_at_least": REGRESSION_CASES_AT_LEAST,
        "fail_open_cases_checked": len(fail_open_cases),
        "fail_open_cases_at_least": FAIL_OPEN_CASES_AT_LEAST,
        # The demonstration the gate block asks for, counted rather than
        # claimed: paths this reader refuses and `urllib.robotparser` allows.
        "paths_refused_that_the_stdlib_allows": len(stdlib_disagreements),
        "stdlib_disagreements_at_least": STDLIB_DISAGREEMENTS_AT_LEAST,
        "misread_cases": misread,
        # Not this gate's number — `second_reader_verdicts_misread` is about the
        # reader T120 adds. This is what the same table says about the matcher
        # that was already here, recorded so it cannot be shipped and forgotten.
        "repo_matcher_verdicts_against_the_rfc": len(repo_disagreements),
        "repo_matcher_disagreement_cases": repo_disagreements,
        # The population the line above does not reach, measured rather than
        # assumed empty. See `REPO_MATCHER_REGRESSION_DISAGREEMENTS`.
        "repo_matcher_verdicts_against_the_implementer_table": len(repo_regression_disagreements),
        "repo_matcher_regression_disagreement_cases": repo_regression_disagreements,
        "contested_readings_gating": list(CONTESTED_CASES),
        # `unmeasured` is the honest reading of a table too small, too
        # one-directional, or too agreeable with the stdlib to mean anything.
        # Not a pass, and not a fail.
        "gate_status": "measured" if floored else "unmeasured",
    }


def record(measured: dict[str, Any]) -> dict[str, Any]:
    """What is committed, out of what was measured.

    The counts of the day go out and the floors they were checked against stay
    in — T100's finding, applied here before it can bite: a table that grows by
    one case would otherwise turn every future PR into an evidence drift.
    """
    moving = (
        "second_reader_fixtures_checked",
        "spec_derived_cases_checked",
        "implementer_regression_cases_checked",
        "fail_open_cases_checked",
        "paths_refused_that_the_stdlib_allows",
    )
    return {key: value for key, value in measured.items() if key not in moving}


def write_evidence(
    evidence: Path = DEFAULT_EVIDENCE_PATH, cases: tuple[Case, ...] | None = None
) -> dict[str, Any]:
    """Measure and record `status/evidence/T120.json`."""
    measured = measure(cases)
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_text(
        json.dumps(record(measured), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return measured


def _main(argv: list[str] | None = None) -> int:
    """`python -m integral.second_reader`.

    Exit 1 on any misread case, 3 when the table is under one of its floors,
    0 otherwise. The 3 is not a pass: `make evidence` records it and continues,
    and `verify-gates` is what adjudicates the number — a zero over an empty
    table must never be reachable through this exit.
    """
    target = DEFAULT_EVIDENCE_PATH if not argv else Path(argv[0])
    measured = write_evidence(target)
    print(json.dumps(record(measured), ensure_ascii=False))
    for case in measured["misread_cases"]:
        print(
            f"{case['id']}: {case['section']} requires {case['expected']} for "
            f"{case['path']!r}, this reader says {case['actual']} ({case['direction']})",
            file=sys.stderr,
        )
    if measured["second_reader_verdicts_misread"]:
        return 1
    if measured["gate_status"] == "unmeasured":
        print(
            "second_reader_verdicts_misread: UNMEASURED — the case table is under "
            "its floor. Not a pass and not a fail.",
            file=sys.stderr,
        )
        return 3
    return 0


if __name__ == "__main__":  # pragma: no cover - entry point
    raise SystemExit(_main(sys.argv[1:]))
