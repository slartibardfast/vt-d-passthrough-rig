# The first divergence: the CP ring test, between radeon and amdgpu

plan/0011#find-the-first-divergence, call/0027, plan/0011-amdgpu-vm-path/experiments.md. The passing
run is radeon on the host; the failing runs are amdgpu on the host and amdgpu in the guest. The
divergence is where the passing run and the failing runs part, not where the host and the guest part.

divergence ring-test
host-amdgpu ring gfx test failed (-110)
guest ring gfx test failed (-110)
host-radeon ib test on ring 1 succeeded in 0 usecs

hypothesis amdgpu's ring test runs before its SMC block by the IP block order, so the SMC is stopped there; radeon's SMC state at its own passing ring tests is not recorded, so the one measurable difference at the test is the SMC state

delta start the SMC before the driver loads and leave it running through the ring test (the tactical quirk gains a leave-running mode), then boot the reference with it
