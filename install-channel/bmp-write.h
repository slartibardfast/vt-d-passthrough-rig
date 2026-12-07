/* bmp-write.h: write a 24-bit BMP of a top-down RGB grab, in the bytes the format specifies.
 *
 * Why a header rather than a function inside desktop-witness.c: nothing on the host can run the
 * witness, because the witness needs a desktop, and the one part of it that can be wrong in a way
 * only a decoder notices is the byte layout of the two headers. So that layout is compiled and
 * decoded here on Linux by tests/test_desktop_witness.py, which provides the five handle calls the
 * writer uses in tests/bmp_harness.c. The check is of the real writer, not of a second statement of
 * its constants, which is what a test that rebuilt the header in Python would have been.
 *
 * The first version hand-counted offsets into a 54-byte array and put the width two bytes late, and
 * nothing would have said so until a boot's bitmap failed to decode. Here the offsets are the
 * compiler's, because the structs below are packed and their fields are named in the format's order,
 * and the asserts restate the format's own numbers so a layout edit that breaks the shape fails the
 * build rather than the reading.
 */
#ifndef BMP_WRITE_H
#define BMP_WRITE_H

#pragma pack(push, 1)
typedef struct
{
    WORD type;              /* 'B','M' as a little-endian word */
    DWORD file_size;
    WORD reserved1;
    WORD reserved2;
    DWORD data_offset;
} BmpFileHeader;            /* 14 bytes on disk */

typedef struct
{
    DWORD size;             /* sizeof(BmpInfoHeader) */
    LONG width;
    LONG height;            /* positive: the rows below are stored bottom-up */
    WORD planes;
    WORD bits;
    DWORD compression;      /* 0 is BI_RGB */
    DWORD image_bytes;
    LONG x_pels_per_meter;
    LONG y_pels_per_meter;
    DWORD colors_used;
    DWORD colors_important;
} BmpInfoHeader;            /* 40 bytes on disk */
#pragma pack(pop)

_Static_assert(sizeof(BmpFileHeader) == 14, "a BMP file header is 14 bytes on disk");
_Static_assert(sizeof(BmpInfoHeader) == 40, "a BMP info header is 40 bytes on disk");
/* The offsets below are the format's, written from the format rather than from this file, which is
 * what makes them a check. */
_Static_assert(__builtin_offsetof(BmpFileHeader, file_size) == 2, "file size follows the two-byte magic");
_Static_assert(__builtin_offsetof(BmpFileHeader, data_offset) == 10, "the data offset ends the file header");
_Static_assert(__builtin_offsetof(BmpInfoHeader, size) == 0, "the info header begins with its own size");
_Static_assert(__builtin_offsetof(BmpInfoHeader, width) == 4, "width is the info header's second field");
_Static_assert(__builtin_offsetof(BmpInfoHeader, height) == 8, "height follows width");
_Static_assert(__builtin_offsetof(BmpInfoHeader, planes) == 12, "planes is a word after the two LONGs");
_Static_assert(__builtin_offsetof(BmpInfoHeader, bits) == 14, "bit count follows planes");
_Static_assert(__builtin_offsetof(BmpInfoHeader, image_bytes) == 20, "image size is past the compression word");

/* `rgb` is top-down and padded to `stride`, the way CreateDIBSection hands it over with a negative
 * height. A grab padded any other way is refused rather than skewed: the rows would still be the
 * right number of bytes, which is exactly the kind of wrong that decodes into a plausible picture. */
static int write_bmp(const char *path, int w, int h, const unsigned char *rgb, int stride)
{
    HANDLE f = CreateFileA(path, GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    BmpFileHeader fh;
    BmpInfoHeader ih;
    DWORD row = ((DWORD)w * 3 + 3) & ~(DWORD)3;
    DWORD data = row * (DWORD)h;
    DWORD wrote;
    int y;
    if (f == INVALID_HANDLE_VALUE)
        return 0;
    if (row != (DWORD)stride)
        return 0;
    ZeroMemory(&fh, sizeof fh);
    ZeroMemory(&ih, sizeof ih);
    fh.type = (WORD)('B' | ('M' << 8));
    fh.file_size = 14 + 40 + data;
    fh.data_offset = 14 + 40;
    ih.size = sizeof ih;
    ih.width = w;
    ih.height = h;
    ih.planes = 1;
    ih.bits = 24;
    ih.image_bytes = data;
    if (!WriteFile(f, (const unsigned char *)&fh, sizeof fh, &wrote, NULL) ||
        !WriteFile(f, (const unsigned char *)&ih, sizeof ih, &wrote, NULL)) {
        CloseHandle(f);
        return 0;
    }
    /* The grab is top-down and the format is bottom-up, so the rows are reversed on the way out. */
    for (y = h - 1; y >= 0; --y)
        if (!WriteFile(f, rgb + (size_t)y * stride, row, &wrote, NULL)) {
            CloseHandle(f);
            return 0;
        }
    CloseHandle(f);
    return 1;
}

#endif /* BMP_WRITE_H */
