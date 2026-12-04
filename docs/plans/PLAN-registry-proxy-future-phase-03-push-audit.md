# Phase 3: Push audit

The last phase of
[PLAN-registry-proxy-future.md](PLAN-registry-proxy-future.md). It runs
this repository's [PUSH-AUDIT.md](../../PUSH-AUDIT.md) over the
accumulated work of phases 1 and 2, and closes the plan out.

## Planning effort

**High.** Not because the audit is intricate to describe, but because
scoping it is the whole job: the range has to be right, the runbook's
thirteen blocks have to be split across sub-agents without leaving a
gap between them, and the one finding the survey has already half-found
-- `occystrap/proxy.py` crossing the 1500-line threshold -- has a fix
that could swallow the phase. The master plan sets no review effort for
this phase.

## Scope

In:

* A read of the accumulated diff of phases 1 and 2 against `develop`,
  across five dimensions (decision 2), covering all thirteen blocks of
  `PUSH-AUDIT.md`. The whole plan's work is audited, not phase 2 alone.
* The mechanical half of the runbook -- the greps, `flake8`,
  `pre-commit`, `pip install -e .` and `tox` -- run once and handed to
  the dimensions as evidence (step 3a).
* Independent re-verification of every finding in the management
  session, then triage with the operator.
* Fixes for the findings taken, in this phase's pull request.
* Narrowing issue #220, which the survey found half-stale (decision 9).
* The record in the master plan's new "Push audit" section: the scope,
  the exact re-runnable diff command, a verdict for each of the thirteen
  blocks, and a disposition for every finding.
* Closing the plan out. This is the last row, so it closes itself
  (decision 8).

Out:

* **Code outside this plan's two landings**, except where a finding
  shows this plan's code relies on it wrongly. The diff is the subject;
  `develop` is the reference.
* **The two phase plan files as audit subjects.** They record what was
  decided and measured at a moment, and retro-editing them destroys the
  only account of why a choice was made. Factual bookkeeping is
  different and was already done in this phase's close-out commit: the
  phase 2 plan's Definition of done was ticked where the tree supports
  it and its stale "one-line change" wording corrected. No further
  edits (decision 3).
* **Issues #215, #218 and #221.** All three are already tracked and
  none is in this plan's diff. The audit cites them where a block asks
  whether deferred work is written down, and does not fix them.
* **The `/stats` endpoint.** The master plan's Deferred Work explains
  why phase 2 did not build it and names the decision it still needs.
  An audit is not where that decision gets taken.
* **Adding mypy, and raising `requires-python`.** The runbook expects
  mypy to be clean and this repository has none. Both are stated, not
  satisfied (decision 5).
* **Writing a runbook.** Unlike the fleet's other push-audit phases,
  occystrap has `PUSH-AUDIT.md`, so the shared block's "no runbook"
  escape does not apply and the audit follows the runbook it has.

## What the survey found

Surveyed against `develop` at `dc4aa1c` on 2026-12-04, before this plan
was written. The master plan's description of phase 3 is a single
sentence, so there was little in it to be stale; the survey's value was
in the range, the runbook and the diff. **No defect was found in the
code diff itself**: no plan references in code, no TODO or FIXME in
added lines, nothing over 120 columns, no syntax newer than the `>=3.7`
floor, and no cross-phase duplication. That is a real result and it
lowers what the audit should expect to find.

Eight corrections were made at their source as part of this phase's two
planning commits, so a later step does not redo them:

1. **The phase 2 row was open.** `PLAN-registry-proxy-future.md`'s
   Execution table read `In progress` with an empty `Merged` cell;
   `dc4aa1c` (#219) had merged. Closed out.
2. **The master plan's status paragraph** said the functional tests
   "are phase 2 and are the only work item still open". Corrected: both
   landed, and the audit is the open phase.
3. **`docs/plans/index.md:32`** listed phase 2 without `(complete)`.
4. **`occystrap/proxy_paths.py` and `occystrap/tests/test_proxy_paths.py`
   are absent from the master plan entirely** -- not in Files Modified,
   not in the prose. They arrived in phase 1's review round as
   `f6e7a76` ("Answer rejected V2 paths instead of renaming them"), 118
   and 293 lines, and are cited only in the phase 1 plan at
   `PLAN-registry-proxy-future-phase-01-freshness.md:622`,
   `ARCHITECTURE.md:23` and `docs/internals.md:466`. Added to Files
   Modified. This is the survey's most consequential find and
   decision 3a turns on it.
5. **`PLAN-registry-proxy-future.md:162`** heads the layer cache tests
   "Test class: `TestLayerCacheProxy` (in `test_proxy.py`)". They landed
   in `occystrap/tests/test_proxy_layer_cache.py`, as
   `TestBuildOutputLayerCache` and `TestPushSharesLayerCache` -- which
   the plan's own text eighteen lines earlier says had to happen,
   because the size ratchet pins `test_proxy.py`. Corrected.
6. **`PLAN-registry-proxy-future.md:129-132`** says `occystrap/proxy.py`
   "is 1400 lines against the 1500-line threshold". True when written,
   before phase 1. It is now 1520. Qualified as historical rather than
   rewritten, since the constraint is why `proxy_freshness.py` exists.
7. **Issue #220 is half-stale.** Its first defect, a 404 after a
   started 200, was fixed by `6dc4146` before #219 merged. Its second,
   a decoded body behind a verbatim `Content-Length`, is still real.
   Decision 9.
8. **The master plan named no issue numbers** for the work phase 2
   deferred. #218, #220 and #221 are now cross-referenced from the
   phase 2 plan's Definition of done.

One class of staleness was found and deliberately **not** corrected:
every `occystrap/proxy.py:NNN` citation in the master plan was written
against an earlier version of that file, which has since grown by 120
lines, so most have drifted. Chasing them is churn against a document
whose line references are already dated by the surveys above it, and
the audit's own findings cite `develop`, not the plan.

### What the two phases did to each other: nothing

This is the question the shared block says the accumulated diff exists
to answer, and the honest answer here is that it found nothing. No
helper or constant is defined twice across the two phases' additions
(`_FakeHandler` appears in `test_proxy_layer_cache.py:24` and
`test_proxy_paths.py:26`, but both are phase 1 and they wrap different
methods). No test module duplicates another's coverage; phase 2's only
edit to a phase 1 test file is two lines in `test_proxy_freshness.py`.
No documentation page that phase 1 wrote was made wrong by phase 2.
`--upstream-check-interval` is documented in `main.py:1116`,
`docs/command-reference.md:172` and `docs/internals.md`, and correctly
absent from `README.md`.

The dimensions still run. A survey looking for cross-phase damage with
a grep is not the same as five readers with the runbook in hand, and
this is the evidence a clean audit is built from rather than a reason
to skip it.

### The range

`git log --first-parent --oneline b91b43e^1..dc4aa1c` is exactly two
commits: the two phase merges. No commit of this plan landed directly,
and no unrelated work landed between them -- #204 to #214 all fall
before `b91b43e^1` (which is `3a2ef85`, PR #214). The range is clean,
which is unusual and worth saying: there is nothing to exclude.

| Phase | Merge | Files | Lines |
|---|---|---|---|
| 1 | `b91b43e` (#216) | 18 | +3622 / -270 |
| 2 | `dc4aa1c` (#219) | 13 | +1801 / -95 |

Production code added or changed, with the plan files and the phase 1
and 2 doc changes excluded: `occystrap/proxy_freshness.py` (+560, new),
`occystrap/proxy_paths.py` (+118, new), `occystrap/proxy.py` (353
changed in phase 1, a further 99 in phase 2), `occystrap/inputs/registry.py`
(+28) and `occystrap/main.py` (10 changed). Tests added:
`test_proxy_freshness.py` (+1039), `test_proxy_paths.py` (+293),
`test_proxy_streaming.py` (+318), `test_proxy_layer_cache.py` (+178),
`test_registry_input_digest.py` (+139) and
`deploy/occystrap_ci/tests/test_pull_through.py` (+513). So roughly 1,160
lines of new production code against 2,480 lines of new tests.

`occystrap/proxy.py` went 1400 lines (`b91b43e^1`) to 1459
(`b91b43e`) to 1520 (`dc4aa1c`), crossing the ratchet's 1500-line
threshold in phase 2's review round, with `1520 occystrap/proxy.py`
hand-added to `tools/source-size-baseline:13`. Decision 4.

### What the runbook asks

`PUSH-AUDIT.md` is 348 lines: six `##` sections and nine embedded
shared blocks, thirteen audit blocks in all. It defines no output
format and no findings-recording convention -- those come from
`PLAN-TEMPLATE.md:65-135` -- so this plan supplies the format.

| Block | Lines | Needs |
|---|---|---|
| Code quality | 4-14 | Judgement; 13-14 greppable |
| comment-proportion v1 | 16-36 | Judgement, advisory findings only |
| source-file-size v2 | 38-89 | Judgement plus `tools/source-size-ratchet.py` |
| plan-references-in-code v1 | 91-123 | Grep |
| Style conformance | 125-135 | Judgement against `AGENTS.md` |
| python-version-discipline v1 | 137-158 | Grep plus judgement |
| Tests | 160-169 | Three commands plus judgement |
| functional-test-coverage v1 | 171-195 | Judgement |
| Documentation | 197-286 | Judgement, some grep |
| readme-discipline v1 | 211-227 | Judgement |
| llm-doc-discipline v1 | 229-251 | Judgement |
| diagram-discipline v1 | 253-281 | Read the doc diffs |
| plan-phase-references v1 | 287-308 | Grep |
| Security review | 310-316 | Judgement |
| path-traversal-review v1 | 318-343 | Judgement |
| Build verification | 345-348 | Two commands |

Four of its asks do not apply, and the audit says so rather than
returning a silent pass:

* **`docs/pipeline.md` (203-204).** The diff adds no pipeline
  component and touches no pipeline module.
* **CLI and pipeline conventions (128-133).** Only
  `--upstream-check-interval` is in scope; the pipeline ABCs and
  `ImageElement` are untouched.
* **Registry auth (134-135).** Phase 1's 28 lines in
  `inputs/registry.py` expose `manifest_digest`, not auth. The
  freshness probe's credentials are described at
  `docs/internals.md:464` and are in scope for dimension E, but the
  `inputs/registry.py` auth *pattern* is not changed.
* **readme-discipline (211-227).** `README.md` is not in the diff.

And two it asks for that this repository cannot satisfy:

* **mypy (149-151).** There is no mypy config in `pyproject.toml`,
  `tox.ini` or `.github`. Decision 5.
* **`flake8 --max-line-length=120 occystrap/` (167-168).** `tox -eflake8`
  runs `tools/flake8wrap.sh -HEAD`, which checks only the files in the
  HEAD patch. The literal command must be run by hand; step 3a does.

## Decisions

1. **What the audit reads.** The union of the two merges' diffs against
   their first parents:

   ```bash
   git diff b91b43e^1 b91b43e
   git diff dc4aa1c^1 dc4aa1c
   ```

   The command goes in the plan and in the record so a reader can
   re-run it and get the same files. Three rules on top of it:

   * **Findings are judged against the code at `develop`, not against
     the diff.** A later phase may have fixed an earlier one's defect,
     and phase 2 did exactly that to an eight-month-old bug.
   * **Whole files are read where the diff touches them**, as
     source-file-size (63-70) requires. The diff of `proxy.py` is 452
     lines across two phases; the file is 1520 and the question the
     block asks is about the file.
   * **Tests are read as evidence of what is guarded**, not audited for
     style. With 2,480 new test lines against 1,160 of production, a
     dimension that spends itself on test style will return nothing
     useful.

2. **Five dimensions, one read-only sub-agent each, run in parallel
   after one mechanical step.** The thirteen blocks are grouped so that
   each dimension has a single question and no block falls between two.

   * **A. Code quality, reuse and conventions.** Code quality (4-14),
     comment-proportion (16-36), style conformance (125-135),
     python-version-discipline (137-158). Target: the 678 new
     production lines in `proxy_freshness.py` and `proxy_paths.py`, and
     the 452 changed lines of `proxy.py`. Specifically whether
     `proxy_freshness.py` reimplements anything `proxy.py` or
     `inputs/registry.py` already does, since it was extracted *from*
     `proxy.py` under size pressure, which is how a near-duplicate
     gets made.
   * **B. Source file size.** source-file-size (38-89), alone. It has
     its own agent because it has a live finding waiting for it
     (decision 4) and because it is the one block that requires reading
     whole files rather than a diff. Also in its remit:
     `test_proxy_freshness.py` at 1039 lines, over the block's 800-line
     "candidate to split" mark; and whether any hunk in the diff
     shrinks a baselined file by deleting rationale comments, which the
     block names as a finding in itself (80-88).
   * **C. Tests and coverage.** Tests (160-169),
     functional-test-coverage (171-195). The central question is the
     block's own: which functional test fails before the change and
     passes after. This plan has an unusually good answer and an
     unusually bad history -- phase 2's functional tests found a
     production bug on their first real run that eight months of unit
     tests had missed, *because* those unit tests mocked
     `iter_content` and a `MagicMock` answers any attribute. The
     dimension looks for the same shape elsewhere in the diff: a test
     whose subject is mocked. #221 is the known gap it should cite.
   * **D. Documentation.** Documentation (197-286), readme-discipline,
     llm-doc-discipline, diagram-discipline (253-281),
     plan-phase-references (287-308). Target: `docs/internals.md`
     (+143 in phase 1) and `docs/development.md` (63 changed in phase
     2) as the two pages that grew; whether `proxy_paths.py` is
     described anywhere a user or an agent would find it; whether
     `AGENTS.md`'s and `ARCHITECTURE.md`'s growth is justified against
     llm-doc-discipline; and the "is all deferred work listed in a plan
     file" check (284-285), which #218, #220 and #221 now answer.
   * **E. Security and paths.** Security review (310-316),
     path-traversal-review (318-343). Target, in order:
     `occystrap/proxy_paths.py`, which parses client-supplied registry
     V2 paths, was added in a review round, and is described in no
     plan; then the freshness probe's URL construction in
     `proxy_freshness.py`, which builds an upstream URL from a
     client-supplied repository and tag; then whether any new
     filesystem path is built from outside data. `safe_path_join` is
     referenced nowhere in `proxy*.py`, and whether that is correct or
     a gap is this dimension's call.

   The grep-only blocks (plan-references-in-code,
   plan-phase-references) and the commands (flake8, pre-commit, tox,
   `pip install -e .`) are deterministic and are run once in step 3a,
   not five times in parallel. Their output is handed to B, C and D as
   evidence.

3. **`occystrap/proxy_paths.py` and its tests are first-class audit
   subjects, and dimension E reads them hardest.** A 118-line module
   that parses untrusted input, arrived in a review round, and appears
   in no plan is precisely what a push audit exists to catch -- and it
   got past two phases' reviews into `develop`. The planning commit
   adds it to the master plan's Files Modified so the next reader finds
   it; the audit treats its absence from the plan as already-found and
   spends its effort on the code.

4. **`proxy.py` at 1520 lines is the audit's one pre-identified
   finding, and this plan does not pre-judge its fix.** The facts are
   settled: the file crossed the 1500-line threshold in phase 2's
   review round and `tools/source-size-baseline:13` was hand-raised to
   `1520 occystrap/proxy.py`, with the reason given in PR #219's body,
   which is what source-file-size (68-70) requires. So the *process*
   was followed and the audit should not re-litigate phase 2.

   The open question is different: whether 1520 is where the file
   should stay. If dimension B says no, the fix taken in this pull
   request is limited to **moving a cohesive block out of `proxy.py`
   with no behaviour change** -- the freshness call sites into
   `proxy_freshness.py`, say, or the path handling into
   `proxy_paths.py`, both of which already exist as destinations.
   Anything larger becomes an issue and is declined in writing.

   This is the decision most likely to be argued with, and the
   argument against it is good: splitting a 1500-line request handler
   is the kind of work that deserves a plan, and a 61-line
   deterioration is not an emergency. The answer is that the
   alternative is worse in a specific way. The ratchet pins the file at
   exactly 1520, so the next person to add a line to `proxy.py` must
   either raise the baseline again or do the split under time pressure
   in someone else's review round -- which is how it got to 1520. An
   audit that records "the file is too big" and moves nothing has
   handed that bill to a stranger. Moving one cohesive block costs
   little, is reviewable, and buys back the headroom. The operator
   decides which block, or none, at the 3c gate.

5. **mypy and the `>=3.7` floor are stated, not satisfied.** The
   runbook expects mypy clean on new code and there is no mypy in this
   repository; adding a type checker to satisfy an audit is a feature,
   not a fix. `pyproject.toml:17` declares `requires-python = ">=3.7"`,
   and the survey confirmed the diff introduces no newer syntax, so the
   diff complies with a floor that is itself questionable in 2026.
   Both go in the record as stated gaps. Whether either deserves an
   issue is the operator's call at 3c; neither is this phase's work.

6. **Every finding is re-verified in the management session before it
   is recorded.** A sub-agent's finding is evidence, not a verdict. The
   management session re-reads the cited code and either reproduces the
   finding or rejects it with the reason, merges duplicates across
   dimensions, and grades each on the fleet's scale: Severe, High,
   Moderate, Minor. A dimension that returns findings without naming
   the files it read is re-run, not recorded -- an audit that read
   nothing and found nothing is indistinguishable from a clean one.

7. **Fixes land in this phase's pull request, with two exceptions.** A
   finding whose fix is a behaviour change large enough to deserve its
   own review becomes an issue; so does any `proxy.py` restructure
   larger than decision 4 permits. Unlike the fleet's other audit
   phases, a fix that needs the functional suite to confirm *is*
   takeable here: this host runs it with two `docker run` commands and
   `tools/push-pull-through-tags.sh`, as `docs/development.md:102-143`
   describes, so "cannot verify its own fix" is not an excuse this
   phase gets.

8. **This phase closes itself out and records no `Merged` cell.** It is
   the last row, so no next phase will carry its close-out. Per
   `plan-phase-landing`, where the audit finds nothing to fix there is
   no carrier pull request and none is opened for the sake of one cell:
   this phase sets its own `Status` and the plan's `index.md` row to
   `Complete` in its own pull request, and leaves `Merged` empty. It is
   the only row permitted to. Where findings are fixed here, the same
   applies -- the fixes are in this pull request. Where a finding is
   declined, it is written into the master plan as declined, with the
   issue number and the reason, because the plan is not complete until
   every finding is resolved or declined in writing.

9. **Issue #220 is narrowed before the audit cites it.** It currently
   describes two defects, and `6dc4146` fixed the first one before #219
   merged. An audit that cites a stale issue as evidence of coverage is
   citing nothing. Step 3c edits it to the `Content-Length` half and
   notes the commit that resolved the other. This is a one-line issue
   edit, not scope creep into the fix.

## Step plan

| Step | Effort | Model | Isolation | Brief for sub-agent |
|------|--------|-------|-----------|---------------------|
| 3a | low | haiku | none | The mechanical half. See brief 3a. No commit. |
| 3b | high | opus (x5, parallel) | none, read-only | One sub-agent per dimension, A to E. See brief 3b. No commit. |
| 3c | high | management session | n/a | Re-verify, dedupe, grade, triage with the operator. **The gate.** Narrow #220 per decision 9. No commit. |
| 3d | high; sonnet for a documentation-only group | opus | none | Fix the findings taken, one commit per coherent group. See brief 3d. |
| 3e | low | sonnet | none | Record the audit and close the plan. See brief 3e. Commit: "Record the registry proxy push audit." |

Run `pre-commit run --all-files` from the worktree root after 3d and
again after 3e.

### Brief 3a: the mechanical half

Read-only except for a scratch venv. Run each of these from the
worktree root and capture the full output to
`$SCRATCHPAD/audit-3a-<name>.txt`, then report each with its exit
status. Do not fix anything; a failure is a finding for 3c.

```bash
# plan-references-in-code (PUSH-AUDIT.md:91-123)
grep -rniE 'phase [0-9]|PLAN-[a-z-]+\.md' occystrap/ deploy/ tools/ .github/
# plan-phase-references (PUSH-AUDIT.md:287-308)
grep -rniE 'phase [0-9]' README.md docs/ --include='*.md' | grep -v '^docs/plans/'
# TODO markers and long lines in the added lines only
git diff b91b43e^1 dc4aa1c -- occystrap/ deploy/ tools/ | grep -nE '^\+.*(TODO|FIXME|XXX)'
# the literal flake8 the runbook asks for, not tox -eflake8
tox -e flake8 --notest 2>/dev/null; .tox/flake8/bin/flake8 --max-line-length=120 occystrap/
# the full suite and the hooks
tox -epy3
pre-commit run --all-files
# build verification (PUSH-AUDIT.md:345-348), in a throwaway venv
python3 -m venv "$SCRATCHPAD/audit-venv" && "$SCRATCHPAD/audit-venv/bin/pip" install -e .
# sizes, for dimension B
python3 -I tools/source-size-ratchet.py; wc -l occystrap/*.py occystrap/tests/*.py
```

Non-obvious constraints. `tox -eflake8` runs
`tools/flake8wrap.sh -HEAD`, which checks only files in the HEAD patch,
so the literal `flake8 --max-line-length=120 occystrap/` must be run
separately -- that is why the brief builds the env and calls the binary
directly. `tox -epy3` is a full `stestr` run and takes minutes. Do not
run the functional suite; it needs two registries and is step 3d's
business if a fix touches it.

### Brief 3b: the audit, one sub-agent per dimension

Five read-only sub-agents, launched in one message. Each gets: the
repository path; the two diff commands from decision 1; its dimension's
blocks from decision 2 **with the `PUSH-AUDIT.md` line numbers**, so it
reads the runbook rather than inventing the criteria; step 3a's captured
output; and the two paragraphs of *What the survey found* that bear on
it. Each brief must say:

* **Read and change nothing.** No edits, no commits, no `gh` writes, no
  worktree. Findings only.
* **What the survey already established, and that it is not a finding.**
  Repeating "`proxy_paths.py` is missing from the master plan" or
  "`proxy.py` is 1520 lines" back at the management session is wasted
  effort; both are in this plan. The dimension's job is what a grep
  could not see.
* **Judge against `develop`, not the diff** (decision 1).
* **Name the files you read, with line counts.** A dimension that
  returns no evidence of reading is re-run (decision 6).
* **Every finding carries a `file:line` that exists at `dc4aa1c`, a
  concrete failure scenario, and a proposed fix with its blast
  radius.** A finding without a scenario in which something goes wrong
  is an opinion.
* **Return "nothing found" explicitly** where that is the answer. The
  survey already found the diff unusually clean, so a clean dimension
  is a plausible result and must be distinguishable from a lazy one --
  which is what the file list is for.

### Brief 3d: the fixes

One sub-agent per coherent group of findings taken at the 3c gate, run
sequentially -- they share the worktree and most will run `tox` or
`pre-commit`, which cannot overlap in one tree. Each gets its findings
with their `file:line` and the agreed fix, and one commit subject.

Two constraints every brief in this step must carry:

* **`occystrap/proxy.py` is baselined at exactly 1520 lines**
  (`tools/source-size-baseline:13`), so adding a single line to it
  fails `source-size-ratchet` unless the entry is raised by hand.
  Shrinking it is free. If the fix is decision 4's move, the baseline
  entry comes *down* with it, or out entirely if the file lands under
  1500.
* **`occystrap/tests/test_proxy.py` is pinned at 2087** for the same
  reason, so a new test goes in a new module or an existing new one --
  never in `test_proxy.py`.

`occystrap/main.py` is at 1485 lines, fifteen under the threshold;
anything that grows it needs checking against the ratchet before
commit.

### Brief 3e: the record

Add a `## Push audit` section to
`PLAN-registry-proxy-future.md`, before `## Verification`, carrying:

* the scope and the two diff commands from decision 1, verbatim and
  re-runnable;
* a verdict for each of the thirteen blocks in the *What the runbook
  asks* table -- a finding, a clean pass, or a sentence saying why the
  block does not apply;
* every finding, graded, with its disposition: fixed in this pull
  request and the commit that did it, or declined with its issue number
  and the reason;
* the stated gaps from decision 5;
* where the audit found nothing, one sentence saying so. That is a real
  result, and a run of them is the evidence the shared block wants for
  making the phase conditional.

Then set the phase 3 row's `Status` to `Complete`, leave its `Merged`
cell empty (decision 8), set `docs/plans/index.md`'s row for the plan to
`Complete`, and change the master plan's opening `Status:` line to
match.

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| The `proxy.py` size finding turns into a refactor and swallows the phase. | Decision 4 caps the fix at one cohesive move with no behaviour change; the operator approves the block, or none, at the 3c gate before any editing starts. |
| A clean audit is indistinguishable from an audit that read nothing. The survey already found the diff clean, so this is the likeliest failure here. | Every dimension names the files it read with line counts (decision 6, brief 3b). The management session rejects and re-runs a dimension that cannot show its reading. |
| Five sub-agents report the same finding, or report what this plan already says. | Briefs state what the survey established and that it is not a finding; 3c dedupes across dimensions before anything is recorded. |
| A fix breaks the pull-through path, which unit tests mocked for eight months without noticing. | Any fix touching `_proxy_downstream_response` or the manifest handlers runs the functional suite against two real registries before commit (decision 7, `docs/development.md:102-143`). This is the one repository where that excuse has already failed once. |
| A fix adds a line to `proxy.py` or `test_proxy.py` and fails the ratchet at commit time, after the work is done. | Named in brief 3d with both baseline numbers, and `pre-commit run --all-files` runs after 3d, not only at the end. |
| The audit cites #220 as its coverage of a bug that is half-fixed. | Decision 9: #220 is narrowed at 3c, before the record is written. |

## Definition of done

Falsifiable items:

* [ ] The master plan has a `## Push audit` section whose diff commands
      are `git diff b91b43e^1 b91b43e` and `git diff dc4aa1c^1 dc4aa1c`,
      and re-running both produces the file lists in *The range* above
      (18 and 13 files).
* [ ] That section carries thirteen verdicts, one per block in the *What
      the runbook asks* table. `grep -c` on the verdict marker returns
      13. A block that does not apply has a sentence saying why, not a
      silent pass.
* [ ] Every finding recorded names a `file:line` that exists at
      `dc4aa1c`, and every one has a disposition: a commit sha in this
      pull request, or an issue number with a declining reason.
* [ ] Five dimension reports exist and each names the files it read.
      No dimension recorded a finding without one.
* [ ] `flake8 --max-line-length=120 occystrap/` was run literally -- not
      via `tox -eflake8` -- and its output is in the record.
* [ ] `pip install -e .` succeeded in a fresh venv, and `tox` passed.
      Both outputs are in the record.
* [ ] `pre-commit run --all-files` passes in the worktree at the tip of
      this branch.
* [ ] `occystrap/proxy_paths.py` and
      `occystrap/tests/test_proxy_paths.py` appear in the master plan's
      Files Modified table.
* [ ] `wc -l occystrap/proxy.py` agrees with its
      `tools/source-size-baseline` entry, whichever way the audit
      decided. If a block was moved out, the entry came down or out; if
      not, the record says why 1520 stands.
* [ ] Issue #220 no longer presents the 404-after-a-started-200 defect
      as open, and names `6dc4146` as what fixed it.
* [ ] `git diff develop -- README.md docs/` adds no new ASCII diagram
      (diagram-discipline, `PUSH-AUDIT.md:253-281`).
* [ ] The master plan's phase 3 row reads `Complete` with an empty
      `Merged` cell, the only row permitted to omit one; its opening
      `Status:` line and `docs/plans/index.md`'s row for the plan both
      read `Complete`.
* [ ] No fact about the audit's scope is stated differently in the
      master plan and in this file.

The first four are the load-bearing ones. The specific failure this
phase is exposed to is a record that reads as a clean audit over work
nobody read -- which is a likelier outcome here than anywhere, because
the survey has already reported that a grep over the diff finds
nothing. The thirteen verdicts and the per-dimension file lists are
what make that failure visible.

This check is worth running over the finished record rather than
promising:

```bash
# Thirteen verdicts, and no finding without a location.
sed -n '/^## Push audit/,/^## Verification/p' \
    docs/plans/PLAN-registry-proxy-future.md > /tmp/audit-section.txt
grep -c '^| ' /tmp/audit-section.txt       # the verdict table's rows
grep -nE '^\* \*\*Finding' /tmp/audit-section.txt
# Every cited file:line must resolve at dc4aa1c.
grep -oE '[a-zA-Z0-9_/.-]+\.(py|md|sh|yml):[0-9]+' /tmp/audit-section.txt \
  | sort -u | while IFS=: read -r f l; do
      git show "dc4aa1c:$f" 2>/dev/null | sed -n "${l}p" | grep -q . \
        || echo "UNRESOLVED $f:$l"
    done
```

## Back brief

Before executing any step of this plan, back brief the operator on the
understanding of the plan and how the intended work aligns with it.

**Gate before step 3d.** Step 3c is the triage gate and 3d is where
editing starts. The specific thing to agree before any file is touched
is decision 4: whether a `proxy.py` restructure is in scope at all, and
if so exactly which block moves and where. That is cheap to propose and
expensive to redo -- a move of the wrong block has to be reverted and
re-reviewed -- and it is the one decision in this plan I expect
pushback on. Bring the dimension B report, the current line count, and
the two candidate blocks, and get a yes, a different block, or a no
before writing anything.
