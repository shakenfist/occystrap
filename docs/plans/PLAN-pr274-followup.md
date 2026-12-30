# Follow-up to PR #274: progress.py test coverage

## Prompt

Before responding to questions or discussion points in this
document, explore the occystrap codebase thoroughly. Read relevant
source files, understand existing patterns (pipeline architecture,
input/filter/output interfaces, URI parsing, CLI commands, registry
authentication, error handling), and ground your answers in what
the code actually does today. Do not speculate about the codebase
when you could read it instead. Flag any uncertainty explicitly
rather than guessing.

Consult `AGENTS.md` for project conventions and
`docs/development.md` for build and test commands. The review this
plan came out of is `MERGE-TEMPLATE.md`.

## Situation

[PR #274](https://github.com/shakenfist/occystrap/pull/274), from
first-time external contributor `silence9527`, added
`occystrap/tests/test_progress.py`: 113 lines, one commit, the first
unit tests for `occystrap/progress.py`, which had none. It closes
[#261](https://github.com/shakenfist/occystrap/issues/261).

It was reviewed under `MERGE-TEMPLATE.md` at teachy level *light*.
Wave 0's scanners were clean with the gitleaks positive control
firing; Waves 1a, 1b and 1c found nothing at any severity; Waves 2a,
2b, 2c and 2d found no blocking item. **Nothing was changed on the
contributor's branch before merge**, and nothing could have been --
`maintainerCanModify` was false on that pull request.

A mutation run over sixteen single-edit mutants of `progress.py`,
each checked against the new tests alone, killed thirteen, every one
by the test whose name claims the behaviour. That is what this plan
treats as the measure of the contribution: the tests are coverage,
not decoration. The three survivors are what this plan picks up,
together with one documentation line the merge falsifies.

Two defects the review found in `progress.py` itself are not this
plan's work. They predate the PR and are filed as
[#276](https://github.com/shakenfist/occystrap/issues/276) and
[#277](https://github.com/shakenfist/occystrap/issues/277).

## Mission and problem statement

Close the three gaps the mutation run exposed, and correct the one
documentation statement that PR #274 makes untrue. Nothing here is
urgent and nothing here is a behaviour fix; this is the tail of
someone else's good contribution.

PR #274 merged as `c55d8b3` on 2026-12-30, closing #261.

## Must fix

Nothing. The review found no correctness defect in the merged
change, and `progress.py` is unmodified by it.

## Should fix

1. **`docs/reading-guide.md:169` becomes false on merge.** It reads
   "`progress.py` has no unit tests yet (occystrap#261)". Rewrite the
   bullet to point at `occystrap/tests/test_progress.py` and drop the
   issue reference, which is closed by the merge. This is the only
   item here that is wrong rather than merely thin, and it is ours
   because external contributors do not know this file exists.

   **Done.** The bullet now names the `isatty()` branch the tests
   exist to cover and cites #276 and #277 instead of the closed
   #261.

## Should consider

2. **Name `_FALLBACK_INTERVAL` in the test.** The new tests advance a
   fake clock by `29.0` and then `1.0` to straddle the throttle, and
   hardcode `37%`. All three are correct and all three are magic:
   change the module constant and the failure is an opaque call-list
   diff. Either derive the steps from `progress._FALLBACK_INTERVAL`
   or add one comment naming it. The repository's
   `comment-proportion` rule is about exactly this -- the part a
   future reader cannot infer from the code.

   **Done**, earlier than planned. Item 4's test is a third test
   straddling the throttle, which made the literals worth removing
   now rather than later: the fake clock steps by
   `progress._FALLBACK_INTERVAL`.

3. **`assertEqual` argument order.** The new file passes the observed
   value first; `testtools.TestCase.assertEqual(expected, observed)`
   means a failure labels the two sides the wrong way round. Do not
   treat this as a convention fix: the existing suite is itself
   mixed, roughly 199 calls with the literal last against 194 with it
   first. Either settle the convention for the whole suite or leave
   this alone. Settling it is a bigger change than this plan.
   **Not done**, deliberately, and not worth reopening without a
   decision about the whole suite.

## Test coverage gaps

Each of these is a mutant that **survived** the run described in
Situation, which is to say a change to `progress.py` that the current
tests would not notice. They are listed in the order worth doing.

4. **The TTY probe's timing is not pinned.** `__init__` sets
   `self._is_tty = sys.stderr.isatty()`, so TTY-ness is decided at
   construction. Moving that probe into `__enter__` passes all six
   new tests unchanged -- verified by mutation. Issue #261 named this
   in its first sentence ("branches on `sys.stderr.isatty()` at
   construction"), so it is the one behaviour the issue asked for that
   the merged tests do not hold. A test constructs with `isatty`
   returning True, flips it to False, then enters, and asserts `tqdm`
   was still called.

   **Done**: `test_tty_is_decided_at_construction_not_on_entry`
   constructs with `isatty` True, flips it to False, enters, and
   asserts `tqdm` was still called. The mutant now dies on it.

5. **`total=0` is not covered.** `if self._total:` treats zero as "no
   total". Changing either occurrence to `is not None` passes all six
   tests -- verified by mutation, at both sites -- and would raise
   `ZeroDivisionError` on the percentage. The behaviour as shipped is
   correct (`'Empty: starting'`, then `'Empty: 1 layers'`, no
   percentage), so this is an unpinned invariant and not a live bug.
   A test asserts those two lines for `total=0`.

   **Done**: `test_non_tty_zero_total_logs_no_percentage` asserts
   exactly those two lines. Both sites' mutants now die on it.

6. **The manual path is not covered**, because it does not work. See
   [#276](https://github.com/shakenfist/occystrap/issues/276): every
   new test uses `with`, and a caller that does not gets the log
   fallback even on a TTY. The test to write depends on which way
   #276 is resolved, so this gap closes with that issue rather than
   here.

7. **Non-TTY `__exit__` on an exception** is not exercised. It
   returns `None` and `close()` does nothing on that path, so there
   is nothing observable to assert. Recorded as considered and
   declined, so the next reader does not re-derive it.

Items 4 and 5 were offered to the contributor as optional notes on
PR #274, explicitly not as a condition of merge, and we said we were
equally happy to take them. We took them, in the same session the PR
merged, which is sooner than "take whatever time you need" implies.
That is a courtesy debt rather than a process error: the contributor
should be told they are done so they do not write them twice.

After this plan's work, every one of the sixteen mutants used to
measure PR #274 is killed by a test named for the behaviour it
breaks.

## Execution

This follow-up is small enough not to want phases, so there is no
phase table. It is one pull request: item 1, then items 4 and 5 if
the contributor has not taken them, with items 2, 3, 6 and 7 left as
recorded judgement rather than work.

The push-audit phase that `plan-push-audit-phase` requires of every
master plan is not separable here: the whole plan is one pull
request, so `PUSH-AUDIT.md` is run over that pull request's merge
commit against its first parent, and the result recorded below
before this plan is marked Complete.

- **Merged:** (to be recorded -- the merge commit of this plan's
  pull request, read against its first parent)
- **Push audit:** (to be recorded)

## Administration / Tracking / Context

- **Original PR**:
  [#274](https://github.com/shakenfist/occystrap/pull/274),
  `silence9527`, merged into `develop`. Head `9e4c790`, merge base
  `6daeddaf`.
- **Issue closed by it**:
  [#261](https://github.com/shakenfist/occystrap/issues/261).
- **Issues filed from the review**:
  [#276](https://github.com/shakenfist/occystrap/issues/276) (manual
  use never creates a bar),
  [#277](https://github.com/shakenfist/occystrap/issues/277) (non-TTY
  progress never logs a completion line). Both predate #274.
- **Unmeasured by CI**: PR #274 came from a fork, so CodeQL's
  `analyze` and the `source-size-ratchet` job skipped, and the gates
  count a skipped need as satisfied. The source-size ratchet was run
  locally instead and passed. CodeQL measured this change for the
  first time on the post-merge push to `develop`; check that run.
- **Review process**: `MERGE-TEMPLATE.md`, teachy level light. The
  per-review `REVIEW-STATE.md` is local-only and is not part of this
  plan.
