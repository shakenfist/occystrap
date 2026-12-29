# Agents Guide

This document provides guidance for AI agents working on the occystrap codebase.

## Project Overview

Occystrap is a Docker/OCI container image processing tool that follows an
input -> filter -> output pipeline pattern. It can fetch images from registries,
local Docker daemons, or tarballs, process them through filters, and write to
various output formats.

## Where the documentation lives

Five documents cover most of what an agent needs:

- [ARCHITECTURE.md](ARCHITECTURE.md) — the module inventory and directory
  structure, plus an index into the rest.
- [docs/reading-guide.md](docs/reading-guide.md) — an order to read the
  code in, and what to look at in each file. Start here if you have not
  read it before.
- [docs/pipeline.md](docs/pipeline.md) — the pipeline, element types, and
  the input, filter and output interface contracts.
- [docs/internals.md](docs/internals.md) — Quay discovery, the Docker
  integrations, the proxy, parallelism, caching and the HTTP layer.
- [docs/extending.md](docs/extending.md) — how to add a filter, input,
  output, command or proxy route, and which class to copy for each.

[docs/index.md](docs/index.md) is the full index; go there for anything
else rather than looking for a second list in this file. New user-visible
documentation belongs in `docs/`; this file and `ARCHITECTURE.md` are a
summary and an index into it.

[PUSH-AUDIT.md](PUSH-AUDIT.md) is the runbook to work through before a
branch is pushed for review, and again over a whole plan's accumulated
work in its final phase. Read it then rather than at the end, so the
work is done the way the audit asks rather than corrected afterwards.

[MERGE-TEMPLATE.md](MERGE-TEMPLATE.md) is the process for reviewing and
merging a pull request that came from a fork. Read it before approving
CI on one, not after: approving a fork's run is what lets a stranger's
code execute on the runners, and the process exists to put the reading
in front of that click.

## Key Patterns

The steps for adding a filter, an input, an output or a multi-image
resolver, with the filter template to copy, are in
[docs/extending.md](docs/extending.md). Two things about them are
easier to get wrong than to look up:

- A content-modifying filter must accept `diff_id_map`, forward it to
  the base class, and register the kwarg in
  `PipelineBuilder.build_filter()`. Without it, cross-image diff_id
  tracking in proxy mode is silently wrong rather than broken; see
  `_forward_buffered_config` in `filters/base.py`.
- A new scheme has to be registered in three places, not one:
  `PipelineBuilder`, `INPUT_SCHEMES` or `OUTPUT_SCHEMES` in `uri.py`,
  and for a filter `occystrap/filters/__init__.py`.

`quay://` is the exception to the pipeline shape: it is a multi-image
resolver which runs *before* the pipeline is built, so `PipelineBuilder`
knows nothing about it. Another registry's bulk scheme follows the same
pattern rather than becoming an `ImageInput`.

## Build System

The project uses `pyproject.toml` with `setuptools` and `setuptools_scm`
for building and versioning. Versions are derived from git tags. There is
no `setup.py` or `setup.cfg`. Dependencies are declared in `pyproject.toml`
under `[project.dependencies]` and `[project.optional-dependencies.test]`.

## Testing

- **Unit tests**: Located in `occystrap/tests/`. Run with `tox -epy3`.
- **Functional tests**: Located in `deploy/occystrap_ci/tests/`. Run in CI, or
  locally with two registries (see `docs/development.md`).

The merge queue is disabled pending occystrap#169: changes merge to
`develop` directly once "Can enqueue" and "Can enqueue: unit" pass, and a
release tag is only accepted on a commit whose push run on `develop`
passed, so push runs must never share a ref-keyed concurrency group. A new
job in `python-unit-tests.yml` or `functional-tests.yml` goes in the
`needs:` of that workflow's "Can enqueue" and "Can merge" jobs. See
"Merging" in [docs/development.md](docs/development.md#merging).

`tox -eflake8`, and so the pre-commit hook, lints only the files changed
in the last commit; how to lint the whole tree or run a single test is in
[docs/development.md](docs/development.md#running-tests).

### Pre-commit Hooks

Install with `pre-commit install`, and run them with `pre-commit run
--all-files` before proposing a commit. Which hooks run, and what each
one is for, is listed once in
[docs/development.md](docs/development.md#pre-commit-hooks) -- the list
changes, and a second copy here would be the one that went stale.

## Human review marks

`REVIEWS.md` and `.vscode/*.weaudit*` are the record of which files a
person has read. They are generated, and they attest in a signed
commit: never edit them by hand, never mark a file reviewed yourself,
and never stamp a tree with uncommitted edits. `.vscode/review-scope.toml`
is the exception -- it is hand-written policy saying which files are
reviewed at all, so narrowing it is a change that needs a reason.
See [docs/development.md](docs/development.md#human-review-tracking).

## Common Tasks

Which existing class to copy for each kind of change is in
[docs/extending.md](docs/extending.md), and the order to read the code
in is in [docs/reading-guide.md](docs/reading-guide.md). What stays
here is what you cannot infer from the code you would be copying, and
where getting it wrong introduces a defect rather than a style
mismatch:

- **Make HTTP requests to registries**: Use `util.request_url()` with per-thread
  httpx clients obtained via `self._get_thread_client()`. Classes that use
  `ThreadPoolExecutor` for parallel I/O should inherit `util.ThreadSafeClientMixin`
  and call `self._init_thread_clients()` in `__init__()` after setting
  `self._client`, `self._rate_limiter`, and `self._own_client`. Do NOT share a
  single `httpx.Client` across threads — it is not thread-safe. For streaming
  responses, the caller must call `r.close()` when done and use `r.iter_bytes()`
  (not `r.iter_content()` as in the old requests API). Docker daemon code
  (`inputs/docker.py`, `inputs/dockerpush.py`, `outputs/docker.py`) still uses
  `requests-unixsocket` for Unix socket access — do not convert those to httpx.
- **Add HTTP server endpoints**: Any `BaseHTTPRequestHandler` subclass must
  inherit from `SafeHeaderMixin` (in `util.py`) as the first base class.
  This strips `\r`/`\n` from header values to prevent HTTP response splitting.
  Additionally, wrap user-controlled values in `sanitize_header_value()`
  at each call site so CodeQL sees the sanitization on the data flow path.
  A route which takes a repository name or a reference from the request
  path must extract them with `V2PathMixin._parse_v2_path()`
  (`occystrap/proxy_paths.py`) and answer the `(None, None)` rejection
  itself, before making any downstream or upstream request: every
  handler interpolates both halves into a URL the proxy then requests
  with its own credentials. See
  [docs/internals.md](docs/internals.md) for the grammar and the status
  code each handler answers with.
- **Construct file paths from user input**: Use `safe_path_join()` from
  `util.py` instead of bare `os.path.join()` when any path component comes
  from external data (image names, tags, digests, layer paths). This
  validates the resolved path stays within the base directory, preventing
  path traversal (CWE-22).
- **Extend the proxy**: The proxy (`proxy.py`) processes images concurrently
  (multiple manifest PUTs run in parallel, limited by a semaphore). Blob
  reference counting prevents shared blobs from being deleted while still
  in use. `LayerCache` is internally thread-safe. To add new proxy features,
  ensure shared state mutations are under `state.lock`. The push path
  trusts what a pushing client's config blob claims, including the
  DiffIDs that key the shared layer cache, so do not add anything which
  assumes a push has been verified; see
  [docs/internals.md](docs/internals.md) for the trust model
- **Pull-through proxy**: When `--upstream` is set, the proxy also handles
  GET requests. `_handle_pull_manifest` and `_handle_head_manifest` share
  `_fresh_downstream_response()` in `proxy_freshness.py`, which a new read
  path must use rather than serving a downstream hit directly -- so a HEAD
  can trigger a pull too. Which two digests it compares, and why, is in
  [docs/internals.md](docs/internals.md). `_handle_pull_blob` proxies blob
  GETs from downstream. Per-image locks (`pull_locks`) prevent duplicate upstream
  fetches. `_build_output_pipeline()` and `_run_pipeline()` are shared
  between push and pull paths. A repository name used downstream must be
  composed with `state.downstream_repository()`, and a downstream URL's
  host must come from `state.downstream_host`: `--downstream` may carry
  a repository prefix, and there is deliberately no un-split attribute
  to reach for instead. Cached `input_registry.Image` instances
  in `state.downstream_images` provide authenticated downstream reads

### CliRunner and JSON Output

Click 8.2+ changed `result.output` to be a mix of stdout and
stderr. Tests that parse structured output (JSON) from CLI
commands must use `result.stdout` (stdout only) instead of
`result.output` (mixed). Use `result.output` only for
human-readable assertions where log messages mixed in are
acceptable.

## Logging Conventions

All modules use `shakenfist_utilities.logs.setup_console(__name__)`
for logger initialization. The returned `ConsoleAdapter` supports
`with_fields()` for structured key-value output.

`main.py` is the entry point, so it also configures the root logger --
see `configure_logging()`. Without that, records from anything which
does not call `setup_console()` itself (urllib3, the docker client)
reach a root logger with no handler and are dropped. Because every
occystrap module has a console handler of its own, `configure_logging()`
turns off propagation for the `occystrap` package as well, or every one
of those lines would be printed twice.

**Log level policy:**
- **INFO**: Milestones only -- pipeline start/end, summary statistics,
  layer counts. Each file should have at most 10 `LOG.info()` calls
  (enforced by the `check-log-levels` pre-commit hook).
- **DEBUG**: Per-layer, per-request, per-blob operations.

**Structured summaries:** Use `LOG.with_fields({...}).info(...)` for
end-of-pipeline summary lines (see `outputs/base.py:_log_summary()`
and `outputs/registry.py:finalize()` for examples).

**Progress bars:** Use `LayerProgress` from `occystrap/progress.py`
for long-running loops (downloads, uploads). It auto-detects TTY
and falls back to periodic log messages in non-TTY environments.

## CI/CD Automation Tools

Nothing in `tools/` generates or applies a review. The bot workflows
reach Claude Code through shared actions in `shakenfist/actions`, which
is where a fix to any of this belongs -- a per-project copy is a copy
that drifts, and every one of them here has been deleted once it had no
caller left.

The bot-triggered workflow in `.github/workflows/` is a copy of
`shakenfist/development`'s template, so fix it there and re-copy rather
than editing it here. Which file came from which template and at which
commit is recorded in
[docs/development.md](docs/development.md#workflows-taken-from-the-fleet-templates):

- `pr-re-review.yml` - Re-review PR via `@shakenfist-bot please re-review`
