/* gdi2d-bench.c: the rig's GDI 2D benchmark for the XP x64 guest.
 *
 * Why this exists. plan/0013#the-benchmark-harness needs a 2D figure the rig controls end to
 * end: 3DMark06 and FEAR cover the 3D path against the x32 peer's baselines, but neither says
 * what the driver's 2D path costs. This tool drives the desktop's own GDI surface the way the
 * desktop's own tools do - fills, blits and text through gdi32 - and writes one fixed-format
 * line the judge parses:
 *
 *   gdi2d score=<operations per second> ops=<total operations> ms=<elapsed milliseconds>
 *
 * It is unattended: no window, no dialog, no keypress. It is built like the desktop witness,
 * with -nostdlib and an explicit entry, because an earlier tool of this kind was linked against
 * the UCRT and XP x64's loader refused it before main - from inside the guest that loss is
 * indistinguishable from a benchmark that never ran. tests/test_benchmark_harness.py reads the
 * finished import table and refuses any build that names a CRT DLL.
 *
 * It calls kernel32, user32 and gdi32 only, and formats its own numbers.
 */
#include <windows.h>

#define RUN_SECONDS_TARGET 10000   /* total operations across the run */
#define WIDTH  1024
#define HEIGHT 768

static char outbuf[256];
static DWORD outused;

static void put(const char *s)
{
    while (*s && outused + 1 < sizeof outbuf)
        outbuf[outused++] = *s++;
}

static void put_num(unsigned long v)
{
    char tmp[12];
    int n = 0;
    if (!v)
        tmp[n++] = '0';
    while (v) {
        unsigned d = v % 10u;
        tmp[n++] = (char)('0' + d);
        v /= 10u;
    }
    while (n--)
        if (outused + 1 < sizeof outbuf)
            outbuf[outused++] = tmp[n];
}

static void flush_out(HANDLE h)
{
    DWORD wrote;
    WriteFile(h, outbuf, outused, &wrote, NULL);
}

static unsigned long long ticks_of(LARGE_INTEGER v)
{
    return (unsigned long long)v.QuadPart;
}

static int run(void)
{
    LARGE_INTEGER freq, t0, t1;
    HDC screen, mem;
    HBITMAP bmp, oldbmp;
    HBRUSH brush, oldbrush;
    unsigned long ops, i;
    unsigned long long dticks, ms, opspersec;

    screen = GetDC(NULL);
    if (!screen)
        return 2;
    mem = CreateCompatibleDC(screen);
    bmp = CreateCompatibleBitmap(screen, WIDTH, HEIGHT);
    oldbmp = SelectObject(mem, bmp);
    brush = CreateSolidBrush(RGB(0x20, 0x40, 0x80));
    oldbrush = SelectObject(mem, brush);
    if (!mem || !bmp || !oldbmp || !brush || !oldbrush)
        return 2;

    SetBkColor(mem, RGB(0, 0, 0));
    SetTextColor(mem, RGB(0xFF, 0xFF, 0xFF));
    TextOutA(mem, 8, 8, "gdi2d warmup", 12);

    QueryPerformanceFrequency(&freq);
    QueryPerformanceCounter(&t0);
    for (i = 0; i < RUN_SECONDS_TARGET / 4; ++i) {
        RECT r;
        r.left = 0; r.top = 0; r.right = WIDTH; r.bottom = HEIGHT;
        FillRect(mem, &r, brush);
        PatBlt(mem, 0, 0, WIDTH, HEIGHT, WHITENESS);
        BitBlt(screen, 0, 0, WIDTH, HEIGHT, mem, 0, 0, SRCCOPY);
        TextOutA(mem, 8, 8, "gdi2d 2d benchmark", 18);
    }
    QueryPerformanceCounter(&t1);
    ops = RUN_SECONDS_TARGET;
    dticks = ticks_of(t1) - ticks_of(t0);
    ms = dticks * 1000 / ticks_of(freq);
    opspersec = ms ? ops * 1000 / ms : 0;

    SelectObject(mem, oldbrush);
    SelectObject(mem, oldbmp);
    DeleteObject(brush);
    DeleteObject(bmp);
    DeleteDC(mem);
    ReleaseDC(NULL, screen);

    put("gdi2d score=");
    put_num(opspersec);
    put(" ops=");
    put_num(ops);
    put(" ms=");
    put_num(ms);
    put("\r\n");

    {
        HANDLE out = GetStdHandle(STD_OUTPUT_HANDLE);
        if (!out || out == INVALID_HANDLE_VALUE)
            return 2;
        flush_out(out);
    }
    return 0;
}

void EntryPoint(void);

void EntryPoint(void)
{
    ExitProcess(run());
}
