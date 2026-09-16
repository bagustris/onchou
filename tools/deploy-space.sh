#!/usr/bin/env bash
# Deploy this repo to a Hugging Face Space.
#
#   tools/deploy-space.sh <user>/<space-name>
#
# Hugging Face requires its configuration in YAML front matter at the top of
# README.md, which would show up as a block of raw text on the GitHub project
# page. So the Space's README lives at space/README.md and is swapped into
# place here, in a throwaway working tree -- this script never modifies your
# checkout.
#
# Needs git, and push access to the Space (`huggingface-cli login`, or a
# token in the remote URL).

set -euo pipefail

if [ $# -lt 1 ]; then
  echo "usage: $0 <user>/<space-name> [commit message]" >&2
  exit 64
fi

SPACE="$1"
MESSAGE="${2:-Deploy onchou}"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [ ! -f "$REPO_ROOT/space/README.md" ]; then
  echo "space/README.md is missing; cannot build the Space front matter" >&2
  exit 1
fi

WORKDIR="$(mktemp -d)"
trap 'rm -rf "$WORKDIR"' EXIT

echo "Assembling deploy tree in $WORKDIR"

# Export the committed tree rather than copying the working directory, so a
# half-finished local edit can never reach a public Space.
git -C "$REPO_ROOT" archive --format=tar HEAD | tar -x -C "$WORKDIR"

# The Space needs its own README, and the vendored Kanjium source is build
# input only -- runtime reads data/words.json, so shipping 3 MB of raw
# accent data to the Space would be dead weight.
cp "$WORKDIR/space/README.md" "$WORKDIR/README.md"
rm -rf "$WORKDIR/vendor" "$WORKDIR/space"

cd "$WORKDIR"
git init -q
git add -A
git -c user.email=deploy@localhost -c user.name=deploy commit -q -m "$MESSAGE"
git remote add space "https://huggingface.co/spaces/$SPACE"

echo "Pushing to https://huggingface.co/spaces/$SPACE"
# Force: the Space's history is a deploy artifact, not a branch to merge with.
git push --force space HEAD:main

echo "Done. The Space will rebuild; the first boot downloads voice models."
