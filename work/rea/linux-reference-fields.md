# The amdgpu reference: what the recorded files carry, and what a boot would add

`check-linux-reference.py <evidence> --fields` reports the task's four fields from recorded files:

| field | state | source |
|---|---|---|
| SMC image range and hash | **present** | `work/linux-reference/hawaii_smc.bin`: load `0x20000`, size `0x1FDEC`, sha256 `9eac7983…`, entry `0x20100`, DPM table `0x3F000` |
| SMC load sequence | **partly** | the evidence's own `smc` lines (`clk=0x1 pc=0x0` on host and guest) name the state, not the ordered load steps; the load mechanism is pinned separately (the driver's uploader and the firmware header read) |
| DPM tables | **MISSING** | no recorded file carries the runtime table; the firmware names it at `0x3F000`, and the VBIOS state/clock arrays give the levels (1040/1300, 727/1250, 300/150) |
| boost sclk | **MISSING** | no recorded sclk sample; the VBIOS array's cap is 1040/1300 MHz |

## The reference boot this proposes to dc

One Linux boot on the host with amdgpu, capturing:

1. `cat /sys/class/drm/card0/device/pp_dpm_sclk` and `pp_dpm_mclk` at idle;
2. the same while a GPU load runs, to record the boost sclk the card actually reaches;
3. a read of SMC SRAM at `0x3F000` (the DpmTable) for the table's first dwords, so the runtime table
   can be compared with the VBIOS-derived levels;
4. the SMC state (`clk`, `pc`) before and after, as the existing evidence does.

The boot is a card session and stops for dc's word, like every other. Until it runs, the two fields
stay MISSING in the judge's report rather than being filled from the VBIOS and labelled as amdgpu's.
