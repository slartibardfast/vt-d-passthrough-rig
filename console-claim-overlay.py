#!/usr/bin/env python3
"""Set `ConfigFlags` to disabled on the fallback display devnode of a run's overlay, offline.

Why this exists, and why it is retired. The console split of 2026-12-07 was read as a session composing
its desktop on an adapter that could be taken out of the contest, so this tool sets `ConfigFlags` to
disabled on the display devnode bound to the fallback service, before a boot. The boot of 2026-12-08
carried the edit and the console did not move, and the reading that followed showed why: the console is
the legacy boot console, which belongs to no devnode, and the devnode this tool disables is not on the
bus the loop boots with, because the launcher names one display device. The edit reached a phantom.
call/0046 retires the act and the launcher is not to be given this tool again; it stays, with its
tests, as the record of what was tried.

What it deliberately does not do. It never touches the golden or a channel image: the edit belongs to one
run's overlay, which is rebuilt from the golden for every boot, so the control's starting state is
unaffected and the next boot from the same golden does not inherit this one. The devnode is not guessed
from a hardware id: the editor walks `Enum\\PCI`, keeps the instances of the display class, and requires
exactly one whose service is the fallback's and at least one whose service is the vendor's, refusing
otherwise, because a disabled guess is worse than a refused edit.

usage: console-claim-overlay.py --hive PATH (--apply | --check) [--unset]
       console-claim-overlay.py --overlay PATH (--apply | --check) [--unset]

`--hive` edits a SYSTEM hive file in place, which is the shape the tests use; `--overlay` attaches the
qcow2 read-write, edits, releases, re-attaches read-only, and reads the value back from the clean
attachment, because a value verified through the attachment the write went through can be a value the
image does not hold once it is opened again.
"""
import argparse
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

RIG = Path(__file__).resolve().parent

DISPLAY_GUID = "{4D36E968-E325-11CE-BFC1-08002BE10318}"
CONFIGFLAG_DISABLED = 0x1


class Bad(Exception):
    pass


def sh(*call):
    got = subprocess.run([str(c) for c in call], capture_output=True, text=True)
    if got.returncode != 0:
        raise Bad(" ".join(str(c) for c in call) + " failed: "
                  + (got.stderr or got.stdout).strip()[:200])
    return got.stdout


def hivex_missing():
    """Whether this interpreter can edit a hive, since hivex lives in the system python and not everywhere."""
    try:
        sys.path.insert(0, str(RIG))
        import registration_graft as rg
        return rg.hivex is None
    except ImportError:
        return True


def a_quiet_host():
    r = subprocess.run([str(RIG / "guest-running.sh"), "check"], capture_output=True)
    if r.returncode == 0:
        raise Bad("a QEMU is running: these images are open. End the guest first.")


def control_set(h, rg):
    """The control set this hive boots from, past the wrapper XP puts around its own root.

    A collected XP SYSTEM hive often carries its real keys under `CMI-CreateHive{...}` rather than at
    the root, and `Select` sits beside them. Look one level down as well as at the root, because a
    navigation that assumes the wrapper away edits nothing and calls it success.
    """
    sel = rg.value_map(h, rg.descend(h, ["Select"]))
    if "current" in sel:
        try:
            n = rg.decode(h, sel["current"])
        except Exception:
            n = None
        if isinstance(n, int):
            name = "ControlSet%03d" % n
            if rg.descend(h, [name]) is not None:
                return [name]
            for child in (h.node_children(h.root()) or []):
                wrapped = rg.descend(h, [h.node_name(child), name])
                if wrapped is not None:
                    return [h.node_name(child), name]
    for child in (h.node_children(h.root()) or []):
        name = h.node_name(child)
        if name.startswith("ControlSet"):
            return [name]
        for grandchild in (h.node_children(child) or []):
            inner = h.node_name(grandchild)
            if inner.startswith("ControlSet"):
                return [name, inner]
    raise Bad("this hive has neither Select\\Current nor a ControlSet### key")


def display_instances(h, rg):
    """Every display-class devnode instance in Enum\\PCI, as (path, service, configflags)."""
    cs = control_set(h, rg)
    pci = rg.descend(h, cs + ["Enum", "PCI"])
    if pci is None:
        raise Bad("no Enum\\PCI under %s in this hive, so this is not the file the edit applies to"
                  % cs[0])
    found = []
    for device in (h.node_children(pci) or []):
        device_name = h.node_name(device)
        for inst in (h.node_children(device) or []):
            values = rg.value_map(h, inst)
            guid = rg.decode(h, values.get("classguid")) if "classguid" in values else ""
            if str(guid).upper() != DISPLAY_GUID:
                continue
            service = str(rg.decode(h, values.get("service"))) if "service" in values else ""
            flags = rg.decode(h, values.get("configflags")) if "configflags" in values else 0
            flags = flags if isinstance(flags, int) else 0
            found.append((h.node_name(device) + "\\" + h.node_name(inst), service, flags))
    return found


def choose(instances, fallback_service, vendor_service):
    """The devnode to disable, and the one that must still be there afterwards.

    Refusing on anything but exactly one fallback instance is the whole safety of this tool: a disabled
    guess is a guest with no console, and a silent pick between two display devices would make the boot
    answer a question the operator did not ask.
    """
    fallback = [f for f in instances if f[1].lower() == fallback_service.lower()]
    vendor = [f for f in instances if f[1].lower() == vendor_service.lower()]
    if not vendor:
        raise Bad("no display devnode binds %s, so this overlay's vendor adapter is not in PnP: "
                  "the edit would remove the only console without opening another one" % vendor_service)
    if not fallback:
        raise Bad("no display devnode binds %s, so there is no fallback to disable; the console is "
                  "already somewhere else" % fallback_service)
    if len(fallback) > 1:
        raise Bad("%d display devnodes bind %s (%s): the edit refuses to guess"
                  % (len(fallback), fallback_service, ", ".join(f[0] for f in fallback)))
    return fallback[0][0], vendor[0][0]


def set_flag(h, rg, path, unset=False):
    parts = path.split("\\")
    node = rg.descend(h, control_set(h, rg) + ["Enum", "PCI"] + parts)
    if node is None:
        raise Bad("the chosen devnode is gone from the hive between the read and the write")
    values = rg.value_map(h, node)
    if "configflags" in values:
        current = rg.decode(h, values["configflags"])
        current = current if isinstance(current, int) else 0
    else:
        current = 0
    value = (current & ~CONFIGFLAG_DISABLED) if unset else (current | CONFIGFLAG_DISABLED)
    # The same value shape `registration_graft.py` writes: a dict of key, type, length and the encoded
    # bytes, which is how this binding writes both new values and existing ones.
    h.node_set_value(node, {"key": "ConfigFlags", "t": rg.REG_DWORD, "length": 4,
                            "value": value.to_bytes(4, "little")})
    return value


def report(instances, chosen, flags):
    print("display devnodes: %s" % json.dumps(
        [{"path": pth, "service": sv, "configflags": "0x%x" % fl} for pth, sv, fl in instances]))
    state = "disabled" if flags & CONFIGFLAG_DISABLED else "enabled"
    print("read back: %s configflags=0x%x (%s)" % (chosen, flags, state))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="console-claim-overlay.py",
                                 description=__doc__.splitlines()[0])
    target = ap.add_mutually_exclusive_group(required=True)
    target.add_argument("--hive", type=Path, help="edit a SYSTEM hive file in place")
    target.add_argument("--overlay", type=Path, help="attach this qcow2, edit, release, read back")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--check", action="store_true")
    ap.add_argument("--unset", action="store_true", help="clear the disabled flag instead of setting it")
    ap.add_argument("--fallback-service", default="vga")
    ap.add_argument("--vendor-service", default="ati2mtag")
    a = ap.parse_args(argv)

    try:
        if hivex_missing():
            raise Bad("editing a hive needs hivex in this interpreter: run this tool with the system "
                      "python3, or install it with `sudo apt install python3-hivex`")
        sys.path.insert(0, str(RIG))
        import registration_graft as rg

        def inspect(path, require_disabled):
            """Read the value back without writing. The write pass commits; this pass proves the
            committed bytes from a clean read-only attachment, which is the only reading the run
            record should cite."""
            h = rg.open_hive(path, write=False)
            instances = display_instances(h, rg)
            chosen, _vendor = choose(instances, a.fallback_service, a.vendor_service)
            flags = dict((f[0], f[2]) for f in instances)[chosen]
            report(instances, chosen, flags)
            if require_disabled and not (flags & CONFIGFLAG_DISABLED):
                raise Bad("the read-back shows the fallback devnode still enabled, so the edit did "
                          "not reach the image")
            return chosen, flags

        def apply_to(path):
            h = rg.open_hive(path, write=True)
            instances = display_instances(h, rg)
            chosen, vendor = choose(instances, a.fallback_service, a.vendor_service)
            report(instances, chosen, dict((f[0], f[2]) for f in instances)[chosen])
            value = set_flag(h, rg, chosen, unset=a.unset)
            h.commit(str(path))
            print("applied: %s service=%s configflags=0x%x" % (chosen, a.fallback_service, value))
            print("kept:     %s service=%s" % (vendor, a.vendor_service))

        if a.hive:
            if a.apply:
                apply_to(a.hive)
            inspect(a.hive, require_disabled=(a.check and not a.unset))
            return 0

        # The attach cycle. The file name carries a dash, so it is loaded by path, the way every rig
        # tool loads the rig's dashed tools.
        spec = importlib.util.spec_from_file_location("golden_settings",
                                                      (RIG / "golden-settings.py").as_posix())
        settings = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(settings)
        settings.a_quiet_host = a_quiet_host
        settings.require_tools()
        a_quiet_host()
        settings.attach(a.overlay)
        try:
            settings.mount(rw=True)
            hive = settings.find(settings.MOUNT, settings.SYSTEM_HIVE)
            if hive is None:
                raise Bad("no %s on the volume: not a Windows overlay" % settings.SYSTEM_HIVE)
            apply_to(hive)
            settings.umount()
            # Read the verdict from a clean read-only attachment: a value checked through the
            # attachment the write went through can be a value the image does not hold once it is
            # opened again, which channel-image.sh learned the expensive way (2026-12-06).
            settings.mount(rw=False)
            inspect(settings.find(settings.MOUNT, settings.SYSTEM_HIVE),
                    require_disabled=(a.apply and not a.unset))
            settings.umount()
        finally:
            settings.umount()
            settings.detach()
    except Bad as error:
        print("console-claim-overlay: %s" % error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
