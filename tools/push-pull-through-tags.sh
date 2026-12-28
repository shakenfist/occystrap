#!/bin/bash
# Push one busybox tag per pull-through functional test to the upstream
# registry.
#
# The tag list below is mirrored in
# deploy/occystrap_ci/pull_through_tags.py and the two must agree.
# deploy/occystrap_ci/tests/tools/test_pull_through_tags.py reads this
# loop and asserts that they do, so a tag added to one side and not the other fails a test
# rather than turning up as a mysterious 404 from upstream.
#
# Each test needs its own tag because CI runs stestr --concurrency=5, so
# these tests run simultaneously against one shared downstream registry.
# If two of them used the same repo:tag, one test's cached copy (or its
# cache miss) would be visible to another and the assertions about what
# the proxy served and what it cached would be racy.
#
# Usage: push-pull-through-tags.sh [upstream-host]
#   upstream-host defaults to localhost:5000, and must already hold
#   library/busybox:latest.

set -eu
set -o pipefail

host="${1:-localhost:5000}"

# CI pushes library/busybox:latest in the step before this one, so the
# tag is always present there. Running the suite locally is a sequence
# of commands in docs/development.md where the pull and push are easy
# to skip, and without this the first failure is raw docker tag output.
if ! docker image inspect "${host}/library/busybox:latest" \
        >/dev/null 2>&1; then
    echo "${host}/library/busybox:latest is not present locally:" \
        "pull busybox, tag it for ${host} and push it first" >&2
    exit 1
fi

for tag in pt-serves pt-populates pt-filter pt-blob pt-cachehit; do
    docker tag "${host}/library/busybox:latest" "${host}/library/busybox:${tag}"
    docker push "${host}/library/busybox:${tag}"
done
