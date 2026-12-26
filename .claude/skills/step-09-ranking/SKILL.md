---
name: step-09-ranking
description: Step 9 (`ranking`) of the candidate process — presents the live offers in order, each position's reason cited from the ad. Do NOT use for collecting the candidate's opinion of what they see — that belongs to step 10, which follows this one.
---

# step-09-ranking

The candidate sees the live offers in order, each with the reason it sits where it does, in words from the advert and numbers in their currency.

CANARY: step-09-ranking-loaded-2026-08-18-f42ed484-59789561a5c8873b

**Required.** No candidate reaches a ranking without this step — §2.5 promises every *offered* step may be declined, and this is not one of those.

## When to load

Load when the candidate's session is at step 9 (`ranking`) of the thirteen-step
process (`status/spec-v2-steps.md`) — the previous step finished, or the step runtime's
`offered()`/`decide_resumption()` (T34/T35) names `ranking` as where this candidate should
be. Phase: **loop**.

If the runtime (`integral.step_runtime.offered`) is not offering `ranking` for this candidate, defer to whichever step it does offer instead of running this one out of turn.

## Preconditions and inputs

Extractions for the live offers, and `profile/constraints.json`. Weights are optional: without them the ranking is L1 and says so.

**Reads:** `extractions/*`; `profile/constraints.json`; `profile/weights.json` — optional; `profile/traits.json` (every dimension with evidence is priced or named as unpriced, T243); `cv/master.json` and the skill statements in `profile/evidence.jsonl`, through `integral.stack_fit` (T219) and `integral.fit` (T244).

**Which copy of an offer is read.** When the brief resolved the employer's own posting, the command ranks and prints that copy (`integral.canonical_ad.primary_offer`), never the aggregator's: quote its text, salary and location.

## Run the ranking

One command ranks the live offers (`new` or `shortlisted`, not a copy of another) and prints what to show. Run it from the repo root; never assemble its calls by hand.

```bash
uv run python -m integral.ranking_run --handle <handle> --preview   # 1. which offers need a brief; stores no ranking
# 2. brief each offer it lists (see "Brief the employer" below)
uv run python -m integral.ranking_run --handle <handle> --present   # 3. stores the ranking, records the batch as shown
```

Then show what step 3 printed, in the same turn. With neither flag it stores the ranking and records nothing as shown: use that when the candidate asked not to see rankings for now. `--limit` is the cards at once (5) and `--offset 1` the next group, when they ask for more. `--root` names a profiles root other than the default, and `--present --phrase "..."` keeps a phrase with the recorded batch.

An advert that exit 1 names for step 8 is read by running step 8 on it, however thin its text; one closed at the source is marked `expired` (`integral.applications mark`), which takes it out of the run.

- **Pay is converted, or the offer is refused.** An offer printed as `not ranked` pays in a currency with no rate, or by the day or the hour. Pass a dated, sourced rate with `--rate <CURRENCY> <units of the ranking's currency for one> <YYYY-MM-DD> "<source>"` (repeatable) and run again, or tell the candidate it was left out. Never guess a rate.
- **Exit 1** names an input that is missing and the step that makes it, or says that no offer of the group can be shown. **Exit 2** is an unknown handle, or an argument or stored record that cannot be used, or that no live offer can be ranked because every offer's pay is refused (pass `--rate` where a currency lacks one, else tell the candidate). Neither is a ranking.

The output has the cards, then `Say with the list` and `Say after the cards`. The cards and the last two lines are in the profile's language; the rest may not be. Say every line of both, in the candidate's language; the sections below say how.

## Protocol — the manner, not the mechanism

- No questions — this step presents. **Presentation is half the specification**, not a rendering detail. Show a handful at a time, not forty.
- Lead with the offer and the one thing that most moved it, not with a score. A card: title and employer, facts as bullets (pay gross and net-equivalent, hours, location, contract), then one line of what actually matters — including the bad part.
- Where the list is rendered as a page, it is a template filled from the normalised offer JSON — never a paragraph assembled by a model.
- Where an offer is out of reach today but reachable, say what it would take and ask whether that is of interest, rather than assigning homework. Lead with whether you recommend pursuing it (see "Lead with the recommendation").

**Say what is happening before a silence.** Work the candidate waits through — creating their profile, running a check, saving what they have just said — is named **before** it starts, in one short line, and closed when it finishes. Acknowledge the person first, then do the work, then come back to them; never open a run of tool calls on someone who has just answered. An unexplained pause is indistinguishable from a tool that has hung, and the candidate has no way to ask.

In this step that sounds like:

```text
"Scoring and ordering them against what you've told me — one moment."
…then, once the work is finished…
"Thanks for waiting — here's the order, and why. …"
```

**Never:**

- Never show what is unknown about an offer as neutral — an advert silent on hours is not an advert promising good ones.
- Never assemble the card's prose a paragraph at a time by a model — it is a template filled from the normalised JSON.

## Say what the order could not use (T233)

Step 7 hands here with no question asked: never ask whether to rank before showing the list.
The ranked view is shown first, in the same turn. When offers come out not separated, say which
input is missing and that an answer could change it, for the one or two inputs that bear on
the most offers. The command prints at most two as `missing input` (from
`integral.rank.missing_inputs`); say no more than two. When it prints that some offers are level on
everything held, it is a real tie: nothing is missing, say so.

`offers` is how many unseparated offers that input bears on, not how many it would separate:
say "are not currently separated; this answer could change that", never "would separate".
`asked_of: "candidate"` is a question for them. `asked_of: "employer"` (`salary`,
`unknown:<dimension>`) is the advert's silence: never ask the candidate for it; say the advert
does not publish it and that those offers are ranked apart until it does.

When a line starts `no offer has a total`, say first that the dimensions
in its `never_stated` are priced but no advert states them, so they carry nothing in the order.
If `moved_order` is empty, the order is published pay alone and carries none of the candidate's
preferences. If it is not empty, name those dimensions: they moved the order, but only for the
adverts that state them (`stated_by` says how many), so a lower-paid offer can sit above a
higher-paid one. Never say "pay only" then. If `never_stated` is empty, skip that sentence.

## Say what is working and what would widen the fit (T209)

Presenting a list and saying nothing of the candidate is half a ranking. After the cards, say
what in their profile is carrying the list and what would widen it: the two lines under
`Say after the cards`, from the same stack fit the cards used, never from a question and never
invented. Say both, always. `--present` records them with the batch, and the checkpoint reports
`unstated_standing` when the newest batch carries none. A strength is a technology the shown adverts name and the candidate
holds at working level or above; a widening item is one they name that the CV lacks or holds
low. Anything the candidate ruled out — an aversion, a `skill:` exclusion, a constraint naming it — is
never listed as something to improve. The widen line ends by asking whether any of it is of
interest; it is never assigned. When the adverts name no technology the lines say so, and when no
fit was carried at all they say it was not assessed — never praising or faulting nothing.

## Lead with the recommendation

Where the candidate has a choice here — which of the shown offers to react to first, whether to
pursue an offer that needs something they lack, whether to read the adverts for skills (step 8) before
trusting the order — recommend one and say why, then name the others.

```text
"I'd recommend reacting to the Girona one first — it's first because of the no-on-call line, and your reaction to it moves the order most. Or take any of the others you prefer."
```

## Say how the pay was read

The ranking is in the weights' currency, or with no weights (L1) the candidate's own. `pay of …` says how each
shown offer's pay got there: converted at which rate, read from the advert's text, or not published. An offer
with no published pay is ordered among the unpaid ones: say so on its card, and never present that order as a
pay verdict.

## The candidate's stack is data, not a question

What the candidate knows is already on disk: `cv/master.json` (`skills` with levels,
`experience`, `episodes`) and any skill statement they made — an evidence row with a
`skill` stance. *"odio Java"* is `{technology: java, averse: true}`; *"Kubernetes no sé
cómo funciona"* is `{technology: kubernetes, level: none}`. A statement overrides the
CV's level (it is later, and said to us rather than to employers); aversion does not
change the level, so the CV stays true for an application document.

- Each card states the fit in the technology's own name — *"no consta en tu CV: Go,
  TypeScript; nivel bajo: Kubernetes"*. A `mismatch` is part of the bad part the card's
  one line must not hide.
- Asking which technologies the candidate knows, or whether they built something, when
  the CV already says so, tells them the tool did not read what they gave it — that is
  the complaint this section exists for. The one stack question worth asking names a
  technology in `missing`, where the CV is silent.
- When the candidate states a level or an aversion, record it as a `statement` row with
  `skill=SkillStance(...)`, their words in `text`. The next ranking reads it.
- `unknown` means the advert named no technology — say so; it is not a fit.

## Whether they can do the job moves the order (T244)

Three readings against the candidate enter the ranking as their own axes: the stack
(`stack_fit`), the level the advert asks for against the last role held (the CV's titles), and
the advert's English against the CV's English level. Each is a shortfall, never a bonus, and
each is unknown on its own when the advert (or the profile) is silent — an advert that states
nothing about the level is not a match. Say "the advert doesn't say" for an unknown one. Fit breaks
ties; it is never priced.

## What the candidate said is priced, or named as unpriced (T243)

The weights price only what step 6's choices reached; a candidate's traits can carry
evidence on thirty dimensions. Never rank on the weights alone and say nothing of the rest.

- **Say the unpriced dimensions by name**, in the candidate's words for them, for every
  `said but not priced` line: *"what you told me about spoken English doesn't move the order yet —
  it's not priced."* A price stated in another currency than the ranking's is skipped and named there too.
- **A stated trait is a route, not a quiz.** When they say "spoken English costs me" or "I want
  a mentor", record it: `record_stated_price(store, dimension=..., direction="less"|"more",
  strength="slight"|"clear"|"strong", currency=..., text=<their words>, at=now)`. No euro
  figure is asked for; the rung becomes a coarse part-worth under `stated_part_worths`, and a
  fitted one from step 6 outranks it. The next ranking moves.
- `priced by a statement` names the dimensions priced by what they said rather than by choices; say so
  when a card's reason rests on one.

## Record what was shown, and say what was held back

**Brief the employer before the offer is shown for a decision (T344).** An aggregator re-posts adverts under its own name and a posting can be closed at the source while still listed. For each offer `--preview` lists under `No employer brief clears these`, resolve the real employer (apply link, then the advert's wording), find the employer's own copy and whether it is still live, what they do and their sector, published pay or the source of an estimate, and whether they hire in the candidate's country; fetch only what `integral.robots.Robots().allows(url)` permits. Record it with `uv run python -m integral.employer_brief record --id <handle> --offer <id> …` before the batch is shown (it compares the real employer and the brief's own sector words against the candidate's exclusions itself; write `--what` and `--sector` in the language of the exclusions). A brief with no source posting URL, a tripped exclusion, or an employer that does not hire in the candidate's country does not clear the offer, and `--present` keeps it off the list: say so. An offer closed at the source is moved to `expired` with `uv run python -m integral.applications mark <offer_id> expired`, not shown. `uv run python -m integral.employer_brief missing --id <handle>` must list nothing; every offer ever shown counts, so a profile with older presentations starts with a backlog to brief. Brief the backlog, or re-check a stale brief, with the true `--checked-at`: a brief written after the showing counts, and a `--checked-at` later than the moment of writing is refused.

**Flags, not filters.** A card that says since when the advert has been listed, and a `PRIOR` line (the same employer, at the same level, with a near title, was applied to in the last 365 days; boards such as Ashby refuse a second application in that window), never hide or demote an offer. Say the `PRIOR` line next to its offer: the candidate decides.

**Say the withheld count and the reason, every time.** The first line has the shape the owner asked for — *"4 descartadas porque «son de investigación»"*. The command withholds what was applied to, ruled out or expired, the same vacancy under another board's wording once a copy was shown or decided on, and any topic the candidate ruled out, including offers stored before they said it. A filter nobody is told about is indistinguishable from a thin market, which is the same failure `step-07-sourcing` names for liveness, arriving by a different route.

**Say what was not checked, every time (T229):** the offers with no employer, which could not be compared; those shown in an earlier batch (`ya se te habían mostrado antes`); and *"sin leer todavía para saber si lo exigen: skill:go en 3"*, adverts shown while a `skill:<tech>` exclusion could not be applied because step 8 has not read them. If there is one of these last, recommend running step 8 on those adverts first.

## Stop rule

A ranking is produced and presented. **Hard cap: the number shown at once**, so the list stays readable; the rest are available on request.

## When declined

A candidate can ask not to see rankings for now; the run still computes and stores one, so it is there when they come back.

## Outputs

`rankings/<timestamp>.json`, pinned to the `profile_revision` and the sufficiency level that produced it.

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
"Here are the top five. The Girona one is first mostly because they say 'we don't do on-call' outright, which is worth about €400 a month to you. I'd react to a couple of these before anything else, because what you say about them is what moves the order next time. Want to?"
```

Writes `last_activity`.

If the conversation is already long, `CLAUDE.md`, section "Suggest compacting once, at a step boundary", says whether and how to suggest compacting here.

## Checkpoint — the number, not the prose

The step's acceptance gate is **`explained_fraction == 1.0`**,
owned by **T19**. That gate is a build-time measurement over evidence this step's
conversation produces; it is not computed here, and this skill's prose never asserts it passed.

What this skill checks, mechanically, before ending the step: run
`${CLAUDE_SKILL_DIR}/scripts/run_checkpoint.py --id <handle> [--input-dir <profiles-root>]`,
this skill's own checkpoint script. It reads the candidate's
`session/state.json` (T35) and profile tree (T34) and reports whether this step's *machine-visible*
half of the stop rule is met — this cycle's work is on record (`cycle_gaps` is empty), and nothing is
left outstanding in the recorded position — never by asking the model to eyeball the transcript
and decide.

What this step must have done in this cycle: a stored ranking that orders at least one offer, no older than the last
search, and pinned to the profile as it is now. Last cycle's ranking does not count, even though it was shown.
`integral.ranking_run` stores it, except with `--preview`.

Exit 0 means that half is satisfied *and* this step's acceptance gate is built, so the run
may be read as the step having passed. Exit 1 means coverage is not met (still open, or
blocked on a missing input). Exit 2 means the candidate or step could not be read. Exit 3
means coverage is met but the gate is not built, so the step cannot be certified — a
covered step is not a passed one (D-21).

**`explained_fraction` is built (T19), so exit 0 is reachable here.** What it measures is
that every ranked offer cites the advert's own words for each dimension that moved its
position — not that the order is right. `rank_spearman` is the gate for that, and it is
T20's, still open: a step that explains itself well has not thereby been shown to rank well.

**A list shown with no `present()` row is not coverage (T226).** The script also reads the latest `rankings/<run_id>.json` against `search/presentations.jsonl` (`integral.presentation_audit.unpresented_ranking`): when no presentation row at or after that run shows any of its offers, it reports them under `unpresented_ranking` and `coverage_met` is false. Run the command with `--present`, show the list, and re-run the script.

The script writes its result to the candidate's own tree at `session/checkpoint-ranking.json`, never to a shared or
global path.

## Gotchas

- Every ranked offer must cite at least one verbatim span per contributing dimension (`explained_fraction == 1.0`) — calibrated against a blind manual ranking (`rank_spearman >= 0.60`).
- A ranking whose pinned revision is behind the current one is shown as out of date with a one-click recompute, not silently served stale.
