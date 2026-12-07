/* A Linux stand-in for the handle calls bmp-write.h uses, so the witness's bitmap writer can be
 * compiled here and its bytes asked about by a decoder that shares no code with it.
 *
 * Why this file exists. The witness needs a desktop, so nothing on a headless host runs it, and the
 * part of it most likely to be quietly wrong is the byte layout of the two headers: a width written
 * two bytes late still produces a file of the right length that looks like a picture. So the writer
 * is included from the same header the witness includes, and run against a known pattern, and the
 * result is read back by PIL in tests/test_desktop_witness.py. The five calls below are the only
 * Windows dependency the writer has.
 *
 * LONG is int32_t, not long: the host is LP64, where long is eight bytes, and a BMP header whose
 * width field is eight bytes wide is exactly the kind of plausible-looking wrong this is here to
 * catch. The pack pragma in the header makes the intent; this makes it true on this machine too.
 */
#include <fcntl.h>
#include <stdint.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

typedef int HANDLE;
typedef uint16_t WORD;
typedef uint32_t DWORD;
typedef int32_t LONG;

#define INVALID_HANDLE_VALUE (-1)
#define GENERIC_WRITE 0x40000000u
#define FILE_ATTRIBUTE_NORMAL 0x80u
#define CREATE_ALWAYS 2u

static HANDLE CreateFileA(const char *path, DWORD access, DWORD share, void *sa,
                          DWORD disp, DWORD flags, void *tmpl)
{
    (void)access;
    (void)share;
    (void)sa;
    (void)disp;
    (void)flags;
    (void)tmpl;
    return open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
}

static int WriteFile(HANDLE f, const void *bytes, DWORD n, DWORD *wrote, void *ov)
{
    ssize_t put;
    (void)ov;
    put = write(f, bytes, n);
    if (wrote)
        *wrote = (DWORD)(put < 0 ? 0 : put);
    return put == (ssize_t)n;
}

static void CloseHandle(HANDLE f)
{
    close(f);
}

static void ZeroMemory(void *p, size_t n)
{
    memset(p, 0, n);
}

#include "bmp-write.h"

/* The grab is padded to four bytes and filled with a sentinel beyond the pixels, so a writer that
 * gets the row length wrong cannot hide it: the reader sees either a skew or 0xEE where a colour
 * should be. */
static int write_pattern(const char *path, int w, int h)
{
    int stride = (w * 3 + 3) & ~3;
    unsigned char *rgb = (unsigned char *)malloc((size_t)stride * h);
    int x, y, ok;
    for (y = 0; y < h; ++y) {
        memset(rgb + (size_t)y * stride, 0xEE, (size_t)stride);
        for (x = 0; x < w; ++x) {
            rgb[(size_t)y * stride + x * 3 + 0] = (unsigned char)(x * 10);      /* blue */
            rgb[(size_t)y * stride + x * 3 + 1] = (unsigned char)(y * 20);      /* green */
            rgb[(size_t)y * stride + x * 3 + 2] = 0x80;                          /* red */
        }
    }
    ok = write_bmp(path, w, h, rgb, stride);
    free(rgb);
    return ok;
}

int main(int argc, char **argv)
{
    const char *dir = argc > 1 ? argv[1] : ".";
    char path[512];
    int stride = (5 * 3 + 3) & ~3;
    unsigned char rgb[3 * 16];
    int refused;

    snprintf(path, sizeof path, "%s/odd.bmp", dir);
    printf("odd %s\n", write_pattern(path, 5, 3) ? "written" : "refused");
    snprintf(path, sizeof path, "%s/even.bmp", dir);
    printf("even %s\n", write_pattern(path, 4, 2) ? "written" : "refused");

    /* A grab padded another way must be refused rather than written skewed. */
    memset(rgb, 0, sizeof rgb);
    snprintf(path, sizeof path, "%s/should-not-exist.bmp", dir);
    refused = write_bmp(path, 1, 1, rgb, stride + 1);
    printf("bad-stride %s\n", refused ? "accepted" : "refused");
    return 0;
}
