#!/bin/bash
# Push one busybox tag per pull-through functional test to the upstream
# registry.
#
# The tag list below is mirrored in
# deploy/occystrap_ci/tests/test_pull_through.py and the two must agree.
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

set -e

host="${1:-localhost:5000}"

for tag in pt-serves pt-populates pt-filter pt-blob pt-cachehit; do
    docker tag "${host}/library/busybox:latest" "${host}/library/busybox:${tag}"
    docker push "${host}/library/busybox:${tag}"
done
