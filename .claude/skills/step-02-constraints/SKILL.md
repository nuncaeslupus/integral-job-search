---
name: step-02-constraints
description: Step 2 (`constraints`) of the candidate process — settles what would rule a job out — residence, pay floor, mobility, permits. Do NOT use for a candidate volunteering trait or history content mid-conversation — capture it and route to step 3 or 4, do not force it into a constraint field.
---

# step-02-constraints

The candidate settles what would rule a job out — and sees it as a short list they can correct, not a form they filled in.

CANARY: step-02-constraints-loaded-2026-08-18-f42ed484-9c81575b4c43384b

**Required.** No candidate reaches a ranking without this step — §2.5 promises every *offered* step may be declined, and this is not one of those.

## When to load

Load when the candidate's session is at step 2 (`constraints`) of the thirteen-step
process (`status/spec-v2-steps.md`) — the previous step finished, or the step runtime's
`offered()`/`decide_resumption()` (T34/T35) names `constraints` as where this candidate should
be. Phase: **first_run**.

If the runtime (`integral.step_runtime.offered`) is not offering `constraints` for this candidate, defer to whichever step it does offer instead of running this one out of turn.

## Preconditions and inputs

A resolved handle. Runs whether or not Intake did; this step is required and Intake is not, so it can never depend on Intake's output existing.

**Reads:** `cv/master.json` and its claims — optional. `constraints.json` from a previous run — optional.

## Protocol — the manner, not the mechanism

- With claims available, open by showing what was inferred and ask for corrections; with none, ask directly.
- Cover residence and currency, work authorisation per country, languages and level, hours and availability, pay floor, employment mode, mobility (remote, commute, relocation, cross-border), and notice period. Ask warmly and one thing at a time.
- **When commuting is in scope, ask how far — and record the places, not the feeling.** "I can move, but in the province of Barcelona, or at most Girona or Tarragona — I want to sleep at home each day" is not relocation and is not a plain yes to on-site work anywhere in the country. Ask which places they would travel to and back from within a day, and record them in `location.commutable_regions`; a radius left as a remark filters nothing, and the candidate goes on being shown jobs four hundred kilometres away (D-20). A radius only makes sense alongside accepting on-site work — someone who will not go in at all has no travel limit to state.
- **Employment mode is a status or a preference, never a menu of arrangements.** The two modes that can be recorded are payroll employment and genuine self-employment (`employed`, `contracting`). Ask which one they are on now, or which one they would rather be on — "are you set up as autónomo?", or "would you consider going autónomo, or would you rather be on payroll?" — and record the answer against those two.
- Ask about the things that quietly rule out whole employers — sectors, causes, employer kinds, countries — using the prepared list of *usual suspects* as material to draw from, never a checklist to read aloud.
- **A topic they rule out in words is recorded the moment they say it, in their own words** — "no banking", "nothing to do with betting", "I am done with buying-and-selling companies". It is not a constraint field: it is an exclusion, kept beside the aim, and every later search leaves out any advert whose title or text says it. Record each one on its own, with what they actually said:

  ```bash
  uv run python -m integral.sourcing_exclusions record --handle <handle> \
      --about sector:banca --words "no banking, please" \
      --term banking --term bank --term bancari --term bancario --term bancaria
  ```

  `--about` is `<facet>:<value>` (`sector:banca`, `topic:betting`), the value in the candidate's own word. **When they rule out a named employer, record `employer:<name>` (`--about employer:"Foo Restauración"`), not a sector.** A sector is matched against the advert's text, and most of one employer's adverts never say what it sells (one such employer had 41 stored adverts and the sector held 9). `employer:` is matched against the offer's company as a whole name — case, accents, a board's trailing " logo", a legal form ("S.L.") and a title's " en <Empresa>" are ignored; "Bar" does not rule out "Barclays" — and it needs no translations, but **record the brand and legal-name variants the candidate may meet as `--term`s** (`--about employer:"Foo" --term "Foo Restauración"`): a different trading name is a different employer to the matcher. An advert that names no employer at all cannot be checked against it, so it is **shown**, and the `sin empresa indicada` line at ranking says it was not checked. **When they rule out a skill they lack ("nunca he usado Go, así que fuera"), record `skill:<technology>` (`--about skill:go --term golang`), not a text topic.** It holds an advert only where step 8 *read* the advert and recorded that skill as **required**: a plus, an option among several ("Java, Go or Python"), an example, something the advert will teach or says it does not need, the company's own stack, or the verb "go" are all shown. An advert step 8 has not read yet is **shown and marked pending** ("not yet read for Go"), never held on a guess from its words; it is held once its extraction lists the skill as required. Record what the tool knows (`integral.stack_fit.VOCABULARY`) or a plain word; `--term` supplies other spellings ("golang"). Say it back honestly: "adverts that require Go are out once I've read them; ones that only mention it are not, and ones I haven't read yet are shown with a note". Adverts say it in the three languages the boards use, so **supply the Spanish, English and Catalan forms with a repeatable `--term`** ("banca" with `banking`, `bank`, `bancari`, `bancario`, `bancaria`; "ciberseguridad" with `cybersecurity`, `ciberseguretat`). The tool matches **whole words and phrases only**, plus the plain plural of a word of four letters or more: `banca` does not find `bancario` or `banco`, so record the singular, the adjective and every other form as its own `--term`. Do this when they say it, not at the end of the step. Say it back in one line — "Noted, nothing on banking will reach you" — and never promise more than word matching does: an advert that only *alludes* to the topic, or that uses the word as a metaphor, is out of its reach.
- An unconfirmed claim stays `unknown`; unknown neither passes nor vetoes, and surfaces later as something still owed.

**Say what is happening before a silence.** Work the candidate waits through — creating their profile, running a check, saving what they have just said — is named **before** it starts, in one short line, and closed when it finishes. Acknowledge the person first, then do the work, then come back to them; never open a run of tool calls on someone who has just answered. An unexplained pause is indistinguishable from a tool that has hung, and the candidate has no way to ask.

In this step that sounds like:

```text
"Saving those so nothing that breaks them reaches you — one moment."
…then, once the work is finished…
"All set — those are saved. Nothing that breaks them will reach you. …"
```

**Never:**

- Never leave a field blank — every constraint field ends the step `stated`, `declined` or `unknown`, and a blank field is indistinguishable from a question nobody asked.
- Never read the usual-suspects list out as a checklist — pick what fits what they already said, and ask it as curiosity.
- Never offer *falso autónomo* as a mode the candidate might want: it is an illegal arrangement — being engaged as self-employed while working under an employer's direction and hours — and not one of the two recordable modes. It may be asked about as something happening to them now, and named when warning them off an advert; it is never put to them as a choice.

## Lead with the recommendation

§3.3 makes the shortcut the candidate's to take and the full run the default, and says why: the
more the tool knows, the better the results. So at the end of this step the offered skip is
never a neutral pair — this step is Required, so it is never the one skipped: once it is done,
recommend the next step, with the reason in a clause, then name the skip second. The tool never
takes the skip for them.

```text
"I'd recommend we go through your history next, now your limits are set — stories from past roles are what let me tell what you're good at. We can stop here and look at real jobs with what I have, but I'd be matching on the CV alone. Shall we?"
```

## Storing what they say

One `resolve` call stores the answers: it appends the evidence rows, records the declines and
rewrites `profile/constraints.json` with all ten fields. Never edit that file, and call it as
answers arrive; a field with no turn keeps what it had.

```python
from datetime import UTC, datetime

from integral.constraints_step import CandidateTurn, read_claims, resolve
from integral.identity import ProfileStore
from integral.profile import EvidenceLog
from integral.state_home import profiles_root

store = ProfileStore(profiles_root(), "<handle>")
now = datetime.now(UTC).isoformat(timespec="seconds")

read_claims(EvidenceLog(store))   # what Intake inferred, by field: show it before asking
result = resolve(store, [
    CandidateTurn("salary", "state", {"floor": 45000, "currency": "EUR"}, "nothing under 45k"),
    CandidateTurn("location", "state", {
        "country": "ES", "accepts_onsite_in_country": True,
        "commutable_regions": ["Barcelona", "Girona"],
    }, "Barcelona, or at most Girona"),
    CandidateTurn("availability", "decline"),
], now=now)
[r.field for r in result.resolutions if r.state == "unknown"]   # still owed
```

`action` is `state`, `confirm` (corrects a claim, with its value; refused when there is no claim)
or `decline`. The fourth argument is their own words. The ten fields and the values each takes are
`integral.candidate.FIELD_MODELS`; a value that does not fit raises and writes nothing.

## Stop rule

Every constraint field is `stated`, `declined` or `unknown` — never blank. **Hard cap: 14 questions**, after which whatever is unresolved stays `unknown` and the step ends.

## When declined

A declined field records `declined`, distinct from `unknown`: it means do not ask again. The step continues to the next field. A candidate who declines everything still leaves with a valid constraints file in which nothing filters.

## Outputs

`profile/constraints.json` (derived), evidence rows for each answer. Unknowns are shown as unknowns, never hidden.

## Boundary

**Invite forward; never close by offering to end the session.** Leaving is always allowed and
never the suggestion — the exit is offered only when the session has actually run long, or the
candidate sounds tired, and never as the standard close of this step. Naming it every time asks
someone who has answered four steps four separate times whether they would rather leave.
This governs the **exit** alone. §3.3's *offered skip* — "we can stop here and go look at real
jobs with what I have" — is a move **forward** to a provisional ranking, not a way out, and is
offered at the end of every first-run step exactly as that section requires.

What the tool says out loud when the step ends, verbatim — the settled example from the spec:

```text
"Right — remote or Barcelona, nothing under €45k, and you'd rather not do defence work. That's already enough to search on. It'll be a rough list though: I'd carry on to your history first, because the stories are what turn a rough list into a good one. Carry on, or shall I show you a first pass now?"
```

Writes `last_activity`.

If the conversation is already long, `CLAUDE.md`, section "Suggest compacting once, at a step boundary", says whether and how to suggest compacting here.

## Checkpoint — the number, not the prose

The step's acceptance gate is **`constraint_field_resolution == 1.0`**,
owned by **T24**. That gate is a build-time measurement over evidence this step's
conversation produces; it is not computed here, and this skill's prose never asserts it passed.

What this skill checks, mechanically, before ending the step: run
`${CLAUDE_SKILL_DIR}/scripts/run_checkpoint.py --id <handle> [--input-dir <profiles-root>]`,
this skill's own checkpoint script. It reads the candidate's
`session/state.json` (T35) and profile tree (T34) and reports whether this step's *machine-visible*
half of the stop rule is met — every artefact `constraints` produces is present, and nothing is
left outstanding in the recorded position — never by asking the model to eyeball the transcript
and decide.

Exit 0 means that half is satisfied *and* this step's acceptance gate is built, so the run
may be read as the step having passed. Exit 1 means coverage is not met (still open, or
blocked on a missing input). Exit 2 means the candidate or step could not be read. Exit 3
means coverage is met but the gate is not built, so the step cannot be certified — a
covered step is not a passed one (D-21).

The script writes its result to the candidate's own tree at `session/checkpoint-constraints.json`, never to a shared or
global path.

## Gotchas

- **Pre-sourcing starts here.** Once country, field and reach are settled, connector work can begin in the background while the conversation continues — nothing is shown and nothing waits on it.
- `declined` survives a re-run — declining is an answer, not a gap to re-ask.
