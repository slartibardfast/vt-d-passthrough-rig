/* drive-3dmark06.c - run 3DMark06 from its own window and read the scores off it.
 *
 * The published key is for the Advanced Edition, whose window has to be used: boot 120 (2026-12-30) sat 25
 * minutes behind the "Tip Of The Day" box. This closes that box, answers No to Windows' offer to restart,
 * presses Run (control 1), and waits for the number beside "3DMark Score:".
 *
 * Windows offers the restart when it has finished installing devices, about 11 seconds in. On boot 122 that box took
 * the screen from a test that had started, and Direct3D reported a lost device. So Run waits for the offer, or
 * for SETTLE seconds. An error box is closed and Run pressed again, three times in all.
 *
 * Every window text it has not seen before goes to the log at once, flushed, so the host can read what the
 * guest is showing. No CRT: XP x64 has none of the current ones.
 *
 * Usage: drive-3dmark06.exe <log> <seconds> <command line of 3DMark06.exe>
 * Exit:  0 scores read, 3 the program ended first, 4 no score in time, 5 it could not be started,
 *        6 an error box every time
 */
#include <windows.h>

static HANDLE out;
static DWORD start, pid;
static HWND mainwin;
static HWND errbox;
static int score, offered;
#define SETTLE 60
static DWORD seen[512], nseen;

static void say(const char *kind, const char *a, const char *b)
{
    char line[1400]; DWORD n, t = (GetTickCount() - start) / 1000;
    static char p[600], q[600]; int i;
    lstrcpynA(p, a, 600); lstrcpynA(q, b, 600);
    for (i = 0; p[i]; i++) if (p[i] < ' ') p[i] = ' ';
    for (i = 0; q[i]; i++) if (q[i] < ' ') q[i] = ' ';
    n = wsprintfA(line, "t=%lu %s [%s]", t, kind, p);
    WriteFile(out, line, n, &n, 0);
    n = wsprintfA(line, " [%s]\r\n", q);
    WriteFile(out, line, n, &n, 0);
    FlushFileBuffers(out);
}

static int fresh(const char *a, const char *b)
{
    DWORD h = 5381, i;
    for (; *a; a++) h = h * 33 + (BYTE)*a;
    for (h = h * 33 + 1; *b; b++) h = h * 33 + (BYTE)*b;
    for (i = 0; i < nseen; i++) if (seen[i] == h) return 0;
    if (nseen < 512) seen[nseen++] = h;
    return 1;
}

static int has(const char *t, const char *w)
{
    int i, n = lstrlenA(w);
    for (; *t; t++) { for (i = 0; i < n && t[i] == w[i]; i++) ; if (i == n) return 1; }
    return 0;
}

struct pair { const char *label; RECT at; char value[64]; LONG best; };

static BOOL CALLBACK right_of(HWND h, LPARAM p)
{
    struct pair *w = (struct pair *)p; RECT r; char t[64] = "";
    GetWindowRect(h, &r);
    if (r.top == w->at.top && r.left > w->at.left && r.left < w->best) {
        GetWindowTextA(h, t, 64);
        if (t[0]) { lstrcpyA(w->value, t); w->best = r.left; }
    }
    return TRUE;
}

static BOOL CALLBACK child(HWND h, LPARAM p)
{
    char t[600] = "", title[200] = "";
    if (!IsWindowVisible(h)) return TRUE;
    GetWindowTextA(h, t, 600); GetWindowTextA((HWND)p, title, 200);
    if (t[0] && fresh(title, t)) say("text", title, t);
    if (!lstrcmpA(title, "System Settings Change") && !lstrcmpA(t, "&No")) {
        PostMessageA(h, BM_CLICK, 0, 0); offered = 1;
    }
    if (has(t, " failed")) errbox = (HWND)p;
    if (!lstrcmpA(t, "3DMark Score:")) {
        struct pair w; w.label = t; w.value[0] = 0; w.best = 0x7fffffff; GetWindowRect(h, &w.at);
        EnumChildWindows((HWND)p, right_of, (LPARAM)&w);
        if (w.value[0] >= '0' && w.value[0] <= '9') score = 1;
    }
    return TRUE;
}

static BOOL CALLBACK report(HWND h, LPARAM p)
{
    char t[64] = ""; struct pair w; int n = GetWindowTextA(h, t, 64);
    if (n < 7 || lstrcmpA(t + n - 6, "Score:")) return TRUE;
    w.label = t; w.value[0] = 0; w.best = 0x7fffffff; GetWindowRect(h, &w.at);
    EnumChildWindows((HWND)p, right_of, (LPARAM)&w);
    say("score", t, w.value);
    { char line[160]; DWORD k = wsprintfA(line, "%s %s\r\n", t, w.value); WriteFile(out, line, k, &k, 0); }
    return TRUE;
}

static BOOL CALLBACK top(HWND h, LPARAM p)
{
    char t[200] = ""; DWORD owner; (void)p;
    if (!IsWindowVisible(h)) return TRUE;
    GetWindowThreadProcessId(h, &owner); GetWindowTextA(h, t, 200);
    if (owner != pid && lstrcmpA(t, "System Settings Change")) return TRUE;
    if (fresh("window", t)) say("window", t, "");
    EnumChildWindows(h, child, (LPARAM)h);
    if (owner == pid && !lstrcmpA(t, "Tip Of The Day")) PostMessageA(GetDlgItem(h, 1), BM_CLICK, 0, 0);
    if (owner == pid && GetDlgItem(h, 38) && GetDlgItem(h, 1)) mainwin = h;
    return TRUE;
}

void EntryPoint(void)
{
    char *c = GetCommandLineA(), log[MAX_PATH]; int i = 0, quote = 0, ready = 0, tries = 0, rc = 4; DWORD limit = 0, code;
    STARTUPINFOA s; PROCESS_INFORMATION pi; char dir[MAX_PATH]; char *q;
    for (; *c && (quote || *c != ' '); c++) if (*c == '"') quote = !quote;
    while (*c == ' ') c++;
    while (*c && *c != ' ' && i < MAX_PATH - 1) log[i++] = *c++;
    log[i] = 0;
    while (*c == ' ') c++;
    while (*c >= '0' && *c <= '9') limit = limit * 10 + (*c++ - '0');
    while (*c == ' ') c++;
    out = CreateFileA(log, GENERIC_WRITE, FILE_SHARE_READ, 0, CREATE_ALWAYS, 0, 0);
    start = GetTickCount();
    lstrcpynA(dir, c, MAX_PATH);                       /* the folder of the program is its working folder */
    for (q = dir; *q && *q != ' '; q++) ;
    while (q > dir && *q != '\\') q--;
    *q = 0;
    for (i = 0; i < (int)sizeof s; i++) ((volatile char *)&s)[i] = 0;
    s.cb = sizeof s;
    if (!CreateProcessA(0, c, 0, 0, FALSE, 0, 0, dir[0] ? dir : 0, &s, &pi)) { say("start-failed", c, ""); ExitProcess(5); }
    SystemParametersInfoA(SPI_SETSCREENSAVEACTIVE, FALSE, 0, 0);   /* it started 10 minutes in, on boot 120 */
    pid = pi.dwProcessId; say("started", c, "");
    while ((GetTickCount() - start) / 1000 < limit) {
        Sleep(500);
        mainwin = 0; score = 0; errbox = 0; EnumWindows(top, 0);
        if (errbox && mainwin && !IsWindowEnabled(mainwin)) {
            HWND ok = GetDlgItem(errbox, 1);
            if (!ok) ok = GetDlgItem(errbox, 2);
            if (tries >= 3) { rc = 6; break; }
            say("error-box", "closing it", ok ? "" : "no OK button found");
            if (ok) PostMessageA(ok, BM_CLICK, 0, 0); else PostMessageA(errbox, WM_CLOSE, 0, 0);
            ready = 0; nseen = 0; Sleep(1500); continue;
        }
        if (ready == 0 && mainwin && IsWindowEnabled(mainwin)
            && (offered || (GetTickCount() - start) / 1000 >= SETTLE)) {
            if (offered) Sleep(3000);
            ready = 1; tries++; say("run", "pressing control 1", ""); PostMessageA(GetDlgItem(mainwin, 1), BM_CLICK, 0, 0);
        }
        if (score) {
            HWND h = 0;
            Sleep(1000);
            while ((h = FindWindowExA(0, h, 0, 0))) {
                DWORD o; GetWindowThreadProcessId(h, &o);
                if (o == pid && IsWindowVisible(h)) EnumChildWindows(h, report, (LPARAM)h);
            }
            rc = 0; break;
        }
        if (WaitForSingleObject(pi.hProcess, 0) == WAIT_OBJECT_0) {
            char n[32]; GetExitCodeProcess(pi.hProcess, &code); wsprintfA(n, "%lu", code); say("ended", n, ""); rc = 3; break;
        }
    }
    say("done", rc == 0 ? "scores read" : rc == 3 ? "the program ended first" : rc == 6 ? "an error box every time" : "no score in time", "");
    TerminateProcess(pi.hProcess, 0);
    ExitProcess(rc);
}
