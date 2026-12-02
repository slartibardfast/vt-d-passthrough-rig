// Inject one verbatim Linux GFX7 SURFACE_SYNC packet into the wedged CP's ring, verify the
// GPU-visible ring placement before publishing the write pointer, and tightly poll the CP_COHER
// register set around the injection. The packet runs on the PFP (the control word leaves the
// ENGINE bit 31 clear, which AMD's guide defines as "Perform Surface Synchronization at
// CP.PFP"), and the PFP handler's register operations write CP_COHER_BASE (index 0x07e, the
// operation trigger) but not CP_COHER_CNTL or CP_COHER_STATUS, so BASE is the primary
// observable and CNTL silence is expected (plan/0011/research/cp-microcode/handler-report.md).
//
// Usage: ssync-probe SYSFS_DEVICE_DIR
//
// Registers, as BAR5 offsets (gfx_7_2_d.h dword index times four): CP_RB0_BASE 0xC100,
// CP_RB0_WPTR 0xC114, CP_RB0_RPTR 0x8700, CP_STAT 0x8680, CP_STALLED_STAT1/2/3
// 0x8674/0x8678/0x8670, CP_CPF_STATUS 0x821C, SCRATCH_REG0 0x30100; the CP_COHER set through
// BAR0-free BAR5 too: CP_COHER_BASE_HI 0x301E4, CP_COHER_CNTL 0x301F0, CP_COHER_SIZE 0x301F4,
// CP_COHER_BASE 0x301F8, CP_COHER_STATUS 0x301FC, CP_COHER_SIZE_HI 0x30230.
//
// The ME_CNTL register is never written by this probe: reads and the one ring write only.
// SPDX-License-Identifier: Unlicense
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

enum { RB_BASE = 0xC100, RB_WPTR = 0xC114, RB_RPTR = 0x8700, CP_STAT = 0x8680,
       STALLED1 = 0x8674, STALLED2 = 0x8678, STALLED3 = 0x8670, CPF_STATUS = 0x821C,
       SCRATCH0 = 0x30100,
       COHER_BASE_HI = 0x301E4, COHER_CNTL = 0x301F0, COHER_SIZE = 0x301F4,
       COHER_BASE = 0x301F8, COHER_STATUS = 0x301FC, COHER_SIZE_HI = 0x30230 };

/* PACKET3(SURFACE_SYNC=0x43, 3), the verbatim gfx_v7_0_emit_mem_sync packet */
static const uint32_t pkt[5] = { 0xC0034300u, 0x28C00000u, 0xFFFFFFFFu, 0x00000000u,
                                 0x0000000Au };

static volatile uint8_t *regs, *vram;
static uint32_t rd(uint32_t off) { uint32_t v = *(volatile uint32_t *)(regs + off); __sync_synchronize(); return v; }
static void wr(uint32_t off, uint32_t v) { *(volatile uint32_t *)(regs + off) = v; __sync_synchronize(); }
static uint32_t vrd(uint32_t off) { return *(volatile uint32_t *)(vram + off); }
static void vwr(uint32_t off, uint32_t v) { *(volatile uint32_t *)(vram + off) = v; __sync_synchronize(); }

static void map_bar(const char *dir, int index, size_t min_size, volatile uint8_t **out, size_t *size)
{
    char path[512];
    snprintf(path, sizeof(path), "%s/resource%d", dir, index);
    int fd = open(path, O_RDWR | O_SYNC);
    if (fd < 0) { perror(path); exit(1); }
    struct stat st;
    if (fstat(fd, &st) != 0 || (size_t)st.st_size < min_size) {
        fprintf(stderr, "%s: too small\n", path);
        exit(1);
    }
    *size = (size_t)st.st_size;
    *out = mmap(NULL, *size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (*out == MAP_FAILED) { perror(path); exit(1); }
    close(fd);
}

static long now_us(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1000000L + ts.tv_nsec / 1000;
}

static void coher(const char *tag)
{
    printf("ss %s base_hi 0x%08x\n", tag, rd(COHER_BASE_HI));
    printf("ss %s cntl 0x%08x\n", tag, rd(COHER_CNTL));
    printf("ss %s size 0x%08x\n", tag, rd(COHER_SIZE));
    printf("ss %s base 0x%08x\n", tag, rd(COHER_BASE));
    printf("ss %s status 0x%08x\n", tag, rd(COHER_STATUS));
    printf("ss %s size_hi 0x%08x\n", tag, rd(COHER_SIZE_HI));
}

int main(int argc, char **argv)
{
    if (argc != 2) { fprintf(stderr, "usage: ssync-probe SYSFS_DEVICE_DIR\n"); return 2; }
    size_t rsize = 0, vsize = 0;
    map_bar(argv[1], 5, 0x40000, &regs, &rsize);
    map_bar(argv[1], 0, 0x10000, &vram, &vsize);

    uint32_t base = rd(RB_BASE);
    uint32_t gpu = base << 8;
    uint32_t check = gpu < vsize ? vrd(gpu) : 0;
    printf("sspre base_reg 0x%08x gpu_addr 0x%08x base_word 0x%08x type3 %d\n",
           base, gpu, check, (int)((check >> 30) == 3));
    if (gpu >= vsize) { printf("sspre vram_unmapped 1\n"); return 0; }

    coher("pre");
    printf("sspre stat 0x%08x scratch 0x%08x\n", rd(CP_STAT), rd(SCRATCH0));

    uint32_t rptr = rd(RB_RPTR);
    printf("sspre rptr 0x%08x wptr 0x%08x\n", rptr, rd(RB_WPTR));

    for (int i = 0; i < 5; i++)
        vwr(gpu + (rptr + (uint32_t)i) * 4, pkt[i]);
    int placed = 1;
    for (int i = 0; i < 5; i++) {
        uint32_t back = vrd(gpu + (rptr + (uint32_t)i) * 4);
        printf("ssplace %d 0x%08x %d\n", i, back, back == pkt[i]);
        placed = placed && back == pkt[i];
    }
    printf("ssplace verified %d\n", placed);
    if (!placed) { printf("sspost aborted placement\n"); return 0; }

    long t0 = now_us();
    wr(RB_WPTR, rptr + 5);
    (void)rd(RB_WPTR);

    uint32_t seen_cntl = 0, seen_base = 0, seen_status_busy = 0, seen_status_nonzero = 0;
    long seen_at = -1;
    uint32_t last_status = rd(COHER_STATUS);
    for (long i = 0; i < 400000; i++) {
        uint32_t st = rd(COHER_STATUS);
        uint32_t b = rd(COHER_BASE);
        uint32_t c = rd(COHER_CNTL);
        if (st != last_status) { printf("sspoll %ld status 0x%08x\n", i, st); last_status = st; }
        if (c && !seen_cntl) { seen_cntl = c; seen_at = now_us() - t0; }
        if (b && !seen_base) { seen_base = b; seen_at = now_us() - t0; }
        if (st & 0xC0000000u) seen_status_busy = 1;
        if (st) seen_status_nonzero = 1;
        if (seen_cntl && seen_base && seen_status_busy)
            break;
    }
    printf("sspoll us %ld\n", now_us() - t0);
    printf("sspoll seen_cntl 0x%08x seen_base 0x%08x status_busy %d status_nonzero %d seen_at_us %ld\n",
           seen_cntl, seen_base, seen_status_busy, seen_status_nonzero, seen_at);

    coher("post");
    printf("sspost rptr 0x%08x wptr 0x%08x scratch 0x%08x\n",
           rd(RB_RPTR), rd(RB_WPTR), rd(SCRATCH0));
    printf("sspost stat 0x%08x s1 0x%08x s2 0x%08x s3 0x%08x cpf 0x%08x\n",
           rd(CP_STAT), rd(STALLED1), rd(STALLED2), rd(STALLED3), rd(CPF_STATUS));
    return 0;
}
