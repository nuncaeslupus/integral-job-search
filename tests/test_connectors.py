"""T32 — the declarative connector format and its interpreter.

Written RED before `integral.connectors` existed, per the task payload.
`test_a_connector_file_cannot_introduce_executable_behaviour` is the gate as a
single test; the rest guard the parts of the contract review alone would
otherwise have to hold: unknown/credential fields refused at load, a markup
change costing exactly one field, and authenticated sources naming only the
candidate's own browser session.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import pytest
import yaml
from pydantic import ValidationError

from integral import connector_coverage, connector_transport, connectors, process_spec, step_skills
from integral.connectors import (
    ARRAY_PATH_CONTRACTS,
    DOT_SEGMENTS,
    JSON_CONTENT_TYPE,
    MINIMUM_ARRAY_PATH_CONTRACTS,
    MINIMUM_PROBES,
    QUERY_PLACEHOLDER,
    SEARCH_SOURCE,
    ConnectorError,
    FieldSelector,
    ListPage,
    _as_float,
    accepts_query,
    array_path_defects,
    assess_staleness,
    build_list_requests,
    build_list_urls,
    build_offer,
    build_search_offer,
    client_headers,
    collect_listing,
    compile_path,
    compile_selector,
    dig,
    dig_container,
    load_connector,
    load_connectors,
    measure_array_paths,
    parse_connector,
    parse_detail_page,
    parse_html,
    parse_list_page,
    probe_connector_isolation,
    select_first,
    write_array_path_evidence,
    write_evidence,
)

_REPO_ROOT = Path(__file__).resolve().parents[1]
_CONNECTOR_LIBRARY = _REPO_ROOT / "connectors"
_FIXTURES = _REPO_ROOT / "tests" / "fixtures" / "connectors"

# The worked example committed at `connectors/examplejobs_es/connector.yaml` — read from
# disk rather than copied inline, so this suite exercises the very file a
# contributor would actually add to the library, not a look-alike string a
# future edit to the real file could drift away from unnoticed.
VALID = (_CONNECTOR_LIBRARY / "examplejobs_es" / "connector.yaml").read_text(encoding="utf-8")

LIST_HTML = (_FIXTURES / "examplejobs_list.html").read_text(encoding="utf-8")
DETAIL_HTML_BEFORE = (_FIXTURES / "examplejobs_detail_before.html").read_text(encoding="utf-8")
# The recorded before/after fixture pair for
# `test_a_site_markup_change_is_a_single_field_edit`: the ad body's class
# renamed from `.job-description` to `.job-body`, nothing else on the page
# moved.
DETAIL_HTML_AFTER = (_FIXTURES / "examplejobs_detail_after.html").read_text(encoding="utf-8")


def write_connector(directory: Path, filename: str, body: str = VALID) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / filename
    path.write_text(body, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# the gate, as a test


def test_a_connector_file_cannot_introduce_executable_behaviour() -> None:
    """`connector_executes_no_shared_code` — every adversarial construction in
    `probe_connector_isolation` (a python expression as a selector, a
    `!!python/object` YAML tag, a lambda, a smuggled shell string, a
    credential field) must be refused, and enough of them must actually run
    for that zero to mean something."""
    report = probe_connector_isolation()
    assert report.probes_run >= MINIMUM_PROBES
    assert report.violations == ()


def test_the_gate_never_shells_out_over_a_malicious_url_pattern() -> None:
    """Adversarial proof, not a plausibility argument: even a url_pattern
    carrying shell metacharacters is only ever treated as literal text —
    `build_list_urls` never reaches a shell, so patching `subprocess.run` to
    explode if called must see nothing happen."""

    def _boom(*args: object, **kwargs: object) -> None:
        raise AssertionError("integral.connectors must never shell out")

    connector = parse_connector(
        "site: acme\nlocale: en\nversion: '1.0.0'\nlast_verified: '2026-01-01'\n"
        "list:\n"
        '  url_pattern: "https://x.test/$(rm -rf /)?page={page}"\n'
        "  pagination:\n    mode: query_param\n    param: page\n    max_pages: 2\n"
        "  item: '.job'\n"
        "  fields:\n    text: {css: '.x'}\n"
    )
    original = subprocess.run
    subprocess.run = _boom  # type: ignore[assignment]
    try:
        urls = build_list_urls(connector, page_count=2)
    finally:
        subprocess.run = original
    assert urls == [
        "https://x.test/$(rm -rf /)?page=1",
        "https://x.test/$(rm -rf /)?page=2",
    ]


def test_the_gate_records_the_measurement_it_made(tmp_path: Path) -> None:
    measured = write_evidence(tmp_path / "T32.json")
    assert measured["connector_executes_no_shared_code"] == 1
    assert measured["probes_run"] >= MINIMUM_PROBES
    assert measured["violations"] == []


# ---------------------------------------------------------------------------
# data-only, per the plan


def test_connector_file_is_data_only() -> None:
    """A well-formed connector loads to a plain, immutable Pydantic model —
    no callables, no code objects, nothing on it that could be invoked."""
    connector = parse_connector(VALID)
    for name in ("site", "locale", "version", "last_verified", "auth", "list", "detail"):
        value = getattr(connector, name)
        assert not callable(value)
    # `frozen=True`: the interpreter cannot mutate what a connector claimed,
    # and neither could a connector's own content even if it wanted to.
    with pytest.raises(ValidationError):
        connector.site = "changed"


def test_a_connector_missing_a_required_field_is_rejected_at_load() -> None:
    """Dropping `last_verified` — required for staleness reporting — fails
    to load rather than defaulting to "just verified"."""
    body = "\n".join(line for line in VALID.splitlines() if not line.startswith("last_verified"))
    with pytest.raises(ConnectorError, match="last_verified"):
        parse_connector(body)


def test_the_two_copies_of_the_label_rule_are_the_same_string() -> None:
    """`connectors` and `reaction_elicit` spell RFC 1123 §2.1 twice, on purpose.

    They must: `reaction_elicit` may not import this module (the `corpus_scope`
    bound), and the questions differ — one validates a bare host a package
    declares, the other extracts one from a url. Two copies drift, so the
    agreement is pinned rather than trusted.

    **Equality, not a list of cases.** The check this replaces tried eleven
    spellings chosen one per boundary of the character class, and a second
    reader (round 4) named three one-sided drifts it left green: the
    RFC-correct 63-octet cap applied to either copy, and §2.1's own "the
    highest-level component label will be alphabetic" rule. Each is a boundary
    nobody had thought to spell, which is what an enumeration is always one
    short of. The alphabet is one string in both modules, so asserting the
    string closes the axis — any edit to either copy fails here whether or not
    anyone anticipated it.

    This pins the **label**. The two grammars also *compose* labels into a
    host, by different code, and that is the test below.
    """
    from integral.reaction_elicit import _LABEL_RE

    assert _LABEL_RE.pattern == connectors._LABEL, (
        "the two copies of RFC 1123 §2.1 have drifted: `connectors._LABEL` is "
        f"{connectors._LABEL!r} and `reaction_elicit._LABEL_RE` is {_LABEL_RE.pattern!r}. "
        "They may not import each other, so equality is the only thing keeping them one rule"
    )


def test_the_two_host_grammars_agree_over_every_shape_the_label_rule_admits() -> None:
    """The **composition** half: same labels, two different ways of joining them.

    `connectors` fullmatches one regex over the whole host
    (`_LABEL(\\._LABEL)+`); `reaction_elicit._hostname` splits on `.`, counts
    the labels and fullmatches each. Equal alphabets do not make those equal
    grammars — the label count, the position within the host and any per-label
    length cap all live here rather than in `_LABEL`, and the one-sided drift
    that survived round 4's other mutation (§2.1's alphabetic top-level label,
    which neither copy implements today) is a rule about a label's **position**,
    so no assertion about the alphabet could ever have caught it.

    **The population is generated from the grammar's own axes** — fill
    character, label length across the 63-octet cap, hyphen at each position of
    a label, the label's position within the host, and the number of labels —
    rather than listed. A list has no last element; a product has every
    combination of the axes it is built from, including the ones nobody
    pictured.

    One asymmetry is deliberate and therefore excluded: RFC 2606 §2's reserved
    TLDs are refused by the declaration model and not by `_hostname`, because a
    url naming `evil.test` still names that host and the question there is what
    it names, not whether anyone may serve from it. No shape built from `a`,
    `1`, `A` and `-` can spell one, so the product never reaches that rule.
    """
    from integral.reaction_elicit import _hostname

    control = "ab"
    # The axes are named rather than inlined so the floors below can be put on
    # *them*. A floor counting hosts is satisfied by 150 copies of one shape,
    # and deleting the single integer `64` from `lengths` left all three of the
    # old floors green while a composition-side 63-octet cap survived (second
    # reader, C3). A floor has to assert the boundary, not the volume.
    fills = ("a", "1", "A")  # the three sides of RFC 1123 §2.1's character class
    lengths = (1, 2, 3, 62, 63, 64)  # at and across the 63-octet cap on one label
    counts = (1, 2, 3)  # how many labels the host has
    hyphen_lengths = (2, 3, 4)  # both ends, and an interior with two positions
    shapes = [fill * length for fill in fills for length in lengths]
    shapes += [
        # a hyphen is legal in a label's interior and nowhere else, and "interior"
        # is a different position in a label of two, three and four
        "".join("-" if index == position else "a" for index in range(length))
        for length in hyphen_lengths
        for position in range(length)
    ]
    outside_the_class = "a_b"  # `_` is in neither §2.1's class nor §3.2.2's separator
    shapes += ["", outside_the_class]  # the empty label, and that one

    hosts = list(
        dict.fromkeys(
            [
                ".".join(control if index != position else shape for index in range(count))
                for shape in shapes
                for count in counts
                for position in range(count)
            ]
            # two whole-host axes, which no label can reach: the rooted spelling,
            # and a host that is nothing but a dot
            + [f"{control}.{control}.", "."]
        )
    )

    accepted = 0
    for host in hosts:
        try:
            parse_connector(VALID + f'serves_from: ["{host}"]\n')
            model_accepts = True
        except ConnectorError:
            model_accepts = False
        # `_hostname` answers a different question, so agreement is that the
        # host it reads back out of a url naming this string is this string —
        # any other answer is a repair, and a repair is a host nobody declared.
        #
        # `== host` alone collapses two different answers into one `False`: a
        # refusal, and a *repair into some other host*. 31 of the shapes below
        # were already the second, scored as agreement, so the predicate could
        # not have seen the round-5 defect even handed the exploit directly
        # (second reader, R2). A repair is therefore its own assertion.
        read = _hostname(f"https://{host}/ad")
        # Exactly two transformations are the spec's rather than repairs, and
        # both are identities: RFC 3986 §3.2.2 makes the host case-insensitive,
        # and RFC 1034 §3.1 makes a single trailing dot the same name written
        # absolutely. Either returns the host it was given. Anything else
        # returns a different host, which is what a forged url is for.
        same_host = host.lower().removesuffix(".")
        assert read in (same_host, None), (
            f"{host!r}: `_hostname` repaired it into {read!r} rather than refusing it — "
            "a url that has to be repaired to name a host names somebody else's"
        )
        reads_back = read == host
        assert model_accepts == reads_back, (
            f"{host!r}: the strict model says {model_accepts} and `_hostname` says "
            f"{reads_back} — the two copies of RFC 1123 §2.1 have drifted apart"
        )
        accepted += model_accepts

    # Floors, because a generator that produced one shape, or only refusable
    # ones, would agree about nothing and pass. Both directions have to be
    # reached for the comparison above to have compared anything.
    assert len(hosts) >= 150, f"only {len(hosts)} host shapes were compared"
    assert accepted >= 40, f"only {accepted} of {len(hosts)} shapes were accepted by both"
    assert len(hosts) - accepted >= 40, (
        f"only {len(hosts) - accepted} of {len(hosts)} shapes were refused by both"
    )
    # …and the same again on the axes, which the three counts above cannot see.
    # Each says the boundary that axis exists to cross was crossed.
    assert min(lengths) == 1 and max(lengths) > 63, (
        f"{lengths} does not cross RFC 1123 §2.1's 63-octet cap in both directions"
    )
    assert {"a", "1", "A"} <= {fill for fill in fills}, (
        f"{fills} does not reach all three sides of the character class"
    )
    assert max(counts) >= 3, f"{counts} never puts a shape in a middle label"
    assert min(hyphen_lengths) == 2 and max(hyphen_lengths) >= 4, (
        f"{hyphen_lengths} does not reach both a label with no interior and one "
        "whose interior has more than a single position"
    )
    assert outside_the_class in shapes and not outside_the_class.isalnum(), (
        "no shape carries a character outside RFC 1123 §2.1's class, so the two "
        "grammars are only ever compared over strings both of them admit"
    )


def test_a_url_that_would_have_to_be_repaired_into_a_host_names_none() -> None:
    """`_hostname` promises a validator; `urlparse` hands it a repair.

    Round 5's live finding. `urlparse` does not refuse an authority it cannot
    parse — it *mends* one: it deletes TAB, CR and LF from it outright, and it
    case-folds past ASCII, so U+212A KELVIN SIGN arrives as `k`. Both
    `https://wewor<U+212A>remotely.com/ad` and the same url with a TAB in the
    middle came back as `weworkremotely.com`, a permitted board, and cleared
    the whole check — a forged `jobUrl` reading as somebody else's host, which
    is the single failure this function exists to stop. Validating the *output*
    of a repair validates the repair's answer and never the input.

    The population is the **rule**, not the three characters that were found:
    RFC 3986 §2 puts a URI wholly inside US-ASCII and §3.2.2's `reg-name`
    admits no whitespace and no control, so every code point outside
    `%x21-7E` is excluded by the spec and must name nothing wherever it
    appears. C0 and space are taken whole rather than sampled; DEL and the
    whole of Latin-1 above ASCII follow the same rule; and four code points
    that NFKC- or case-fold *into* ASCII are named separately because those are
    the ones a repair turns into a permitted host rather than into an error.
    """
    from integral.reaction_elicit import _hostname

    excluded = (
        [chr(code) for code in range(0x00, 0x21)]  # every C0 control, and space
        + [chr(0x7F)]  # DEL
        + [chr(code) for code in range(0x80, 0x100)]  # all of Latin-1 above ASCII
        # …and the folding ones, which are the dangerous half: each of these
        # becomes an ASCII character a permitted host is spelt with.
        + ["\u212a", "\u2024", "\uff4d", "\u00a0"]
    )
    host = "weworkremotely.com"
    positions = (0, len(host) // 2, len(host))

    refused = 0
    for character in excluded:
        for position in positions:
            forged = f"https://{host[:position]}{character}{host[position:]}/ad"
            read = _hostname(forged)
            assert read is None, (
                f"{character!r} at {position} in the authority read back as {read!r}: "
                "the url was repaired into a host rather than refused"
            )
            refused += 1

    # The clean spelling must still work, or the rule above is "refuse
    # everything" wearing a fix's clothes — and so must the two legitimate
    # normalisations, which are the host's own case-insensitivity (RFC 3986
    # §3.2.2) and a port that is not part of the host.
    assert _hostname(f"https://{host}/ad") == host
    assert _hostname("https://WeWorkRemotely.com/ad") == host
    assert _hostname("https://www.usajobs.gov:443/job/1") == "www.usajobs.gov"

    assert refused >= 3 * (0x21 + 1 + 0x80), f"only {refused} forgeries were tried"
    assert len(positions) >= 3, "a character was never placed inside the host"

    # The same rule over the *inside* of the ASCII range, which the axis above
    # cannot reach. RFC 1123 §2.1 spells a label with letters, digits and the
    # hyphen; §3.2.2 makes the dot the separator. Every other graphic character
    # is outside the grammar wherever it sits, so a url carrying one names no
    # host — and a step that removed one to make the name fit would be the
    # repair this whole function refuses to perform.
    # Every graphic character carries an *expected verdict* rather than a skip:
    # round 6's blocking finding was that the one exemption this axis granted
    # (`@`, a correct read) was also the hole a mutation could widen, because a
    # skipped character is a character nobody checks. There is no skip list
    # below, so nothing can be added to one.
    mid = positions[1]
    tried = 0
    for code in range(0x21, 0x7F):
        character = chr(code)
        if character.isalnum() or character in "-.":
            continue
        # §3.2 gives `@` one meaning inside an authority: it ENDS the userinfo
        # and the host begins after it. `https://wewor@kremotely.com/ad` names
        # `kremotely.com`, a different real host — a correct read of a valid
        # url, not a repair of a broken one. Every other graphic character is
        # outside RFC 1123 §2.1's label and §3.2.2's separator, so it names no
        # host wherever it sits, and removing it to make the name fit would be
        # the repair this whole function refuses to perform.
        expected = host[mid:] if character == "@" else None
        forged = f"https://{host[:mid]}{character}{host[mid:]}/ad"
        assert _hostname(forged) == expected, (
            f"{character!r} inside the authority read back as "
            f"{_hostname(forged)!r}, not {expected!r}"
        )
        tried += 1
    assert tried >= 30, f"only {tried} of the 30 non-label graphic characters were tried"

    # The userinfo position, which the axis above structurally cannot reach —
    # and which is where round 6's live forgery lived. `\` is graphic ASCII, so
    # the code-point rule admits it; WHATWG ends a special scheme's authority at
    # it and `urlsplit` does not, so `https://evil.test\@remotive.com/ad` reads
    # as `remotive.com` here while the candidate's browser goes to `evil.test`.
    # The verdict is derived from RFC 3986 §3.2.1's production rather than from
    # the character that was found: `userinfo = *( unreserved / pct-encoded /
    # sub-delims / ":" )`, so a url whose userinfo is spelt inside that set is a
    # valid url naming the host after the `@`, and one whose userinfo is not is
    # no url at all. `%` is in the set only as `pct-encoded`, and a bare `%` is
    # therefore outside it — which is why it is written out rather than listed.
    userinfo = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
    userinfo += "-._~" + "!$&'()*+,;=" + ":"
    # `/`, `?` and `#` are the three characters that END the authority in RFC
    # 3986 (§3.3, §3.4, §3.5) *and* in WHATWG alike, so the url plainly names
    # `evil.test` and the rest is path, query or fragment. Reading it that way
    # is not a forgery — the two grammars agree, the candidate's browser goes
    # where this function says, and a host nobody permitted is refused a step
    # later. `\` is the entire difference between the two lists, which is why
    # it forges and these three do not.
    terminators = "/?#"
    forged_userinfo = 0
    for code in range(0x21, 0x7F):
        character = chr(code)
        if character in terminators:
            wanted = "evil.test"
        elif character in userinfo:
            wanted = host
        else:
            wanted = None
        forged = f"https://evil.test{character}@{host}/ad"
        assert _hostname(forged) == wanted, (
            f"{character!r} in the userinfo read back as {_hostname(forged)!r}, "
            f"not {wanted!r}: RFC 3986 §3.2.1 "
            f"{'admits' if character in userinfo else 'does not admit'} it there"
        )
        assert len(terminators) == 3, "the shared terminator set is /?# and nothing else"
        forged_userinfo += 1
    assert forged_userinfo == 0x7F - 0x21, (
        f"only {forged_userinfo} of the 94 graphic characters were tried in the userinfo position"
    )
    # A second `@` is not a userinfo either — §3.2.1 admits none — and it is the
    # other spelling of the same forgery, since both `urlsplit` and WHATWG take
    # the last one.
    assert _hostname("https://evil.test@@weworkremotely.com/ad") is None

    # And the authority is validated whole, not the host alone. RFC 3986 §3.2.3
    # spells `port = *DIGIT`, so a port that is not digits is not an authority
    # this url validly has — while `:443` is, and `usajobs_en` serves every
    # advert with one.
    assert _hostname("https://weworkremotely.com:notaport/ad") is None
    assert _hostname("https://weworkremotely.com:443/ad") == host
    assert _hostname("https://evil.test\\@weworkremotely.com:443/ad") is None


def test_a_serves_from_entry_that_is_not_already_a_hostname_is_rejected() -> None:
    """#558. A declared serving host is validated, never repaired.

    It is matched against `urlparse(url).hostname` — lowercased, no scheme, no
    port, no path — so a declaration in any other spelling matches nothing, and
    the failure is silent in the fail-*closed* direction that reads like a bug
    in another module ("I declared it and the advert is still refused"). The
    obvious remedy is to normalise it here, and that is the repair
    trap: what a repair welds onto the string is a host nobody declared, and
    provenance is the entire purpose of the field. So each spelling below is
    refused where the file loads and the error names the connector.
    """
    for spelling in (
        "https://jobs.lever.co",
        "jobs.lever.co/acme",
        "jobs.lever.co:443",
        "JOBS.LEVER.CO",
        "jobs",
        "-jobs.lever.co",
        "jobs..lever.co",
        "jobs.lever.co.",
    ):
        with pytest.raises(ConnectorError, match="serves_from"):
            parse_connector(VALID + f"serves_from: [{spelling}]\n")

    # RFC 2606 §2 — reserved for documentation, resolves nowhere, so no advert
    # was ever served from it. Checked here as well as in `reaction_elicit`,
    # which reads the YAML directly and never builds this model.
    with pytest.raises(ConnectorError, match="reserved TLD"):
        parse_connector(VALID + "serves_from: [jobs.lever.example]\n")

    assert parse_connector(VALID + "serves_from: [jobs.lever.co]\n").serves_from == (
        "jobs.lever.co",
    )


def test_an_unknown_top_level_field_is_rejected_at_load() -> None:
    with pytest.raises(ConnectorError):
        parse_connector(VALID + "notes: some scraped internal id\n")


def test_a_field_name_outside_the_offer_vocabulary_is_rejected() -> None:
    body = VALID.replace(
        '    company:\n      css: ".job-company"\n',
        '    company:\n      css: ".job-company"\n    internal_score:\n      css: ".score"\n',
    )
    with pytest.raises(ConnectorError, match="internal_score"):
        parse_connector(body)


def test_the_filename_must_match_the_declared_site_and_locale(tmp_path: Path) -> None:
    path = write_connector(tmp_path, "wrongname.yaml")
    with pytest.raises(ConnectorError, match="examplejobs_es"):
        load_connector(path)


def test_the_package_directory_must_match_the_declared_site_and_locale(tmp_path: Path) -> None:
    """The name moved to the directory with T53; the rule moved with it."""
    package = tmp_path / "wrongname"
    write_connector(package, "connector.yaml")
    with pytest.raises(ConnectorError, match="examplejobs_es"):
        load_connector(package)


def test_loading_the_whole_directory_sorts_by_package_name(tmp_path: Path) -> None:
    """Sorted by name, across the whole library — see `load_connectors`.

    Written with the alphabetically-later package created first, so a loader
    that returned discovery order rather than sorted order would fail here.
    """
    other = VALID.replace("site: examplejobs", "site: otherboard").replace(
        "locale: es", "locale: en"
    )
    write_connector(tmp_path / "otherboard_en", "connector.yaml", other)
    write_connector(tmp_path / "examplejobs_es", "connector.yaml")
    from integral.connectors import load_connectors

    connectors = load_connectors(tmp_path)
    assert [c.site for c in connectors] == ["examplejobs", "otherboard"]


def test_a_loose_yaml_file_beside_the_packages_is_not_loaded(tmp_path: Path) -> None:
    """Packages only, so runtime and the contract check discover the same set.

    Review on #77: while both shapes loaded, a loose file was loaded at runtime
    and never checked by the contract, so CI could report zero violations over
    a connector nothing had examined.
    """
    write_connector(tmp_path / "examplejobs_es", "connector.yaml")
    other = VALID.replace("site: examplejobs", "site: otherboard").replace(
        "locale: es", "locale: en"
    )
    write_connector(tmp_path, "otherboard_en.yaml", other)
    from integral.connectors import load_connectors

    assert [c.site for c in load_connectors(tmp_path)] == ["examplejobs"]


# ---------------------------------------------------------------------------
# no credential, ever


def test_no_connector_stores_a_credential() -> None:
    """A field named like a credential is refused, whether it appears as a
    top-level key or as an offer-field name — the schema has no field for
    one anywhere, so there is nothing to leave unset."""
    for bad in ("password", "api_key", "cookie", "session_token", "secret", "basic_auth"):
        with pytest.raises(ConnectorError):
            parse_connector(VALID + f"{bad}: leaked\n")
        body = VALID.replace(
            '    company:\n      css: ".job-company"\n',
            f"    company:\n      css: \".job-company\"\n    {bad}:\n      css: '.x'\n",
        )
        with pytest.raises(ConnectorError):
            parse_connector(body)


def test_authenticated_source_uses_the_candidate_session() -> None:
    """`auth` may only ever name "no login needed" or "the candidate's own
    browser session" (spec-v2-process step 7) — never anything that implies
    a stored secret."""
    connector = parse_connector(VALID.replace("auth: none", "auth: candidate_session"))
    assert connector.auth == "candidate_session"
    # No field anywhere on the model could carry a credential even if a
    # connector wanted `auth: candidate_session` to be backed by one.
    assert not hasattr(connector, "password")
    assert not hasattr(connector, "token")
    with pytest.raises(ConnectorError):
        parse_connector(VALID.replace("auth: none", "auth: stored_password"))


# ---------------------------------------------------------------------------
# markup changes are a one-field edit


def test_a_site_markup_change_is_a_single_field_edit() -> None:
    """A recorded before/after fixture pair: the site renames one class,
    `.job-description` → `.job-body`. The old connector correctly reads the
    "before" page and fails to find the ad body on "after"; editing exactly
    one field — the `text` selector — restores it, with every other
    selector untouched."""
    connector = parse_connector(VALID)

    before = parse_detail_page(connector, DETAIL_HTML_BEFORE)
    assert before["text"] == ("Build and operate our payments API. Python, remote-friendly.")

    after_with_old_selector = parse_detail_page(connector, DETAIL_HTML_AFTER)
    assert "text" not in after_with_old_selector

    fixed_fields = dict(connector.detail.fields)  # type: ignore[union-attr]
    fixed_fields["text"] = FieldSelector(css=".job-body")
    fixed_detail = connector.detail.model_copy(update={"fields": fixed_fields})  # type: ignore[union-attr]
    fixed_connector = connector.model_copy(update={"detail": fixed_detail})

    after_with_fixed_selector = parse_detail_page(fixed_connector, DETAIL_HTML_AFTER)
    assert after_with_fixed_selector["text"] == before["text"]
    # Nothing else needed to change.
    assert after_with_fixed_selector["title"] == before["title"]
    assert after_with_fixed_selector["company"] == before["company"]


# ---------------------------------------------------------------------------
# parsing recorded fixtures end to end


def test_parse_list_page_extracts_every_item() -> None:
    connector = parse_connector(VALID)
    items = parse_list_page(connector, LIST_HTML)
    assert len(items) == 2
    assert items[0]["title"] == "Backend Engineer"
    assert items[0]["detail_url"] == "/jobs/123"
    assert items[1]["company"] == "Beta SL"


def test_build_offer_merges_list_and_detail_and_matches_offer_schema() -> None:
    connector = parse_connector(VALID)
    list_items = parse_list_page(connector, LIST_HTML)
    detail = parse_detail_page(connector, DETAIL_HTML_BEFORE)
    offer = build_offer(
        connector,
        list_fields=list_items[0],
        detail_fields=detail,
        url="https://www.examplejobs.test/jobs/123",
    )
    assert offer.source == "examplejobs"
    assert offer.language == "es"
    assert offer.title == "Backend Engineer (Python)"  # detail wins over list
    assert offer.location is not None
    assert offer.location.raw == "Barcelona"
    assert offer.text == detail["text"]
    assert offer.id.startswith("sha256:")


def test_build_offer_without_any_text_is_refused() -> None:
    connector = parse_connector(VALID)
    with pytest.raises(ConnectorError, match="text"):
        build_offer(connector, list_fields={"title": "x"}, detail_fields=None)


# ---------------------------------------------------------------------------
# salary numbers — locale-aware parsing (review finding 2, MEDIUM)


def test_as_float_parses_european_thousands_dot_decimal_comma() -> None:
    """Regression: `"1.234,56"` (thousands-dot, decimal-comma — the format
    `connectors/examplejobs_es.yaml`'s locale actually uses) used to become
    `"1.23456"` after the old naive comma-strip/dot-keep logic, parsing as
    `1.23456` — a ~1000x error with no exception. Must now read as
    `1234.56`."""
    assert _as_float("1.234,56") == 1234.56
    assert _as_float("45.000,00") == 45000.0
    assert _as_float("-1.234,56") == -1234.56


def test_as_float_parses_english_thousands_comma_decimal_dot() -> None:
    """The other convention must keep working: `"1,234.56"`
    (thousands-comma, decimal-dot) reads as `1234.56`, not regress while
    fixing the European case."""
    assert _as_float("1,234.56") == 1234.56
    assert _as_float("45,000.00") == 45000.0
    assert _as_float("1234.56") == 1234.56  # no thousands grouping at all


def test_as_float_a_lone_separator_with_three_digits_is_thousands_not_decimal() -> None:
    """The documented disambiguation rule for a single separator occurring
    once: exactly three following digits reads as grouped-thousands, not a
    fractional amount — `"1.234"` and `"1,234"` (either convention's plain
    whole-number-with-grouping spelling) both mean `1234`, not `1.234`/
    `1234.0` interpreted the other way."""
    assert _as_float("1.234") == 1234.0
    assert _as_float("1,234") == 1234.0
    # A different digit count after a lone separator is unambiguous as a
    # decimal instead.
    assert _as_float("1234.5") == 1234.5
    assert _as_float("1234,5") == 1234.5
    assert _as_float("1234,56") == 1234.56


def test_as_float_repeated_thousands_grouping() -> None:
    assert _as_float("1.234.567") == 1234567.0
    assert _as_float("1,234,567") == 1234567.0


def test_as_float_genuinely_ambiguous_input_returns_none_not_a_guess() -> None:
    """A wrong salary is worse than an absent one — it silently reorders a
    ranking. Anything this module cannot resolve with confidence must come
    back `None`, exactly like the rest of the parsing pipeline (e.g. a
    JS-rendered page yielding no selector matches), never a guessed number."""
    assert _as_float("1.2.3") is None  # repeated separator, not valid grouping
    assert _as_float("1,23,456") is None  # inconsistent group sizes
    assert _as_float("12a4") is None  # not a number at all
    assert _as_float("1.234,56,78") is None  # decimal separator repeats
    assert _as_float("") is None
    assert _as_float(None) is None


def test_build_offer_feeds_a_correctly_parsed_european_salary_into_the_offer() -> None:
    """End-to-end: a connector field carrying the European format must reach
    `Offer.salary` correctly, not silently 1000x wrong."""
    connector = parse_connector(VALID)
    offer = build_offer(
        connector,
        list_fields={
            "text": "Backend role.",
            "salary_min": "30.000,00",
            "salary_max": "45.000,00",
            "salary_currency": "EUR",
        },
        detail_fields=None,
    )
    assert offer.salary is not None
    assert offer.salary.min == 30000.0
    assert offer.salary.max == 45000.0


@pytest.mark.parametrize(
    "written",
    [
        "2026-08-30 00:00:00",
        "'2026-08-30T00:00:00'",
        "2026-08-30T00:00:00Z",
        "'2026-8-30'",
        "20260830",
    ],
)
def test_connector_yaml_last_verified_refuses_a_non_canonical_date(written: str) -> None:
    body = VALID.replace("last_verified: 2026-08-01", f"last_verified: {written}")
    if body == VALID:
        body = re.sub(r"(?m)^last_verified:.*$", f"last_verified: {written}", VALID)
    assert f"last_verified: {written}" in body
    with pytest.raises(ConnectorError, match="last_verified"):
        parse_connector(body)


def test_build_list_urls_fills_only_the_page_placeholder() -> None:
    connector = parse_connector(VALID)
    urls = build_list_urls(connector, page_count=2)
    assert urls == [
        "https://www.examplejobs.test/jobs?page=1",
        "https://www.examplejobs.test/jobs?page=2",
    ]


@pytest.mark.parametrize("start", [0, 1, 7])
def test_build_list_urls_counts_pages_from_the_declared_start(start: int) -> None:
    """`pagination.start` is the first page number; a 0-indexed board's first
    URL must carry 0, not 1."""
    connector = parse_connector(VALID)
    pagination = connector.list.pagination.model_copy(update={"start": start})
    connector = connector.model_copy(
        update={"list": connector.list.model_copy(update={"pagination": pagination})}
    )
    assert build_list_urls(connector, page_count=3) == [
        f"https://www.examplejobs.test/jobs?page={start + n}" for n in range(3)
    ]


# ---------------------------------------------------------------------------
# pagination.mode is honoured, not just max_pages/start


def test_pagination_mode_none_with_max_pages_above_one_is_rejected_at_load() -> None:
    """Regression for review finding 3 (LOW), load-time half: a connector
    declaring `mode: none` (no second page exists) while leaving `max_pages`
    above its default of 1 is self-contradicting — nothing describes what a
    second page's URL would even be. Caught here rather than only discovered
    once T12 fetches the same URL `max_pages` times."""
    body = VALID.replace(
        "  pagination:\n    mode: query_param\n    param: page\n    start: 1\n    max_pages: 5\n",
        "  pagination:\n    mode: none\n    max_pages: 3\n",
    )
    assert "mode: none" in body and "max_pages: 3" in body  # the replace actually matched
    with pytest.raises(ConnectorError, match="max_pages"):
        parse_connector(body)


def test_build_list_urls_honours_pagination_mode_none() -> None:
    """Regression for review finding 3 (LOW), interpreter-side half:
    `build_list_urls` used to read only `max_pages`/`start`, never
    `pagination.mode`. `Pagination`'s own validator now refuses `mode: none`
    with `max_pages > 1` at *load* (see the sibling test above), but a
    connector built in-memory via `model_copy(update=...)` — as this test
    suite itself does elsewhere, e.g.
    `test_a_site_markup_change_is_a_single_field_edit` — does not re-run that
    validator, so the contradictory state can still exist on an object
    `build_list_urls` is asked to interpret. Without the fix, that object's
    default page count (`max_pages`, since no `page_count` override is
    given) would make `build_list_urls` emit the same URL repeatedly:
    duplicate requests, duplicate offers once T12 fetches them."""
    connector = parse_connector(VALID)
    assert connector.list.pagination.max_pages == 5  # the fixture's own default

    contradictory_pagination = connector.list.pagination.model_copy(
        update={"mode": "none", "param": None, "max_pages": 3}
    )
    contradictory_list = connector.list.model_copy(update={"pagination": contradictory_pagination})
    contradictory_connector = connector.model_copy(update={"list": contradictory_list})

    # No page_count override: the connector's own (contradictory) max_pages
    # must not leak through — mode: none means exactly one page.
    assert build_list_urls(contradictory_connector) == ["https://www.examplejobs.test/jobs?page=1"]

    # An explicit page_count override is still honoured as given — mode only
    # overrides the *default* derived from the connector's own max_pages.
    assert build_list_urls(contradictory_connector, page_count=2) == [
        "https://www.examplejobs.test/jobs?page=1",
        "https://www.examplejobs.test/jobs?page=2",
    ]


def test_a_query_key_repeated_with_a_fixed_value_is_refused_at_load() -> None:
    """T154. `?page=1&page={page}` under `param: page` holds the placeholder at
    exactly one position and under the right name, so every check that reads
    *where the placeholder sits* — routes 1-3's own validator — is satisfied.
    The request this issues nonetheless carries `page` twice, once fixed at
    `1`: `integral.pagination_capture.query_keys` reads a captured URL into a
    *set* of names, so a capture of either page's request still contains
    `page` and certifies a key no capture ever measured in the position that
    actually matters. Some servers honour the first occurrence, which pins
    every page this connector requests to page 1.

    The rule is over the query string's own grammar — not RFC 3986 §3.4, whose
    `query` ABNF (`*( pchar / "/" / "?" )`) states no `name=value` pair
    grammar at all and calls pairs only a frequent *usage*, but
    `application/x-www-form-urlencoded` (plus its historical `;` alternate,
    HTML 4.01 Appendix B.2.2 — the same ambiguity `urllib.parse.parse_qsl` itself grew
    a `separator` parameter over, CVE-2021-23336; see
    `connectors._QUERY_PAIR_SEPARATORS`) — so it is checked by **counting
    occurrences of the name** `pagination.param` holds, not by asking whether
    that name happens to spell `page`.
    Exercised here under a name that does not."""
    duplicated = VALID.replace(
        'url_pattern: "https://www.examplejobs.test/jobs?page={page}"',
        'url_pattern: "https://www.examplejobs.test/jobs?page=1&page={page}"',
    )
    assert "page=1&page={page}" in duplicated  # the replace actually matched
    with pytest.raises(ConnectorError, match="names 'page' 2 times"):
        parse_connector(duplicated)

    # Renamed throughout, so nothing about the refusal is keyed to the literal
    # spelling "page" — a duplicated `p` is refused exactly the same way.
    renamed = VALID.replace(
        'url_pattern: "https://www.examplejobs.test/jobs?page={page}"',
        'url_pattern: "https://www.examplejobs.test/jobs?p=1&p={page}"',
    ).replace("param: page", "param: p")
    assert "p=1&p={page}" in renamed and "param: p\n" in renamed
    with pytest.raises(ConnectorError, match="names 'p' 2 times"):
        parse_connector(renamed)

    # A duplicate under some OTHER key is not this rule's business: the
    # certifying key is the one `pagination.param` names, and a board that
    # happens to repeat an unrelated filter still has exactly one `page`.
    unrelated_duplicate = VALID.replace(
        'url_pattern: "https://www.examplejobs.test/jobs?page={page}"',
        'url_pattern: "https://www.examplejobs.test/jobs?tag=a&tag=b&page={page}"',
    )
    assert build_list_urls(parse_connector(unrelated_duplicate), page_count=2) == [
        "https://www.examplejobs.test/jobs?tag=a&tag=b&page=1",
        "https://www.examplejobs.test/jobs?tag=a&tag=b&page=2",
    ]


def test_a_single_page_key_still_loads() -> None:
    """The control for the test above: a `param` key that appears exactly
    once, holding the placeholder, is the ordinary shape and must keep
    loading — a check this aggressive would otherwise take the whole library
    down with it. `VALID` itself already is this shape; asserted directly so
    a future edit to the fixture cannot silently stop exercising it."""
    connector = parse_connector(VALID)
    assert connector.list.pagination.mode == "query_param"
    assert connector.list.pagination.param == "page"
    assert build_list_urls(connector, page_count=2) == [
        "https://www.examplejobs.test/jobs?page=1",
        "https://www.examplejobs.test/jobs?page=2",
    ]


# ---------------------------------------------------------------------------
# the selector grammar itself


def test_compile_selector_accepts_the_closed_vocabulary() -> None:
    tag_id_class_attr = compile_selector("div#main.job.featured[data-x]")
    assert tag_id_class_attr.tag == "div"
    assert tag_id_class_attr.id_ == "main"
    assert set(tag_id_class_attr.classes) == {"job", "featured"}
    assert tag_id_class_attr.attrs == (("data-x", None),)


@pytest.mark.parametrize(
    "css",
    [
        "",
        "div > span",
        "div span",
        "a[href^='https']",
        "__import__('os')",
        "div; DROP TABLE offers",
        "$(whoami)",
        "a:hover",
    ],
)
def test_compile_selector_rejects_anything_outside_the_grammar(css: str) -> None:
    with pytest.raises(ConnectorError):
        compile_selector(css)


def test_uppercase_tag_and_attribute_names_still_match_lowercased_markup() -> None:
    """Regression for review finding 1 (MEDIUM): `html.parser.HTMLParser`
    lowercases tag and attribute *names* while parsing (verified directly
    against the stdlib below), but `compile_selector` used to store them
    verbatim. A connector author writing `DIV.job-card` or `[DISABLED]` —
    exactly the kind of hand-edit this format exists to make safe for a
    non-programmer — got a selector that loaded without error and then
    matched nothing, ever: no exception at load, no exception at parse, just
    a silently empty result. Without the fix in `compile_selector`, this
    test's first two assertions fail because `select_first`/`select_all`
    return nothing for the uppercase-written selectors."""
    from html.parser import HTMLParser

    class _Probe(HTMLParser):
        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            self.seen_tag = tag
            self.seen_attrs = dict(attrs)

    probe = _Probe()
    probe.feed('<DIV DISABLED CLASS="Featured"></DIV>')
    assert probe.seen_tag == "div"  # tag name lowercased by the stdlib parser
    assert "disabled" in probe.seen_attrs  # attribute *name* lowercased too
    assert probe.seen_attrs["class"] == "Featured"  # attribute *value* untouched

    root = parse_html('<div class="Featured job-card" disabled>hi</div>')

    tag_selector = compile_selector("DIV")
    assert select_first(root, tag_selector) is not None

    attr_selector = compile_selector("[DISABLED]")
    assert select_first(root, attr_selector) is not None

    # Class names stay case-sensitive: HTML class matching is case-sensitive,
    # so an uppercase class in a selector must NOT be silently lowercased —
    # doing so would break a correctly-written connector instead of fixing a
    # broken one.
    assert select_first(root, compile_selector(".Featured")) is not None
    assert select_first(root, compile_selector(".featured")) is None

    # Attribute *values* stay case-sensitive too.
    other = parse_html('<div data-x="Foo"></div>')
    assert select_first(other, compile_selector('[data-x="Foo"]')) is not None
    assert select_first(other, compile_selector('[data-x="foo"]')) is None


# ---------------------------------------------------------------------------
# what the format does not cover


def test_a_javascript_rendered_page_yields_nothing_a_selector_can_reach() -> None:
    """The honest failure mode for a JS-rendered site: the markup a connector
    ever sees has no content for a selector to match, so parsing returns
    nothing rather than a wrong answer."""
    connector = parse_connector(VALID)
    js_only_shell = "<html><body><div id='app'></div></body></html>"
    assert parse_list_page(connector, js_only_shell) == []
    assert parse_detail_page(connector, js_only_shell) == {}


# ---------------------------------------------------------------------------
# staleness


def test_a_connector_not_verified_recently_is_reported_stale() -> None:
    connector = parse_connector(VALID)  # last_verified: 2026-08-01
    fresh = assess_staleness(connector, today=date(2026, 8, 15))
    assert fresh.stale is False
    assert fresh.reason is None

    old = assess_staleness(connector, today=date(2027, 2, 1), max_age_days=90)
    assert old.stale is True
    assert old.reason is not None
    assert "examplejobs_es" in old.reason


def test_a_stale_connector_returning_nothing_is_reported_not_silent() -> None:
    """The requirement in the payload's own words: "a connector that has not
    been verified since the site last changed is stale, and the tool should
    say so rather than quietly returning nothing." An empty page from a
    fresh connector says nothing is wrong; the same empty page from a stale
    one must carry a message."""
    connector = parse_connector(VALID)
    empty_html = "<html><body></body></html>"

    fresh_result = collect_listing(connector, empty_html, today=date(2026, 8, 15))
    assert fresh_result.items == ()
    assert fresh_result.stale is False
    assert fresh_result.message is None

    stale_result = collect_listing(connector, empty_html, today=date(2027, 2, 1), max_age_days=90)
    assert stale_result.items == ()
    assert stale_result.stale is True
    assert stale_result.message is not None
    assert "zero listings" in stale_result.message


# ---------------------------------------------------------------------------
# YAML loading is the safe loader, provably


def test_yaml_safe_load_is_the_only_loader_used() -> None:
    """`yaml.safe_load` refuses a `!!python/object` tag outright — asserted
    directly against the library primitive this module depends on, so a
    future edit that swapped in `yaml.load`/`yaml.unsafe_load` would break
    this test rather than silently reopening the hole."""
    with pytest.raises(yaml.YAMLError):
        yaml.safe_load("a: !!python/object/apply:os.system ['touch /tmp/pwned']")


# ---------------------------------------------------------------------------
# D-16 — a run with no connector for the candidate's market must say so


def _meta(country: str = "ES", site: str = "realboard.example.com") -> str:
    return yaml.safe_dump(
        {
            "site": site,
            "country": country,
            "language": "es",
            "maintainer": "@someone",
            "last_verified": "2026-08-01",
            "policy": {"listings": "public", "robots_txt": "respected", "authentication": "none"},
            "fixture": {"provenance": "sampled", "recorded": "2026-08-01"},
        }
    )


def _connector_yaml(name: str) -> str:
    """A minimal loadable `connector.yaml` for a package directory `<site>_<locale>`."""
    site, _, locale = name.rpartition("_")
    return (
        f"site: {site}\nlocale: {locale}\nversion: '1.0.0'\nlast_verified: '2026-08-01'\n"
        "list:\n"
        "  url_pattern: 'https://x.test/jobs?page={page}'\n"
        "  pagination:\n    mode: query_param\n    param: page\n    max_pages: 2\n"
        "  item: '.job'\n"
        "  fields:\n    text: {css: '.body'}\n"
    )


def _library(root: Path, **packages: str) -> Path:
    """A connector library on disk: package name -> its `meta.yaml` body.

    Each package also gets a loadable `connector.yaml`, because that is what
    makes it a package — metadata alone declares a maintainer, not a way to
    fetch anything. `_metadata_only` is how a test asks for the other case.
    """
    root.mkdir(parents=True, exist_ok=True)
    for name, meta in packages.items():
        package = root / name
        package.mkdir()
        (package / "meta.yaml").write_text(meta, encoding="utf-8")
        (package / "connector.yaml").write_text(_connector_yaml(name), encoding="utf-8")
    return root


def _metadata_only(root: Path, name: str, meta: str) -> Path:
    """A directory holding `meta.yaml` and nothing that can fetch."""
    package = root / name
    package.mkdir(parents=True, exist_ok=True)
    (package / "meta.yaml").write_text(meta, encoding="utf-8")
    return root


def test_sourcing_without_a_connector_says_so() -> None:
    """D-16's gate. `undisclosed_connectorless_sourcing == 0`.

    Every sourcing situation the installed library can put a candidate in
    either has a usable connector or comes with the disclosure the step spec
    requires — the absence stated, both remedies offered, and search results
    labelled as search results.
    """
    measured = connector_coverage.measure()
    assert measured["shortfalls"] == []
    assert measured["undisclosed_connectorless_sourcing"] == 0
    # Not a vacuous zero: the situations must actually have been probed, and
    # the one D-16 was filed from — a market nothing covers — must be among
    # them, disclosed rather than absent.
    assert measured["situations_probed"] >= 2
    connectorless = [r for r in measured["readings"] if r["connectorless"]]
    assert connectorless, "no connectorless situation was probed — the rule went unexercised"
    assert all(r["disclosed"] and r["discloses"] for r in connectorless)


def test_a_search_result_is_not_presented_as_a_connector_result() -> None:
    """The other half: what a general web search produced stays legible as
    that, in the record, after the disclosure has scrolled away.

    `source` is the only place an offer says where it came from, so the
    reserved name has to hold from both ends — the search path always stamps
    it, and no connector may claim it.
    """
    offer = build_search_offer(
        text="Se busca albañil en Bilbao. Jornada completa.",
        url="https://aggregator.example.com/ad/1",
        source_ref="query: albañil bilbao",
    )
    assert offer.source == SEARCH_SOURCE
    assert connector_coverage.offer_provenance(offer, ["examplejobs"]) == "search"

    from_connector = build_offer(
        parse_connector(VALID), detail_fields={"text": "Se busca programador."}
    )
    assert connector_coverage.offer_provenance(from_connector, ["examplejobs"]) == "connector"

    # And a connector cannot dress itself as the search path to reach the same
    # `source` from the other side.
    with pytest.raises(ConnectorError, match="reserved"):
        parse_connector(
            f"site: {SEARCH_SOURCE}\nlocale: en\nversion: '1.0.0'\n"
            "last_verified: '2026-01-01'\n"
            "list:\n  url_pattern: 'https://x.test/'\n"
            "  item: '.job'\n  fields:\n    text: {css: '.x'}\n"
        )


def test_an_offer_from_neither_path_is_not_read_as_a_connector_result() -> None:
    """The third answer, and the reason it exists: an offer whose source names
    no installed connector is `unattributed`, never `connector`. Reading the
    unknown as a connector result is how a model-written record would have
    passed itself off as a board's."""
    offer = build_search_offer(text="An advert from somewhere.").model_copy(
        update={"source": "infojobs"}
    )
    assert connector_coverage.offer_provenance(offer, ["examplejobs"]) == "unattributed"


def test_an_example_connector_is_not_counted_as_coverage(tmp_path: Path) -> None:
    """`examplejobs.test` is a worked example of the format, not a board. A
    library holding only examples covers nothing, and the reading says which
    packages were discounted rather than reporting an empty market."""
    library = _library(tmp_path / "connectors", examplejobs_es=_meta(site="examplejobs.test"))
    coverage = connector_coverage.assess_coverage("ES", directory=library)
    assert not coverage.covered
    assert coverage.example_only == ("examplejobs_es",)
    assert connector_coverage.disclosure(coverage)


def test_a_real_connector_for_the_market_is_coverage(tmp_path: Path) -> None:
    """The other side of the same rule — a usable package for the candidate's
    market means there is nothing to disclose, so the gate is not simply
    asserting that everything is always uncovered."""
    library = _library(tmp_path / "connectors", realboard_es=_meta())
    coverage = connector_coverage.assess_coverage("ES", directory=library)
    assert coverage.covered
    assert coverage.usable == ("realboard_es",)
    assert connector_coverage.disclosure(coverage) is None
    # A connector for one market is not coverage of another.
    assert not connector_coverage.assess_coverage("PT", directory=library).covered


def test_a_skill_that_stops_disclosing_fails_the_gate(tmp_path: Path) -> None:
    """The gate confirmed against the state D-16 was filed in: with the
    sourcing skill's Coverage section removed, every connectorless situation
    counts again. Without this, a zero would only mean the regexes matched
    something, not that they would notice the defect coming back."""
    steps = process_spec.load_steps()
    step = connector_coverage.sourcing_step(steps)
    assert step is not None
    skills = tmp_path / "skills" / step_skills.skill_dir_name(step)
    skills.mkdir(parents=True)
    original = (
        step_skills.DEFAULT_SKILLS_DIR / step_skills.skill_dir_name(step) / "SKILL.md"
    ).read_text(encoding="utf-8")
    stripped = original.split("## Coverage — say when nothing here covers this market")[0]
    assert stripped != original, "the section this test strips has been renamed"
    (skills / "SKILL.md").write_text(stripped, encoding="utf-8")

    measured = connector_coverage.measure(skills_dir=tmp_path / "skills")
    assert measured["undisclosed_connectorless_sourcing"] > 0
    assert measured["shortfalls"]


def test_a_library_that_cannot_be_read_records_minus_one(tmp_path: Path) -> None:
    """`-1`, never `0`. A gate that reports a clean pass on the strength of
    having looked at nothing is the inert gate this project keeps finding."""
    measured = connector_coverage.measure(directory=tmp_path / "gone")
    assert measured["undisclosed_connectorless_sourcing"] == -1
    assert measured["shortfalls"]

    empty = tmp_path / "connectors"
    empty.mkdir()
    assert connector_coverage.measure(directory=empty)["undisclosed_connectorless_sourcing"] == -1


def test_the_gate_stops_measuring_when_the_spec_drops_the_requirement(tmp_path: Path) -> None:
    """D-15's rule, applied here: if the step spec no longer requires the
    disclosure, this check is enforcing a policy the project has dropped. It
    records `-1` and says why, rather than a pass nobody asked for."""
    doc = tmp_path / "spec-v2-steps.md"
    doc.write_text("## Step 7 — Sourcing\n\nNothing about connectors.\n", encoding="utf-8")
    measured = connector_coverage.measure(steps_doc=doc)
    assert measured["undisclosed_connectorless_sourcing"] == -1
    assert not measured["rule_declared_in_step_spec"]


def test_the_gate_records_the_coverage_measurement_it_made(tmp_path: Path) -> None:
    """The evidence file carries what was measured, so `make evidence` has
    something to detect drift against."""
    written = tmp_path / "D-16.json"
    measured = connector_coverage.write_evidence(written)
    assert json.loads(written.read_text(encoding="utf-8")) == measured


def test_the_undeclared_market_is_attributed_to_no_package(tmp_path: Path) -> None:
    """`UNDECLARED_MARKET` means exactly that: no installed package declares
    it. An example that names a country explains *that* country being
    uncovered and nothing else, so it must not appear in the sentinel reading
    — evidence asserting a connection that does not exist is worse than
    evidence saying nothing.
    """
    library = _library(
        tmp_path / "connectors",
        examplejobs_es=_meta(site="examplejobs.test"),
        realboard_pt=_meta(country="PT"),
    )
    packages = connector_coverage.installed_packages(library)

    undeclared = connector_coverage.assess_coverage(None, packages)
    assert undeclared.market == connector_coverage.UNDECLARED_MARKET
    assert not undeclared.covered
    assert undeclared.usable == ()
    assert undeclared.example_only == ()
    assert connector_coverage.disclosure(undeclared)

    # The example still explains the market it does declare.
    assert connector_coverage.assess_coverage("ES", packages).example_only == ("examplejobs_es",)
    # And a package that declares no country is not swept in either.
    nameless = _metadata_only(tmp_path / "other", "mystery", yaml.safe_dump({"site": "who.test"}))
    assert (
        connector_coverage.assess_coverage(
            None, connector_coverage.installed_packages(nameless)
        ).example_only
        == ()
    )


def test_metadata_alone_is_not_coverage(tmp_path: Path) -> None:
    """`meta.yaml` says who maintains a package; `connector.yaml` is the only
    thing that can fetch anything. A directory of plausible metadata reporting
    as coverage would suppress the disclosure outright — D-16's own failure,
    reached through the back door — so a package counts only when the runtime
    could actually load it.
    """
    library = _metadata_only(tmp_path / "connectors", "fakeboard_es", _meta(site="fakeboard.com"))
    coverage = connector_coverage.assess_coverage("ES", directory=library)
    assert not coverage.covered
    assert coverage.usable == ()
    assert coverage.unreadable == ("fakeboard_es",)
    assert connector_coverage.disclosure(coverage)

    # A package whose connector.yaml contradicts its directory name cannot be
    # loaded at runtime either, so it is not coverage however good its meta is.
    misnamed = tmp_path / "misnamed" / "realboard_es"
    misnamed.mkdir(parents=True)
    (misnamed / "meta.yaml").write_text(_meta(), encoding="utf-8")
    (misnamed / "connector.yaml").write_text(_connector_yaml("otherboard_en"), encoding="utf-8")
    assert not connector_coverage.assess_coverage("ES", directory=tmp_path / "misnamed").covered


# ---------------------------------------------------------------------------
# the JSON route
#
# Several boards keep their cleanest data in JSON and render a messier HTML view
# of the same facts. These tests are written against schema.org's `JobPosting`
# shape — the thing actually on the page — and they lean on the *fail-open*
# side, because a path that quietly resolves to the wrong node is worse than one
# that resolves to nothing: `build_offer` turns any salary key into
# `Salary(stated=True)`.

JOB_POSTING = json.dumps(
    {
        "@context": "https://schema.org",
        "@type": "JobPosting",
        "title": "Mid Data Platform Engineer",
        "description": "We build data pipelines.",
        "employmentType": "FULL_TIME",
        "baseSalary": {
            "@type": "MonetaryAmount",
            "currency": "PLN",
            "value": {
                "@type": "QuantitativeValue",
                "unitText": "MONTH",
                "minValue": 15000,
                "maxValue": 21500,
            },
        },
        "hiringOrganization": {"@type": "Organization", "name": "QED.ai"},
        "jobLocation": {
            "@type": "Place",
            "address": {
                "@type": "PostalAddress",
                "addressCountry": "PL",
                "addressLocality": "Warszawa",
            },
        },
    }
)
BREADCRUMBS = json.dumps(
    {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [{"name": "Python"}],
    }
)


def _ld(*blocks: str) -> str:
    body = "".join(f'<script type="application/ld+json">{b}</script>' for b in blocks)
    return f"<html><head>{body}</head><body><p>rendered later</p></body></html>"


JSON_DETAIL_CONNECTOR = """
site: jsonboard
locale: en
version: "1.0.0"
last_verified: "2026-08-30"
list:
  url_pattern: "https://jsonboard.test/jobs"
  from_json:
    embedded_in: 'script[type="application/ld+json"]'
    match:
      "@type": CollectionPage
    items: hasPart
    fields:
      detail_url: url
detail:
  from_json:
    embedded_in: 'script[type="application/ld+json"]'
    match:
      "@type": JobPosting
    fields:
      title: title
      text: description
      company: hiringOrganization.name
      salary_min: baseSalary.value.minValue
      salary_max: baseSalary.value.maxValue
      salary_currency: baseSalary.currency
      salary_period: baseSalary.value.unitText
      location_raw: jobLocation.address.addressLocality
      location_country: jobLocation.address.addressCountry
"""


@pytest.mark.parametrize(
    "path",
    [
        "title",
        "baseSalary.value.minValue",
        "hiringOrganization.name",
        "@type",
        "a-b.c_d",
    ],
)
def test_a_json_path_of_plain_dotted_keys_compiles(path: str) -> None:
    assert compile_path(path)


@pytest.mark.parametrize(
    "path",
    [
        "",
        "a[0]",
        "a.*",
        "a..b",
        "a.",
        ".a",
        "a b",
        "a['b']",
        "$.a",
        "a/b",
        "__class__.__mro__",
        "a()",
    ],
)
def test_a_json_path_outside_the_grammar_is_refused(path: str) -> None:
    """The same 'too small to smuggle anything through' rule as the selector
    grammar: refusal is a whole-string match, never an evaluator."""
    if path == "__class__.__mro__":
        # It matches the grammar's shape, and that is fine — it is looked up as
        # two ordinary dict keys and finds nothing. Nothing is ever `getattr`ed.
        assert dig({"a": 1}, compile_path(path)) is None
        return
    with pytest.raises(ConnectorError):
        compile_path(path)


# Every path `connectors/justjoin_en/connector.yaml` declares on its detail
# route, with the value the schema.org document above holds at it. This is the
# audit that is independent of the connector file: `check_fixture` proves the
# package parses *its own* fixture, which a mistyped path can still do by
# resolving to nothing on a board that often omits the field. Here the document
# is known and every declared path must land on its known value.
#
# It covered `minValue` and `hiringOrganization.name` and nothing else, so a
# path wrong for the ceiling, the currency, the period or either half of the
# location would have gone unnoticed — and a salary with a floor and no ceiling
# is exactly the shape this route was built to stop (#260 review).
JUSTJOIN_DECLARED_PATHS = {
    "title": "Mid Data Platform Engineer",
    "description": "We build data pipelines.",
    "hiringOrganization.name": "QED.ai",
    "baseSalary.value.minValue": "15000",
    "baseSalary.value.maxValue": "21500",
    "baseSalary.currency": "PLN",
    "baseSalary.value.unitText": "MONTH",
    "jobLocation.address.addressLocality": "Warszawa",
    "jobLocation.address.addressCountry": "PL",
}


@pytest.mark.parametrize(("path", "expected"), sorted(JUSTJOIN_DECLARED_PATHS.items()))
def test_dig_returns_the_scalar_at_the_end_of_the_path(path: str, expected: str) -> None:
    assert dig(json.loads(JOB_POSTING), compile_path(path)) == expected


def test_the_path_audit_covers_every_path_the_shipped_connector_declares() -> None:
    """An audit that lags the connector it audits is not an audit.

    Two of the nine paths were covered when this was written, so the table is
    pinned against the shipped file rather than left to be extended by whoever
    remembers. A new field on justjoin's detail route fails here until it has a
    known-value assertion above.
    """
    shipped = yaml.safe_load(
        (_CONNECTOR_LIBRARY / "justjoin_en" / "connector.yaml").read_text(encoding="utf-8")
    )
    declared = set(shipped["detail"]["from_json"]["fields"].values())
    assert declared == set(JUSTJOIN_DECLARED_PATHS)


@pytest.mark.parametrize(
    "path",
    [
        "baseSalary",
        "baseSalary.value",
        "hiringOrganization",
        "jobLocation.address",
        "missing",
        "baseSalary.missing.minValue",
    ],
)
def test_dig_treats_a_container_or_a_miss_as_no_value(path: str) -> None:
    """Landing on an object must read as *absent*, not as `str({...})`.

    This is the fail-open case the whole route is shaped around: a salary key
    holding a Python repr still makes `build_offer` construct
    `Salary(stated=True)`, so the candidate is told the employer stated a wage
    when nobody stated anything.
    """
    assert dig(json.loads(JOB_POSTING), compile_path(path)) is None


def test_dig_refuses_a_boolean() -> None:
    """JSON's `true` is not a title, a body or a wage."""
    assert dig({"remote": True}, compile_path("remote")) is None
    assert dig({"n": 0}, compile_path("n")) == "0"


# ---------------------------------------------------------------------------
# T118 — array indexing in the shared path resolver.
#
# The document below holds one of every shape the grammar must answer for, and
# the tests read the answers off the GRAMMAR: an index segment names element N
# of a sequence and nothing else, the first segment is always a key, and
# landing on a container is still a miss.

ARRAY_DOCUMENT = {
    "locations": ["Marbella, Espa\u00f1a", "Madrid, Espa\u00f1a"],
    "empty": [],
    "offices": [{"city": "Barcelona"}],
    "counts": {"0": "seven"},
    "nested": {"tags": ["alpha"]},
}


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("locations.0", "Marbella, Espa\u00f1a"),
        ("locations.1", "Madrid, Espa\u00f1a"),
        ("offices.0.city", "Barcelona"),
        ("nested.tags.0", "alpha"),
    ],
)
def test_an_index_segment_reads_the_element_it_names(path: str, expected: str) -> None:
    assert dig(ARRAY_DOCUMENT, compile_path(path)) == expected


@pytest.mark.parametrize(
    ("path", "why"),
    [
        ("locations.2", "index past the end"),
        ("locations.9999", "far past the end, and still not an exception"),
        ("empty.0", "an empty array has no element 0 — getmanfred's remote offers"),
        ("locations", "the array itself is a container, which indexing does not change"),
        ("offices.0", "the element is an object, so `str({...})` never reaches build_offer"),
        ("counts.0", 'a mapping key spelled "0" is not element 0'),
        ("locations.0.0", "a string is not a sequence to index into"),
        ("nested.0", "an object is not indexable"),
        ("locations.1.5", "not a decimal index: two segments, and the second reads a string"),
    ],
)
def test_an_index_that_names_no_element_is_absent_rather_than_invented(path: str, why: str) -> None:
    """Every one of these is fail-closed, and that is the direction that matters
    for `location_raw`: a missing city is a gap the candidate can see, while
    `M` or `{'city': 'Barcelona'}` is a place that is simply wrong."""
    assert dig(ARRAY_DOCUMENT, compile_path(path)) is None, why


@pytest.mark.parametrize(
    "path",
    [
        "locations.-1",
        "locations.01",
        "locations[0]",
        "locations.1_0",
        "locations.+1",
        "0",
        "0.name",
    ],
)
def test_a_spelling_the_index_grammar_does_not_have_is_refused_at_load(path: str) -> None:
    """The refusals are the decision T118 actually makes. `-1` would wrap to the
    last element, `01` would be a second spelling of `0`, brackets are a syntax
    this grammar has no room for, and a bare leading index is `str.format`'s
    positional syntax — which `compile_url_template` refuses a `{0}` slot for."""
    with pytest.raises(ConnectorError):
        compile_path(path)


def test_a_container_path_still_reads_its_array_and_an_index_reads_into_it() -> None:
    """`dig_container` and `dig` keep their opposite acceptances after T118."""
    assert dig_container(ARRAY_DOCUMENT, compile_path("locations")) == [
        "Marbella, Espa\u00f1a",
        "Madrid, Espa\u00f1a",
    ]
    assert dig_container({"a": [["x"]]}, compile_path("a.0")) == ["x"]
    assert dig_container(ARRAY_DOCUMENT, compile_path("locations.0")) == []


def test_a_null_or_a_boolean_inside_an_array_is_not_a_value() -> None:
    assert dig({"maybe": [None]}, compile_path("maybe.0")) is None
    assert dig({"flags": [True]}, compile_path("flags.0")) is None
    assert dig({"figures": [50000]}, compile_path("figures.0")) == "50000"


def test_marbella_survives_into_a_parsed_offer() -> None:
    """The end of the journey T118 exists for: the board publishes the city in
    an array, and it reaches `Offer.location.raw`.

    The candidate this tool is built for is constrained to Barcelona with
    `relocation.willingness: "no"`, so the city is what decides whether an
    offer is reachable at all. Before this, a Manfred offer carried a remote
    percentage and no place.
    """
    package = _CONNECTOR_LIBRARY / "getmanfred_es"
    connector = load_connector(package / "connector.yaml")
    rows = parse_list_page(
        connector, (package / "fixture" / "list.html").read_text(encoding="utf-8")
    )
    row = next(r for r in rows if r.get("location_raw") == "Marbella, Espa\u00f1a")
    offer = build_offer(
        connector,
        list_fields=row,
        detail_fields={"text": "A body long enough to be an advert." * 3},
        url=row["detail_url"],
    )
    assert offer.location is not None
    assert offer.location.raw == "Marbella, Espa\u00f1a"
    assert offer.location.remote == "40"


def test_an_empty_locations_array_yields_no_location_raw() -> None:
    """`"locations": []` — the fully-remote offers — must yield nothing, not an
    empty string and not an exception. Absent beats invented: `location_remote`
    already says what those offers are."""
    package = _CONNECTOR_LIBRARY / "getmanfred_es"
    connector = load_connector(package / "connector.yaml")
    listing = (package / "fixture" / "list.html").read_text(encoding="utf-8")
    assert '"locations": []' in listing or '"locations":[]' in listing
    rows = parse_list_page(connector, listing)
    row = next(r for r in rows if r["title"] == "Scala developer")
    assert "location_raw" not in row
    offer = build_offer(
        connector,
        list_fields=row,
        detail_fields={"text": "A body long enough to be an advert." * 3},
        url=row["detail_url"],
    )
    assert offer.location is not None
    assert offer.location.raw is None
    assert offer.location.remote == "100"


def test_every_array_path_contract_holds() -> None:
    """T118's gate, run as a test as well as recorded as evidence."""
    assert array_path_defects() == []


def test_the_array_path_table_is_at_or_above_its_floor() -> None:
    """A zero over a shrunken table says nothing, so the floor is asserted here
    as well as reported as `gate_status` — the `naming.MINIMUM_SCANNED` shape."""
    assert len(ARRAY_PATH_CONTRACTS) >= MINIMUM_ARRAY_PATH_CONTRACTS
    assert measure_array_paths()["gate_status"] == "measured"


def test_a_shrunken_array_path_table_reports_unmeasured_rather_than_a_clean_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The denominator's whole job. With one pair evaluated the record must not
    read as a pass, and `_main` must exit 1 — not the 3 `make evidence` records
    as `unmeasured (recorded)` and continues past (#297, #309)."""
    monkeypatch.setattr(connectors.probes, "ARRAY_PATH_CONTRACTS", ARRAY_PATH_CONTRACTS[:1])
    measured = measure_array_paths()
    assert measured["connector_array_paths_misresolved"] == 0
    assert measured["gate_status"] == "unmeasured"
    assert measured["reasons"]


def test_the_array_path_record_is_written_from_what_was_measured(tmp_path: Path) -> None:
    written = write_array_path_evidence(tmp_path / "T118.json")
    on_disk = json.loads((tmp_path / "T118.json").read_text(encoding="utf-8"))
    assert on_disk == written
    assert on_disk["connector_array_path_pairs_at_least"] == MINIMUM_ARRAY_PATH_CONTRACTS


def test_dig_container_wants_an_array_and_a_scalar_is_the_miss() -> None:
    assert dig_container({"hasPart": [{"url": "/a"}]}, compile_path("hasPart")) == [{"url": "/a"}]
    assert dig_container({"hasPart": "not a list"}, compile_path("hasPart")) == []
    assert dig_container({}, compile_path("hasPart")) == []


def test_a_json_list_page_reads_its_items_out_of_the_embedded_document() -> None:
    connector = parse_connector(JSON_DETAIL_CONNECTOR)
    page = _ld(
        BREADCRUMBS,
        json.dumps(
            {
                "@type": "CollectionPage",
                "hasPart": [
                    {"url": "https://jsonboard.test/job/1"},
                    {"url": "https://jsonboard.test/job/2"},
                ],
            }
        ),
    )
    assert parse_list_page(connector, page) == [
        {"detail_url": "https://jsonboard.test/job/1"},
        {"detail_url": "https://jsonboard.test/job/2"},
    ]


def test_match_picks_the_right_document_when_a_page_carries_several() -> None:
    """A page serving a BreadcrumbList beside its JobPosting must not have the
    breadcrumbs read as the advert."""
    connector = parse_connector(JSON_DETAIL_CONNECTOR)
    record = parse_detail_page(connector, _ld(BREADCRUMBS, JOB_POSTING))
    assert record["title"] == "Mid Data Platform Engineer"
    assert record["company"] == "QED.ai"


def test_one_broken_json_block_does_not_lose_the_others() -> None:
    connector = parse_connector(JSON_DETAIL_CONNECTOR)
    record = parse_detail_page(connector, _ld("{not json,", JOB_POSTING))
    assert record["title"] == "Mid Data Platform Engineer"


def test_a_json_salary_reaches_the_offer_as_real_numbers() -> None:
    """The point of the route: `minValue` is a number, so nothing has to be
    split out of a string, and `Salary` carries figures rather than a `stated`
    flag with nothing behind it.

    `unitText` arrives as schema.org's `"MONTH"` and is normalised to `"month"`
    (T170) — `build_offer` maps every board's own period word onto
    `offers.SalaryPeriod` before a `Salary` is ever built, which is also what
    lets a candidate's `year`/`month` pay floor compare against it at all."""
    connector = parse_connector(JSON_DETAIL_CONNECTOR)
    offer = build_offer(
        connector,
        detail_fields=parse_detail_page(connector, _ld(JOB_POSTING)),
        url="https://jsonboard.test/job/1",
    )
    assert offer.salary is not None
    assert (offer.salary.min, offer.salary.max) == (15000.0, 21500.0)
    assert (offer.salary.currency, offer.salary.period) == ("PLN", "month")
    assert offer.salary.stated is True


def test_a_salary_path_that_lands_on_the_object_produces_no_salary_at_all() -> None:
    """Rather than `Salary(stated=True, min=None, max=None)` — the failure this
    library has already hit six times with unsplittable HTML strings."""
    connector = parse_connector(
        JSON_DETAIL_CONNECTOR.replace(
            "salary_min: baseSalary.value.minValue", "salary_min: baseSalary"
        )
        .replace("      salary_max: baseSalary.value.maxValue\n", "")
        .replace("      salary_currency: baseSalary.currency\n", "")
        .replace("      salary_period: baseSalary.value.unitText\n", "")
    )
    offer = build_offer(
        connector,
        detail_fields=parse_detail_page(connector, _ld(JOB_POSTING)),
        url="https://jsonboard.test/job/1",
    )
    assert offer.salary is None


def test_a_json_document_is_never_evaluated() -> None:
    """`json.loads` cannot construct an object, so a string that looks like code
    stays a string. The YAML loader's `!!python/…` route is closed the same way
    (`yaml.safe_load`) — this is the JSON half of the same promise."""
    connector = parse_connector(JSON_DETAIL_CONNECTOR)
    hostile = json.dumps(
        {"@type": "JobPosting", "title": "__import__('os').system('id')", "description": "body"}
    )
    record = parse_detail_page(connector, _ld(hostile))
    assert record["title"] == "__import__('os').system('id')"


def test_a_page_that_declares_both_routes_is_refused() -> None:
    both = JSON_DETAIL_CONNECTOR.replace(
        "  from_json:\n    embedded_in: 'script[type=\"application/ld+json\"]'\n"
        '    match:\n      "@type": CollectionPage\n    items: hasPart\n'
        "    fields:\n      detail_url: url\n",
        '  item: ".card"\n  fields:\n    detail_url:\n      css: "a.link"\n      attr: href\n'
        "  from_json:\n    embedded_in: 'script[type=\"application/ld+json\"]'\n"
        '    match:\n      "@type": CollectionPage\n    items: hasPart\n'
        "    fields:\n      detail_url: url\n",
    )
    with pytest.raises(ConnectorError, match="exactly one"):
        parse_connector(both)


def test_a_list_page_json_source_must_name_its_items() -> None:
    with pytest.raises(ConnectorError, match="items is required"):
        parse_connector(JSON_DETAIL_CONNECTOR.replace("    items: hasPart\n", "", 1))


def test_a_detail_page_json_source_may_not_name_items() -> None:
    with pytest.raises(ConnectorError, match="items is not allowed"):
        parse_connector(
            JSON_DETAIL_CONNECTOR.replace(
                '    match:\n      "@type": JobPosting\n',
                '    match:\n      "@type": JobPosting\n    items: results\n',
            )
        )


def test_a_json_field_outside_the_offer_vocabulary_is_refused() -> None:
    with pytest.raises(ConnectorError, match="api_key"):
        parse_connector(
            JSON_DETAIL_CONNECTOR.replace(
                "      title: title\n", "      api_key: token\n      title: title\n"
            )
        )


def test_a_json_host_selector_outside_the_grammar_is_refused() -> None:
    with pytest.raises(ConnectorError):
        parse_connector(
            JSON_DETAIL_CONNECTOR.replace(
                "embedded_in: 'script[type=\"application/ld+json\"]'",
                'embedded_in: "head > script"',
            )
        )


def test_the_root_path_names_a_document_that_is_itself_the_array() -> None:
    """An API whose response *is* the list of adverts has no key to name."""
    assert compile_path("$") == ()
    assert dig_container([{"url": "/a"}, {"url": "/b"}], compile_path("$")) == [
        {"url": "/a"},
        {"url": "/b"},
    ]
    # …and it is still a miss when the document is not an array.
    assert dig_container({"jobs": []}, compile_path("$")) == []


def test_item_alone_beside_from_json_is_refused() -> None:
    """The gap CodeRabbit found on #259: `item` without `fields` read as "no
    markup route", so the exclusivity check passed and the declared selector
    was silently ignored in favour of the JSON one."""
    both = JSON_DETAIL_CONNECTOR.replace(
        "  from_json:\n    embedded_in:", '  item: ".card"\n  from_json:\n    embedded_in:', 1
    )
    with pytest.raises(ConnectorError, match="exactly one"):
        parse_connector(both)


def test_fields_alone_beside_from_json_is_refused() -> None:
    both = JSON_DETAIL_CONNECTOR.replace(
        "  from_json:\n    embedded_in:",
        '  fields:\n    title:\n      css: "h2.t"\n  from_json:\n    embedded_in:',
        1,
    )
    with pytest.raises(ConnectorError, match="exactly one"):
        parse_connector(both)


def test_the_markup_route_needs_both_halves() -> None:
    """And `item` alone with no `from_json` at all is not a working page either
    — it selects containers nothing is read out of."""
    with pytest.raises(ConnectorError, match="needs both"):
        parse_connector(
            """
site: halfaroute
locale: en
version: "1.0.0"
last_verified: "2026-08-30"
list:
  url_pattern: "https://halfaroute.test/jobs"
  item: ".card"
detail:
  fields:
    text:
      css: "div.body"
"""
        )


def test_an_embedded_document_is_read_unchanged() -> None:
    """`text_content` collapses runs of whitespace, which is right for prose
    read out of markup and wrong for a `<script>` holding JSON: whitespace
    between tokens does not matter, whitespace *inside a string value* does,
    and an advert body is a string value.

    Caught by review on the PR that introduced this route — the first
    implementation reflowed every body it parsed.
    """
    connector = parse_connector(JSON_DETAIL_CONNECTOR)
    body = "Line one.\n\nLine  two with  double  spaces, and a trailing run.   "
    posting = json.dumps({"@type": "JobPosting", "title": "T", "description": body})
    record = parse_detail_page(connector, _ld(posting))
    assert record["text"] == body


def test_raw_text_concatenates_and_text_content_still_collapses() -> None:
    node = parse_html("<div><span>a  b</span>\n<span>c   d</span></div>")
    div = select_first(node, compile_selector("div"))
    assert div is not None
    assert div.raw_text() == "a  b\nc   d"
    assert div.text_content() == "a b c d"


def test_an_ampersand_in_an_embedded_document_survives() -> None:
    """HTMLParser treats `script` as CDATA, so `&amp;` inside the JSON is not
    decoded on the way in and `json.loads` sees what the board sent."""
    connector = parse_connector(JSON_DETAIL_CONNECTOR)
    posting = json.dumps({"@type": "JobPosting", "title": "T", "description": "R&amp;D at AT&T"})
    record = parse_detail_page(connector, _ld(posting))
    assert record["text"] == "R&amp;D at AT&T"


# ---------------------------------------------------------------------------
# T89 — a board whose search is a POST


# A board whose search is a POST — read from
# `tests/fixtures/connectors/post_board.yaml` rather than written inline, so
# this suite and T89's acceptance gate exercise the same bytes rather than two
# copies that can drift apart.
POST_BOARD = (_FIXTURES / "post_board.yaml").read_text(encoding="utf-8")

# The one line every adversarial case below swaps out.
PAGE_LINE = '    Page: "{page}"'
KEYWORD_LINE = "    Keyword: python"


def post_board(old: str, new: str) -> str:
    """`POST_BOARD` with one line swapped — one edit per adversarial case."""
    assert old in POST_BOARD, old
    return POST_BOARD.replace(old, new)


@pytest.mark.parametrize(
    "written", ["01234", "12:30:00", "0x1F", "yes", "on", "NO", "1_000", "~", "+5"]
)
def test_an_unquoted_body_json_scalar_yaml_would_rewrite_is_refused(written: str) -> None:
    """`yaml.safe_load` is YAML 1.1: `01234` is 668, `12:30:00` is 45000, `yes`
    is True. The body would go out as something other than what the file says."""
    with pytest.raises(ConnectorError, match="quote them"):
        parse_connector(post_board(KEYWORD_LINE, f"    Keyword: {written}"))


@pytest.mark.parametrize("written", ["'01234'", '"12:30:00"', "'yes'", "0", "-12", "2.5", "true"])
def test_a_quoted_or_json_exact_body_json_scalar_is_kept(written: str) -> None:
    connector = parse_connector(post_board(KEYWORD_LINE, f"    Keyword: {written}"))
    assert connector.list.body_json is not None
    assert connector.list.body_json["Keyword"] == yaml.safe_load(written)


def test_a_list_page_may_declare_a_post_method_and_a_literal_body() -> None:
    """T89's first property. A board whose search is a POST is expressible:
    the method is declared, the body is declared as data, and the engine
    issues both. `Content-Type` follows from the body's declared form rather
    than being a third thing to get wrong — there is no header field in the
    schema for a connector to set, which is also what keeps "a connector may
    not carry a credential" true of the transport."""
    connector = parse_connector(POST_BOARD)
    assert connector.list.method == "POST"
    assert connector.list.body_json == {
        "Keyword": "python",
        "ResultsPerPage": 25,
        "Page": "{page}",
    }

    requests = build_list_requests(connector)
    assert len(requests) == 3
    first = requests[0]
    assert first.method == "POST"
    assert first.url == "https://boards.test/Search/ExecuteSearch"
    assert first.headers == {"Content-Type": JSON_CONTENT_TYPE}
    assert isinstance(first.body, bytes) and first.body

    # The default did not move: a connector that says nothing is a GET with no
    # body and no headers, exactly as before T89.
    plain = build_list_requests(parse_connector(VALID))[0]
    assert (plain.method, plain.body, plain.headers) == ("GET", None, {})

    # A POST board's pages are the *same* URL — which is why `build_list_urls`
    # alone stopped being enough and this seam exists at all.
    assert len({request.url for request in requests}) == 1
    assert len({request.body for request in requests}) == 3


def test_a_templated_request_body_is_refused_at_load() -> None:
    """T89's contract for a literal body, case by case, each derived from the
    task text rather than from what the code happens to do.

    "Literal body" and "substitute the page" are only compatible because the
    exception is written down: one placeholder, `{page}`, only as a complete
    value, only in a value. Everything else is refused at load — the posture
    `url_pattern` already takes, and what stops general templating coming back
    one convenience at a time."""
    refused = {
        # A brace in the middle of a string. The task allows either passing it
        # through untouched or refusing; this implementation refuses, because
        # a brace that quietly does nothing is indistinguishable from a
        # placeholder that silently stopped working.
        "an interpolated string": '    Page: "page {page} of many"',
        # A brace anywhere else at all.
        "a stray opening brace": '    Page: "{page}"\n    Note: "a{b"',
        "a stray closing brace": '    Page: "{page}"\n    Note: "a}b"',
        # A key may not be a placeholder: only values substitute, and a body
        # whose *shape* varies by page is not a literal body.
        "a placeholder as a key": '    "{page}": 1',
        "a brace inside a key": "    Pa{ge}: 1",
        # Nested, because a walk that only looked at the top level would let
        # every one of these through.
        "a template nested in an object": '    Page: "{page}"\n    Filters:\n      q: "{query}"',
        "a template nested in an array": '    Page: "{page}"\n    Tags:\n      - "{page}x"',
        # `str.format`'s attribute-traversal surface, which is the reason
        # `url_pattern` refuses braces in the first place.
        "an attribute traversal": '    Page: "{0.__class__.__mro__}"',
    }
    for label, replacement in refused.items():
        with pytest.raises(ConnectorError, match="body_json") as raised:
            parse_connector(post_board(PAGE_LINE, replacement))
        assert "brace" in str(raised.value), label

    # The one form that is *not* refused, so the block above is not simply
    # "every body is refused": a whole-value placeholder, and strings carrying
    # no brace at all.
    assert parse_connector(POST_BOARD).list.body_json is not None


def test_the_page_placeholder_substitutes_as_a_json_number() -> None:
    """The substitution is on the parsed structure, never on the serialised
    text, so `"{page}"` becomes a JSON *number* and the body's shape cannot
    vary by page. Asserting only that the literal `{page}` is gone would pass
    a body that dropped the field, or set it to the wrong page, or set it to
    the string `"1"` — so name the field, the value and the type."""
    connector = parse_connector(POST_BOARD)
    requests = build_list_requests(connector)
    field_name = connector.list.pagination.param
    assert field_name is not None

    for offset, request in enumerate(requests):
        assert request.body is not None
        paged = json.loads(request.body.decode("utf-8"))
        assert field_name in paged
        assert paged[field_name] == connector.list.pagination.start + offset
        assert type(paged[field_name]) is int
        assert "{page}" not in json.dumps(paged)
        # Every other value is passed through unchanged — the placeholder is
        # the only thing that moves, and nothing is added or dropped.
        assert paged["Keyword"] == "python"
        assert paged["ResultsPerPage"] == 25
        assert sorted(paged) == ["Keyword", "Page", "ResultsPerPage"]

    # `start` is honoured, not assumed to be 1.
    from_zero = parse_connector(POST_BOARD.replace("start: 1", "start: 0"))
    body = build_list_requests(from_zero)[0].body
    assert body is not None
    assert json.loads(body.decode("utf-8"))["Page"] == 0


def test_the_post_search_the_ledger_recorded_is_expressible_as_a_connector() -> None:
    """T89's third property, and the one the other two cannot supply: a real
    board, not a string this file wrote.

    `connectors/ruled-out.yaml` carries usajobs.gov under `corrected` with a
    measured `retest:` command — a bare `curl -X POST` under this tool's own
    product token, no key and no cookie, that returned 25 rows. The engine's
    request is compared against *that*, field by field. A test asserting "the
    POST I built is the POST I meant" would prove nothing; the curl line was
    written before this code existed, from a response nobody here produced."""
    posts, scanned = connector_transport.recorded_post_boards()
    assert scanned >= connector_transport.MINIMUM_LEDGER_ENTRIES
    assert [recorded.site for recorded in posts] == ["usajobs.gov"]

    recorded = posts[0]
    assert recorded.url == "https://www.usajobs.gov/Search/ExecuteSearch"
    assert recorded.headers["Content-Type"] == "application/json"
    assert json.loads(recorded.body or "") == {"Keyword": "python", "ResultsPerPage": 25}
    assert connector_transport.why_unreadable(recorded) == []


def test_the_usajobs_package_parses_its_fixture_to_offers() -> None:
    """T89's third property, against the board the task was written for.

    usajobs.gov is the live example the ledger carries: a POST search, no key
    and no cookie, that nothing in this repository could reach. The package is
    here now, and this asserts the whole path — the request the engine issues,
    the rows its recorded response parses to, and an `Offer` built from one of
    them — because each of those can be green while the others are broken.

    The salary assertions are the ones with teeth. `connectors/ruled-out.yaml`
    test 4 exists because remoteok stamped ONE invented band onto 48 of 50
    adverts, and ticjob and weworkremotely both publish a sentinel zero that a
    naive reader coerces into "the employer stated 0". So this counts the
    spread rather than checking that a number arrived."""
    package = _CONNECTOR_LIBRARY / "usajobs_en"
    connector = load_connector(package)

    # The request. A POST, a JSON body, and exactly the body that was measured
    # — `connectors/ruled-out.yaml`'s `retest` line and `probe/captured.json`
    # both record `{"Keyword":"python","ResultsPerPage":25}`; T152 captured page
    # 2 live, so `Page` is a real key again and the engine issues exactly the two
    # pages whose requests were captured or are the first page.
    requests = build_list_requests(connector)
    assert len(requests) == 2, "a page nobody captured is a page this connector may not fetch"
    request = requests[0]
    assert request.method == "POST"
    assert request.url == "https://www.usajobs.gov/Search/ExecuteSearch"
    assert request.headers == {"Content-Type": JSON_CONTENT_TYPE}
    assert request.body is not None
    assert json.loads(request.body.decode("utf-8")) == {
        "Keyword": "python",
        "ResultsPerPage": 25,
        "Page": 1,
    }

    rows = parse_list_page(connector, (package / "fixture" / "list.html").read_text("utf-8"))
    assert len(rows) == 25
    for row in rows:
        assert row["title"]
        assert row["company"]
        assert row["detail_url"].startswith("https://www.usajobs.gov")

    # The salary spread, over every row and not a sample. A board publishing
    # one figure everywhere is publishing a sentinel, and mapping it would
    # stamp an invented wage across the whole board.
    minimums = [row["salary_min"] for row in rows if "salary_min" in row]
    assert len(minimums) == len(rows), "a row with no MinimumRange"
    assert len(set(minimums)) >= 10, sorted(set(minimums))
    assert all(float(value) > 0 for value in minimums), "a sentinel zero"
    assert max(float(v) for v in minimums) > 3 * min(float(v) for v in minimums)
    # "Starting at $X" is a floor. Nothing may invent the other end of it.
    assert not any("salary_max" in row for row in rows)

    # The detail page, which is where the advert body comes from — a list row
    # carries none, so a connector without this block could not produce `text`
    # at all and `_something_produces_the_offer_text` would refuse it.
    detail = parse_detail_page(connector, (package / "fixture" / "detail.html").read_text("utf-8"))
    assert detail["title"] == "Python Developer"
    assert "Duties" in detail["text"]

    offer = build_offer(
        connector,
        list_fields=rows[0],
        detail_fields=detail,
        url=rows[0]["detail_url"],
        source_ref=f"{connector.site}:{connector.locale}",
    )
    assert offer.salary is not None
    assert offer.salary.min == 143913.0
    assert offer.salary.max is None, "the board states a floor, never a range"
    assert offer.language == "en"


def test_the_transport_gate_reports_a_post_the_engine_cannot_issue() -> None:
    """The measurement has teeth, which a clean zero on its own never shows.

    A board whose search is a form POST is *not* readable by this engine — the
    only body form the schema declares is JSON — and the gate must say so
    rather than reporting the zero it reports for a board it can read."""
    form_post = connector_transport.RecordedRequest(
        site="formboard.test",
        url="https://formboard.test/search",
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        body='{"q": "python"}',
    )
    reasons = connector_transport.why_unreadable(form_post)
    assert reasons and all(reason.startswith("formboard.test:") for reason in reasons)

    assert connector_transport.why_refused(form_post) == []

    # And the plain JSON POST the engine *can* issue reports nothing, so the
    # case above is a discrimination and not a matcher that says no to
    # everything.
    fine = connector_transport.RecordedRequest(
        site="other.test",
        url="https://other.test/search",
        method="POST",
        headers={"Content-Type": JSON_CONTENT_TYPE},
        body='{"q": "python"}',
    )
    assert connector_transport.why_unreadable(fine) == []
    assert connector_transport.why_refused(fine) == []


def test_a_lowercase_content_type_is_compared_not_skipped() -> None:
    """HTTP header names are case-insensitive (RFC 9110 §5.1), and a recorded
    command is written by a person.

    `parse_curl` keeps whatever case the `-H` was typed in, so a recording of
    `-H 'content-type: application/x-www-form-urlencoded'` used to make the
    lookup return `None` — and the comparison was then skipped rather than
    failed. `why_unreadable` returning `[]` reads as "the engine can issue this
    request", so a form POST the engine cannot send was reported as a board with
    no gap: the check said yes because it could not find the header (#295 review).
    """
    lowercased = connector_transport.RecordedRequest(
        site="lowerboard.test",
        url="https://lowerboard.test/search",
        method="POST",
        headers={"content-type": "application/x-www-form-urlencoded"},
        body='{"q": "python"}',
    )
    reasons = connector_transport.why_unreadable(lowercased)
    assert any("Content-Type" in reason for reason in reasons), reasons

    # The negative control: matching content types in different cases are the
    # same header, so a lookup that lowercases both must not invent a mismatch.
    mixed_case = connector_transport.RecordedRequest(
        site="mixedboard.test",
        url="https://mixedboard.test/search",
        method="POST",
        headers={"CONTENT-TYPE": JSON_CONTENT_TYPE},
        body='{"q": "python"}',
    )
    assert connector_transport.why_unreadable(mixed_case) == []


def test_a_board_refused_on_policy_is_not_a_board_readable_only_by_post(tmp_path: Path) -> None:
    """A credential refusal is this tool declining a board, not an engine gap.

    Counting the two together made the gate go permanently red on a
    *legitimate* ledger addition. `ruled-out.yaml`'s own test 3 tells the next
    surveyor to record the curl a capture revealed; recording idealist.org's
    Algolia call — a POST whose query string, headers and payload all carry a
    key — turned `boards_readable_only_by_post` to 1 with the message "the
    schema cannot express the recorded request: … names a credential". The
    only route back to green was deleting a measured `retest:` line, which is
    the one thing that file exists to prevent."""
    algolia = connector_transport.RecordedRequest(
        site="idealist.org",
        url=(
            "https://nsv3auess7-dsn.algolia.net/1/indexes/jobs/query"
            "?x-algolia-api-key=abc&x-algolia-application-id=NSV3AUESS7"
        ),
        method="POST",
        headers={"Content-Type": JSON_CONTENT_TYPE, "X-Algolia-API-Key": "abc"},
        body='{"apiKey": "abc", "params": "query=python"}',
    )
    # All three places a credential can ride, each named separately.
    refused = connector_transport.why_refused(algolia)
    assert len(refused) == 4, refused
    assert any("x-algolia-api-key" in reason for reason in refused)
    assert any("x-algolia-application-id" in reason for reason in refused)
    assert any("X-Algolia-API-Key" in reason for reason in refused)
    assert any("apiKey" in reason for reason in refused)

    # And the ledger it is patched into stays green, with the board counted
    # under its own heading rather than as an engine failure. Patched into a
    # copy of the *real* ledger, because the whole failure was about what
    # happens when a surveyor follows the documented process on this file.
    curl = (
        "curl -s -X POST -H 'Content-Type: application/json' "
        "-H 'X-Algolia-API-Key: abc' "
        '-d \'{"apiKey":"abc","params":"query=python"}\' '
        f"'{algolia.url}'"
    )
    ledger = yaml.safe_load(connector_transport.DEFAULT_LEDGER_PATH.read_text(encoding="utf-8"))
    for entry in connector_transport._entries(ledger):
        if entry["site"] == "idealist.org":
            entry["retest"] = curl
    patched = tmp_path / "ruled-out.yaml"
    patched.write_text(yaml.safe_dump(ledger), encoding="utf-8")

    measured = connector_transport.measure(patched)
    assert measured["gate_status"] == "measured"
    assert measured["boards_readable_only_by_post"] == 0
    assert measured["boards_refused_on_policy"] == 1
    assert measured["boards_readable_only_by_post_evaluated"] == 1
    assert measured["unreadable"] == []

    # The denominator stays honest in the other direction too: refuse every
    # POST board and there is nothing left to ask the engine about, so the
    # gate says `unmeasured` rather than reporting the zero it would report
    # for a board it can read.
    for entry in connector_transport._entries(ledger):
        if isinstance(entry.get("retest"), str) and " -X POST" in entry["retest"]:
            entry["retest"] = curl
    patched.write_text(yaml.safe_dump(ledger), encoding="utf-8")
    assert connector_transport.measure(patched)["gate_status"] == "unmeasured"


def test_a_retest_command_with_a_broken_quote_is_unmeasured_not_a_crash(
    tmp_path: Path,
) -> None:
    """`parse_curl` tokenises with `shlex`, and `shlex.split` raises
    `ValueError: No closing quotation` on an unmatched quote. `measure` caught
    `OSError` and `yaml.YAMLError` and not that, so one mistyped `retest:` in
    the ledger took down `make evidence` instead of recording that the ledger
    could not be read (#295 review).

    The direction matters: a crash is fail-closed and loses nothing, but the
    gate's own contract is that an input it cannot read is `unmeasured` — a
    module that dies instead never gets to say so, and the drift check reports
    a traceback rather than a missing measurement.
    """
    ledger = yaml.safe_load(connector_transport.DEFAULT_LEDGER_PATH.read_text(encoding="utf-8"))
    for entry in connector_transport._entries(ledger):
        if isinstance(entry.get("retest"), str):
            entry["retest"] = "curl -s 'https://boards.test/search?q=python"
            break
    patched = tmp_path / "ruled-out.yaml"
    patched.write_text(yaml.safe_dump(ledger), encoding="utf-8")

    measured = connector_transport.measure(patched)
    assert measured["gate_status"] == "unmeasured"


def test_parse_curl_raises_on_an_unmatched_quote_rather_than_guessing() -> None:
    """The refusal above is only meaningful if the tokeniser really does fail
    here — a `parse_curl` that silently recovered would make the guard dead
    code. Pinned so the guard cannot become decorative.
    """
    with pytest.raises(ValueError, match="No closing quotation"):
        connector_transport.parse_curl("curl -s 'https://boards.test/a")


def test_every_committed_connector_still_builds_a_plain_get() -> None:
    """A POST route that quietly changed what a GET connector sends would
    break every existing package silently, and T89's own count of POST-only
    boards would still read zero. Enumerated from disk, so a package added
    after this test was written is covered without anybody remembering."""
    packages = sorted(_CONNECTOR_LIBRARY.glob("*/connector.yaml"))
    assert len(packages) >= 10
    for path in packages:
        connector = load_connector(path)
        if connector.list.method != "GET":
            continue
        # T133: a GET still carries no body and no headers of its own. What a
        # connector declaring a `client` carries is that client's fixed set and
        # nothing else — the header names are literals in `integral.connectors`, so
        # this asserts the derivation rather than a fixed empty dict, which
        # would have to be relaxed to `!= None` the first time a client landed
        # and would then assert nothing at all.
        expected = client_headers(connector.list.client, connector.list.client_target)
        for request in build_list_requests(connector, query="python"):
            assert request.method == "GET", path.parent.name
            assert request.body is None, path.parent.name
            assert request.headers == expected, path.parent.name
            assert all(name.startswith("HX-") for name in request.headers), path.parent.name


def test_a_get_may_not_declare_a_body() -> None:
    """The default stays honest: a connector declaring a body without
    declaring the method has contradicted itself, and is told so at load
    rather than getting a body nothing sends."""
    for swap in ("  method: GET\n", ""):
        with pytest.raises(ConnectorError, match="only a POST carries a request body"):
            parse_connector(post_board("  method: POST\n", swap))


def test_a_post_with_no_body_is_refused_at_load_or_carries_a_content_type() -> None:
    """T110. The other direction of the same rule, which the schema used to
    leave unsaid.

    `Content-Type` is *derived* from `body_json` and from nothing else — that
    is what leaves a connector nowhere to write an `Authorization` — so a POST
    with no body had nothing to derive a header from, loaded without complaint,
    and became `ListRequest(method="POST", headers={}, body=None)`: a bodyless
    POST with no content type, which several back ends answer 400 or 415 to.

    The refusal is at load, in the direction that costs a contributor one error
    message rather than the one that puts a malformed request on the wire. The
    title's `or` is the alternative the task allowed — bless the shape and give
    it a content type — and it was not taken: there is no content type for a
    request with no content, and inventing one would mean the schema deriving a
    header from nothing.
    """
    post_no_body = VALID.replace("list:\n", "list:\n  method: POST\n")
    with pytest.raises(ConnectorError, match="a POST carries a body"):
        parse_connector(post_no_body)

    # And the shape it is refused *for* is unreachable, which is the property
    # the error message only describes. An object built with
    # `model_copy(update=...)` never met that validator — this module's own
    # tests build several — so the clamp is repeated where the request is made.
    connector = parse_connector(VALID)
    unvalidated = connector.model_copy(
        update={"list": connector.list.model_copy(update={"method": "POST"})}
    )
    with pytest.raises(ConnectorError, match="Content-Type is derived"):
        build_list_requests(unvalidated, query="python")

    # The legal POST is untouched and still carries the header, so this is not
    # the fail-closed reading of the same rule.
    first = build_list_requests(parse_connector(POST_BOARD))[0]
    assert first.method == "POST"
    assert first.headers["Content-Type"] == JSON_CONTENT_TYPE
    assert first.body is not None


def test_the_schema_states_a_verdict_for_both_directions() -> None:
    """T110's actual finding: not that a bodyless POST was legal, but that the
    schema had an opinion about one direction of `method`/`body_json` and none
    about the other. A silence is not a permission a contributor can read.

    Both halves are asserted on one validator, so a future edit cannot restore
    the asymmetry by deleting the half that has no test of its own. The empty
    mapping is here as the boundary: `{}` is a declared body — the schema's
    test is `is None` — and it stays legal, because "no body" and "an empty
    body" are different documents and only the first has no content type to
    derive.
    """
    with pytest.raises(ConnectorError, match="only a POST carries a request body"):
        parse_connector(post_board("  method: POST\n", "  method: GET\n"))
    with pytest.raises(ConnectorError, match="a POST carries a body"):
        parse_connector(VALID.replace("list:\n", "list:\n  method: POST\n"))

    # Neither direction fires on the two shapes that are legal: the default
    # (a GET with no body) and a POST with one.
    assert build_list_requests(parse_connector(VALID))[0].method == "GET"
    assert build_list_requests(parse_connector(POST_BOARD))[0].method == "POST"

    # And the builder repeats BOTH halves, not just the new one. A clamp that
    # covers one direction while the validator covers two leaves the shape
    # `model_copy(update=...)` can still reach — here a GET issued with a body
    # and a `Content-Type`, a request no connector can declare.
    post = parse_connector(POST_BOARD)
    as_a_get = post.model_copy(update={"list": post.list.model_copy(update={"method": "GET"})})
    with pytest.raises(ConnectorError, match="only a POST carries a request body"):
        build_list_requests(as_a_get)

    empty_body = parse_connector(
        post_board(
            "  body_json:\n    Keyword: python\n    ResultsPerPage: 25\n" + PAGE_LINE + "\n",
            "  body_json: {}\n",
        ).replace(
            "    mode: body_field\n    param: Page\n    start: 1\n    max_pages: 3\n",
            "    mode: none\n",
        )
    )
    request = build_list_requests(empty_body)[0]
    assert request.body == b"{}"
    assert request.headers["Content-Type"] == JSON_CONTENT_TYPE


def test_the_page_field_and_the_body_placeholder_must_name_each_other() -> None:
    """Both directions, because the two failures differ and both are real.

    Too narrow and a real paginating board is rejected; too broad and the page
    number lands in a field nothing declared, so a caller reading
    `pagination.param` is told the wrong thing varies."""
    # A placeholder the pagination does not claim.
    with pytest.raises(ConnectorError, match="mode: body_field"):
        parse_connector(post_board("    mode: body_field", "    mode: query_param"))
    # `body_field` over a body with nothing to vary — every page the same
    # request, which is the duplicate fetch `mode: none` already guards.
    with pytest.raises(ConnectorError, match="nothing would vary"):
        parse_connector(post_board(PAGE_LINE, "    Page: 1"))
    # The placeholder is at a key other than the one the pagination names.
    with pytest.raises(ConnectorError, match="carrying the page number"):
        parse_connector(post_board(PAGE_LINE, '    Offset: "{page}"'))
    # Nested rather than top level: `pagination.param` names a top-level key,
    # so a placeholder buried in a sub-object is refused rather than left
    # silently unreachable to a caller that reads `param`.
    with pytest.raises(ConnectorError, match="carrying the page number"):
        parse_connector(post_board(PAGE_LINE, '    Paging:\n      Page: "{page}"'))


def test_a_request_body_may_not_name_a_credential() -> None:
    """`body_json` is the one free-form structure in this schema, so the rule
    the rest of the format keeps by having no field for a secret needs a check
    here instead. Admission lint, not a sandbox — a determined author can call
    a token `q` — but a board whose search needs a key is a board this tool
    may not read, and that is said at load rather than after the commit."""
    for bad in ("api_key", "apiKey", "X-Api-Key", "token", "accessToken", "sessionId", "secret"):
        with pytest.raises(ConnectorError, match="names a credential"):
            parse_connector(post_board(KEYWORD_LINE, f"    {bad}: leaked"))
    # Nested just as much as top level.
    with pytest.raises(ConnectorError, match="names a credential"):
        parse_connector(post_board(KEYWORD_LINE, "    Filters:\n      apiKey: leaked"))


def test_every_committed_credential_key_case_is_judged_the_way_the_rule_says() -> None:
    """The audit's cases, committed as the gate's own fixtures.

    `tests/fixtures/connectors/credential_keys.yaml` holds both directions and
    the gate counts them, so the token list cannot regress behind a green
    suite: `credential_key_cases_checked` is a number `make evidence` records.

    Nearly every `refused` entry was ADMITTED before this — the splitter could
    break neither a capital run (`SECRETKEY`) nor a lowercase concatenation
    (`apitoken`), and a dozen ordinary words for a secret were absent from the
    list (`passwd` was in it; `pwd` and `pass` were not)."""
    misjudged, checked = connector_transport.credential_key_misjudgements()
    assert misjudged == []
    assert checked >= connector_transport.MINIMUM_CREDENTIAL_CASES

    # Both lists are non-trivial, so "no misjudgements" is not a report over
    # an empty half — a matcher refusing everything, or nothing, fails one.
    table = yaml.safe_load((_FIXTURES / "credential_keys.yaml").read_text(encoding="utf-8"))
    assert len(table["refused"]) >= 40
    assert len(table["accepted"]) >= 40

    # And the refusal reaches a load, not just the predicate: three shapes the
    # old splitter could not see, refused in a real connector file.
    for bad in ("apitoken", "SECRETKEY", "pwd", "app_id", "X-Signature"):
        with pytest.raises(ConnectorError, match="names a credential"):
            parse_connector(post_board(KEYWORD_LINE, f"    {bad}: leaked"))


def test_a_credential_in_the_url_query_is_refused_the_same_as_one_in_the_body() -> None:
    """A request has two halves and the rule was applied to one of them.

    `connectors/ruled-out.yaml` claimed idealist.org's Algolia payload "cannot
    be written into a connector even by accident". That was true of
    `body_json` and false of `url_pattern` — where the ledger's own entry says
    those credentials actually live: "carries an application id plus a search
    key in the query string"."""
    algolia = (
        "https://nsv3auess7-dsn.algolia.net/1/indexes/jobs/query"
        "?x-algolia-api-key=abc&x-algolia-application-id=NSV3AUESS7"
    )
    with pytest.raises(ConnectorError, match="name a credential") as raised:
        parse_connector(post_board("https://boards.test/Search/ExecuteSearch", algolia))
    # Both halves of the pair are named, not just the one spelled "key".
    assert "'x-algolia-api-key'" in str(raised.value)
    assert "'x-algolia-application-id'" in str(raised.value)

    # An ordinary query string is untouched — this is a credential check, not
    # a ban on query strings.
    fine = "https://boards.test/search?q=python&sort=date"
    assert (
        parse_connector(
            post_board("https://boards.test/Search/ExecuteSearch", fine)
        ).list.url_pattern
        == fine
    )

    # Every committed package still loads, which is the other direction: a
    # check this aggressive would have taken the library down with it.
    assert len(load_connectors()) >= 10


def test_a_body_value_with_no_json_spelling_is_refused_at_load() -> None:
    """The same YAML/JSON divergence the `date` case catches, one level down.

    A `date` is a *type* JSON has no spelling for, and that was caught. `.nan`
    and `.inf` are *values* it has no spelling for, and they were not: they
    loaded, and `json.dumps` emitted the bare words `NaN` and `Infinity`
    — invalid JSON, on the wire, under a `Content-Type` this engine derived
    itself. Enumerating members is how the second one got through behind the
    first, so the class is asserted here too: whatever loads must serialise.
    """
    for spelling in (".nan", ".inf", "-.inf"):
        with pytest.raises(ConnectorError, match="no JSON spelling"):
            parse_connector(post_board(KEYWORD_LINE, f"    Score: {spelling}"))
    # Nested and in an array, because a top-level-only walk would miss both.
    with pytest.raises(ConnectorError, match="no JSON spelling"):
        parse_connector(post_board(KEYWORD_LINE, "    Filters:\n      Score: .nan"))
    with pytest.raises(ConnectorError, match="no JSON spelling"):
        parse_connector(post_board(KEYWORD_LINE, "    Scores:\n      - .inf"))

    # The rest of the class, each a value that passes every per-node check and
    # then cannot be put on the wire. A lone surrogate is the one no type
    # check can see: it is an ordinary `str`.
    for label, line in {
        "a lone surrogate": '    Note: "\\uD800"',
        "binary": "    Note: !!binary aGk=",
        "a set": "    Note: !!set {a, b}",
    }.items():
        with pytest.raises(ConnectorError) as raised:
            parse_connector(post_board(KEYWORD_LINE, line))
        assert "body_json" in str(raised.value), label

    # A finite number is still a number, so the block above is a refusal of
    # three values and not of the type.
    body = parse_connector(post_board(KEYWORD_LINE, "    Score: 1.5")).list.body_json
    assert body is not None and body["Score"] == 1.5


def test_a_connector_cannot_declare_its_own_headers() -> None:
    """`Content-Type` follows from the body's declared form. There is no
    header field anywhere in the schema, which is what makes "no connector
    carries a credential" structural for the transport rather than a lint: an
    `Authorization` has nowhere to be written."""
    with pytest.raises(ConnectorError):
        parse_connector(post_board("  method: POST\n", "  method: POST\n  headers:\n    X: y\n"))
    assert "headers" not in ListPage.model_fields


def test_a_request_body_may_hold_only_json_values() -> None:
    """`yaml.safe_load` produces a `date` for an unquoted date, and
    `json.dumps` cannot serialise one. Refused at load, where the connector's
    author is still in the room, rather than at request-build time."""
    with pytest.raises(ConnectorError, match="not a JSON value"):
        parse_connector(post_board(KEYWORD_LINE, "    Since: 2026-08-31"))
    # A body must be an object. An array top level is refused by the declared
    # type, so there is no shape for a connector to smuggle in.
    with pytest.raises(ConnectorError):
        parse_connector(
            post_board(
                '  body_json:\n    Keyword: python\n    ResultsPerPage: 25\n    Page: "{page}"\n',
                "  body_json:\n    - 1\n",
            ).replace("    mode: body_field", "    mode: query_param")
        )


def test_the_transport_evidence_records_both_denominators(tmp_path: Path) -> None:
    """`boards_readable_only_by_post == 0` over zero POST boards is what a
    check that never ran also reports, so the record carries what was scanned
    and refuses to call itself measured when there was nothing to scan."""
    measured = connector_transport.write_evidence(tmp_path / "T89.json")
    assert measured["gate_status"] == "measured"
    assert measured["boards_readable_only_by_post"] == 0
    assert measured["boards_readable_only_by_post_evaluated"] >= 1
    assert measured["ledger_entries_scanned"] >= connector_transport.MINIMUM_LEDGER_ENTRIES
    assert measured["get_connectors_evaluated"] >= connector_transport.MINIMUM_GET_PACKAGES
    assert measured["get_connectors_still_plain_gets"] == measured["get_connectors_evaluated"]
    assert measured["boards_refused_on_policy"] == 0
    assert measured["credential_key_misjudged"] == 0
    assert measured["credential_key_cases_checked"] >= connector_transport.MINIMUM_CREDENTIAL_CASES
    # T111: what is measured and what is committed are no longer the same
    # object. The file carries the finding and the floor; the two GET censuses
    # are what a new connector package would move, so they stay out of it.
    committed = json.loads((tmp_path / "T89.json").read_text(encoding="utf-8"))
    assert committed == connector_transport.record(measured)
    assert "get_connectors_evaluated" not in committed
    assert "get_connectors_still_plain_gets" not in committed
    assert committed["get_packages_changed"] == []
    assert (
        committed["get_connectors_evaluated_at_least"] == connector_transport.MINIMUM_GET_PACKAGES
    )

    empty = tmp_path / "empty.yaml"
    empty.write_text("corrected: []\n", encoding="utf-8")
    thin = connector_transport.measure(empty)
    assert thin["gate_status"] == "unmeasured"
    assert thin["boards_readable_only_by_post_evaluated"] == 0


# ---------------------------------------------------------------------------
# T111 — the committed record must survive the connector library growing.
#
# `status/evidence/T89.json` used to commit `get_connectors_evaluated` and
# `get_connectors_still_plain_gets`, both being the number of GET packages on
# the day, so the next connector package moved two numbers in an evidence file
# its pull request had not touched and `make evidence` went red there. T55,
# T100 and T104's defect, in this module. What follows measures the effect of
# the repair rather than its shape.


def _linked_library(packages: list[Path], destination: Path) -> Path:
    """A connector directory holding just `packages`, linked rather than copied."""
    destination.mkdir(parents=True, exist_ok=True)
    for package in packages:
        (destination / package.name).symlink_to(package.resolve(), target_is_directory=True)
    return destination


def test_adding_a_get_package_does_not_change_any_asserted_value(tmp_path: Path) -> None:
    """The regression T111 was filed over: one more GET package lands in the
    library, the raw measurement moves by one, and the committed record does
    not move at all. `evidence_keys_compared` is what says the comparison
    happened — a `record` that answered "nothing moved" by committing nothing
    would score the same clean zero without it."""
    live = connector_transport.measure()
    with connector_transport._library_grown_by_one(connectors.DEFAULT_CONNECTORS_DIR) as grown_dir:
        grown = connector_transport.measure(directory=grown_dir)
    # The perturbation is real: the scan genuinely saw one more package.
    assert grown["get_connectors_evaluated"] == live["get_connectors_evaluated"] + 1
    assert grown["get_connectors_still_plain_gets"] == live["get_connectors_still_plain_gets"] + 1
    assert connector_transport.record(grown) == connector_transport.record(live)

    reading = connector_transport.write_growth_sensitivity_evidence(tmp_path / "T111.json")
    assert reading["gate_status"] == "measured"
    assert reading["growth_sensitive_evidence_keys"] == 0
    assert reading["sensitive"] == []
    assert reading["evidence_keys_compared"] >= connector_transport.MINIMUM_RECORD_KEYS_COMPARED
    committed = json.loads((tmp_path / "T111.json").read_text(encoding="utf-8"))
    assert committed["growth_sensitive_evidence_keys"] == 0
    assert "unmeasured_reason" not in committed


def test_the_relation_between_evaluated_and_still_plain_gets_is_the_real_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Dropping the two counts from the record drops nothing that was being
    checked. The claim they carried was the equality — every GET package still
    builds a plain GET — and that is `get_packages_changed == []`, which stays
    in the record and still goes red when a package's request changes shape."""
    clean = connector_transport.measure()
    assert clean["get_connectors_still_plain_gets"] == clean["get_connectors_evaluated"]
    assert connector_transport.record(clean)["get_packages_changed"] == []

    real_build = connectors.build_list_requests

    def a_body_appears(connector: connectors.Connector, **kwargs: object) -> list[Any]:
        built = real_build(connector, **kwargs)  # type: ignore[arg-type]
        if connector.site != "arbeitnow":
            return built
        return [
            connectors.ListRequest(
                url=built[0].url, method="GET", headers={}, body=b'{"smuggled": true}'
            )
        ]

    monkeypatch.setattr(connector_transport, "build_list_requests", a_body_appears)
    changed = connector_transport.measure()
    assert changed["get_connectors_still_plain_gets"] == changed["get_connectors_evaluated"] - 1
    assert changed["get_packages_changed"] == ["arbeitnow_en"]
    assert connector_transport.record(changed)["get_packages_changed"] == ["arbeitnow_en"]
    assert connector_transport._main([__file__, str(tmp_path / "T89.json")]) == 1


def test_an_empty_package_scan_fails_the_floor(tmp_path: Path) -> None:
    """`get_connectors_evaluated_at_least` is the denominator the zero rests
    on, so the floor has to be enforced somewhere the record cannot fake: a
    library of two packages is not a pass, it is a scan that did not happen."""
    packages = connectors.connector_packages(connectors.DEFAULT_CONNECTORS_DIR)
    thin = connector_transport.measure(
        directory=_linked_library(packages[:2], tmp_path / "thin"),
    )
    assert thin["gate_status"] == "unmeasured"
    assert "floor" in thin["unmeasured_reason"]
    assert thin["get_connectors_evaluated"] == 0

    empty = connector_transport.measure(directory=_linked_library([], tmp_path / "empty"))
    assert empty["gate_status"] == "unmeasured"

    # And a library that thin cannot be compared either — a growth reading
    # over an unmeasurable library is not a clean zero.
    reading = connector_transport.measure_growth_sensitivity(
        directory=_linked_library(packages[:2], tmp_path / "thin2")
    )
    assert reading["gate_status"] == "unmeasured"
    assert reading["growth_sensitive_evidence_keys"] == 0


def _measuring_a_library_of(packages: list[Path], destination: Path) -> Any:
    """`connector_transport.measure`, redirected at a library of `packages`.

    `write_evidence` and `_main` take no directory, so the only way to put a
    sub-floor library in front of the code path that *writes* is to replace
    the module-global the writer resolves. Everything else — the ledger, the
    credential cases, the whole of `measure` — is the real thing.
    """
    real = connector_transport.measure
    thin = _linked_library(packages, destination)

    def over_a_thin_library(
        ledger: Path = connector_transport.DEFAULT_LEDGER_PATH,
        directory: Path = connectors.DEFAULT_CONNECTORS_DIR,
        cases: Path = connector_transport.DEFAULT_CREDENTIAL_CASES_PATH,
    ) -> dict[str, Any]:
        return real(ledger, thin, cases)

    return over_a_thin_library


def test_a_sub_floor_scan_fails_instead_of_recording_a_floor_it_never_met(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """T104's rule in this module: a run that breaches the floor must not
    write the floor.

    `record` used to append `get_connectors_evaluated_at_least: 10`
    unconditionally, so a scan of an empty directory — which `measure`
    correctly calls `unmeasured` with `get_connectors_evaluated: 0` — produced
    a record claiming ten packages were read. Since T111 stopped committing
    the census, that line is the only thing left in the file speaking to scan
    size, and it said the opposite of what happened: fail-open.
    """
    monkeypatch.setattr(connector_transport, "measure", _measuring_a_library_of([], tmp_path / "e"))
    target = tmp_path / "T89.json"

    exit_code = connector_transport._main([__file__, str(target)])

    # Exit 1, not 3: `make evidence` prints "unmeasured (recorded)" for 3 and
    # carries on, and nothing was recorded — the same code the key-count floor
    # below already returns.
    assert exit_code == 1
    assert "floor 10" in capsys.readouterr().err
    # And it wrote nothing. A floor is a constant by construction, so the only
    # record this run could write is one asserting the floor it just failed.
    assert not target.exists()
    # The claim itself is gone from the unmeasured record, not merely unwritten.
    unmeasured = connector_transport.measure(directory=_linked_library([], tmp_path / "e2"))
    assert unmeasured["gate_status"] == "unmeasured"
    assert "get_connectors_evaluated_at_least" not in connector_transport.record(unmeasured)


def test_a_sub_floor_run_leaves_an_existing_record_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ordering, where it costs something: the exit code is not a run's
    only output.

    `write_evidence` wrote before anything checked, so an empty scan
    overwrote the committed T89 record — and that overwritten file is what the
    *next* `make evidence` diffs against. Commit it once and the drift check
    goes green over a library that scanned nothing. Byte-identical, not merely
    still valid.
    """
    monkeypatch.setattr(connector_transport, "measure", _measuring_a_library_of([], tmp_path / "e"))
    healthy = tmp_path / "T89.json"
    healthy.write_text('{"kept": true}\n', encoding="utf-8")
    before = healthy.read_bytes()

    exit_code = connector_transport._main([__file__, str(healthy)])

    assert exit_code == 1
    assert healthy.read_bytes() == before


def test_a_census_committed_as_an_exact_value_is_reported_growth_sensitive(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The gate, shown failing. Put the census back into the record and the
    reading names it, the evidence file records one, and the module exits 1 —
    so this is a check with teeth rather than a comparison of two dicts a test
    built itself."""
    honest = connector_transport.record

    def with_the_census(measured: Mapping[str, Any]) -> dict[str, Any]:
        committed = honest(measured)
        committed["get_connectors_evaluated"] = measured["get_connectors_evaluated"]
        return committed

    monkeypatch.setattr(connector_transport, "record", with_the_census)
    reading = connector_transport.measure_growth_sensitivity()
    assert reading["gate_status"] == "measured"
    assert reading["sensitive"] == ["get_connectors_evaluated"]
    assert reading["growth_sensitive_evidence_keys"] == 1

    assert connector_transport._main([__file__, str(tmp_path / "T89.json")]) == 1
    assert "get_connectors_evaluated" in capsys.readouterr().err
    written = json.loads((tmp_path / "T111.json").read_text(encoding="utf-8"))
    assert written["growth_sensitive_evidence_keys"] == 1


def test_the_growth_reading_is_unmeasured_when_no_package_enters_the_scan(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Zero moved keys over a library that never grew is what a comparison of
    a tree with itself also reports — `connector_health`'s probe defect, and
    the one `naming.first_task_file` guards against for T100."""

    @contextmanager
    def grows_nothing(directory: Path) -> Iterator[Path]:
        yield directory

    monkeypatch.setattr(connector_transport, "_library_grown_by_one", grows_nothing)
    reading = connector_transport.measure_growth_sensitivity()
    assert reading["gate_status"] == "unmeasured"
    assert "did not enter the scan" in reading["unmeasured_reason"]
    assert reading["evidence_keys_compared"] == 0

    assert connector_transport._main([__file__, str(tmp_path / "T89.json")]) == 3
    assert "UNMEASURED" in capsys.readouterr().err


def test_a_record_that_stops_committing_the_finding_fails_the_key_floor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`MINIMUM_RECORD_KEYS_COMPARED` is a literal for #297's D-4 reason: a
    denominator asserted against the record it is the denominator of compares
    the fix with itself. A `record` that satisfied "no key moved" by
    committing two keys is growth-invariant and worthless, and exits 1."""

    def almost_nothing(measured: Mapping[str, Any]) -> dict[str, Any]:
        return {"gate_status": measured["gate_status"]}

    monkeypatch.setattr(connector_transport, "record", almost_nothing)
    reading = connector_transport.measure_growth_sensitivity()
    assert reading["growth_sensitive_evidence_keys"] == 0
    assert reading["evidence_keys_compared"] == 1

    assert connector_transport._main([__file__, str(tmp_path / "T89.json")]) == 1
    assert "floor" in capsys.readouterr().err


def test_a_record_that_drops_only_the_finding_fails_the_key_floor_too(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Why the floor is twelve and not ten (second-reader note on #402).

    The interval [10, 11] is where a floor with slack differs from one without,
    and the case that lives there is the one that matters: a `record` that
    commits everything *except* `get_packages_changed` — the finding itself —
    still moves no key when the library grows, so `growth_sensitive_evidence_keys`
    is a clean zero. Eleven keys cleared a floor of ten, and the module exited
    0 over a record that had stopped carrying its own finding.
    """
    honest = connector_transport.record

    def without_the_finding(measured: Mapping[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in honest(measured).items() if k != "get_packages_changed"}

    monkeypatch.setattr(connector_transport, "record", without_the_finding)
    reading = connector_transport.measure_growth_sensitivity()
    assert reading["growth_sensitive_evidence_keys"] == 0
    assert reading["evidence_keys_compared"] == 11

    assert connector_transport._main([__file__, str(tmp_path / "T89.json")]) == 1
    assert "only 11 record key(s) were compared" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# `detail_url_template` — a board that publishes an id and a slug, not a URL.
#
# The adversarial half of this coverage (percent-encoding equivalence, host
# escape, every shape of malformed template) is owed to a session other than
# the one that wrote the builder, per CLAUDE.md's "fixtures for a
# correctness-critical gate are written by a second session". What is here is
# the implementer's own reading, which is exactly what that rule says is not
# sufficient on its own.

TEMPLATE_CONNECTOR = """
site: templateboard
locale: en
version: "1.0.0"
last_verified: "2026-09-01"
list:
  url_pattern: "https://templateboard.test/api/jobs"
  from_json:
    items: "$"
    detail_url_template: "https://templateboard.test/jobs/{id}/{slug}"
    fields:
      title: position
detail:
  from_json:
    fields:
      text: description
"""


def test_a_detail_url_is_composed_from_the_records_own_fields() -> None:
    connector = parse_connector(TEMPLATE_CONNECTOR)
    body = json.dumps([{"id": 8451, "slug": "senior-python-engineer", "position": "Senior Python"}])
    (row,) = parse_list_page(connector, body)
    assert row["detail_url"] == "https://templateboard.test/jobs/8451/senior-python-engineer"


def test_a_substituted_value_cannot_leave_the_host_the_template_names() -> None:
    """The template is reviewed; the values are a remote response and are not.

    `quote(..., safe="")` is what keeps a value one opaque segment, so a slug
    of `//elsewhere/x` becomes a path component rather than the authority of a
    protocol-relative URL.
    """
    connector = parse_connector(TEMPLATE_CONNECTOR)
    body = json.dumps([{"id": 1, "slug": "//elsewhere.test/x?a=b#c", "position": "P"}])
    (row,) = parse_list_page(connector, body)
    assert row["detail_url"] == (
        "https://templateboard.test/jobs/1/%2F%2Felsewhere.test%2Fx%3Fa%3Db%23c"
    )
    assert row["detail_url"].startswith("https://templateboard.test/jobs/")


def test_a_record_missing_a_named_field_gets_no_detail_url_rather_than_a_broken_one() -> None:
    """A URL with a hole in it is worse than none on any board that answers 200
    to an unknown id — getmanfred, the board this was written for, renders a
    page with no offer in it rather than a 404."""
    connector = parse_connector(TEMPLATE_CONNECTOR)
    body = json.dumps([{"id": 7, "position": "P"}])
    (row,) = parse_list_page(connector, body)
    assert "detail_url" not in row
    assert row["title"] == "P"


@pytest.mark.parametrize(
    "record",
    [
        pytest.param({"id": 7, "slug": "", "position": "P"}, id="empty-slug"),
        pytest.param({"id": "", "slug": "s", "position": "P"}, id="empty-id"),
        pytest.param({"id": 7, "slug": "   ", "position": "P"}, id="blank-slug"),
    ],
)
def test_an_empty_or_blank_value_gets_no_detail_url_either(record: dict[str, object]) -> None:
    """Second-reader audit on #264, D2: the guard was `value is None`, so these
    three rows composed `…/jobs/7/`, `…/jobs//s` and `…/jobs/7/%20%20%20` — the
    hole the docstring promises never to build, on a board that answers 200 to
    the holed path. `_json_record` already read `""` as absent for every mapped
    field; `_present` is now the one rule both of them read."""
    connector = parse_connector(TEMPLATE_CONNECTOR)
    (row,) = parse_list_page(connector, json.dumps([record]))
    assert "detail_url" not in row
    assert row["title"] == "P"


@pytest.mark.parametrize("value", ["..", "."])
def test_a_dot_segment_is_refused_rather_than_left_to_steer_the_url(value: str) -> None:
    """Second-reader audit on #264, D3: `.` is unreserved, so `quote(safe="")`
    leaves `..` intact and "one opaque segment" was false for exactly two
    strings. The consequence is measurable against this repo's own robots
    matcher, which answers `True` to `https://www.dice.com/x/../jobs?q=python`
    and `False` to `https://www.dice.com/jobs?q=python` — a remote value
    steering a fetch past the check built to refuse it."""
    connector = parse_connector(TEMPLATE_CONNECTOR)
    (row,) = parse_list_page(connector, json.dumps([{"id": value, "slug": "x", "position": "P"}]))
    assert "detail_url" not in row


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        # Quoting happens before the check, so a percent-encoded spelling of
        # `..` arrives double-encoded and is a segment like any other: the
        # guard refuses two strings, not a family of near-misses.
        ("%2e%2e", "%252e%252e"),
        ("%2E%2E", "%252E%252E"),
        ("...", "..."),
        ("..x", "..x"),
        (".hidden", ".hidden"),
    ],
)
def test_a_value_that_merely_resembles_a_dot_segment_still_composes(
    value: str, expected: str
) -> None:
    """The other half of D3: a guard that over-refused would cost real rows
    their `detail_url`, which is the same silent loss in the other direction."""
    connector = parse_connector(TEMPLATE_CONNECTOR)
    (row,) = parse_list_page(connector, json.dumps([{"id": 1, "slug": value, "position": "P"}]))
    assert row["detail_url"] == f"https://templateboard.test/jobs/1/{expected}"


@pytest.mark.parametrize(
    "template",
    [
        "https://b.test/jobs/{0.__class__}",
        "https://b.test/jobs/{}",
        "https://b.test/jobs/{id}{",
        "https://b.test/jobs/{{id}}",
        "https://b.test/jobs/every-row-the-same",
        # Second-reader audit on #264, D7. `{$}` compiled to the empty path and
        # `dig(record, ())` is `None` for any dict row, so the template named no
        # field and silently gave every row no `detail_url` while the "names no
        # field" guard never fired. Fail-closed, and still a template whose
        # author would never learn it did nothing.
        "https://b.test/jobs/{$}",
    ],
)
def test_a_template_outside_the_grammar_is_refused_at_load(template: str) -> None:
    text = TEMPLATE_CONNECTOR.replace(
        'detail_url_template: "https://templateboard.test/jobs/{id}/{slug}"',
        f'detail_url_template: "{template}"',
    )
    with pytest.raises(ConnectorError):
        parse_connector(text)


def test_a_list_may_not_both_map_and_compose_its_detail_url() -> None:
    text = TEMPLATE_CONNECTOR.replace(
        "      title: position",
        "      title: position\n      detail_url: link",
    )
    with pytest.raises(ConnectorError, match="detail_url_template"):
        parse_connector(text)


def test_a_detail_page_may_not_carry_a_detail_url_template() -> None:
    detail_block = "  from_json:\n    fields:\n      text: description"
    with_template = (
        '  from_json:\n    detail_url_template: "https://b.test/{id}"'
        "\n    fields:\n      text: description"
    )
    text = TEMPLATE_CONNECTOR.replace(detail_block, with_template)
    with pytest.raises(ConnectorError, match="detail_url_template"):
        parse_connector(text)


# ---------------------------------------------------------------------------
# Zero is not a wage.


@pytest.mark.parametrize("figure", ["0", "0.0", "-1", "-50000"])
def test_a_salary_figure_of_zero_or_less_is_absent_rather_than_stated(figure: str) -> None:
    """getmanfred's list API sends `salaryFrom: 0` on ten of twenty-one live
    offers beside a real `salaryTo`. Zero there means "no floor stated"; passed
    through it would rank the offer as the worst-paid job on the board."""
    connector = parse_connector(TEMPLATE_CONNECTOR)
    offer = build_offer(
        connector,
        list_fields={"salary_min": figure, "salary_max": "65000", "salary_currency": "EUR"},
        detail_fields={"text": "A body long enough to be an advert." * 3},
    )
    assert offer.salary is not None
    assert offer.salary.min is None
    assert offer.salary.max == 65000.0
    assert offer.salary.stated is True


def test_a_currency_with_no_surviving_figure_is_no_salary_at_all() -> None:
    """Second-reader audit on #264, D6. `_as_wage` nulls both figures while the
    old guard asked only whether any salary KEY was present, so a 0/0 advert
    that also sent a currency yielded `Salary(stated=True)` carrying no numbers
    — `ruled-out.yaml`'s caveat: "worse than no salary at all, because the
    ranking uses it". No shipped fixture reaches it today; weworkremotely's
    JSON-LD `minValue '0' / maxValue '0'` is one connector-change away."""
    connector = parse_connector(TEMPLATE_CONNECTOR)
    offer = build_offer(
        connector,
        list_fields={"salary_min": "0", "salary_max": "0", "salary_currency": "EUR"},
        detail_fields={"text": "A body long enough to be an advert." * 3},
    )
    assert offer.salary is None


def test_a_real_floor_still_survives() -> None:
    connector = parse_connector(TEMPLATE_CONNECTOR)
    offer = build_offer(
        connector,
        list_fields={"salary_min": "50000", "salary_max": "60000"},
        detail_fields={"text": "A body long enough to be an advert." * 3},
    )
    assert offer.salary is not None
    assert (offer.salary.min, offer.salary.max) == (50000.0, 60000.0)


def test_getmanfreds_thousands_scale_salary_never_reaches_the_offer() -> None:
    """The board publishes the same band twice, in two units.

    `offer.salaryMin`/`salaryMax` on a Manfred advert page are `50` and `60`
    where its list API says `50000` and `60000`. `build_offer` lets detail win
    on overlap, so a connector mapping the detail figures would publish a
    fifty-euro job and pass every gate — nothing in the schema knows what a
    euro is.

    The package's answer is to declare no salary on the detail route at all, so
    the only figures for this board are the ones already in euros. The fixture
    keeps `salaryMin`/`salaryMax` on purpose; this is the test that could not
    exist without them.
    """
    package = _CONNECTOR_LIBRARY / "getmanfred_es"
    connector = load_connector(package / "connector.yaml")
    detail_bytes = (package / "fixture" / "detail.html").read_text(encoding="utf-8")
    assert '"salaryMin": 50' in detail_bytes and '"salaryMax": 60' in detail_bytes

    detail = parse_detail_page(connector, detail_bytes)
    assert not any(name.startswith("salary") for name in detail)

    rows = parse_list_page(
        connector, (package / "fixture" / "list.html").read_text(encoding="utf-8")
    )
    row = next(r for r in rows if r["salary_min"] != "0")
    offer = build_offer(connector, list_fields=row, detail_fields=detail, url=row["detail_url"])
    assert offer.salary is not None
    assert offer.salary.min is not None and offer.salary.min >= 1000
    assert offer.salary.max is not None and offer.salary.max >= 1000


def test_getmanfreds_detail_urls_are_composed_and_stay_on_the_portal() -> None:
    package = _CONNECTOR_LIBRARY / "getmanfred_es"
    connector = load_connector(package / "connector.yaml")
    rows = parse_list_page(
        connector, (package / "fixture" / "list.html").read_text(encoding="utf-8")
    )
    assert rows
    for row in rows:
        assert row["detail_url"].startswith("https://www.getmanfred.com/ofertas-empleo/")


def test_a_recorded_curl_that_authenticates_is_refused_and_its_secret_is_not_kept() -> None:
    """`-u` and `-b` are credentials curl puts on the wire by itself.

    Neither reaches the URL's query, a `-H` header or the body, so all three of
    `why_refused`'s checks looked and found nothing. The parser consumed both
    options and dropped them, so a board answering only to HTTP Basic parsed
    into a request carrying no credential — and the gate counted it as a board
    the engine could read once it learned to POST. It cannot: `build_list_requests`
    sends neither (#295 review).

    The second assertion is the other half of the rule. A refusal has to name
    the option, and it may not carry the secret: `integral.connectors`'s line is that
    a connector may not carry a credential, and a ledger value copied into a
    dataclass and then into an evidence file is exactly that.
    """
    for option, secret in (("-u", "surveyor:hunter2"), ("-b", "session=abc123")):
        recorded = connector_transport.parse_curl(
            f"curl -s -X POST {option} '{secret}' "
            "-H 'Content-Type: application/json' "
            '-d \'{"q":"python"}\' '
            "'https://boards.test/api/search'"
        )
        assert recorded is not None
        refused = connector_transport.why_refused(recorded)
        assert len(refused) == 1, refused
        assert option in ("-u", "-b")
        assert ("--user" if option == "-u" else "--cookie") in refused[0]
        assert secret not in repr(recorded), "the value was kept, not just the option name"
        assert secret not in refused[0]


def test_the_long_spellings_of_the_credential_options_are_refused_too() -> None:
    """`--user` and `--cookie` are the same wire behaviour spelled out, and a
    surveyor pasting a captured command may use either. Matching only the short
    form would leave the fail-open open for half the ways of writing it."""
    for option in ("--user", "--cookie"):
        recorded = connector_transport.parse_curl(
            f"curl -X POST {option} 'x' -d '{{}}' 'https://boards.test/api/search'"
        )
        assert recorded is not None
        assert recorded.credential_options == (option,)
        assert connector_transport.why_refused(recorded) != []


# ---------------------------------------------------------------------------
# `{query}` — the candidate's own search terms reaching the board's search box.


def _with_query_slot() -> str:
    """The worked example, its listing URL given a `{query}` slot."""
    connector = parse_connector(VALID)
    return VALID.replace(
        connector.list.url_pattern,
        connector.list.url_pattern + "&q={query}",
    )


def test_a_query_slot_is_filled_with_the_candidates_terms() -> None:
    connector = parse_connector(_with_query_slot())
    assert accepts_query(connector)
    urls = build_list_urls(connector, page_count=1, query="python")
    assert urls[0].endswith("&q=python")


def test_a_query_is_percent_encoded_rather_than_pasted() -> None:
    """One encoder, `safe=""`, so the slot is correct in a path or a query
    string. A space must not arrive as a space, and `&` must not start a
    parameter the candidate did not ask for."""
    connector = parse_connector(_with_query_slot())
    url = build_list_urls(connector, page_count=1, query="ingeniero de datos & ML")[0]
    assert url.endswith("&q=ingeniero%20de%20datos%20%26%20ML")
    assert " " not in url


def test_a_board_that_asks_what_to_search_for_is_not_searched_for_nothing() -> None:
    """Substituting an empty query would fetch the board's unfiltered list and
    present it as the candidate's search — the silent wrong answer, not an
    empty one."""
    connector = parse_connector(_with_query_slot())
    for nothing in (None, "", "   "):
        with pytest.raises(ConnectorError):
            build_list_urls(connector, page_count=1, query=nothing)


def _with_path_query_slot() -> str:
    """The worked example with its `{query}` slot in the path, as #455's
    `infojobs_es` has it (`…/ofertas-trabajo/{query}/barcelona`)."""
    connector = parse_connector(VALID)
    parts = urlsplit(connector.list.url_pattern)
    moved = f"{parts.scheme}://{parts.netloc}{parts.path}/{{query}}/barcelona?{parts.query}"
    return VALID.replace(connector.list.url_pattern, moved)


@pytest.mark.parametrize("dot_segment", [".", ".."])
def test_a_dot_segment_query_in_a_path_slot_is_refused(dot_segment: str) -> None:
    """T175: RFC 3986 §5.2.4 removes the segment, so `…/{query}/barcelona`
    with `..` is fetched as `…/barcelona`, carrying no search at all. It is
    the blank query's outcome, refused the same way."""
    connector = parse_connector(_with_path_query_slot())
    assert QUERY_PLACEHOLDER in urlsplit(connector.list.url_pattern).path
    with pytest.raises(ConnectorError, match="dot-segment"):
        build_list_urls(connector, page_count=1, query=dot_segment)


@pytest.mark.parametrize("dot_segment", [".", ".."])
def test_a_dot_segment_query_in_the_query_string_is_a_literal_search(dot_segment: str) -> None:
    """In the query component nothing removes it: `?q=..` asks the board for `..`."""
    connector = parse_connector(_with_query_slot())
    url = build_list_urls(connector, page_count=1, query=dot_segment)[0]
    assert url.endswith(f"&q={dot_segment}")


@pytest.mark.parametrize("dot_segment", [".", ".."])
def test_a_slot_outside_the_path_is_read_by_urlsplit_not_by_the_first_question_mark(
    dot_segment: str,
) -> None:
    """Second reader on #469, O2: the component is RFC 3986's.

    A fragment slot is not in the path, so §5.2.4 never touches it and the
    refusal must not fire. `pattern.split("?")[0]` cannot tell the two apart —
    it reads the whole string when there is no `?` — and that is the only
    shape where the two readings disagree.
    """
    connector = parse_connector(VALID)
    # No `?` anywhere, which is the one shape where `split("?")[0]` reads the
    # whole pattern and so calls a fragment slot a path slot.
    moved = "https://www.examplejobs.test/jobs#{query}"
    body = (
        VALID.replace(connector.list.url_pattern, moved)
        .replace("    mode: query_param\n    param: page\n", "    mode: none\n")
        .replace("    max_pages: 5\n", "    max_pages: 1\n")
    )
    fragment = parse_connector(body)
    assert fragment.list.url_pattern == moved
    assert QUERY_PLACEHOLDER not in urlsplit(moved).path
    assert QUERY_PLACEHOLDER in moved.split("?")[0]
    assert build_list_urls(fragment, page_count=1, query=dot_segment)[0].endswith(f"#{dot_segment}")


@pytest.mark.parametrize("query", ["...", ".x", "x..", "%2e%2e", " .. ", "python"])
def test_a_path_slot_still_takes_every_query_that_is_not_a_dot_segment(query: str) -> None:
    """Only the two dot-segments are refused. `%2e%2e` is quoted to
    `%252e%252e` before the check, so no percent-spelling needs a case."""
    connector = parse_connector(_with_path_query_slot())
    url = build_list_urls(connector, page_count=1, query=query)[0]
    assert f"/{quote(query, safe='')}/barcelona?" in url


#: A library of 26 packages ships today. The floor is a literal with margin
#: (T159): it refuses a scan that read nothing, and retiring a board is not a
#: gate failure. It is not `len(connector_packages(...))`, which would be a
#: bound derived from the thing it bounds.
MINIMUM_PACKAGES_SCANNED_FOR_PATH_SLOTS = 20


def test_no_path_slot_dot_segment_query_is_sent_by_any_package() -> None:
    """T175's plan metric, `path_slot_dot_segment_queries_sent == 0`, over the
    shipped library rather than the worked example alone.

    Second reader on #469 (F1): the metric was declared in `status/plan.md`
    and nothing carried that name, because the three tests above pin the rule
    on a connector this file constructs. A package that grows a path slot
    later — `infojobs_es` grew one in #455, after this rule was written — is
    counted here without anyone remembering to add a case.

    The constructed connector joins the population so the zero can never rest
    on a library that happens to ship no path slot at all, and the scan's own
    denominator is floored so it cannot rest on a scan that read nothing.

    Second reader on #469 (F2): those two floors bound how many packages were
    *read*, never how many the `.path` test actually evaluated to true — a
    mutant swapping it for `.fragment` empties ``steerable`` of every real
    package and leaves ``sent == {}`` trivially, unnoticed. `infojobs_es` has
    carried a path `{query}` slot since #455, so its presence in ``steerable``
    is a floor the predicate must clear, not merely a package it must read.
    """
    packages = connectors.connector_packages(connectors.DEFAULT_CONNECTORS_DIR)
    assert len(packages) >= MINIMUM_PACKAGES_SCANNED_FOR_PATH_SLOTS

    steerable = {"<the worked example, path slot>": parse_connector(_with_path_query_slot())}
    for package in packages:
        connector = load_connector(package)
        if QUERY_PLACEHOLDER in urlsplit(connector.list.url_pattern).path:
            steerable[package.name] = connector

    assert "infojobs_es" in steerable, (
        "infojobs_es has carried a path {query} slot since #455 (T173); a "
        "predicate that finds none has stopped reading the real library, not "
        "merely lost the one package this floor was written for"
    )

    sent = {}
    for name, connector in steerable.items():
        for dot_segment in sorted(DOT_SEGMENTS):
            try:
                sent[f"{name} {dot_segment!r}"] = build_list_urls(
                    connector, page_count=1, query=dot_segment
                )
            except ConnectorError:
                continue
    assert sent == {}


def test_the_two_builders_read_one_dot_segment_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    """`_templated_url` refused dot-segments with its own literal. T175 moved it
    into `DOT_SEGMENTS`, and this shows behaviourally, not by reading source,
    that both builders read it. With the set swapped for another value, both
    refuse that value and both let `..` through. The real set is RFC 3986
    §3.3's two, written out here from the RFC."""
    assert frozenset({".", ".."}) == DOT_SEGMENTS
    for module in (connectors.model, connectors.read):
        monkeypatch.setattr(module, "DOT_SEGMENTS", frozenset({"swapped"}))
    listing = parse_connector(_with_path_query_slot())
    template = parse_connector(TEMPLATE_CONNECTOR)

    def detail_url(value: str) -> object:
        record = {"id": value, "slug": "x", "position": "P"}
        (row,) = parse_list_page(template, json.dumps([record]))
        return row.get("detail_url")

    with pytest.raises(ConnectorError, match="dot-segment"):
        build_list_urls(listing, page_count=1, query="swapped")
    assert detail_url("swapped") is None
    assert build_list_urls(listing, page_count=1, query="..")
    assert detail_url("..") is not None


def test_a_board_with_no_query_slot_reports_that_rather_than_pretending() -> None:
    connector = parse_connector(VALID)
    assert not accepts_query(connector)
    assert build_list_urls(connector, page_count=1, query="python") == build_list_urls(
        connector, page_count=1
    )


def test_the_second_placeholder_does_not_reopen_the_first_ones_hole() -> None:
    """`{query}` is a second *literal*, not permission for a template."""
    connector = parse_connector(VALID)
    for hostile in ("{0.__class__}", "{query!r}", "{}", "{QUERY}"):
        body = VALID.replace(connector.list.url_pattern, connector.list.url_pattern + hostile)
        with pytest.raises((ConnectorError, ValidationError, ValueError)):
            parse_connector(body)


def test_every_shipped_connector_that_takes_a_query_still_builds_a_url() -> None:
    """The library's own packages, not a fixture: a `{query}` written into a
    committed `url_pattern` must be reachable through the real builder."""
    steered = []
    for package in sorted(_CONNECTOR_LIBRARY.iterdir()):
        if not (package / "connector.yaml").is_file():
            continue
        connector = parse_connector((package / "connector.yaml").read_text(encoding="utf-8"))
        if not accepts_query(connector):
            continue
        steered.append(package.name)
        url = build_list_urls(connector, page_count=1, query="ingeniero de datos")[0]
        assert "{query}" not in url and "%20" in url
    assert steered, "no shipped connector takes a query — the aim is baked in again"


# ---------------------------------------------------------------------------
# T132 / #356 — taking part of a text node without an expression language


def _one_item(item_html: str, fields: dict[str, dict[str, str]]) -> dict[str, str]:
    """One list row parsed by a connector declaring `fields`, and nothing else."""
    from integral.connectors import parse_list_page

    connector = parse_connector(
        f"""
site: exampleboard
locale: en
version: "1.0.0"
last_verified: "2026-09-06"
auth: none
list:
  url_pattern: "https://exampleboard.test/jobs"
  item: "article.card"
  fields:
{_fields_yaml({"text": {"css": "article.card"}, **fields})}
"""
    )
    return parse_list_page(connector, f"<html><body>{item_html}</body></html>")[0]


def _fields_yaml(fields: dict[str, dict[str, str]]) -> str:
    lines = []
    for name, spec in fields.items():
        lines.append(f"    {name}:")
        for key, value in spec.items():
            lines.append(f'      {key}: "{value}"')
    return "\n".join(lines)


CARD = (
    '<article class="card">'
    '<a class="link" href="/at/acme/staff-python-engineer">Staff Python Engineer</a>'
    '<span class="salary">€50.000 - €65.000</span>'
    "</article>"
)


def test_a_salary_band_in_one_text_node_becomes_a_range() -> None:
    """`landing.jobs` writes the whole band into one span. Before this the
    connector could name the span and take nothing but the whole string, so the
    only board reachable through this format that publishes pay in euros could
    not have its pay read."""
    record = _one_item(
        CARD,
        {
            "title": {"css": "a.link"},
            "salary_min": {"css": "span.salary", "take": "range_low"},
            "salary_max": {"css": "span.salary", "take": "range_high"},
            "salary_currency": {"css": "span.salary", "take": "currency"},
        },
    )
    assert record["salary_min"] == "50000"
    assert record["salary_max"] == "65000"
    assert record["salary_currency"] == "EUR"


def test_the_range_survives_the_round_trip_into_an_offer() -> None:
    """The vocabulary emits text, `build_offer` re-reads it with `_as_float`.
    A thousands separator rendered back into that text would be re-read in the
    other convention, turning 50000 into 50."""
    from integral.connectors import build_offer

    connector = parse_connector(
        """
site: exampleboard
locale: en
version: "1.0.0"
last_verified: "2026-09-06"
auth: none
list:
  url_pattern: "https://exampleboard.test/jobs"
  item: "article.card"
  fields:
    text: {css: "article.card"}
    title: {css: "a.link"}
"""
    )
    offer = build_offer(
        connector,
        list_fields={
            "title": "Staff Python Engineer",
            "text": "an advert body",
            "salary_min": "50000",
            "salary_max": "65000",
            "salary_currency": "EUR",
        },
        url="https://example.test/at/acme/staff-python-engineer",
    )
    assert offer.salary is not None
    assert (offer.salary.min, offer.salary.max) == (50000.0, 65000.0)
    assert offer.salary.currency == "EUR"


@pytest.mark.parametrize(
    "text",
    [
        "€60.000",  # one figure is not a band
        "Competitive",  # no figures at all
        "€250 - €350 per day, 40 hours",  # three, and nobody can say which two
        "€1.2.3 - €65.000",  # a run `_as_float` refuses leaves one number, not two
    ],
)
def test_text_that_is_not_a_band_yields_nothing_not_the_whole_string(text: str) -> None:
    """#356's negative control, in the direction that matters. A missing salary
    is a gap the candidate can see; `€250 - €350 per day, 40 hours` landing in
    `salary_min` is a number that is wrong and looks fine."""
    record = _one_item(
        CARD.replace("€50.000 - €65.000", text),
        {
            "title": {"css": "a.link"},
            "salary_min": {"css": "span.salary", "take": "range_low"},
        },
    )
    assert "salary_min" not in record, record


def test_two_currencies_in_one_string_is_no_currency() -> None:
    """A conversion or a comparison. Either way nobody can say which one the
    pay is in, and picking the first is picking by document order."""
    record = _one_item(
        CARD.replace("€50.000 - €65.000", "€50.000 - €65.000 (about $54,000 - $70,000)"),
        {"title": {"css": "a.link"}, "salary_currency": {"css": "span.salary", "take": "currency"}},
    )
    assert "salary_currency" not in record, record


def test_last_text_node_drops_a_prefix_that_is_a_sibling_piece() -> None:
    """#356's own board: `arbeitsagentur.de` offers three elements holding the
    title and every one carries `1.` in front of it. In all three the title is
    the final text piece, which is why this member adds no syntax — no prefix
    string, no index, nothing a connector supplies."""
    record = _one_item(
        '<article class="card">'
        '<h2 class="titel"><span>1.&nbsp;</span><span>Python Entwickler (m/w/d)</span></h2>'
        "</article>",
        {"title": {"css": "h2.titel", "take": "last_text_node"}},
    )
    assert record["title"] == "Python Entwickler (m/w/d)"

    plain = _one_item(
        '<article class="card"><h2 class="titel">1.&nbsp;Python Entwickler (m/w/d)</h2></article>',
        {"title": {"css": "h2.titel", "take": "last_text_node"}},
    )
    # One text piece, so there is nothing to drop — and the value is returned
    # whole rather than emptied. A connector must not be able to lose a title
    # by declaring a take the markup does not need.
    assert "Python Entwickler (m/w/d)" in plain["title"]


def test_a_take_this_vocabulary_does_not_name_is_refused_at_load() -> None:
    """The whole point of a closed vocabulary. A connector naming `regex` or
    `slice` must fail to load, not be ignored at parse time and read as a plain
    selector — which is how a field silently returns the unedited string."""
    with pytest.raises((ValidationError, ConnectorError)):
        parse_connector(
            """
site: exampleboard
locale: en
version: "1.0.0"
last_verified: "2026-09-06"
auth: none
list:
  url_pattern: "https://exampleboard.test/jobs"
  item: "article.card"
  fields:
    text: {css: "article.card"}
    title: {css: "a.link", take: "regex:(.*)"}
"""
        )


def test_last_text_node_and_attr_cannot_be_combined() -> None:
    """They read different things, and silently preferring one would make the
    file say something it does not do."""
    with pytest.raises((ValidationError, ConnectorError)):
        parse_connector(
            """
site: exampleboard
locale: en
version: "1.0.0"
last_verified: "2026-09-06"
auth: none
list:
  url_pattern: "https://exampleboard.test/jobs"
  item: "article.card"
  fields:
    text: {css: "article.card"}
    title: {css: "a.link", attr: "href", take: "last_text_node"}
"""
        )


def test_the_low_end_is_the_smaller_figure_not_the_first_one() -> None:
    """Document order is not the band's order. `hasta €65.000, desde €50.000`
    reads the same way to a person and backwards to `numbers[0]`, and a
    `salary_min` above its `salary_max` is refused by `Salary` — so the mistake
    surfaces as a dropped offer rather than as a wrong number, which is worse
    to diagnose and just as lossy."""
    record = _one_item(
        CARD.replace("€50.000 - €65.000", "hasta €65.000, desde €50.000"),
        {
            "title": {"css": "a.link"},
            "salary_min": {"css": "span.salary", "take": "range_low"},
            "salary_max": {"css": "span.salary", "take": "range_high"},
        },
    )
    assert (record["salary_min"], record["salary_max"]) == ("50000", "65000")


# ---------------------------------------------------------------------------
# T133 — a named client, never a header the connector writes


_HTMX_BOARD = """
site: htmxboard
locale: en
version: "1.0.0"
last_verified: "2026-09-06"
auth: none
list:
  url_pattern: "https://htmxboard.test/hiring/jobs/?job_search={query}"
  client: htmx
  client_target: "mc_1"
  item: "li.list-group-item"
  fields:
    title: {css: "a.stretched-link"}
    text: {css: "li.list-group-item"}
    detail_url: {css: "a.stretched-link", attr: "hx-get"}
"""


def test_a_named_client_sends_its_fixed_headers() -> None:
    """foorilla.com serves its listing only to an htmx request. Measured
    2026-09-06 from a browser capture and reproduced from a cold shell:
    `HX-Request: true` alone answers 400; with `HX-Target` it answers 200 and
    the full fragment. No cookie, no CSRF token, no account — the site is
    public and the request has a shape."""
    connector = parse_connector(_HTMX_BOARD)
    request = build_list_requests(connector, query="agentic")[0]
    assert request.headers == {"HX-Request": "true", "HX-Target": "mc_1"}


def test_a_connector_with_no_client_sends_no_headers() -> None:
    """Every connector written before this one is unchanged."""
    connector = parse_connector(
        _HTMX_BOARD.replace("  client: htmx\n", "").replace('  client_target: "mc_1"\n', "")
    )
    assert build_list_requests(connector, query="agentic")[0].headers == {}


@pytest.mark.parametrize(
    "target",
    [
        "mc_1: x\\r\\nAuthorization",  # a second header by concatenation
        "mc 1",  # whitespace
        "Authorization: Bearer x",
        "1mc",  # an id does not start with a digit
        "",
    ],
)
def test_a_target_that_is_not_an_element_id_is_refused_at_load(target: str) -> None:
    """The single value crossing the file boundary. It is an id, validated as
    one — no colon-space, no newline, nothing that could terminate this header
    and begin an `Authorization`."""
    with pytest.raises((ValidationError, ConnectorError)):
        parse_connector(_HTMX_BOARD.replace('client_target: "mc_1"', f'client_target: "{target}"'))


def test_a_client_this_vocabulary_does_not_name_is_refused_at_load() -> None:
    """The property being preserved is that header *names* are this module's.
    A connector naming an unknown client must fail to load, not be ignored and
    silently send nothing — which reads as "the board returned an empty page"."""
    with pytest.raises((ValidationError, ConnectorError)):
        parse_connector(_HTMX_BOARD.replace("client: htmx", "client: curl"))


def test_a_target_without_a_client_is_refused() -> None:
    """A file that declares a target and no client says something it does not
    do: the target would be silently dropped and the board would answer 400."""
    with pytest.raises((ValidationError, ConnectorError)):
        parse_connector(_HTMX_BOARD.replace("  client: htmx\n", ""))


def test_no_client_can_name_a_header() -> None:
    """The rule this relaxes, asserted rather than described: every header name
    the engine can emit is a literal in `integral.connectors`. A connector declaring
    `headers:` is refused by `Strict` for not being a field at all."""
    from integral.connectors import client_headers

    for client in ("htmx",):
        for name in client_headers(client, "mc_1"):
            assert name.lower().startswith("hx-"), name
    assert client_headers(None, "mc_1") == {}
    with pytest.raises((ValidationError, ConnectorError)):
        parse_connector(
            _HTMX_BOARD.replace("  client: htmx\n", '  headers: {"Authorization": "Bearer x"}\n')
        )


@pytest.mark.parametrize(
    ("text", "low", "high"),
    [
        # A magnitude suffix is a whole token, never the first letter of a word.
        ("USD 174,000-252,000 Mountain View", "174000", "252000"),
        ("EUR 40.000-50.000 Madrid", "40000", "50000"),
        ("EUR 40.000-50.000 Kiel", "40000", "50000"),
        ("EUR 40.000-50.000 M\u00e1laga", "40000", "50000"),
        ("EUR 40.000-50.000 M\u00f3stoles", "40000", "50000"),
        ("EUR 40.000-50.000 \u00c1vila", "40000", "50000"),
        ("USD 174K-252K Mountain View", "174000", "252000"),
        ("CAD 150k-190k", "150000", "190000"),
        ("$1.5M - $2M", "1500000", "2000000"),
    ],
)
def test_take_reads_a_magnitude_only_as_a_whole_token(text: str, low: str, high: str) -> None:
    from integral.connectors import _take

    assert _take("range_low", text) == low
    assert _take("range_high", text) == high


def test_first_text_node_reads_the_place_before_a_marker_child() -> None:
    from integral.connectors import parse_list_page

    connector = parse_connector(
        _HTMX_BOARD.replace(
            '    text: {css: "li.list-group-item"}',
            '    text: {css: "li.list-group-item"}\n'
            '    location_raw: {css: ".place", take: first_text_node}',
        )
    )
    html = (
        '<li class="list-group-item"><a class="stretched-link" hx-get="/x/">T</a>'
        '<div class="place">  Vienna,  AT <span>[R]</span> tail</div></li>'
    )
    [row] = parse_list_page(connector, html)
    assert row["location_raw"] == "Vienna, AT"


def test_first_text_node_cannot_combine_with_attr() -> None:
    with pytest.raises((ValidationError, ConnectorError)):
        parse_connector(
            _HTMX_BOARD.replace(
                '    text: {css: "li.list-group-item"}',
                '    text: {css: "li.list-group-item"}\n'
                '    location_raw: {css: ".place", attr: title, take: first_text_node}',
            )
        )


# ---------------------------------------------------------------------------
# the HTML tree: implied end tags, bounded depth, linear tail scan


@pytest.mark.parametrize(
    "markup",
    [
        "<ul><li><b>A</b><i>a</i><li><i>b</i><li><b>C</b><i>c</i></ul>",
        "<div><p><b>A</b><i>a</i><p><i>b</i><p><b>C</b><i>c</i></div>",
        "<dl><dt><b>A</b><i>a</i><dd><i>b</i><dt><b>C</b><i>c</i></dl>",
        "<table><tr><td><b>A</b><i>a</i><tr><td><i>b</i><tr><th><b>C</b><i>c</i></table>",
        "<table><tr><td><b>A</b><i>a</i><td><i>b</i><th><b>C</b><i>c</i></tr></table>",
        "<table><tbody><tr><td><b>A</b><i>a</i><tbody><tr><td><i>b</i>"
        "<tfoot><tr><td><b>C</b><i>c</i></table>",
        "<select><option><b>A</b><i>a</i><option><i>b</i><option><b>C</b><i>c</i></select>",
    ],
)
def test_an_omitted_end_tag_does_not_nest_the_next_row_inside(markup: str) -> None:
    rows = [
        node
        for node in parse_html(markup).iter_descendants()
        if node.tag in {"li", "p", "dt", "dd", "tr", "td", "th", "option"}
        and any(getattr(child, "tag", None) == "i" for child in node.children)
    ]
    assert [row.text_content() for row in rows] == ["A a", "b", "C c"]


def test_a_nested_list_stays_nested() -> None:
    root = parse_html("<ul><li>a<ul><li>b</li></ul>c</li><li>d</li></ul>")
    items = [n for n in root.iter_descendants() if n.tag == "li"]
    assert [n.text_content() for n in items] == ["a b c", "b", "d"]


@pytest.mark.parametrize("opening", ["<li>job", "<p>para ", "<div>", "<span>", "<b>x"])
def test_thousands_of_unclosed_elements_parse(opening: str) -> None:
    root = parse_html(opening * 3000 + "end")
    assert "end" in root.text_content()
    assert "end" in root.raw_text()
    assert len(list(root.iter_descendants())) == 3000


def test_the_tail_scan_copies_the_page_once() -> None:
    """A page full of comments and bare `<` was rebuilt once per rewrite."""
    page = "<!-- c -->a < b " * 100_000
    started = time.monotonic()
    text = parse_html(page).text_content()
    assert time.monotonic() - started < 20
    assert text.count("a < b") == 100_000


# ---------------------------------------------------------------------------
# salary text and currency spellings


@pytest.mark.parametrize(
    ("text", "low", "high", "currency"),
    [
        ("£40-50k", "40000", "50000", "GBP"),
        ("£40 - £50k", "40000", "50000", "GBP"),
        ("40 to 50K EUR", "40000", "50000", "EUR"),
        ("30k€ - 40k€", "30000", "40000", "EUR"),
        ("30 k€ - 40 k€", "30000", "40000", "EUR"),
        ("US$120k - US$150k", "120000", "150000", "USD"),
        ("A$90,000 - A$110,000", "90000", "110000", "AUD"),
        ("50000 - 60000 m/w/d", "50000", "60000", None),
        ("50000 - 60000m/w/d", "50000", "60000", None),
        ("£1.2M - £1.5M", "1200000", "1500000", "GBP"),
        ("£1 M - £2 M", "1000000", "2000000", "GBP"),
        ("1 m€ - 2 m€", "1000000", "2000000", "EUR"),
        ("50000 - 60000 M/W/D", "50000", "60000", None),
        ("50k - 60000", "50000", "60000", None),
        ("50000 - 60000 M/H", "50000", "60000", None),
        ("1 m PLN - 2 m PLN / month", "1000000", "2000000", "PLN"),
        ("1.5 m EUR - 2 m EUR / year", "1500000", "2000000", "EUR"),
        ("1 m zł - 2 m zł", "1000000", "2000000", "PLN"),
        ("from 40-50k EUR", "40000", "50000", "EUR"),
        ("€45 - 50K", "45000", "50000", "EUR"),
        ("USD 120-150k", "120000", "150000", "USD"),
        ("40-50k €", "40000", "50000", "EUR"),
        # near misses that stay unread
        ("40k-50", None, None, None),
        ("£50k, 25 days", None, None, "GBP"),
        ("25 days, £50k", None, None, "GBP"),
        ("90-50k", None, None, None),
        ("Band 6 - £40k", None, None, "GBP"),
        ("Grade 7 - £50k", None, None, "GBP"),
        ("Nivel 5 - 30k€", None, None, "EUR"),
        ("Grupo 10 - 25k €", None, None, "EUR"),
        ("Hours 37.5 - £40k", None, None, "GBP"),
        ("Ingenieur 5 - 30k €", None, None, "EUR"),
        ("Electron 5 - 50k €", None, None, "EUR"),
        ("Nivel: 5 - 30k €", None, None, "EUR"),
        ("Grupo: 10 - 25k €", None, None, "EUR"),
        ("Grade #7 - 45k EUR", None, None, "EUR"),
        ("Band 6 - 40k", None, None, None),
        ("6 - £40k", None, None, "GBP"),
        ("CA$5 - CA$6", "5", "6", None),
        ("K€ 5 - 6", "5", "6", None),
    ],
)
def test_salary_text_spellings(
    text: str, low: str | None, high: str | None, currency: str | None
) -> None:
    assert connectors._take("range_low", text) == low
    assert connectors._take("range_high", text) == high
    assert connectors._take("currency", text) == currency


def test_a_json_number_with_three_decimals_is_not_read_as_thousands() -> None:
    assert _as_float(dig({"rate": 85.125}, ("rate",))) == 85.125
    assert _as_float(dig({"rate": "85.125"}, ("rate",))) == 85125.0


@pytest.mark.parametrize(
    ("written", "stored"),
    [("€", "EUR"), ("eur", "EUR"), (" Eur ", "EUR"), ("US$", "USD"), ("HUF", "HUF")],
)
def test_build_offer_stores_the_iso_currency_code(written: str, stored: str) -> None:
    offer = build_offer(
        parse_connector(VALID),
        list_fields={
            "text": "Backend role.",
            "salary_min": "30000",
            "salary_currency": written,
            "salary_period": "year",
        },
    )
    assert offer.salary is not None
    assert offer.salary.currency == stored


@pytest.mark.parametrize("written", ["doubloons", "kr", "huf", "¥"])
def test_build_offer_drops_a_band_in_a_currency_nobody_can_name(written: str) -> None:
    offer = build_offer(
        parse_connector(VALID),
        list_fields={
            "text": "Backend role.",
            "salary_min": "30000",
            "salary_currency": written,
            "salary_period": "year",
        },
    )
    assert offer.salary is None


@pytest.mark.parametrize("name", ["weworkremotely_en", "remotive_en"])
def test_a_listing_with_no_company_element_leaves_the_company_unset(name: str) -> None:
    connector = load_connector(_CONNECTOR_LIBRARY / name)
    page = (_CONNECTOR_LIBRARY / name / "fixture" / "list.html").read_text(encoding="utf-8")
    rows = parse_list_page(connector, page)
    assert rows
    assert all("company" not in row for row in rows)
