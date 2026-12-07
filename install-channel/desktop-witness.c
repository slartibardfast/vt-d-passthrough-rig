/* desktop-witness.c: what the session sees, written twice, once as pixels and once as facts.
 *
 * Why this exists. The campaign can photograph the card's scanout through the GLKVM and can read
 * the guest's registry, but it has no picture of the desktop as GDI composes it. That gap is the
 * whole difference between two readings that otherwise look identical: the vendor adapter owns the
 * panel while the console opened somewhere else, and nothing renders on the vendor adapter at all.
 * A black panel and an empty desktop are the same photograph. Only the session's own canvas tells
 * them apart.
 *
 * It writes two files, because a bitmap needs the claim it is read against:
 *   display-devices.txt  one line per display device from EnumDisplayDevices, with the flags that
 *                        answer "attached to the desktop" and "this is the primary", plus
 *                        GetDeviceCaps for the surface it actually drew on;
 *   desktop.bmp          a 24-bit BMP of the desktop DC, BitBlt'd: the console's own content.
 *
 * No CRT, on purpose. An earlier tool of this kind was built against the UCRT and XP's loader
 * refused it before main, which is indistinguishable from a session with nothing to show. So this
 * file calls only kernel32 and gdi32, formats its own numbers, and is linked with -nostdlib;
 * tests/test_desktop_witness.py reads the import table and refuses any build that names a CRT DLL,
 * because the mistake is invisible from the guest.
 */
#include <windows.h>

#ifndef CAPTUREBLT
#define CAPTUREBLT 0x40000000
#endif

#define OUT_BMP  "desktop.bmp"
#define OUT_TXT  "display-devices.txt"

/* The bitmap's byte layout lives beside this file, in a header, so the one part of the witness
 * that only a decoder can catch is compiled and decoded by the test suite on Linux. See the head of
 * that file for why the offsets are the compiler's rather than hand-counted.
 */
#include "bmp-write.h"

static char buf[4096];
static size_t used;

static void put(const char *s)
{
    while (*s && used + 1 < sizeof buf)
        buf[used++] = *s++;
}

static void put_num(unsigned long v, int hex)
{
    char tmp[16];
    int n = 0;
    if (hex)
        put("0x");
    if (!v)
        tmp[n++] = '0';
    while (v) {
        unsigned d = v % (hex ? 16u : 10u);
        tmp[n++] = (char)(d < 10 ? '0' + d : 'A' + d - 10);
        v /= (hex ? 16u : 10u);
    }
    while (n--)
        if (used + 1 < sizeof buf)
            buf[used++] = tmp[n];
}

static void flush(HANDLE h)
{
    DWORD wrote;
    WriteFile(h, buf, (DWORD)used, &wrote, NULL);
    used = 0;
}

static int run(void)
{
    HDC screen = GetDC(NULL), mem;
    BITMAPINFO bi;
    HBITMAP dib;
    void *bits = NULL;
    HANDLE txt;
    DISPLAY_DEVICEA dev, mon;
    DWORD i;
    int w, h, stride, ok = 0;

    txt = CreateFileA(OUT_TXT, GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    if (!screen) {
        if (txt != INVALID_HANDLE_VALUE) {
            put("no desktop DC gle=");
            put_num(GetLastError(), 1);
            put("\n");
            flush(txt);
            CloseHandle(txt);
        }
        return 2;
    }
    w = GetDeviceCaps(screen, HORZRES);
    h = GetDeviceCaps(screen, VERTRES);
    stride = ((w * 3 + 3) & ~3);
    mem = CreateCompatibleDC(screen);
    ZeroMemory(&bi, sizeof bi);
    bi.bmiHeader.biSize = sizeof bi.bmiHeader;
    bi.bmiHeader.biWidth = w;
    bi.bmiHeader.biHeight = -h;            /* top-down, so the rows match the DC's order */
    bi.bmiHeader.biPlanes = 1;
    bi.bmiHeader.biBitCount = 24;
    bi.bmiHeader.biCompression = BI_RGB;
    dib = CreateDIBSection(mem, &bi, DIB_RGB_COLORS, &bits, NULL, 0);

    if (txt != INVALID_HANDLE_VALUE) {
        put("desktop "); put_num((unsigned long)w, 0); put("x"); put_num((unsigned long)h, 0);
        put(" bits="); put_num((unsigned long)GetDeviceCaps(screen, BITSPIXEL), 0);
        put(" planes="); put_num((unsigned long)GetDeviceCaps(screen, PLANES), 0); put("\n");
        for (i = 0; ; ++i) {
            ZeroMemory(&dev, sizeof dev);
            dev.cb = sizeof dev;
            if (!EnumDisplayDevicesA(NULL, i, &dev, 0))
                break;
            put("device["); put_num(i, 0); put("] name="); put(dev.DeviceName);
            put(" devicestring="); put(dev.DeviceString);
            put(" flags="); put_num(dev.StateFlags, 1);
            if (dev.StateFlags & DISPLAY_DEVICE_ATTACHED_TO_DESKTOP) put(" attached-to-desktop");
            if (dev.StateFlags & DISPLAY_DEVICE_PRIMARY_DEVICE) put(" primary");
            if (dev.StateFlags & DISPLAY_DEVICE_MIRRORING_DRIVER) put(" mirroring");
            put("\n");
            ZeroMemory(&mon, sizeof mon);
            mon.cb = sizeof mon;
            if (EnumDisplayDevicesA(dev.DeviceName, 0, &mon, 0)) {
                put("  monitor name="); put(mon.DeviceName);
                put(" devicestring="); put(mon.DeviceString);
                put(" flags="); put_num(mon.StateFlags, 1); put("\n");
            }
        }
        flush(txt);
    }

    if (dib && bits && mem && SelectObject(mem, dib)) {
        if (BitBlt(mem, 0, 0, w, h, screen, 0, 0, SRCCOPY | CAPTUREBLT)) {
            ok = write_bmp(OUT_BMP, w, h, (const unsigned char *)bits, stride);
            if (txt != INVALID_HANDLE_VALUE) {
                put(ok ? "bitblt and bmp ok\n" : "bitblt ok, bmp write failed\n");
                flush(txt);
            }
        } else if (txt != INVALID_HANDLE_VALUE) {
            put("bitblt failed gle="); put_num(GetLastError(), 1); put("\n");
            flush(txt);
        }
    } else if (txt != INVALID_HANDLE_VALUE) {
        put("no dib: the session has no drawable surface gle=");
        put_num(GetLastError(), 1); put("\n");
        flush(txt);
    }
    if (txt != INVALID_HANDLE_VALUE)
        CloseHandle(txt);
    ReleaseDC(NULL, screen);
    return ok ? 0 : 1;
}

void EntryPoint(void);

void EntryPoint(void)
{
    ExitProcess(run());
}
