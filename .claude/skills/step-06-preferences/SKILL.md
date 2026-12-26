---
name: step-06-preferences
description: Step 6 (`preferences`) of the candidate process — turns reactions into salary-equivalent weights via forced pairwise choices. Do NOT use for presenting the ranked offer list itself — that is step 9, which reads `weights.json` as an optional input.
---

# step-06-preferences

The candidate sees what each thing is worth to them per month, in their own currency, as a list they can argue with.

CANARY: step-06-preferences-loaded-2026-08-18-f42ed484-db4e7c0c9cb5aa76

**Offered.** May be declined at any time; declining never blocks a required step downstream (§2.5).

## When to load

Load when the candidate's session is at step 6 (`preferences`) of the thirteen-step
process (`status/spec-v2-steps.md`) — the previous step finished, or the step runtime's
`offered()`/`decide_resumption()` (T34/T35) names `preferences` as where this candidate should
be. Phase: **first_run**.

If the runtime (`integral.step_runtime.offered`) is not offering `preferences` for this candidate, defer to whichever step it does offer instead of running this one out of turn.

## Preconditions and inputs

Reaction evidence, or enough constraint and history evidence to seed the choices. With neither, explain that it would be guessing and recommend Reactions first, offering to carry on regardless only if they insist.

**Reads:** Reaction evidence rows; `profile/constraints.json` for currency and pay floor; `weights.json` from a previous fit.

## Protocol — the manner, not the mechanism

- Forced pairwise choices between two realistic packages that differ on a few dimensions — never sliders, never "rate how important autonomy is out of ten", both of which measure what someone believes about themselves.
- Draw the pairs from what reactions suggested is contested. Dress them as real jobs rather than attribute lists — two plausible offers, described the way an advert would.
- Keep it moving, say what the answers are revealing as they go, and stop early when the fit is identifiable rather than running the full set for completeness.
- When a choice contradicts a stated preference, do not correct them — record both and let the fit reconcile it.

**Say what is happening before a silence.** Work the candidate waits through — creating their profile, running a check, saving what they have just said — is named **before** it starts, in one short line, and closed when it finishes. Acknowledge the person first, then do the work, then come back to them; never open a run of tool calls on someone who has just answered. An unexplained pause is indistinguishable from a tool that has hung, and the candidate has no way to ask.

In this step that sounds like:

```text
"Turning those into weights now — one moment."
…then, once the work is finished…
"All set — that's your weights. …"
```

**Never:**

- Never use a slider or a 1-to-10 rating — both measure self-belief, not revealed preference.
- Never correct a candidate whose choice contradicts something they said earlier — record both.

## Lead with the recommendation

The tool knows what the weights need; the candidate does not. When more evidence would make the
fit better — more reactions before the choices, one more contested pair, looking at real adverts
before settling — say so as the recommendation and enforce it: lead with the one option that is
better for the search, give the reason in a clause, and name the alternative second. Never open
with a neutral menu of equal-looking choices.

```text
"I'd recommend two more choices before I fit this — the commute and the pay are still tied, and that's the pair that moves your list most. We can stop here and look at real jobs with what I have, but the list will be less sharp. Ready?"
```

## Storing what they say

Each forced choice is one evidence row whose text is `encode_choice`; `score_if_due` fits
`profile/weights.json` from them. Never write a weight by hand.

```python
from datetime import UTC, datetime

from integral.identity import ProfileStore
from integral.profile import EvidenceLog
from integral.scoring import score_if_due
from integral.state_home import profiles_root
from integral.weights import Choice, Package, encode_choice

store = ProfileStore(profiles_root(), "<handle>")
now = datetime.now(UTC).isoformat(timespec="seconds")

choice = Choice(
    a=Package(salary_per_month=48000 / 12, dimensions={"commute_burden": 0.0, "on_call_load": 0.5}),
    b=Package(salary_per_month=55000 / 12, dimensions={"commute_burden": 0.9, "on_call_load": 0.0}),
    chosen="a",
)
EvidenceLog(store).append(
    recorded_at=now, step="preferences", kind="reaction", source="conversation",
    text=encode_choice(choice, currency="EUR"),
)
score_if_due(store, "step_boundary", at=now)
fit = store.read_json("profile", "weights.json")
fit["part_worths"], fit.get("unfitted")
```

Every choice names the same dimensions (`dimensions/*.yaml` ids, on the -1 to 1 scale of their
`levels`), pay differs between the two offers, and all are in one currency, the one in
`profile/constraints.json`. While `part_worths` is empty, `unfitted` says what the choices still
lack; that is the reason to ask for another pair.

## Stop rule

Enough choices for the part-worths to be identifiable, or the candidate stops. **Hard cap: 20 choices.**

## When declined

Offered. Without weights the ranking is L1: hard filters and defaults, explicitly labelled provisional. That is a real result, and saying so is more honest than implying the list is worthless.

## Outputs

`profile/weights.json` (derived) — part-worths in salary-equivalent terms, in the candidate's currency.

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
"So a shorter commute is worth about €200 a month to you, and remote about €600 — say if either of those is off. I'd go and look at real jobs now, because the weights only prove themselves against adverts you can actually take or leave. Shall I?"
```

Writes `last_activity`.

If the conversation is already long, `CLAUDE.md`, section "Suggest compacting once, at a step boundary", says whether and how to suggest compacting here.

## Checkpoint — the number, not the prose

The step's acceptance gate is **`weight_salary_equivalent_roundtrip_error <= 0.01`**,
owned by **T10**. That gate is a build-time measurement over evidence this step's
conversation produces; it is not computed here, and this skill's prose never asserts it passed.

What this skill checks, mechanically, before ending the step: run
`${CLAUDE_SKILL_DIR}/scripts/run_checkpoint.py --id <handle> [--input-dir <profiles-root>]`,
this skill's own checkpoint script. It reads the candidate's
`session/state.json` (T35) and profile tree (T34) and reports whether this step's *machine-visible*
half of the stop rule is met — every artefact `preferences` produces is present, and nothing is
left outstanding in the recorded position — never by asking the model to eyeball the transcript
and decide.

Exit 0 means that half is satisfied *and* this step's acceptance gate is built, so the run
may be read as the step having passed. Exit 1 means coverage is not met (still open, or
blocked on a missing input). Exit 2 means the candidate or step could not be read. Exit 3
means coverage is met but the gate is not built, so the step cannot be certified — a
covered step is not a passed one (D-21).

**`weight_salary_equivalent_roundtrip_error` is built** (T10, `integral.weights`), so exit 0 is now reachable:
coverage met plus a gate that measured something. What it measures is the trip between the two scales — the
euro figure written into `weights.json` at the precision the candidate is shown, multiplied back by the fitted
salary utility, has to land on the part-worth the ranking uses. Coarsen what is shown and the number rises,
which is the point: it is a check on a design decision, not on division. It says nothing about whether the
choices themselves were good ones, and this skill's prose still never asserts the gate passed.

The script writes its result to the candidate's own tree at `session/checkpoint-preferences.json`, never to a shared or
global path.

## Gotchas

- Converting a dimension to currency and back must recover the part-worth within 1% (`weight_salary_equivalent_roundtrip_error <= 0.01`) — the number the candidate is shown has to be the number the ranking actually uses.
- Weights are derived, local and never transmitted. A salary expectation may only be shared with an employer through step 11, per-item approved.
