// Replay packets into the wedged CP's own ring, after the driver's init has loaded the ucode and
// consumed the ring to its write pointer. The CIK driver never sends ME_INITIALIZE, which the SI
// and evergreen programming guides require immediately after microcode load, and which the SI
// driver emits as the first ring packet (gfx_v6_0_cp_gfx_start; plan/0011/research/cp-microcode).
// The probe halts the CP, writes one variant's words at the ring's read pointer, publishes the
// write pointer, unhaults, and polls SCRATCH_REG0 for the ring-test write 0xDEADBEEF.
//
// Usage: ring-probe SYSFS_DEVICE_DIR
//
// Variants, in order:
//   ringa  the gfx ring test packet alone (PACKET3_SET_UCONFIG_REG writing SCRATCH_REG0)
//   ringb  the SI driver's ME_INITIALIZE block verbatim (header count 5, six data words), then test
//   ringc  the same block with a corrected header count of 6, then test
//
// Registers, as BAR5 offsets (gfx_7_2_d.h dword index times four): CP_RB0_BASE 0xC100,
// CP_RB0_CNTL 0xC104, CP_RB0_RPTR_ADDR 0xC10C, CP_RB0_WPTR 0xC114, CP_RB0_RPTR 0x8700,
// CP_ME_CNTL 0x86D8, CP_STAT 0x8680, CP_STALLED_STAT1/2/3 0x8674/0x8678/0x8670, CP_CPF_STATUS
// 0x821C, SCRATCH_REG0 0x30100. The ring lives in VRAM, whose aperture is BAR0, so the ring dword
// at gpu address g sits at BAR0 offset g (only true inside the visible window; the base-word check
// reports whether the readback looks like a type-3 packet header).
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

#define ME_HALT_ALL 0x1C000000u
#define RB_CNTL_WR_ENA 0x80000000u
#define SCRATCH_DEAD 0xDEADBEEFu

/* regs, as BAR5 offsets */
enum { RB_BASE = 0xC100, RB_CNTL = 0xC104, RB_RPTR_ADDR = 0xC10C, RB_WPTR = 0xC114,
       RB_RPTR = 0x8700, ME_CNTL = 0x86D8, CP_STAT = 0x8680, STALLED1 = 0x8674,
       STALLED2 = 0x8678, STALLED3 = 0x8670, CPF_STATUS = 0x821C, SCRATCH0 = 0x30100 };

/* packets */
enum { PKT_TEST_HDR = 0xC0017900u };            /* PACKET3(SET_UCONFIG_REG, 1) */
enum { PKT_TEST_OFF = 0x40 };                   /* mmSCRATCH_REG0 - 0xC000 */
static const uint32_t me_init_si[] = { 0xC0054400u, 0x1, 0x0, 0x7, 0x10000u, 0x0, 0x0 };
static const uint32_t me_init_c6[] = { 0xC0064400u, 0x1, 0x0, 0x7, 0x10000u, 0x0, 0x0 };

static volatile uint8_t *regs, *vram;
static uint32_t rd(uint32_t off) { uint32_t v = *(volatile uint32_t *)(regs + off); __sync_synchronize(); return v; }
static void wr(uint32_t off, uint32_t v) { *(volatile uint32_t *)(regs + off) = v; __sync_synchronize(); }
static uint32_t vrd(uint32_t off) { return *(volatile uint32_t *)(vram + off); }
static void vwr(uint32_t off, uint32_t v) { *(volatile uint32_t *)(vram + off) = v; __sync_synchronize(); }

static long now_us(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1000000L + ts.tv_nsec / 1000;
}

static void map_bar(const char *dir, int index, size_t min_size, volatile uint8_t **out, size_t *size)
{
    char path[512];
    snprintf(path, sizeof(path), "%s/resource%d", dir, index);
    int fd = open(path, O_RDWR | O_SYNC);
    if (fd < 0) { perror(path); exit(1); }
    struct stat st;
    if (fstat(fd, &st) != 0 || (size_t)st.st_size < min_size) {
        fprintf(stderr, "%s: size %ld < %lu\n", path, (long)st.st_size, (unsigned long)min_size);
        exit(1);
    }
    *size = (size_t)st.st_size;
    *out = mmap(NULL, *size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (*out == MAP_FAILED) { perror(path); exit(1); }
    close(fd);
}

/* one variant: name, packet words; returns when the poll window closes */
static void variant(const char *name, const uint32_t *pkts, int n)
{
    uint32_t rptr = rd(RB_RPTR);
    uint32_t pre_scratch = rd(SCRATCH0);

    wr(ME_CNTL, ME_HALT_ALL);
    usleep(50000);

    for (int i = 0; i < n; i++)
        vwr(rptr * 4 + (uint32_t)(i * 4), pkts[i]);

    long t0 = now_us();
    wr(RB_WPTR, rptr + (uint32_t)n);
    (void)rd(RB_WPTR);
    wr(ME_CNTL, 0);

    uint32_t scratch = pre_scratch;
    long elapsed = -1;
    for (long waited = 0; waited < 2000000L; waited += 1000) {
        usleep(1000);
        scratch = rd(SCRATCH0);
        if (scratch == SCRATCH_DEAD) { elapsed = now_us() - t0; break; }
    }
    printf("%s pre_scratch 0x%08x\n", name, pre_scratch);
    printf("%s rptr_pre 0x%08x\n", name, rptr);
    printf("%s scratch 0x%08x\n", name, scratch);
    printf("%s scratch_us %ld\n", name, elapsed);
    printf("%s rptr 0x%08x\n", name, rd(RB_RPTR));
    printf("%s wptr 0x%08x\n", name, rd(RB_WPTR));
    printf("%s cp_stat 0x%08x\n", name, rd(CP_STAT));
    printf("%s stalled1 0x%08x\n", name, rd(STALLED1));
    printf("%s stalled2 0x%08x\n", name, rd(STALLED2));
    printf("%s stalled3 0x%08x\n", name, rd(STALLED3));
    printf("%s cpf_status 0x%08x\n", name, rd(CPF_STATUS));
}

int main(int argc, char **argv)
{
    if (argc != 2) { fprintf(stderr, "usage: ring-probe SYSFS_DEVICE_DIR\n"); return 2; }
    size_t rsize = 0, vsize = 0;
    map_bar(argv[1], 5, 0x40000, &regs, &rsize);
    map_bar(argv[1], 0, 0x10000, &vram, &vsize);

    uint32_t base = rd(RB_BASE);
    uint32_t cntl = rd(RB_CNTL);
    uint32_t gpu = base << 8;
    uint32_t check = gpu < vsize ? vrd(gpu) : 0;
    printf("ringpre base_reg 0x%08x\n", base);
    printf("ringpre gpu_addr 0x%08x\n", gpu);
    printf("ringpre cntl 0x%08x\n", cntl);
    printf("ringpre base_word 0x%08x\n", check);
    printf("ringpre base_word_type3 %d\n", (check >> 30) == 3);
    printf("ringpre scratch 0x%08x\n", rd(SCRATCH0));
    printf("ringpre cp_stat 0x%08x\n", rd(CP_STAT));
    if (gpu >= vsize) {
        printf("ringpre vram_unmapped 1\n");
        return 0;
    }

    static const uint32_t test[] = { PKT_TEST_HDR, PKT_TEST_OFF, SCRATCH_DEAD };
    variant("ringa", test, 3);
    static uint32_t b[10], c[10];
    memcpy(b, me_init_si, sizeof(me_init_si));
    memcpy(b + 7, test, sizeof(test));
    variant("ringb", b, 10);
    memcpy(c, me_init_c6, sizeof(me_init_c6));
    memcpy(c + 7, test, sizeof(test));
    variant("ringc", c, 10);

    printf("ringpost scratch 0x%08x\n", rd(SCRATCH0));
    printf("ringpost cp_stat 0x%08x\n", rd(CP_STAT));
    return 0;
}
