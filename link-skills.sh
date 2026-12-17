#!/bin/sh
# Link the host tools/specula skills for the rig (plan/0013#the-specula-lane-in-the-rig).
# The links are generated and gitignored (worktree-absence coherence); run after the host
# host-template submodule is materialized.
set -eu
cd "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
SPECULA="../../../tools/specula/skills"
if [ ! -d "$SPECULA" ]; then
  echo "link-skills: $SPECULA is not materialized" >&2
  exit 1
fi
mkdir -p .claude/skills
n=0
for s in "$SPECULA"/*/; do
  [ -d "$s" ] || continue
  name=$(basename "$s")
  ln -sfn "../../../../../tools/specula/skills/$name" ".claude/skills/$name"
  n=$((n + 1))
done
echo "link-skills: linked $n specula skill(s)"
