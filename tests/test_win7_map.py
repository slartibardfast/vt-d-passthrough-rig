"""Byte pins for the Win7 Hawaii map (work/rea/win7-hawaii-map.md).

The pins hold the map's claims against the ingested Win7 x64 driver: the
selector's head and family gate, the guard fail shape at the PAGE_PPL sites,
the string anchors, and the 15-site xref census. Skipped, never faked, when
the image is not ingested; the hash binds the pins to the recorded file.
"""
import hashlib
import os
import struct
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

WIN7 = os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "work", "rea", "win7-x64-atikmdag.sys"))
WIN7_SHA256 = "119c85492edca82731e23a261de39a72783713b01b89d8fa2f47400eb03c7c57"


@pytest.fixture(scope="module")
def image():
    if not os.path.exists(WIN7):
        pytest.skip("win7 x64 image not ingested (work/rea); the pins never fake it")
    data = open(WIN7, "rb").read()
    assert hashlib.sha256(data).hexdigest() == WIN7_SHA256
    return data


def sections(data):
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    opt = pe + 24
    n = struct.unpack_from("<H", data, pe + 6)[0]
    optsz = struct.unpack_from("<H", data, pe + 20)[0]
    ib = struct.unpack_from("<Q", data, opt + 24)[0]
    out = []
    for i in range(n):
        o = opt + optsz + i * 40
        name = data[o:o + 8].rstrip(b"\0").decode()
        vsz, va, rsz, ro = struct.unpack_from("<IIII", data, o + 8)
        out.append((name, ib + va, vsz, ro, rsz))
    return out


def off_of(secs, va):
    for name, v, vsz, ro, rsz in secs:
        if v <= va < v + rsz:
            return ro + (va - v)
    pytest.fail("va %#x not in a section" % va)


def test_selector_head_is_the_smc_start_sequence(image):
    secs = sections(image)
    o = off_of(secs, 0xA6E0C)
    head = image[o:o + 22]
    assert head[:4] == b"\x40\x53\x48\x83"                      # push rbx; sub rsp
    assert head[6:9] == b"\x45\x33\xc9"                         # xor r9d, r9d
    assert head[9:10] == b"\xba"                                # mov edx,
    assert head[10:14] == b"\x80\x00\x00\x00"                   # edx = 0x80
    assert head[14:20] == b"\x41\xb8\x04\x00\x00\xc0"           # r8d = 0xC0000004


def test_selector_family_gate_and_the_0x20000_destination(image):
    secs = sections(image)
    o = off_of(secs, 0xA6E0C)
    body = image[o:o + 0x90]
    assert bytes.fromhex("837b081473") in body                  # cmp [rbx+8],0x14; jae
    assert bytes.fromhex("41b800000200") in body                # mov r8d, 0x20000


def test_string_anchors(image):
    secs = sections(image)
    for needle, va in ((b"No proper smc firmware", 0x202050),
                       (b"Invalid ASIC family", 0x2061C8),
                       (b"Unknown C.I. Device ID", 0x218E58)):
        off = image.find(needle)
        assert off != -1
        for name, v, vsz, ro, rsz in secs:
            if ro <= off < ro + rsz:
                assert v + (off - ro) == va, needle
                break


def test_fifteen_invalid_asic_family_sites_in_page_ppl(image):
    secs = sections(image)
    off = image.find(b"Invalid ASIC family")
    for name, v, vsz, ro, rsz in secs:
        if ro <= off < ro + rsz:
            sva = v + (off - ro)
            break
    modrms = {0x05, 0x0D, 0x15, 0x1D, 0x25, 0x2D, 0x35, 0x3D}
    sites = []
    for name, v, vsz, ro, rsz in secs:
        i, end = ro, ro + rsz - 7
        while i < end:
            if image[i] in (0x48, 0x4C) and image[i + 1] == 0x8D and image[i + 2] in modrms:
                disp = struct.unpack_from("<i", image, i + 3)[0]
                if v + (i - ro) + 7 + disp == sva:
                    sites.append((name, v + (i - ro)))
            i += 1
    assert len(sites) == 15
    assert all(name == "PAGE_PPL" for name, _va in sites)


def test_guard_fail_shape_returns_two_after_the_debug_flag_gate(image):
    secs = sections(image)
    o = off_of(secs, 0xB2AC6C - 0x30)
    window = image[o:o + 0x60]
    assert bytes.fromhex("b802000000") in window                # return 2
    assert bytes.fromhex("7401cc") in window                    # jne-skip int3
    assert bytes.fromhex("41b9") in window                      # mov r9d, <line>


def test_ci_device_id_single_site_function(image):
    secs = sections(image)
    o = off_of(secs, 0xB872E3 - 0x40)
    window = image[o:o + 0x60]
    assert bytes.fromhex("488d05") in window                    # the string lea


def test_reload_firmware_message_block(image):
    """SmuIceland_ReloadFirmware (0xa72e0): the task-program writer ends in the
    SMC-message start - args 0x250, 0x251, then 0x254 with 0x5fe (Request SMU
    Load uCode) - and calls the uploader 0xa6e0c at body offset 0x164."""
    secs = sections(image)
    o = off_of(secs, 0xA72E0)
    body = image[o:o + 518]
    assert body[:4] == b"\x48\x89\x5c\x24"                      # mov [rsp+8],rbx
    assert body[0x17D:0x182] == bytes.fromhex("ba50020000")     # mov edx, 0x250
    assert body[0x18D:0x192] == bytes.fromhex("ba51020000")     # mov edx, 0x251
    assert body[0x19D:0x1A2] == bytes.fromhex("ba54020000")     # mov edx, 0x254
    assert body[0x1A2:0x1A8] == bytes.fromhex("41b8fe050000")   # mov r8d, 0x5fe
    rel = struct.unpack_from("<i", body, 0x164 + 1)[0]
    assert 0xA72E0 + 0x164 + 5 + rel == 0xA6E0C                 # call the uploader


def test_upload_aperture_latch(image):
    """smuSramUpload (0xa6c90): the 0x80/0x81 auto-increment aperture with the
    0x92 upload-enable latch, set then cleared around the dword loop."""
    secs = sections(image)
    o = off_of(secs, 0xA6C90)
    body = image[o:o + 300]
    assert bytes.fromhex("ba80000000") in body                  # mov edx, 0x80
    assert bytes.fromhex("ba81000000") in body                  # mov edx, 0x81
    assert bytes.fromhex("ba92000000") in body                  # mov edx, 0x92


def test_iceland_image_head(image):
    """The image DAT_00d7f280 the uploader copies to SRAM 0x20000: a raw SRAM
    image, not a headered ucode - its first 16 bytes are pinned here."""
    secs = sections(image)
    o = off_of(secs, 0xD7F280)
    assert image[o:o + 16] == bytes.fromhex("010000000000000000000200a0390100")


def test_donor_blob_is_unreferenced_in_its_own_driver(image):
    """The donor's x64 slot has no lea reference in any section, no pointer
    slot, and nothing within +-0x40: it is data the accessor reads (the
    descriptor path), not an SMC image the driver uploads."""
    donor_head = bytes.fromhex("1c780300013863d6")     # the committed donor's head
    off = image.find(donor_head)
    assert off != -1
    secs = sections(image)
    sva = None
    for name, v, vsz, ro, rsz in secs:
        if ro <= off < ro + rsz:
            sva = v + (off - ro)
            break
    assert sva is not None
    modrms = {0x05, 0x0D, 0x15, 0x1D, 0x25, 0x2D, 0x35, 0x3D}
    refs = 0
    for name, v, vsz, ro, rsz in secs:
        i, end = ro, ro + rsz - 7
        while i < end:
            if image[i] in (0x48, 0x4C) and image[i + 1] == 0x8D and image[i + 2] in modrms:
                disp = struct.unpack_from("<i", image, i + 3)[0]
                t = v + (i - ro) + 7 + disp
                for _n, sv, svsz, sro, srsz in secs:
                    if sv <= t < sv + srsz:
                        fo = sro + (t - sv)
                        if off - 0x40 <= fo <= off + 0x40:
                            refs += 1
                        break
            i += 1
    assert refs == 0
    assert image.find(struct.pack("<Q", sva)) == -1    # no pointer slot


def test_no_hawaii_module_in_the_win7_driver(image):
    assert b"Hawaii" not in image
    assert b"hawaii" not in image


def test_device_table_record_layout(image):
    """The record is {u32 family; u32 did; u32 val; u32 flags; u64 cfg_ptr;
    u64 tile_ptr}. Win7 carries the full Hawaii family set: 67B0, 67B1, 67B9
    and 67BE, all family 0x78, val 0x28, sharing both config pointers."""
    secs = sections(image)
    o = off_of(secs, 0x3048F0)
    recs = [struct.unpack_from("<QQIIII", image, o + i * 32) for i in range(4)]
    for k, r in enumerate(recs):
        assert r[0] & 0xFFFFFFFF == 0x78 and (r[0] >> 32) in (0x67B0, 0x67B1, 0x67B9, 0x67BE)
        assert r[1] & 0xFFFFFFFF == 0 and r[1] >> 32 == 0x28
    assert recs[0][2] == recs[1][2] == recs[2][2] == recs[3][2]
    assert recs[0][3] == recs[1][3] == recs[2][3] == recs[3][3]


STAGE_E = os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "work", "rea", "stageE-ati2mtag.sys"))
STAGE_E_SHA256 = "8a77818ca9aeea19e6d5ece6bcde789211fcc6d54ee4966e265092bce7bd69a5"


@pytest.fixture(scope="module")
def stagee():
    if not os.path.exists(STAGE_E):
        pytest.skip("stageE image not ingested (work/rea); the pins never fake it")
    data = open(STAGE_E, "rb").read()
    assert hashlib.sha256(data).hexdigest() == STAGE_E_SHA256
    return data


def test_stagee_device_table_is_the_reduced_set(stagee):
    """stageE's table: 67B0 (val 0x28), 67B1 (val 0x3c), then 6900 (0x82), then
    the terminator 0xffff... - the reduced set the XP driver ships. Layout:
    +0 family, +4 did, +8 flags, +12 val, +16 cfg ptr, +24 tile ptr."""
    secs = sections(stagee)
    o = off_of(secs, 0x2035D0)
    recs = [struct.unpack_from("<QQIIII", stagee, o + i * 32) for i in range(4)]
    assert (recs[0][0] & 0xFFFFFFFF, recs[0][0] >> 32) == (0x78, 0x67B0)
    assert recs[0][1] & 0xFFFFFFFF == 0 and recs[0][1] >> 32 == 0x28
    assert (recs[1][0] & 0xFFFFFFFF, recs[1][0] >> 32) == (0x78, 0x67B1)
    assert recs[1][1] >> 32 == 0x3C
    assert recs[2][0] >> 32 == 0x6900
    assert recs[3][0] == 0xFFFFFFFFFFFFFFFF


def test_hawaii_did_switch_has_its_tables(image):
    """PhwCIslands_InitializePowerTune (hwmgr_cislands_powertune[0xe0], 0xb87220):
    the DID switch carries explicit Hawaii cases - 67B0 and 67B8 select the
    Hawaii XT tables, 67B1 the Pro tables - and only an unknown DID reaches the
    'Unknown C.I. Device ID' assert our driver prints. The 0x67B0 immediate is
    pinned in code at its scanning sites."""
    secs = sections(image)
    needle = struct.pack("<I", 0x67B0)
    modrms = {0x05, 0x0D, 0x15, 0x1D, 0x25, 0x2D, 0x35, 0x3D}
    sites = []
    for name, v, vsz, ro, rsz in secs:
        i, end = ro, ro + rsz - 4
        while i < end:
            if image[i:i + 4] == needle:
                va = v + (i - ro)
                if name.startswith("PAGE"):
                    sites.append(va)
            i += 1
    assert sites, "the 0x67B0 immediate must appear in Win7's PowerPlay code"
    assert 0xB872B9 in sites, "the C.I. device-id function's DID compare"


def _strings(data):
    out, i = [], 0
    while i < len(data):
        if 0x20 <= data[i] < 0x7F:
            j = i
            while j < len(data) and 0x20 <= data[j] < 0x7F:
                j += 1
            if j - i >= 6:
                out.append(data[i:j].decode("ascii", "replace"))
            i = j
        else:
            i += 1
    return out


def test_no_positive_powerplay_completion_line_in_either_driver(image, stagee):
    """The PowerPlay completion marker is not a printed line: every
    PowerPlay-containing string in both drivers is a name, a format
    assertion, or a failure line. call/0015's premise (a line printed only
    by a completing path) is refuted for this driver generation; the
    positive witness is state (SMC running with firmware, no asserts)."""
    for data, count in ((stagee, 55), (image, 74)):
        ss = [s for s in _strings(data) if "PowerPlay" in s]
        assert len(ss) == count
        for s in ss:
            assert "success" not in s.lower()
            assert "complet" not in s.lower()
        positives = [s for s in ss if "initializ" in s.lower()
                     and "not initialized" not in s.lower()
                     and "uninitializ" not in s.lower()]
        assert positives == [], positives


def test_powerplay_library_versions(image, stagee):
    assert b"[ATI LIB=PowerPlay, 2.254]" in stagee
    assert b"[ATI LIB=PowerPlay, 2.316]" in image


def test_evv_parse_and_its_strings(image):
    """PhwIceland_GetEVVVoltages (hwmgr_iceland_hwmgr.c[0x1aa], 0xb38e44):
    the EVV loop with the 'Iceland should always support EVV' gate and the
    'Error retrieving EVV voltage value!' failure. String VAs and the lea
    census pinned; our driver carries no EVV strings at all."""
    secs = sections(image)
    err = b"Error retrieving EVV voltage value!"
    gate = b"Iceland should always support EVV"
    assert image[off_of(secs, 0x203180):off_of(secs, 0x203180) + len(err)] == err
    assert image[off_of(secs, 0x207698):off_of(secs, 0x207698) + len(gate)] == gate
    o = off_of(secs, 0xB38E44)
    assert image[o:o + 24] == bytes.fromhex("48895c241048896c241856574154415641574883ec30488b")
    stagee = os.path.join(os.path.dirname(__file__), "..", "work", "rea", "stageE-ati2mtag.sys")
    assert b"EVV voltage" not in open(stagee, "rb").read()


def _pt_defaults(svi_load_line_en, tdc_release, dte_base, gradient, arr1, arr2):
    """The driver's ci_pt_defaults layout: six u8s, two pad, u32, u32 gradient,
    then two u16[15] arrays (76 bytes per entry)."""
    return (bytes([svi_load_line_en, 0x0F, 0xFD, 0x19, 5, tdc_release, 0, 0])
            + struct.pack("<II", 0, gradient)
            + struct.pack("<15H", *arr1) + struct.pack("<15H", *arr2))


def test_powertune_tables_match_the_radeon_oracle(image):
    """The three powertune tables are the radeon ci_pt_defaults structs:
    DAT_003374c0 = defaults_hawaii_xt, DAT_00337510 = defaults_hawaii_pro
    (gradient 0x65062 vs 0xB0000, all else shared), DAT_00337560 =
    defaults_bonaire_xt (dte_ambient_temp_base 45). Values from the Linux
    radeon source are the independent oracle."""
    secs = sections(image)
    hawaii1 = [0x2E, 0, 0, 0x88, 0, 0, 0x72, 0x60, 0x51, 0xA7, 0x79, 0x6B, 0x90, 0xBD, 0x79]
    hawaii2 = [0x217, 0x217, 0x217, 0x242, 0x242, 0x242, 0x269, 0x269, 0x269,
               0x2A1, 0x2A1, 0x2A1, 0x2C9, 0x2C9, 0x2C9]
    bonaire1 = [0x79, 0x253, 0x25D, 0xAE, 0x72, 0x80, 0x83, 0x86, 0x6F, 0xC8, 0xC9, 0xC9, 0x2F, 0x4D, 0x61]
    bonaire2 = [0x17C, 0x172, 0x180, 0x1BC, 0x1B3, 0x1BD, 0x206, 0x200, 0x203,
                0x25D, 0x25A, 0x255, 0x2C3, 0x2C5, 0x2B4]
    xt = _pt_defaults(1, 0x14, 0x14, 0xB0000, hawaii1, hawaii2)
    pro = _pt_defaults(1, 0x14, 0x14, 0x65062, hawaii1, hawaii2)
    bon = _pt_defaults(1, 0x2D, 0x2D, 0xB0000, bonaire1, bonaire2)
    o = off_of(secs, 0x3374C0)
    assert image[o:o + len(xt)] == xt
    assert image[o + len(xt):o + len(xt) + 4] == b"\0\0\0\0"      # entry alignment
    o = off_of(secs, 0x337510)
    assert image[o:o + len(pro)] == pro
    o = off_of(secs, 0x337560)
    assert image[o:o + len(bon)] == bon
    sat1 = [0x8C, 0x247, 0x249, 0xA6, 0x80, 0x81, 0x8B, 0x89, 0x86, 0xC9, 0xCA, 0xC9, 0x4D, 0x4D, 0x4D]
    sat2 = [0x187, 0x187, 0x187, 0x1C7, 0x1C7, 0x1C7, 0x210, 0x210, 0x210,
            0x266, 0x266, 0x266, 0x2C9, 0x2C9, 0x2C9]
    sat = _pt_defaults(1, 0x37, 0x37, 0x70000, sat1, sat2)
    o = off_of(secs, 0x3375b0)
    assert image[o:o + len(sat)] == sat          # defaults_saturn_xt
    # the chain ends here: the next block is 16-byte register-script records,
    # not another ci_pt_defaults header - and no static sclk array exists
    # (DPM states are built at runtime from the VBIOS table into the SMC TOC).
    assert image[o + 76 + 4:o + 76 + 8] == bytes.fromhex("10000000")


def test_leakage_patch_sites(image, stagee):
    """The [6696] assert is PhwCIslands_PatchWithVddcLeakage: ati2mtag's call
    site (file 0xff8f6) carries the four argument strings; Win7's counterpart
    function 0xb31780 walks the leakage table and asserts the same two laws at
    cislands_hwmgr.c[0x1c3d] and [0x1c43] (our generation sits at 6696). The
    delta is the table's population (the EVV path), not the patch function."""
    win = stagee[0xFF896:0xFF900]                                  # the [6696] call block
    assert bytes.fromhex("41b9281a0000") in win                    # r9d = 6696
    for s in (b"PhwCIslands_PatchWithVddcLeakage", b"Voltage value looks like a Leakage ID"):
        assert s in stagee                                         # the assert's own text
    wsecs = sections(image)
    o = off_of(wsecs, 0xB31780)
    assert image[o:o + 23] == bytes.fromhex("48895c240848896c24104889742418574883ec30488b59")
    body = image[o:o + 0x200]
    assert bytes.fromhex("41b93d1c0000") in body                   # r9d = 0x1c3d
    assert bytes.fromhex("41b9431c0000") in body                   # r9d = 0x1c43


def test_smuiceland_initialize_installs_the_method_set(image):
    """SmuIceland_Initialize (hwmgr_iceland_smumgr.c[0x332], 0xa6f94): after
    the CAC/TOC setup it installs the smumgr's four method pointers at
    smuMgr+0x28/0x30/0x38/0x40 - the last wrapper (0xa72e0) is
    SmuIceland_ReloadFirmware. The record's 'hwmgr+0x390..0x430' phrasing
    named the hwmgr sub-manager blocks instead (torn down by PHM_UnInitialize
    0xb20e9c)."""
    secs = sections(image)
    o = off_of(secs, 0xA6F94) + 0x226
    block = image[o:o + 44]
    assert block == bytes.fromhex(
        "488d055f06000048894328488d052006000048894330"
        "488d0545fdffff48894338488d05fe00000048894340")
    # the four lea targets resolve to the installed functions
    def lea_target(at):
        disp = struct.unpack_from("<i", image, at + 3)[0]
        return at + 7 + disp
    base = off_of(secs, 0xA6F94)
    va0 = 0xA6F94
    import struct as _s
    targets = [0xA7820, 0xA77EC, 0xA6F1C, 0xA72E0]
    for k, tgt in enumerate(targets):
        lea_off = 0x226 + k * 11
        assert va0 + lea_off + 7 + _s.unpack_from("<i", image, base + lea_off + 3)[0] == tgt


def test_phm_initialize_consumes_the_match_record(image):
    """PHM_Initialize (hwmgr_hardwaremanager.c[0x239], 0xb1ecb4) takes the
    record our matcher (0x89218) left at adapter+0x1c0: it derefs
    [rcx+0x1c0], memsets the hwmgr at adapter+8, stores the hwmgr back into
    record+0x40, and copies the InitInfo into record[0..2]. Pinned by bytes."""
    secs = sections(image)
    o = off_of(secs, 0xB1ECB4)
    assert image[o:o + 16] == bytes.fromhex("48895c24085556574154415541564157")
    body = image[o:o + 0x120]
    assert body[0x8B:0x92] == bytes.fromhex("488bb9c0010000")   # mov rdi,[rcx+0x1c0]
    assert body[0xC2:0xC6] == bytes.fromhex("48895f40")         # mov [rdi+0x40],rbx


def test_pp_initialize_internal_call_order(image):
    """PP_Initialize_internal (support/powerplay.c[0x7f], 0xb0e07c) is the
    top-level PP init: it builds the InitInfo at body+0x106 (0xb1acf0), runs
    the smumgr init at body+0x15c (0xa5a18), then PHM_Initialize at body+0x1b8
    (0xb1ecb4) with the same InitInfo - the chain that carries the family."""
    secs = sections(image)
    o = off_of(secs, 0xB0E07C)
    body = image[o:o + 0x320]
    assert body[:9] == bytes.fromhex("488bc4488958084889")
    for k, tgt in ((0x106, 0xB1ACF0), (0x15C, 0xA5A18), (0x1B8, 0xB1ECB4)):
        rel = struct.unpack_from("<i", image, o + k + 1)[0]
        assert 0xB0E07C + k + 5 + rel == tgt, hex(k)


def test_peci_setup_initinfo_builds_the_family_from_the_asic_queries(image):
    """PECI_SetupInitInfo (support/peci.c[0x2e7], 0xb1acf0) builds the InitInfo
    from three ASIC queries: selector 0x27 = ASIC Family ID -> InitInfo[0],
    selector 1 = ASIC ID -> InitInfo[4], selector 4 = ASIC Revision ->
    InitInfo[8]. The queries' immediates and their output offsets are pinned.
    Understanding, not transposition: what the XP x64 form of this query is
    belongs to the divergence design (AGENTS.md guiding principle)."""
    secs = sections(image)
    o = off_of(secs, 0xB1ACF0)
    body = image[o:o + 0x180]
    assert body[:12] == bytes.fromhex("48895c240848897424105748")   # prologue
    assert body[0x10E:0x113] == bytes.fromhex("ba27000000")         # mov edx, 0x27
    assert body[0x10F:0x113] == bytes.fromhex("27000000")
    assert body[0x160:0x165] == bytes.fromhex("ba01000000")         # mov edx, 1
    # the +4 / +8 output offsets follow the first two queries
    assert bytes.fromhex("4c8d4704") in body                        # lea r8,[rdi+4]


def test_pp_tables_initialize_chain(stagee):
    """The XP driver's PowerPlay table walk: PP_Tables_Initialize
    (hwmgr_processpptables.c[0x70a], 0xe823c) obtains the table and runs the
    parser chain at fixed body offsets - the parser that reads the state and
    clock arrays is in this chain. Pinned so the VBIOs decode follows the
    driver's own offsets, not a guessed header layout."""
    secs = sections(stagee)
    o = off_of(secs, 0xE823C)
    body = stagee[o:o + 0x120]
    assert body[:7] == bytes.fromhex("48535556574883")
    chain = {0x59: 0xE5D78, 0xA8: 0xE5EF0, 0xB8: 0xE5B28, 0xC8: 0xE6358,
             0xD8: 0xE6678, 0xE8: 0xE7DD8, 0xF8: 0xE6DFC, 0x108: 0xE71A0}
    for k, tgt in chain.items():
        rel = struct.unpack_from("<i", stagee, o + k + 1)[0]
        assert 0xE823C + k + 5 + rel == tgt, hex(k)


def test_pp_table_parsers_read_these_offsets(stagee):
    """The parsers of PP_Tables_Initialize read the PowerPlay table at fixed
    offsets: 0xe6358 the platform-caps bytes (+0x19..+0x1e) and the +0x2a
    sub-table; 0xe6dfc the powertune/thermal fields (+0x42,+0x46,+0x4a,+0x4e
    pointer table,+0x50,+0x54,+0x56) into hwmgr+0x238..+0x256; 0xe6678 the
    version dispatch; 0xe7dd8 the entry-count offsets (+0x13,+0x2c). The call
    chain is pinned by the PP_Tables_Initialize test."""
    secs = sections(stagee)
    body = stagee[off_of(secs, 0xE6DFC):off_of(secs, 0xE6DFC) + 0x60]
    assert body[:8] == bytes.fromhex("48535556574883ec")
    # the gate: cmp word [rdx+0x13], 0x58 - the table's +0x13 field
    assert bytes.fromhex("66837a1358") in body
    # the powertune field reads and their hwmgr stores, byte-exact
    for pair in ("8b4242", "89813802", "8b4246", "89813c02", "0fb74254", "6689814c02"):
        assert bytes.fromhex(pair) in body, pair


def test_state_array_walker_and_the_rom_tables(stagee):
    """The PPLIB state walker is 0xe5ef0 (its asserts: '0 < pPowerPlayTable->
    ucStateEntrySize', 'Invalid PowerPlay Table'). For rev>=6 tables it reads
    u16+9 = state-array offset (count at that offset), u16+0xb and +0xd = the
    clock and nonclock array offsets, and checks statesEnd/clocksEnd/
    nonClocksEnd against usStructureSize. Pinned in the driver and applied to
    the ROM: 2 states (indices {0} and {1,2}), 3 clock entries."""
    secs = sections(stagee)
    body = stagee[off_of(secs, 0xE5EF0):off_of(secs, 0xE5EF0) + 0x20]
    assert body[:8] == bytes.fromhex("4853555657415441")     # push rbx,rbp,rsi,rdi,r12
    rom_path = os.path.join(os.path.dirname(__file__), "..", "290x-vbios.rom")
    if not os.path.exists(rom_path):
        pytest.skip("VBIOS not present")
    rom = open(rom_path, "rb").read()
    t = 0xA582
    u16 = lambda o: struct.unpack_from("<H", rom, t + o)[0]
    assert u16(9) == 0x58 and u16(0xB) == 0x60 and u16(0xD) == 0x7D
    assert rom[t + 0x58] == 2                              # two states
    assert rom[t + 0x60] == 3                              # three clock entries


def test_clock_value_table_carries_the_cards_figures():
    """Rev>=6 PowerPlay tables index into a separate clock-value table; the
    PPLIB walker 0xe5ef0 treats the clock array as count-prefixed index lists,
    and the values table at 0xECF6 (484 bytes, rev 1) carries the card's own
    figures: 125000 (10 kHz = the 1250 MHz memory clock) and the sclk ladder
    300..2800 MHz. Which value keys each index is the next decompile line."""
    rom_path = os.path.join(os.path.dirname(__file__), "..", "290x-vbios.rom")
    if not os.path.exists(rom_path):
        pytest.skip("VBIOS not present")
    rom = open(rom_path, "rb").read()
    o = 0xECF6
    assert struct.unpack_from("<H", rom, o)[0] == 484
    assert rom[o + 2] == 1
    assert struct.unpack_from("<I", rom, o + 0x28)[0] == 125000        # 1250 MHz in 10 kHz
    ladder = [struct.unpack_from("<H", rom, o + 0x38 + i * 2)[0]
              for i in range(16)]
    assert ladder[:8] == [300, 400, 500, 600, 700, 800, 900, 1000]
    assert ladder[8] == 1240


def test_master_list_confirms_the_pp_tables():
    """The ATOM master data table (0x9F16, rev 1.1) names every table the
    decode uses, by the enum's index: FirmwareInfo (4) at 0xA044 rev 2.2 with
    the boot clocks 30000/15000 in 10 kHz (300/150 MHz); PowerPlayInfo (15) at
    0xA582 rev 6.1, size 648; ASIC_ProfilingInfo (31) at 0xB2C4 rev 3.1, size
    148; VoltageObjectInfo (32) at 0xB358 rev 3.1. The identities match the
    plan/0004 A.6 measurements and the boot clocks are the card's own."""
    rom_path = os.path.join(os.path.dirname(__file__), "..", "290x-vbios.rom")
    if not os.path.exists(rom_path):
        pytest.skip("VBIOS not present")
    rom = open(rom_path, "rb").read()
    md = 0x9F16
    assert struct.unpack_from("<HBB", rom, md) == (74, 1, 1)
    def entry(i):
        return struct.unpack_from("<H", rom, md + 4 + i * 2)[0]
    fw, pp, prof, volt = entry(4), entry(15), entry(31), entry(32)
    assert fw == 0xA044 and struct.unpack_from("<HBB", rom, fw) == (108, 2, 2)
    assert struct.unpack_from("<I", rom, fw + 8)[0] == 30000     # boot sclk 300 MHz
    assert struct.unpack_from("<I", rom, fw + 0xC)[0] == 15000   # boot mclk 150 MHz
    assert pp == 0xA582 and struct.unpack_from("<HBB", rom, pp) == (648, 6, 1)
    assert prof == 0xB2C4 and struct.unpack_from("<HBB", rom, prof) == (148, 3, 1)
    assert volt == 0xB358 and struct.unpack_from("<HBB", rom, volt) == (166, 3, 1)


def test_smc_image_descriptor_and_the_empty_source(stagee):
    """Our accept path hands the uploader the descriptor at 0x34BF10: count 1,
    load address 0x20000, size 0x1FDEC, source pointer 0x32C120 - and that
    source is an EMPTY buffer in the file (zeros). 0x1FDEC is exactly the size
    of Linux hawaii_smc.bin's payload, so the driver's descriptor is sized for
    Hawaii's own ucode while the buffer is runtime-filled. The SMC script
    (0x70..0x73 pairs) follows the descriptor."""
    secs = sections(stagee)
    o = off_of(secs, 0x34BF10)
    d = stagee[o:o + 0x60]
    assert struct.unpack_from("<I", d, 0)[0] == 1
    assert struct.unpack_from("<I", d, 8)[0] == 0x20000
    assert struct.unpack_from("<I", d, 0xC)[0] == 0x1FDEC
    assert struct.unpack_from("<I", d, 0x10)[0] == 0x32C120
    so = off_of(secs, 0x32C120)
    assert stagee[so:so + 21] == bytes(21)                 # the source is empty at its head
    assert stagee[so + 21:so + 27] == bytes.fromhex("0b1003000001")  # a short nonzero run only
    assert struct.unpack_from("<I", d, 0x50)[0] == 0x70   # the SMC script follows
    hsb = os.path.join(os.path.dirname(__file__), "..", "work", "linux-reference", "hawaii_smc.bin")
    if os.path.exists(hsb):
        import struct as _s
        h = open(hsb, "rb").read()
        size, offset, _start = _s.unpack_from("<III", h, 20)
        assert size == 0x1FDEC and len(h) - offset == 0x1FDEC
