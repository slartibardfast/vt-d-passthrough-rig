#!/usr/bin/env bash
# The one place a variant name is resolved to the three files that define it.
#
# delta-verify.sh and channel-image.sh both need this mapping, and a second copy of a table is a
# second thing that can disagree with the first. The names are content, not positions: descriptor,
# dispatch and smc say which operation the manifest carries.
#
# Sourced, not run. It sets MANIFEST, EXPECT and BASE_BINARY in the caller.
#
# Usage: . ./delta-paths.sh; delta_paths descriptor
DELTA_ROOT=${DELTA_ROOT:-$RIG}

delta_paths() {
  case "${1:-}" in
    descriptor)
      MANIFEST=$DELTA_ROOT/fixtures/graft/manifest-descriptor-redirect-deploy.json
      EXPECT=$DELTA_ROOT/fixtures/graft/descriptor-redirect-deploy.expect.json
      ;;
    dispatch)
      MANIFEST=$DELTA_ROOT/fixtures/graft/manifest-dispatch-routing-deploy.json
      EXPECT=$DELTA_ROOT/fixtures/graft/dispatch-routing-deploy.expect.json
      ;;
    smc)
      MANIFEST=$DELTA_ROOT/fixtures/graft/manifest-smc-fill-deploy.json
      EXPECT=$DELTA_ROOT/fixtures/graft/smc-fill-deploy.expect.json
      ;;
    descriptor-smc)
      # A cumulative delta, not a fourth experiment: the union without the dispatch routing, so one
      # boot can separate that delta's effect from the rest. Its records are derived by
      # combined-graft.py driven with its two banked names, and it carries the proof of its own union.
      MANIFEST=$DELTA_ROOT/fixtures/graft/manifest-descriptor-smc-deploy.json
      EXPECT=$DELTA_ROOT/fixtures/graft/descriptor-smc-deploy.expect.json
      ;;
    # The combined graft is a delta like the others in everything the builder and the verifier care
    # about: a base, an op manifest, an expectation, and one file to move onto a channel. It is not a
    # fourth experiment; it is the union whose parts each already have a boot behind them, which is
    # why it belongs in this table rather than in a second path through the tooling.
    combined)
      MANIFEST=$DELTA_ROOT/fixtures/graft/manifest-combined-deploy.json
      EXPECT=$DELTA_ROOT/fixtures/graft/combined-deploy.expect.json
      ;;
    # call/0064, call/0067 and call/0065: each is cut on top of the one before it.
    smc-routing)
      MANIFEST=$DELTA_ROOT/fixtures/graft/manifest-smc-routing.json
      EXPECT=$DELTA_ROOT/fixtures/graft/manifest-smc-routing.expect.json
      ;;
    hawaii-mc)
      MANIFEST=$DELTA_ROOT/fixtures/graft/manifest-hawaii-mc.json
      EXPECT=$DELTA_ROOT/fixtures/graft/manifest-hawaii-mc.expect.json
      BASE_BINARY=${BASE_BINARY:-$DELTA_ROOT/work/candidates/smc-routing.sys}
      ;;
    evv-reader)
      MANIFEST=$DELTA_ROOT/fixtures/graft/manifest-evv-reader.json
      EXPECT=$DELTA_ROOT/fixtures/graft/manifest-evv-reader.expect.json
      BASE_BINARY=${BASE_BINARY:-$DELTA_ROOT/work/candidates/hawaii-mc.sys}
      ;;
    hawaii-powertune)
      MANIFEST=$DELTA_ROOT/fixtures/graft/manifest-hawaii-powertune.json
      EXPECT=$DELTA_ROOT/fixtures/graft/manifest-hawaii-powertune.expect.json
      BASE_BINARY=${BASE_BINARY:-$DELTA_ROOT/work/candidates/evv-reader.sys}
      ;;
    hawaii-superset)
      MANIFEST=$DELTA_ROOT/fixtures/graft/manifest-hawaii-superset.json
      EXPECT=$DELTA_ROOT/fixtures/graft/manifest-hawaii-superset.expect.json
      BASE_BINARY=${BASE_BINARY:-$DELTA_ROOT/work/candidates/hawaii-powertune.sys}
      ;;
    hawaii-link)
      MANIFEST=$DELTA_ROOT/fixtures/graft/manifest-hawaii-link.json
      EXPECT=$DELTA_ROOT/fixtures/graft/manifest-hawaii-link.expect.json
      BASE_BINARY=${BASE_BINARY:-$DELTA_ROOT/work/candidates/hawaii-superset.sys}
      ;;
    hawaii-tiling)
      MANIFEST=$DELTA_ROOT/fixtures/graft/manifest-hawaii-tiling.json
      EXPECT=$DELTA_ROOT/fixtures/graft/manifest-hawaii-tiling.expect.json
      BASE_BINARY=${BASE_BINARY:-$DELTA_ROOT/work/candidates/hawaii-link.sys}
      ;;
    hawaii-lanes)
      MANIFEST=$DELTA_ROOT/fixtures/graft/manifest-hawaii-lanes.json
      EXPECT=$DELTA_ROOT/fixtures/graft/manifest-hawaii-lanes.expect.json
      BASE_BINARY=${BASE_BINARY:-$DELTA_ROOT/work/candidates/hawaii-tiling.sys}
      ;;
    hawaii-fan)
      MANIFEST=$DELTA_ROOT/fixtures/graft/manifest-hawaii-fan.json
      EXPECT=$DELTA_ROOT/fixtures/graft/manifest-hawaii-fan.expect.json
      BASE_BINARY=${BASE_BINARY:-$DELTA_ROOT/work/candidates/hawaii-lanes.sys}
      ;;
    # call/0068: the hang row's control, cut on the base channel's driver. Never a release candidate.
    mc-only)
      MANIFEST=$DELTA_ROOT/fixtures/graft/manifest-mc-only.json
      EXPECT=$DELTA_ROOT/fixtures/graft/manifest-mc-only.expect.json
      ;;
    *) return 1;;
  esac
  BASE_BINARY=${BASE_BINARY:-$DELTA_ROOT/work/stageE/ati2mtag-s5_accessor_blob.sys}
  return 0
}

delta_names() { printf '%s\n' descriptor dispatch smc descriptor-smc combined smc-routing hawaii-mc evv-reader hawaii-powertune hawaii-superset hawaii-link hawaii-tiling hawaii-lanes hawaii-fan mc-only; }
