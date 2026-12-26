---
name: step-10-feedback
description: Step 10 (`feedback`) of the candidate process — captures what the candidate thinks of the ranked offers and re-ranks. Do NOT use for writing an application document from what was said here — a rejection reason given in this step is never quoted to any employer.
---

# step-10-feedback

The candidate says what they think of the offers in front of them, and watches the list move because of it.

CANARY: step-10-feedback-loaded-2026-08-18-f42ed484-06b10b617d49b456

**Offered.** May be declined at any time; declining never blocks a required step downstream (§2.5).

## When to load

Load when the candidate's session is at step 10 (`feedback`) of the thirteen-step
process (`status/spec-v2-steps.md`) — the previous step finished, or the step runtime's
`offered()`/`decide_resumption()` (T34/T35) names `feedback` as where this candidate should
be. Phase: **loop**.

If the runtime (`integral.step_runtime.offered`) is not offering `feedback` for this candidate, defer to whichever step it does offer instead of running this one out of turn.

## Preconditions and inputs

A ranking has been presented. Nothing else — this step exists to catch what someone says while looking at real jobs, the most informative moment in the process.

**Reads:** The current `rankings/<timestamp>.json` and the offers it names, with their extractions; `profile/weights.json`, which this step's output revises.

## Protocol — the manner, not the mechanism

- Follow, do not survey. Most feedback arrives unprompted; the step's main job is to be listening when it does.
- When prompting, prompt once and lightly — is there anything here worth ruling out straight away? Never work down the list asking for an opinion on each.
- Capture their words, extract afterwards, and **show the consequence immediately** — which offer moved, and which sentence caused it.
- **Expect the conversation to leave the list.** A discovered preference or a new search is the most valuable outcome here — take it, and run a fresh search rather than steering back to the screen.

**Say what is happening before a silence.** Work the candidate waits through — creating their profile, running a check, saving what they have just said — is named **before** it starts, in one short line, and closed when it finishes. Acknowledge the person first, then do the work, then come back to them; never open a run of tool calls on someone who has just answered. An unexplained pause is indistinguishable from a tool that has hung, and the candidate has no way to ask.

In this step that sounds like:

```text
"Re-ranking with that in — one moment."
…then, once the work is finished…
"All set — that's the new order. …"
```

**Never:**

- Never infer an offer status from silence — `screened_out` and `shortlisted` are recorded from what the candidate actually said.
- Never work down the list item by item asking for an opinion on each — that is a survey, not following.
- **A topic, sector or kind of company they rule out in words is recorded the moment they say it** — "no me interesa la hostelería", "ya estoy cansado de las agritechs", "nada de asegurar y reasegurar" — as well as being kept as their reason. `rule_out` screens out one advert and the reason explains it; the exclusion is what stops the next search and the next list from showing it again. Run it with the Spanish, English and Catalan forms as `--term` (the tool matches whole words and their plain plural only, so the singular and adjective forms are terms too), and say it back in one line:

  ```bash
  uv run python -m integral.sourcing_exclusions record --handle <handle> \
      --about sector:agritech --words "ya estoy cansado de las agritechs" --term "tecnología agrícola" --term "tecnologia agrària"
  ```

  Offers already stored on that topic are withheld by `partition` from the next list, with the count and reason in `withheld_line` — a fresh search is not needed for them to go.

## Recording a decision — one route, and it keeps the words

```python
from integral.presentation_log import choose, rule_out

choose(store, offer_id, at=now, reason="me interesa")            # -> shortlisted
rule_out(store, offer_id, "yo no soy applied researcher", at=now)  # -> screened_out
```

Both go through `feedback.record_decision`, so the sentence lands in the
advert's own history **and** in `profile/evidence.jsonl`, and the weights are
rebuilt before the next ranking is computed (re-rank with step 9's command,
`integral.ranking_run`). `rule_out` refuses a blank
reason: a `screened_out` with nothing behind it records the verdict and loses
the only part worth keeping.

**Choosing one advert does not reject the others in its batch**, and the
reason is not tidiness. `screened_out` is purge-eligible at sixty days, so
marking four adverts rejected because the candidate picked the second would
schedule the deletion of their text for not having been picked first. Being
passed over is recorded as a fact about the presentation and the status is
left alone.

**Weak signal becomes strong by asking, never by inferring.**
`passed_over(store)` names adverts shown at least twice, never chosen and
never ruled on. That is a list to ask **one** question about:

```text
"Has pasado de cuatro de investigación en dos rondas. ¿Te las quito del todo?"
```

What is stored is then their answer, in their words. A category this step
guessed is not evidence, and `record_decision` would file it as though it
were.

## Stop rule

The candidate stops talking about the offers, or every offer they raised has a recorded reaction. **Hard cap: no prompt is issued more than twice in a session.**

## When declined

Offered, and the most declinable step in the process — decline is recorded so the prompt does not return next session. Unprompted feedback is still captured, because that is them volunteering it.

## Outputs

Evidence rows of kind `reaction` and `outcome`; offer status changes with `status_changed_at`; a recomputed ranking.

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
"Noted — agencies out. That dropped three of them and pushed the Girona role to the top. Being top of the list isn't the same as you wanting it, so I'd mark the Girona one shortlisted now, because that's the step that records your interest and nothing gets drafted for a role you haven't shortlisted. Shall I shortlist it?"
```

Writes `last_activity`.

If the conversation is already long, `CLAUDE.md`, section "Suggest compacting once, at a step boundary", says whether and how to suggest compacting here.

## Checkpoint — the number, not the prose

The step's acceptance gate is **`feedback_traceability == 1.0`**,
owned by **T21**. That gate is a build-time measurement over evidence this step's
conversation produces; it is not computed here, and this skill's prose never asserts it passed.

What this skill checks, mechanically, before ending the step: run
`${CLAUDE_SKILL_DIR}/scripts/run_checkpoint.py --id <handle> [--input-dir <profiles-root>]`,
this skill's own checkpoint script. It reads the candidate's
`session/state.json` (T35) and profile tree (T34) and reports whether this step's *machine-visible*
half of the stop rule is met — this cycle's work is on record (`cycle_gaps` is empty), and nothing is
left outstanding in the recorded position — never by asking the model to eyeball the transcript
and decide.

What this step must have done in this cycle: at least one thing the candidate said about the list now in front of
them, recorded after it was shown: a `choose` or `rule_out`, or a remark kept as evidence with `step="feedback"`.
What they said about an earlier list, in step 5 or in an interview does not count. When they said nothing the script
exits 1, which is what a declined step looks like; never record a reaction to clear it.

Exit 0 means that half is satisfied *and* this step's acceptance gate is built, so the run
may be read as the step having passed. Exit 1 means coverage is not met (still open, or
blocked on a missing input). Exit 2 means the candidate or step could not be read. Exit 3
means coverage is met but the gate is not built, so the step cannot be certified — a
covered step is not a passed one (D-21).

**`feedback_traceability` is built (T21), so exit 0 is reachable here.** What it measures is
that every derived value names the evidence rows behind it, and that no reason recorded against
an offer stopped at that offer's own history — so "the list moved because you said X" is
checkable. It does not measure whether the re-ordering is any good; that is `rank_spearman`,
which is T20's and still open.

**A discard recorded with no decision behind it is not coverage (T226).** The script also reports, under `unrecorded_discards`, every step-10 decision row (`kind="statement"`, `source="offer_reaction"`) that no offer's lifecycle history carries as a reason (`integral.presentation_audit.unrecorded_discards`). It also reports, under `unpresented_ranking`, a re-ranked list shown with no `present()` row. Either one makes `coverage_met` false. The remedy for a flagged discard is to **ask the candidate** whether to rule that offer out, then record what they answer. Never call `rule_out` or `choose` to clear the flag. A status the candidate did not give is the inference this step forbids. Step-5 stimulus reactions and step-10 asides recorded as `kind="reaction"` are not read, and an offer purged after it was ruled out is carried by its tombstone.

The script writes its result to the candidate's own tree at `session/checkpoint-feedback.json`, never to a shared or
global path.

## Gotchas

- A rejection reason recorded here triggers a weight refit (step 6) — this step's output is an input to an earlier one, and that loop is the product, not a defect.
- A rejection reason given here is the candid version and never leaves the machine — different from one given to an employer.
