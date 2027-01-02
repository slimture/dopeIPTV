#!/usr/bin/env bash
# Cut a release, safely.
#
#   tools/release.sh 1.2.3              testing merged into main, and released
#   tools/release.sh 1.2.3 --main-only  what is on origin/main, testing left out
#
# --main-only is for a serious fix while testing holds the next big version:
# the fix, the version and its notes are committed on main and pushed first
# (docs/MAINTAINING.md, "A fix while testing holds the next version").
#
# Every release that went out wrong went wrong in the same place: the tag was
# placed on a commit that predated the version bump, because the local clone
# was behind origin and `git merge testing` merged a stale local branch. So
# this script never trusts a local branch, and it refuses to tag anything
# whose version, release notes and tag name don't all agree.
#
# It is safe to re-run: if the tag already exists it is removed (locally and
# on origin) and recreated, and every step is checked.
set -euo pipefail

VER=${1:-}
MODE=${2:-}
if [ -z "$VER" ] || [ $# -gt 2 ] || { [ -n "$MODE" ] && [ "$MODE" != "--main-only" ]; }; then
    echo "usage: tools/release.sh <version> [--main-only]   e.g. tools/release.sh 1.2.3" >&2
    exit 1
fi
TAG="v${VER}"

say() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }
die() { printf '\n\033[1;31mSTOPPED: %s\033[0m\n' "$*" >&2; exit 1; }

# Every path below is relative to the repository root. Run from tools/ (or
# anywhere else inside the clone), the version check found no __init__.py and
# stopped with main merged locally but not pushed.
cd "$(git rev-parse --show-toplevel)" || die "not inside the dopeIPTV clone"

if [ -n "$(git status --porcelain)" ]; then
    die "working tree is dirty - commit or stash first"
fi

say "Fetching origin"
git fetch origin --tags --force

if [ "$MODE" = "--main-only" ]; then
    say "Releasing origin/main alone - testing is left out"
    git checkout main
    git merge --ff-only origin/main
    # Only what GitHub has, and has tested: never a commit that is here alone.
    [ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ] \
        || die "main here has commits origin/main lacks - push them and let CI pass first"
else
    say "Merging origin/testing into main"
    git checkout main
    git merge --ff-only origin/main
    # Only what GitHub has, and has tested: never a commit that is here alone.
    [ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ] \
        || die "main here has commits origin/main lacks - push them and let CI pass first"
    # origin/testing, never the local branch: that is the mistake this exists for.
    git merge --no-edit origin/testing
fi

# --- the three things that must agree -------------------------------------
FILE_VER=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' dopeiptv/__init__.py)
PROJ_VER=$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml | head -1)

say "Checking version ${VER}"
[ "$FILE_VER" = "$VER" ] || die "__init__.py says ${FILE_VER}, you asked for ${VER}"
[ "$PROJ_VER" = "$VER" ] || die "pyproject.toml says ${PROJ_VER}, you asked for ${VER}"
grep -q "^## dopeIPTV ${VER}\$" RELEASE_NOTES.md \
    || die "RELEASE_NOTES.md does not start a section with '## dopeIPTV ${VER}'"
grep -q "^## \[${VER}\]\$" CHANGELOG.md \
    || die "CHANGELOG.md has no '## [${VER}]' section"
grep -q "<release version=\"${VER}\"" packaging/io.github.slimture.dopeIPTV.metainfo.xml \
    || die "the AppStream metainfo has no <release version=\"${VER}\"> - catalogs read the version there"
echo "version, pyproject, release notes, changelog and metainfo all say ${VER}"

say "Pushing main"
git push origin main

say "Tagging ${TAG} on $(git rev-parse --short HEAD)"
git tag -d "$TAG" 2>/dev/null || true
git push origin ":refs/tags/${TAG}" 2>/dev/null || true
git tag -a "$TAG" -m "dopeIPTV ${VER}"
git push origin "$TAG"

say "Done - ${TAG} is on $(git rev-parse HEAD)"
cat <<EOF

The release workflow is now building. If a GitHub release for ${TAG} already
existed from an earlier attempt, delete it first so no stale assets survive:
https://github.com/slimture/dopeIPTV/releases/tag/${TAG}

Back to the working branch with:  git checkout testing
EOF
