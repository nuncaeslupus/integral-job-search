.PHONY: help sync build lint format test gate evidence verify-gates host-gate ci reader reader-process reader-steps clean hero demo

help:  ## list available targets
	@awk 'BEGIN {FS = ":.*##"} /^[a-zA-Z_-]+:.*##/ {printf "  %-18s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

sync:  ## install the project and its dev dependencies
	uv sync --extra dev

build:  ## build the wheel and sdist
	uv build

# `--extra dev` on every target that needs a dev tool, not just `sync`.
# Without it `uv run ruff` finds no ruff in the project environment and falls
# through to whatever is on PATH — which silently works on a machine that has
# one installed globally and fails on a clean one. The flag makes each target
# self-contained from a fresh clone.
lint:  ## ruff format --check + ruff check + strict mypy
	uv run --extra dev ruff format --check .
	uv run --extra dev ruff check .
	uv run --extra dev mypy .

format:  ## ruff format + autofix
	uv run --extra dev ruff format .
	uv run --extra dev ruff check --fix .

test:  ## run the test suite
	# `collect` too, not just `dev`: tests/test_collect_ads_fetch.py loads
	# tools/collect_ads.py, which imports py3langid from the collect extra.
	# Without it the module fails to import and pytest aborts on collection —
	# which passed unnoticed for as long as the venv happened to still carry it.
	# `-n auto` here, not in pyproject.toml's addopts: this target always runs the
	# whole suite, which is where parallelism pays — 3x to 5x on a twelve-core
	# laptop. Independent sessions re-measuring this tree landed all over that
	# band, and their absolute seconds disagreed as well, so the band is the
	# honest unit and no single figure is committed here — a percentage nobody
	# can re-derive is the same defect one decimal further out. A single-file
	# invocation (`pytest tests/test_x.py`,
	# what task gates and CONTRIBUTING.md use) bypasses this target and stays
	# serial on purpose.
	# Its companion `--dist loadfile` is NOT here — it is in addopts, where the
	# comment says why. Short version: it is load-bearing rather than a
	# preference, and nothing reads a recipe body, so written here it was a rule
	# no gate could enforce.
	# Parallel is not free of consequence either. Running the suite concurrently
	# made one cross-process race reachable that a single process could not, and
	# the fix rides with this change.
	uv run --extra dev --extra collect pytest -n auto

gate:  ## record lint_typecheck_exit_code into status/evidence/T1.json
	@mkdir -p status/evidence
	@if $(MAKE) --no-print-directory lint; then rc=0; else rc=$$?; fi; \
	printf '{\n  "lint_typecheck_exit_code": %s\n}\n' "$$rc" > status/evidence/T1.json; \
	echo "lint_typecheck_exit_code = $$rc  -> status/evidence/T1.json"; \
	exit $$rc

# Every module that owns a gate writes its own evidence file. Regenerating them
# all and refusing any diff is what keeps a committed number honest. The module
# list is derived, never listed here: any src/integral module with a `__main__`
# that mentions evidence is run, so a new one is covered without an edit.
#
# The modules run concurrently (`EVIDENCE_JOBS`, default = CPU count); see
# src/integral/evidence_runner.py for the shared-output check.
#
# Exit 3 is "unmeasured", and it is a verdict, not a failure: the record is
# still written. Any other non-zero is a hard stop.
evidence:  ## regenerate every module's gate evidence and fail on any drift
	@uv run python -m integral.evidence_runner
	@git diff --exit-code --stat status/evidence/ \
		|| { echo "evidence: committed evidence does not match what the code measures now" >&2; exit 1; }
	@echo "evidence: no drift"

# The release path runs a task's gate once, the minute it is released. This
# asserts every task the ledger calls done or merged can still show the
# measurement its status claims — the same hole, reopened by time.
verify-gates:  ## assert every done/merged task's declared gate still holds
	uv run python tools/verify_gates.py

# The repo gate: the four `CLAUDE.md` says must pass before a merge, as one
# command. The name is the one `claude-arsenal`'s `host-gate` key points at, so
# a worker that gains the hook has something real to call — `gate` was already
# taken by T1's lint-exit-code recorder, and reusing it would have made "the
# payload gate ran" indistinguishable from "the repo gate ran", which is the
# confusion D-22 is about.
#
# The list lives here once. `ci` depends on it rather than repeating it: two
# lists of the same four drift, and the one that drifts is the one nobody runs.
host-gate: lint test evidence verify-gates  ## the four CLAUDE.md requires before a merge

ci: host-gate  ## everything CI runs — the same four, by one name

# The readers are generated but committed, so a spec edit without a regenerate
# leaves a reviewer annotating text that has changed underneath them — and
# nothing fails. `test_regenerating_the_reader_produces_no_diff` catches it;
# this is the one-line fix it tells you to run.
READER_NAME ?= Job Search — Specification v2

# Regenerating both on every edit stamps a fresh date into the one you did not
# touch, which turns a one-document change into a two-document diff nobody can
# trace. `make reader` still does both for a release; `reader-steps` and
# `reader-process` do one, and one is what a normal edit needs.
reader: reader-process reader-steps  ## regenerate both annotatable spec readers

reader-process:  ## regenerate the process-spec reader only
	uv run --with markdown python3 claude-arsenal/scripts/create_reader.py \
		--input status/spec-v2-process.md --output-dir docs/spec-v2 --name "$(READER_NAME)"

reader-steps:  ## regenerate the step-spec reader only
	uv run --with markdown python3 claude-arsenal/scripts/create_reader.py \
		--input status/spec-v2-steps.md --output-dir docs/spec-v2-steps --name "$(READER_NAME)"

ROUND ?= 02
DIMENSIONS ?= talking_clients,english_demand,team_autonomy,product_vs_services,travel_requirement,learning_support

labelling-round:  ## build the labelling page for just the adverts this round must cover
	uv run python tools/labelling_round.py --dimensions "$(DIMENSIONS)"
	uv run python tools/labelling_page.py \
		--only "$$(uv run python tools/labelling_round.py --dimensions "$(DIMENSIONS)" --ids)" \
		--out corpus/labelled/round-$(ROUND).html

hero:  ## redraw the README banner, docs/hero.svg and docs/hero.png (needs Chromium)
	uv run --with pillow python tools/hero.py

# reelspec renders demo/board.yaml; override REELSPEC with a local checkout path to test.
REELSPEC ?= git+https://github.com/nuncaeslupus/reelspec@a74a63cf7fcfdcc63500828bf3b5fa7a0bd7b33a
demo:  ## render the README promo video, demo/demo.gif + demo/demo.mp4 from demo/board.yaml (needs uv, Chromium, ffmpeg)
	uvx --from "$(REELSPEC)" reelspec render demo/board.yaml --format gif,mp4 -o demo/demo

clean:  ## remove build and tool caches
	rm -rf dist build .pytest_cache .mypy_cache .ruff_cache *.egg-info
	find . -type d -name __pycache__ -not -path './.git/*' -exec rm -rf {} +

# Upstream is a Claude Code **marketplace**, not a vendored tree. The two
# plugins are installed once per machine, into ~/.claude/plugins/cache/, and
# updated there:
#
#     /plugin marketplace add github:nuncaeslupus/claude-arsenal
#     /plugin install skill-workshop@claude-arsenal
#     /plugin install core@claude-arsenal
#     /plugin update claude-arsenal
#
# So there is nothing here to pull, re-vendor or verify. The assembled bundle
# under claude-arsenal/ is still repo-side — every protocol step calls into it —
# and `init.py` out of the installed `core` plugin refreshes it, which the
# session-start protocol already does on turn one of every session.
#
# What this replaces: a subtree pull whose squash merge dropped the
# `git-subtree-split:` trailer, so the next pull replayed from a stale base and
# conflicted on files carrying no local edits by construction. The standing
# resolution was "take upstream's tree verbatim" — a ceremony to reconcile a
# copy nobody edits. T58 removed the class rather than the symptom.
