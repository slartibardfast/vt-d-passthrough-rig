"""The variant table resolves each name to files that agree with each other."""
import hashlib
import json
import os
import subprocess

import pytest

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def resolve(name):
    r = subprocess.run(["bash", "-c", 'RIG=$1; unset BASE_BINARY; . "$RIG/delta-paths.sh"; '
                        'delta_paths "$2" && printf "%s\\n" "$MANIFEST" "$EXPECT" "$BASE_BINARY"',
                        "_", RIG, name], capture_output=True, text=True)
    return r.returncode, r.stdout.split()


@pytest.mark.parametrize("name", ["smc-routing", "hawaii-mc", "evv-reader", "hawaii-powertune",
                                  "hawaii-superset", "hawaii-link", "hawaii-tiling", "hawaii-lanes", "hawaii-fan",
                                  "mc-only"])
def test_a_variant_names_the_base_its_expectation_binds(name):
    code, (manifest, expect, base) = resolve(name)
    assert code == 0
    assert os.path.basename(manifest) == "manifest-%s.json" % name
    if not os.path.exists(base):
        pytest.skip("%s is not on this machine" % os.path.relpath(base, RIG))
    want = json.load(open(expect))["base_sha256"]
    assert hashlib.sha256(open(base, "rb").read()).hexdigest() == want


def test_an_unknown_variant_is_refused():
    assert resolve("no-such-variant")[0] != 0
