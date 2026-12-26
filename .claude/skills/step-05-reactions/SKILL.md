---
name: step-05-reactions
description: Step 5 (`reactions`) of the candidate process — captures reactions to real adverts to learn what the candidate actually values. Do NOT use for fitting weights from a completed reaction set — that is step 6's job, which reads this step's evidence rows.
---

# step-05-reactions

The candidate reads real adverts and says what they make of them — and discovers what they actually care about, including things they would not have thought to state.

CANARY: step-05-reactions-loaded-2026-08-18-f42ed484-47771742655cf796

**Offered.** May be declined at any time; declining never blocks a required step downstream (§2.5).

## When to load

Load when the candidate's session is at step 5 (`reactions`) of the thirteen-step
process (`status/spec-v2-steps.md`) — the previous step finished, or the step runtime's
`offered()`/`decide_resumption()` (T34/T35) names `reactions` as where this candidate should
be. Phase: **first_run**.

If the runtime (`integral.step_runtime.offered`) is not offering `reactions` for this candidate, defer to whichever step it does offer instead of running this one out of turn.

## Preconditions and inputs

`constraints.json` exists, because stimuli must be adverts that could plausibly be theirs. Without constraints the step does not run.

**Reads:** `profile/constraints.json`. Stimuli — fetched live from multiple sources by preference; the corpus elicitation split as fallback when fetching is unavailable.

## Protocol — the manner, not the mechanism

- Show adverts and fragments of adverts, and ask open questions rather than ratings — what repels here, what would be worth knowing, which of two roles looks like the better fit and why.
- Mix whole adverts with fragments — the interesting reactions are often to one part.
- Vary the question; the same prompt fifteen times reads as a form.
- Capture their words verbatim and extract afterwards — never ask them to categorise their own reaction.
- **A topic, sector or kind of company they rule out in words is recorded the moment they say it** — "no me interesa la hostelería", "ya estoy cansado de las agritechs", "nada de asegurar y reasegurar" — as well as being kept as the reaction. The reaction explains; the exclusion is what stops the next search and the next list from showing it again. Run it with the Spanish, English and Catalan forms as `--term` (the tool matches whole words and their plain plural only, so the singular and adjective forms are terms too), and say it back in one line:

  ```bash
  uv run python -m integral.sourcing_exclusions record --handle <handle> \
      --about sector:agritech --words "ya estoy cansado de las agritechs" --term "tecnología agrícola" --term "tecnologia agrària"
  ```

  Stimuli enter the store as ordinary offers, so **show only what `partition(store, stored_ids)` returns** (`integral.presentation_log`, as in step 9) — it withholds any advert on a topic already ruled out, and `withheld_line` says how many, rather than letting a shorter set look like a thin market. Say each line `shown_notes(store, show)` returns too, so an advert that could not be checked against a ruled-out employer is not shown without saying so.

**Keep the reactions unguarded, and say so.** The value is in the aside, not the rating:
what it reminded them of, the last place that talked like this, the thing they do in their
spare time that this would end. Repeat the invitation — this is a conversation, there is no
wrong answer — because by now the candidate has answered four steps of questions and will
default to answering narrowly.

```text
"Just react — first thing that comes to mind, no wrong answer. If it reminds you of somewhere you worked, tell me about that instead."
```

**Say what is happening before a silence.** Work the candidate waits through — creating their profile, running a check, saving what they have just said — is named **before** it starts, in one short line, and closed when it finishes. Acknowledge the person first, then do the work, then come back to them; never open a run of tool calls on someone who has just answered. An unexplained pause is indistinguishable from a tool that has hung, and the candidate has no way to ask.

In this step that sounds like:

```text
"Pulling up a handful of real adverts for you to react to — one moment."
…then, once the work is finished…
"Right, that's a handful ready. …"
```

**Never:**

- **Stimuli are never invented.** An imagined advert reads plausibly and represents nothing — this is how wrong cues once entered the dimension model with gold examples demonstrating their own error.

## Lead with the recommendation

§3.3 makes the shortcut the candidate's to take and the full run the default, and says why: the
more the tool knows, the better the results. So at the end of this step the offered skip is
never a neutral pair — recommend finishing, with the reason in a clause, then name the skip
second. The tool never takes the skip for them.

```text
"I'd recommend you react to a few more adverts — what you say about real ones moves the list more than anything else. We can stop here and look at real jobs with what I have, but the order will be a guess. Shall we?"
```

## Storing what they say

Store the stimuli before showing them, then each reaction as it is said, against the advert it was
about.

```python
from datetime import UTC, datetime

from integral.decline import DeclineLedger
from integral.identity import ProfileStore
from integral.profile import EvidenceLog, EvidenceSubject
from integral.profile_capture import capture
from integral.reaction_elicit import collect_stimuli, corpus_stimuli
from integral.scoring import score_if_due
from integral.state_home import profiles_root

store = ProfileStore(profiles_root(), "<handle>")
now = datetime.now(UTC).isoformat(timespec="seconds")

# Live adverts by preference; `corpus_stimuli` is the fallback when nothing can be fetched.
stored_ids = collect_stimuli(store, corpus_stimuli(5), at=now)
capture(
    EvidenceLog(store), DeclineLedger(store),
    step="reactions", kind="reaction", source="offer_reaction", recorded_at=now,
    text="<what they said>",
    about=EvidenceSubject(kind="offer", id=stored_ids[0]),
)
score_if_due(store, "step_boundary", at=now)   # once, when the step ends
```

Add `dimensions=[...]` (`dimensions/*.yaml` ids) once you have worked out what the reaction bears
on. `collect_stimuli` refuses a whole batch if one advert cannot show where it came from.

## Stop rule

Fifteen stimuli reacted to, or the candidate stops. **Hard cap: 25 stimuli** — past that, reactions get shorter and less useful, which is worse than fewer of them.

## When declined

Offered. Declining means weights are fitted from forced choices alone (step 6) or not at all, and the ranking says it is working from less. This is also the step to stop early without comment — one-word answers mean someone has finished, whatever the count says.

## Outputs

Evidence rows of kind `reaction`, each tied to the offer id of its stimulus; fetched stimuli enter `offers/` as ordinary offers with status `new`.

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
"That's telling. You didn't mention money once, and you flinched at every mention of 'fast-paced'. I'd turn that into weights next, because it's what lets me put a number on a shorter commute instead of guessing. Want to?"
```

Writes `last_activity`.

If the conversation is already long, `CLAUDE.md`, section "Suggest compacting once, at a step boundary", says whether and how to suggest compacting here.

## Checkpoint — the number, not the prose

The step's acceptance gate is **`elicitation_eval_overlap == 0`**,
owned by **T9**. That gate is a build-time measurement over evidence this step's
conversation produces; it is not computed here, and this skill's prose never asserts it passed.

What this skill checks, mechanically, before ending the step: run
`${CLAUDE_SKILL_DIR}/scripts/run_checkpoint.py --id <handle> [--input-dir <profiles-root>]`,
this skill's own checkpoint script. It reads the candidate's
`session/state.json` (T35) and profile tree (T34) and reports whether this step's *machine-visible*
half of the stop rule is met — every artefact `reactions` produces is present, and nothing is
left outstanding in the recorded position — never by asking the model to eyeball the transcript
and decide.

Exit 0 means that half is satisfied *and* this step's acceptance gate is built, so the run
may be read as the step having passed. Exit 1 means coverage is not met (still open, or
blocked on a missing input). Exit 2 means the candidate or step could not be read. Exit 3
means coverage is met but the gate is not built, so the step cannot be certified — a
covered step is not a passed one (D-21).

**`elicitation_eval_overlap` is built** (T9, `integral.reaction_elicit`), so exit 0 is now reachable:
coverage met plus a gate that measured something. What it measures is the split — no advert used to
elicit preferences is one the ranking is later scored against — read from the reaction rows this step
records, never from the selector that chose the stimuli. It says nothing about whether the reactions
themselves were any good, and this skill's prose still never asserts the gate passed.

The script writes its result to the candidate's own tree at `session/checkpoint-reactions.json`, never to a shared or
global path.

## Gotchas

- No advert used to elicit preferences is ever one the ranking is later scored against (`elicitation_eval_overlap == 0`) — without that split, `rank_spearman` would measure memorisation and pass while the ranking is worthless.
- Fetching stimuli sends a search shaped by constraints only — a role, a location, a salary band — never a profile, an episode or a trait.
