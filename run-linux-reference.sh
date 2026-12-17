#!/usr/bin/env bash
# Boot the Linux reference guest on the passed-through 290X (plan/0009#linux-reference-vm).
#
# The reference is the machine the Windows guest runs on (run-driver.sh: pc, kvm, hpet=off, host
# cpu, 4 vcpus, 3072 MiB, the card at pci.0 slot 0x4 with its ROM and x-vga), with a different
# guest: the host's kernel, an initramfs built by linux-reference/build.sh, and a virtio result
# disk. SeaBIOS still runs the card's option ROM at POST, as it does for the Windows boots, so
# the two guests differ in the driver they load and in nothing else.
#
# The card is a PCIe endpoint behind the host's own root port (00:01.1), and that port stays on
# the host: the port the guest sees is QEMU's. Three shapes give the card a PCIe path (plan/0011).
# --root-port puts both functions behind one emulated root port with the ROM hidden from firmware,
# --root-port-posted is the same with the ROM dispatched by SeaBIOS, and --port-chain puts a PCIe
# switch between the root port and the card. --q35 is plan/0010's comparison shape, a conventional
# PCI bridge, kept so the bridge and the root port can be read against each other.
#
# The guest loads the radeon driver, writes its report to the result disk and the serial log,
# and holds. The launcher holds the machine for HOLD seconds, quits it through the monitor, and
# cuts the report out of the result disk.
#
# Usage: run-linux-reference.sh --dry-run        check the assets, print the command, start nothing
#        run-linux-reference.sh [--hold SECONDS] boot, hold, quit, cut the report (default 180)
set -euo pipefail

RIG=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
REF=$RIG/linux-reference
MON=${MON:-$RIG/mon.sock}
KERNEL=${REF_KERNEL:-/boot/vmlinuz-linux-zen}
INITRD=${REF_INITRD:-$RIG/work/linux-reference/initramfs-radeon.img}
HOLD=180 DRY=0 NO_MMAP=0 NO_VGA=0 OVMF=0 VERBOSE=0 IOMMUFD=0 DRIVER=amdgpu TRACE= QEMU_BIN=qemu-system-x86_64 KARGS=() QEMU_DATA= WITH_AUDIO=0 GPU_ONLY=0 SMC_RESET=0 SMC_LEAVE=0 TOPO=default PRE_START_RESET=0
VFIO_PROPS=()

while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) printf 'usage: %s\n' 'run-linux-reference.sh [--dry-run] [--no-mmap] [--no-vga] [--ovmf] [--verbose-console] [--iommufd] [--qemu PATH] [--qemu-data DIR] [--with-audio] [--q35] [--root-port] [--root-port-posted] [--port-chain] [--gpu-only] [--smc-reset] [--smc-leave-running] [--vfio-prop KEY=VAL] [--trace PATTERN] [--pre-start-reset] [--driver NAME] [--hold SECONDS]'; exit 0;;
    --dry-run) DRY=1; shift;;
    --no-mmap) NO_MMAP=1; shift;;
    --no-vga) NO_VGA=1; shift;;
    --ovmf) OVMF=1; shift;;
    --verbose-console) VERBOSE=1; shift;;
    --iommufd) IOMMUFD=1; shift;;
    --qemu) QEMU_BIN=${2:?--qemu needs a binary path}; shift 2;;
    --qemu-data) QEMU_DATA=${2:?--qemu-data needs a directory}; shift 2;;
    --with-audio) WITH_AUDIO=1; shift;;
    --q35) TOPO=q35; shift;;
    --root-port) TOPO=root-port; shift;;
    --root-port-posted) TOPO=root-port-posted; shift;;
    --port-chain) TOPO=port-chain; shift;;
    --gpu-only) GPU_ONLY=1; shift;;
    --smc-reset) SMC_RESET=1; shift;;
    --smc-leave-running) SMC_LEAVE=1; shift;;
    --vfio-prop) VFIO_PROPS+=("${2:?--vfio-prop needs KEY=VAL}"); shift 2;;
    --karg) KARGS+=("${2:?--karg needs a kernel command line argument}"); shift 2;;
    --trace) TRACE=${2:?--trace needs an event pattern}; shift 2;;
    --pre-start-reset) PRE_START_RESET=1; shift;;
    --hold) HOLD=${2:?--hold needs a number}; shift 2;;
    --driver) DRIVER=${2:?--driver needs a name}; shift 2;;
    *) printf 'unknown argument: %s\nusage: %s\n' "$1" 'run-linux-reference.sh [--dry-run] [--no-mmap] [--no-vga] [--ovmf] [--verbose-console] [--iommufd] [--qemu PATH] [--qemu-data DIR] [--with-audio] [--q35] [--root-port] [--root-port-posted] [--port-chain] [--gpu-only] [--smc-reset] [--smc-leave-running] [--vfio-prop KEY=VAL] [--trace PATTERN] [--pre-start-reset] [--driver NAME] [--hold SECONDS]' >&2; exit 2;;
  esac
done

# Guest S3 is refused until a protocol call permits it (plan/0013#the-s3-safety-analysis):
# S3-RESET-READING.md; the launcher carries the machine's ACPI disable_s3 global below and
# refuses an environment that would re-enable it.
if [ -n "${ALLOW_GUEST_S3:-}" ] && [ "${ALLOW_GUEST_S3}" != 0 ]; then
  printf 'refusing guest S3: ALLOW_GUEST_S3=%s is set; no protocol call permits guest S3 (plan/0013#the-s3-safety-analysis)\n' "$ALLOW_GUEST_S3" >&2
  exit 2
fi
for a in "$KERNEL" "$INITRD" "$RIG/290x-vbios.rom" "$REF/manifest.txt"; do
  [ -f "$a" ] || { printf 'missing asset: %s (build it: linux-reference/build.sh)\n' "$a" >&2; exit 1; }
done
grep -v '^kernel ' "$REF/manifest.txt" | sha256sum --quiet -c - || {
  printf 'an asset moved from linux-reference/manifest.txt; rebuild with linux-reference/build.sh\n' >&2; exit 1; }
if "$RIG/guest-running.sh" check >/dev/null; then
  printf 'a QEMU is already running; refusing a second one on this GPU\n' >&2; exit 2
fi
if "$RIG/kdc-running.sh" check >/dev/null; then
  printf 'a kdc.py collector is already running; refusing to race it\n' >&2; exit 2
fi
if [ "$PRE_START_RESET" = 1 ] && [ "$DRY" = 1 ]; then
  printf 'dry run: the pre-start step would run here, and it writes\n'
fi
RUN=${REF_RUN:-$RIG/work/runs/linux-reference-$(date -u +%Y%m%dT%H%M%SZ)}
# One delta per boot: --no-mmap makes every guest access to the card trap to QEMU and reach it as
# a single region access, instead of letting KVM map the BAR into the guest. QEMU documents it as
# "Disable MMAP for device. Allows to trace MMIO accesses".
# x-vga=on makes QEMU present the card as the boot VGA, so SeaBIOS runs its option ROM. With
# --no-vga the card is an ordinary PCI device: the ROM is still in its ROM BAR for the driver to
# read, and nothing POSTs the card before the guest's driver does, which is the state the host
# control worked in.
VGA_OPT=x-vga=on
CONSOLE_EXTRA=""
[ "$VERBOSE" = 1 ] && CONSOLE_EXTRA=" loglevel=8"
[ "$NO_VGA" = 1 ] && VGA_OPT=x-vga=off
# The ROM is hidden from firmware dispatch with rombar=0; the driver reads the VBIOS from the card.
# One emulated root port carries the card in whole: the GPU is function 0 and the audio function 1,
# which is the shape the card has on the host, where both sit alone in IOMMU group 17.
ROOT_PORT="pcie-root-port,id=rp0,bus=pcie.0,addr=0x1c,chassis=1,slot=1,port=1"
case "$TOPO" in
  default)
    MACHINE="pc,accel=kvm,hpet=off"
    VFIO_DEV="vfio-pci,host=02:00.0,id=radeon290x,bus=pci.0,addr=0x4,romfile=$RIG/290x-vbios.rom,$VGA_OPT"
    BRIDGE=(); CARDBUS=pci.0; CARDSLOT=0x4 ;;
  q35)
    MACHINE="q35,accel=kvm,hpet=off"
    # plan/0010's comparison shape: a conventional PCI bridge under q35's PCIe root bus.
    VFIO_DEV="vfio-pci,host=02:00.0,id=radeon290x,bus=br0,addr=0x0,rombar=0"
    BRIDGE=(-device "pcie-pci-bridge,id=br0,bus=pcie.0,addr=0x5"); CARDBUS=br0; CARDSLOT=0x0 ;;
  root-port)
    MACHINE="q35,accel=kvm,hpet=off"
    VFIO_DEV="vfio-pci,host=02:00.0,id=radeon290x,bus=rp0,addr=0x0,rombar=0"
    BRIDGE=(-device "$ROOT_PORT"); CARDBUS=rp0; CARDSLOT=0x0 ;;
  root-port-posted)
    MACHINE="q35,accel=kvm,hpet=off"
    VFIO_DEV="vfio-pci,host=02:00.0,id=radeon290x,bus=rp0,addr=0x0,romfile=$RIG/290x-vbios.rom,$VGA_OPT"
    BRIDGE=(-device "$ROOT_PORT"); CARDBUS=rp0; CARDSLOT=0x0 ;;
  port-chain)
    MACHINE="q35,accel=kvm,hpet=off"
    VFIO_DEV="vfio-pci,host=02:00.0,id=radeon290x,bus=dn0,addr=0x0,rombar=0"
    BRIDGE=(-device "$ROOT_PORT" -device "x3130-upstream,id=up0,bus=rp0,addr=0x0"
            -device "xio3130-downstream,id=dn0,bus=up0,addr=0x0,chassis=2,slot=2,port=2")
    CARDBUS=dn0; CARDSLOT=0x0 ;;
  *) printf 'unknown topology: %s\n' "$TOPO" >&2; exit 2 ;;
esac
case "$TOPO" in root-port|root-port-posted|port-chain) WITH_AUDIO=1 ;; esac
# --gpu-only leaves the audio function out of any shape. Attaching both functions to one QEMU
# changes the reset at start: the bus reset no longer runs (reset_rung none, where the GPU alone
# reaches bus), so the port is read on its own with this flag (measured 2026-11-30).
[ "$GPU_ONLY" = 1 ] && WITH_AUDIO=0
if [ "$SMC_RESET" = 1 ]; then
  # The tactical quirk starts the card's SMC before the config reset, so the reset has the
  # precondition the hardware requires. The image is the host's uncompressed amdgpu/hawaii_smc.bin,
  # decompressed and pinned by linux-reference/build.sh (plan/0011).
  [ -f "$RIG/work/linux-reference/hawaii_smc.bin" ] || {
    printf 'missing asset: hawaii_smc.bin (build it: linux-reference/build.sh)\n' >&2
    exit 1
  }
  VFIO_DEV="$VFIO_DEV,x-radeon-smc-firmware=$RIG/work/linux-reference/hawaii_smc.bin"
  # The divergence delta: keep the started SMC running through the driver's ring test
  # (plan/0011#test-the-first-divergence).
  [ "$SMC_LEAVE" = 1 ] && VFIO_DEV="$VFIO_DEV,x-radeon-smc-leave-running=on"
fi
[ "$SMC_LEAVE" = 1 ] && [ "$SMC_RESET" = 0 ] && {
  printf '--smc-leave-running needs --smc-reset (there is no started SMC to leave)\n' >&2
  exit 2
}
[ "$NO_MMAP" = 1 ] && VFIO_DEV="$VFIO_DEV,x-no-mmap=on"
# The iommufd backend asks the kernel for a different path to the same translation (plan/0010).
for prop in "${VFIO_PROPS[@]}"; do VFIO_DEV="$VFIO_DEV,$prop"; done
AUDIO_DEV=()
if [ "$WITH_AUDIO" = 1 ]; then
  # Both functions must be marked multifunction: vfio presents each alone as a single-function
  # device, and the PCI core refuses a second function in a single-function slot.
  VFIO_DEV="$VFIO_DEV,multifunction=on"
  AUDIO_DEV=(-device "vfio-pci,host=02:00.1,id=radeon290x-audio,bus=$CARDBUS,addr=$CARDSLOT.1,multifunction=on")
fi
IOMMUFD_ARGS=()
if [ "$IOMMUFD" = 1 ]; then
  IOMMUFD_ARGS=(-object iommufd,id=iommufd0)
  VFIO_DEV="$VFIO_DEV,iommufd=iommufd0"
fi
# OVMF has no CSM, so it never dispatches the card's legacy ATOM option ROM; it does load the ROM's
# EFI half as a GOP, and the Linux driver still reads the VBIOS from the ROM BAR. This is the
# unposted path (the state the host control worked in) with UEFI in place of SeaBIOS.
FLASH=()
if [ "$OVMF" = 1 ]; then
  FLASH=(-drive if=pflash,format=raw,unit=0,readonly=on,file=/usr/share/edk2/x64/OVMF_CODE.4m.fd
         -drive if=pflash,format=raw,unit=1,file=$RUN/OVMF_VARS.fd)
fi
# Guest S3 is disabled at the ACPI controller the machine type uses (pc/i440fx -> PIIX4_PM,
# q35 -> ICH9-LPC), until a protocol call permits it (plan/0013#the-s3-safety-analysis;
# S3-RESET-READING.md).
case "$MACHINE" in
  q35*) S3_DISABLE=(-global ICH9-LPC.disable_s3=1);;
  *)    S3_DISABLE=(-global PIIX4_PM.disable_s3=1);;
esac
QEMU=("$QEMU_BIN"
  ${QEMU_DATA:+-L "$QEMU_DATA"}
  "${IOMMUFD_ARGS[@]}"
  -name linux-reference
  -machine "$MACHINE"
  "${S3_DISABLE[@]}"
  "${BRIDGE[@]}"
  "${FLASH[@]}"
  -cpu "host,-x2apic"
  -smp 4
  -m 3072
  -rtc base=localtime
  -nodefaults
  -display none
  -monitor "unix:$MON,server,nowait"
  -chardev "file,id=seabios,path=$RUN/seabios.log"
  -device isa-debugcon,iobase=0x402,chardev=seabios
  -serial "file:$RUN/serial.log"
  -kernel "$KERNEL"
  -initrd "$INITRD"
  -append "console=tty0 console=ttyS0,115200 linuxref.driver=$DRIVER$CONSOLE_EXTRA ${KARGS[*]}"
  -drive "file=$RUN/result.img,format=raw,if=none,id=result,cache=writeback"
  -device virtio-blk-pci,drive=result,addr=0x6
  -device "$VFIO_DEV"
  "${AUDIO_DEV[@]}"
)
# One -trace argument per event pattern: QEMU rejects a comma-separated list inside one enable=.
# The same file is named each time, so every pattern lands in one log; with different files QEMU
# keeps only the last one named (measured 2026-11-30).
if [ -n "$TRACE" ]; then
  for pat in ${TRACE//,/ }; do
    QEMU+=(-trace "enable=$pat,file=$RUN/trace.log")
  done
fi
printf 'qemu-argv: %s\n' "${QEMU[*]}"
printf 'run directory: %s\n' "$RUN"
[ "$DRY" = 1 ] && { printf 'dry run: nothing started\n'; exit 0; }

# The pre-start step of plan/0011#put-the-reset-in-the-launcher-s-pre-start-path: it reads the card,
# takes the registered branch (the config write, a release then the write, or one suspend), and logs the
# branch it took every time. It runs past the guards, which are above, and past the run directory above
# it, so a runner that gives up on the launch can stop it before any of its writes begin. QEMU starts
# further down, so nothing holds the device while the step acts, and a refusal means the boot must not
# start.
if [ "$PRE_START_RESET" = 1 ]; then
  "$RIG/pre-start-reset.sh"
  code=$?
  [ "$code" -eq 0 ] || { printf 'the pre-start step refused the boot (exit %d)\n' "$code" >&2; exit 4; }
fi

# THP handling, the clause the November rig carried and the refactor lost (plan/0011 launch G/H).
# With THP=always, this host kernel's VFIO domain PTEs for THP-backed guest RAM are rejected by
# VT-d (DMAR reason 0x0c, non-zero reserved fields in PTE) and every CP DMA read is dropped: the
# wedge of thirty launches. Guest RAM must not be THP-backed while the VM runs. The setting is
# saved and restored on every exit path.
THP=/sys/kernel/mm/transparent_hugepage/enabled
THP_SAVED=$(sed -E 's/.*\[([a-z]+)\].*/\1/' "$THP" 2>/dev/null || echo unknown)
if [ "$THP_SAVED" != never ] && [ -w "$THP" ]; then
  printf 'never\n' > "$THP" && printf 'thp: saved=%s set=never\n' "$THP_SAVED"
  trap 'printf "%s\n" "$THP_SAVED" > "$THP" 2>/dev/null || true' EXIT
elif [ "$THP_SAVED" != never ]; then
  sudo sh -c "printf 'never\n' > $THP" && printf 'thp: saved=%s set=never (sudo)\n' "$THP_SAVED"
  # echo piped through tee: an earlier form put printf escapes inside this single-quoted
  # string, where the shell strips them before printf runs, so the restore wrote garbage.
  trap 'echo "$THP_SAVED" | sudo tee "$THP" >/dev/null || true' EXIT
else
  printf 'thp: already never, restoring afterwards is skipped\n'
fi

mkdir -p "$RUN"
if [ "$OVMF" = 1 ]; then
  cp -f /usr/share/edk2/x64/OVMF_VARS.4m.fd "$RUN/OVMF_VARS.fd" || { printf 'missing OVMF variable store\n' >&2; exit 1; }
fi
truncate -s 8M "$RUN/result.img"
printf '%s\n' "${QEMU[@]}" > "$RUN/qemu-argv.txt"
printf 'qemu-binary %s\nqemu-sha256 %s\n' "$(command -v "$QEMU_BIN")" \
  "$(sha256sum "$(command -v "$QEMU_BIN")" | cut -d' ' -f1)" > "$RUN/qemu-binary.txt"
rm -f "$MON"
"${QEMU[@]}" > "$RUN/qemu-stdout.log" 2>&1 &
QEMUPID=$!
for _ in $(seq 1 80); do [ -S "$MON" ] && break; sleep 0.25; done
printf 'monitor up; holding %s seconds\n' "$HOLD"
sleep "$HOLD"
if [ -S "$MON" ]; then
  python3 - "$MON" <<'PY'
import socket, sys
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.settimeout(5)
try:
    s.connect(sys.argv[1])
    s.sendall(b"quit\n")
except OSError as e:
    print("monitor:", e)
PY
fi
wait "$QEMUPID" || printf 'qemu exit=%s\n' "$?" >&2
head -c 1M "$RUN/result.img" | tr -d '\000' > "$RUN/report.txt"
printf 'serial markers:\n'
grep -a 'linux-reference:' "$RUN/serial.log" | tail -4 || true
printf 'connectors:\n'
grep -a '^/sys/class/drm/card' "$RUN/report.txt" | grep 'status=' || printf '  (none in the report)\n'
