// Read and write dwords of a PCI device's memory BAR through its sysfs resource file, and dump the
// graphics command processor's instruction RAM. The initramfs has no other way to touch a memory
// BAR: sysfs reads a port BAR only, and the reference guest carries no driver tool (plan/0011).
//
// Usage: pci-mmio SYSFS_RESOURCE r OFFSET            print one dword
//        pci-mmio SYSFS_RESOURCE w OFFSET VALUE      write one dword
//        pci-mmio SYSFS_RESOURCE meram N             print N dwords of the ME's RAM as "meram I VALUE"
//        pci-mmio SYSFS_RESOURCE pfp N               the same for the PFP's RAM
//        pci-mmio SYSFS_RESOURCE dump ADDR DATA NAME N   per-index reads of any indexed pair
//        pci-mmio SYSFS_RESOURCE dumpro ADDR DATA NAME N one index write, then bare reads
//        pci-mmio SYSFS_RESOURCE sem NAME VRAMDIR    one snapshot of the semaphore family
//        pci-mmio SYSFS_RESOURCE waitsem MS VRAMDIR  print each value change until SIGTERM
//
// The sem family (plan/0011/research/cp-microcode/handler-report.md addendum four): the CP
// semaphore CP_SEMA (mm 0x8710, BAR5 0x21C40), the ring control pair, the CP scratch window and
// the VRAM words at the ring base, the address class a CP semaphore names. Reads only.
//
// The RAM is read the way gfx_v7_0 writes it: the address register, then the data register
// (mmCP_PFP_UCODE_ADDR 0x3054, mmCP_PFP_UCODE_DATA 0x3055, mmCP_ME_RAM_RADDR 0x3056, mmCP_ME_RAM_DATA
// 0x3058; cikd.h counts dwords, so each is four times that in the BAR).
// SPDX-License-Identifier: Unlicense
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define BAR_SIZE 0x40000

static uint32_t rd(const volatile uint8_t *bar, uint32_t off)
{
    uint32_t v = *(const volatile uint32_t *)(bar + off);
    __sync_synchronize();
    return v;
}

static void wr(volatile uint8_t *bar, uint32_t off, uint32_t v)
{
    *(volatile uint32_t *)(bar + off) = v;
    __sync_synchronize();
}

enum { PFP_ADDR = 0xC150, PFP_DATA = 0xC154, ME_ADDR = 0xC158, ME_DATA = 0xC160,
       CE_ADDR = 0xC168, CE_DATA = 0xC16C };

static int dump(volatile uint8_t *bar, uint32_t addr_reg, uint32_t data_reg, const char *name, long n)
{
    long i;

    for (i = 0; i < n; i++) {
        wr(bar, addr_reg, (uint32_t)i);
        printf("%s %ld 0x%08x\n", name, i, rd(bar, data_reg));
    }
    return 0;
}

/* Write the index once, then read the data register n times with no further writes: the
 * wedged boot measured the index auto-incrementing on every data read, so a reads-only
 * pass exercises that path alone (plan/0011#read-the-cp-s-instruction-ram). */
static int dumpro(volatile uint8_t *bar, uint32_t addr_reg, uint32_t data_reg, const char *name, long n)
{
    long i;

    wr(bar, addr_reg, 0);
    for (i = 0; i < n; i++) {
        printf("%s %ld 0x%08x\n", name, i, rd(bar, data_reg));
    }
    return 0;
}

/* The semaphore family, read at three moments. Each line names its header provenance
 * class: si = defined in the public SI header (gca/gfx_7_2_d.h, dword index times four
 * for BAR5); legacy = defined only in the pre-SI gca/gfx_6_0_d.h block, presence on SI
 * unconfirmed; uncorroborated = named by neither (kept per the review, never polled in
 * the tight loop). The three semaphore MECHANISMS stay distinct in the record: these
 * CP registers, the driver's PACKET3_MEM_SEMAPHORE on dynamic GPU addresses (plus
 * PFP_SYNC_ME for GFX waits), and the firmware's wait-pair condition are separate
 * hypotheses, not one semaphore (operator review, 2026-12-03;
 * plan/0011/research/cp-microcode/handler-report.md addendum four). */
#define SEM_SEMA      0x21C40u /* uncorroborated: mmCP_SEMA absent from the SI headers */
#define SEM_WAIT_TM   0x301BCu /* si: mmCP_SEM_WAIT_TIMER 0xc06f, zeroed at resume */
#define SEM_INCOMP    0x301C8u /* si: mmCP_SEM_INCOMPLETE_TIMER_CNTL 0xc072, zeroed at
                                  resume EXCEPT Hawaii (gfx_v7_0.c:2537) */
#define SEM_WAIT_LO   0x85D4u  /* legacy: mmCP_WAIT_SEM_ADDR_LO 0x2175 */
#define SEM_WAIT_HI   0x85D8u  /* legacy: mmCP_WAIT_SEM_ADDR_HI 0x2176 */
#define SEM_SIG_LO    0x85C0u  /* legacy: mmCP_SIG_SEM_ADDR_LO 0x2170 */
#define SEM_SIG_HI    0x85C4u  /* legacy: mmCP_SIG_SEM_ADDR_HI 0x2171 */
#define SEM_WTM_TO    0x85D0u  /* legacy: mmCP_WAIT_REG_MEM_TIMEOUT 0x2174 */
#define SEM_CNTL      0xC104u  /* the ring's control register: where the driver writes it (the
                                  host-amdgpu evidence reads CP_RB0_CNTL 0xC104 = 0x90A healthy;
                                  0x8704, used in earlier snapshots, is CP_RB_WPTR_DELAY, whose
                                  driver value is 0, so those zeros measured the wrong window) */
#define SEM_WPDLY     0x8704u  /* CP_RB_WPTR_DELAY: driver writes 0; kept as a landing probe */
#define SEM_RPTR      0x8700u  /* si: mmCP_RB0_RPTR 0x21c0 */
#define SEM_WPTR      0xC114u  /* si: mmCP_RB0_WP */

/* The gap registers and their neighbours, through the validated transform
 * BAR = 0x30000 + 4*index, index = mm - 0xc000 (addendum six): the CP-internal boot state the
 * engines' parking waits are armed by, and the named registers the ME's region-609 semaphore
 * cycle writes. BAR visibility of CP-internal state is unestablished: zeros stay ambiguous
 * (unimplemented, unprogrammed, or internal-only), and that caveat prints with the values. */
#define GAP_3E4       0x30F90u /* engine idx 0x3e4: ME boot, header gap */
#define GAP_3E5       0x30F94u /* idx 0x3e5: ME boot, gap */
#define GAP_3E6       0x30F98u /* idx 0x3e6: ME boot, gap, just before the parking pair */
#define GAP_3EA       0x30FA8u /* idx 0x3ea: PFP boot, gap */
#define GAP_3EB       0x30FACu /* idx 0x3eb: PFP boot, gap, just before the parking pair */
#define GAP_3F7       0x30FDCu /* idx 0x3f7: ME handler writes, gap */
#define NP_WSEM_LO    0x301D4u /* idx 0x075: CP_WAIT_SEM_ADDR_LO (gfx_7_2_d.h: mm 0xc075) */
#define NP_WSEM_HI    0x301D8u /* idx 0x076: CP_WAIT_SEM_ADDR_HI */
#define NP_EOP_A_LO   0x30000u /* idx 0x000: CP_EOP_DONE_ADDR_LO */
#define NP_EOP_A_HI   0x30004u /* idx 0x001: CP_EOP_DONE_ADDR_HI */
#define NP_EOP_D_LO   0x30008u /* idx 0x002: CP_EOP_DONE_DATA_LO */
#define NP_EOP_D_HI   0x3000Cu /* idx 0x003: CP_EOP_DONE_DATA_HI */
#define NP_RPTR_WB_LO  0xC10Cu /* CP_RB0_RPTR_ADDR: where the CP writes back RPTR, if enabled
                                  (host evidence: healthy card 0x00001040 / hi 0x000000FF) */
#define NP_RPTR_WB_HI  0xC110u

static volatile uint8_t *vbar;
static size_t vlast;

static long now_us(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1000000L + ts.tv_nsec / 1000;
}

static void vmap(const char *dir)
{
    char path[512];
    struct stat st;
    snprintf(path, sizeof(path), "%s/resource0", dir);
    int fd = open(path, O_RDWR | O_SYNC);
    if (fd < 0) { vbar = NULL; vlast = 0; return; }
    if (fstat(fd, &st) != 0 || st.st_size <= 0) { close(fd); vbar = NULL; vlast = 0; return; }
    vlast = (size_t)st.st_size;
    vbar = mmap(NULL, vlast, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (vbar == MAP_FAILED) { vbar = NULL; vlast = 0; }
    close(fd);
}

static uint32_t vrd(uint32_t off)
{
    uint32_t v = *(const volatile uint32_t *)(vbar + off);
    __sync_synchronize();
    return v;
}

static void sem_snapshot(volatile uint8_t *bar, const char *name, int vram_ok)
{
    static const struct { const char *nm; uint32_t off; } regs[] = {
        { "cpsema_uncor", SEM_SEMA },
        { "sem_wait_timer_si", SEM_WAIT_TM },
        { "sem_incomp_si", SEM_INCOMP },
        { "wait_sem_lo_legacy", SEM_WAIT_LO },
        { "wait_sem_hi_legacy", SEM_WAIT_HI },
        { "sig_sem_lo_legacy", SEM_SIG_LO },
        { "sig_sem_hi_legacy", SEM_SIG_HI },
        { "wait_reg_mem_to_legacy", SEM_WTM_TO },
        { "gap_3e4", GAP_3E4 }, { "gap_3e5", GAP_3E5 }, { "gap_3e6", GAP_3E6 },
        { "gap_3ea", GAP_3EA }, { "gap_3eb", GAP_3EB }, { "gap_3f7", GAP_3F7 },
        { "np_waitsem_lo", NP_WSEM_LO }, { "np_waitsem_hi", NP_WSEM_HI },
        { "np_eop_addr_lo", NP_EOP_A_LO }, { "np_eop_addr_hi", NP_EOP_A_HI },
        { "np_eop_data_lo", NP_EOP_D_LO }, { "np_eop_data_hi", NP_EOP_D_HI },
        { "rb_cntl", SEM_CNTL },
        { "rb_wptr_delay", SEM_WPDLY },
        { "rb_rptr", SEM_RPTR },
        { "rb_wptr", SEM_WPTR },
        { "scratch0", 0x30100 }, { "scratch1", 0x30104 }, { "scratch2", 0x30108 },
        { "cpf_status", 0x821C },
        { "np_rptr_wb_lo", NP_RPTR_WB_LO }, { "np_rptr_wb_hi", NP_RPTR_WB_HI },
    };
    uint32_t base_reg = rd(bar, 0xC100);   /* mmCP_RB0_BASE: dword unit in the low 28 */
    uint32_t gpu = base_reg << 8;

    for (unsigned i = 0; i < sizeof(regs) / sizeof(regs[0]); i++)
        printf("%s %s 0x%08x\n", name, regs[i].nm, rd(bar, regs[i].off));
    printf("%s gap_caveat bar_visibility_of_cp_internal_state_unestablished\n", name);
    if (vram_ok && vbar && gpu + 0x10 < vlast)
        for (uint32_t i = 0; i < 4; i++)
            printf("%s vram_%08x 0x%08x\n", name, gpu + i * 4, vrd(gpu + i * 4));
    /* The RPTR writeback location: a nonzero word here while rb_rptr names a moved
     * pointer is direct proof that a CP-originated write reaches VRAM. Attribution
     * caveat printed: only RB0_CNTL's RB_RPTR_WR_ENA bit (0x20000000) makes a zero
     * meaningful; the bit's field on CIK is recorded unverified in this campaign. */
    if (vram_ok && vbar) {
        uint32_t wb_lo = rd(bar, NP_RPTR_WB_LO), wb_hi = rd(bar, NP_RPTR_WB_HI);
        /* enable bit read corrected the same day it was deployed: CP_RB0_CNTL's
         * RB_RPTR_WR_ENA is bit 31 (0x80000000) per gfx_7_2_sh_mask.h:1057; an earlier
         * revision printed bit 29 and must not be read as an enable verdict */
        printf("%s rptr_wb_ena %d\n", name, rd(bar, SEM_CNTL) & 0x80000000u ? 1 : 0);
        printf("%s rptr_wb_lo 0x%08x\n", name, wb_lo);
        printf("%s rptr_wb_hi 0x%08x\n", name, wb_hi);
        if (wb_lo < vlast - 0x10)
            printf("%s vram_wb_%08x 0x%08x\n", name, wb_lo, vrd(wb_lo));
        else
            printf("%s vram_wb_unmapped 1\n", name);
    }
    fflush(stdout);
}

static volatile sig_atomic_t stop_seen;
static void onterm(int sig) { (void)sig; stop_seen = 1; }

/* The change-catch loop reads only the ring pair, the scratch window and the two SI timer
 * registers, never the uncorroborated 0x21C40 (no read-side effects established, operator
 * review), and never VRAM (a polling loop through the GART aperture is a different
 * transaction class than a snapshot read). */
static int sem_wait(volatile uint8_t *bar, long ms)
{
    static const struct { uint32_t off; const char *nm; } watch[] = {
        { SEM_WAIT_TM, "sem_wait_timer_si" }, { SEM_INCOMP, "sem_incomp_si" },
        { SEM_CNTL, "rb_cntl" }, { SEM_WPDLY, "rb_wptr_delay" },
        { SEM_RPTR, "rb_rptr" }, { SEM_WPTR, "rb_wptr" },
        { 0x30100, "scratch0" }, { 0x30104, "scratch1" }, { 0x30108, "scratch2" },
        { GAP_3E4, "gap_3e4" }, { GAP_3E5, "gap_3e5" }, { GAP_3E6, "gap_3e6" },
        { GAP_3EA, "gap_3ea" }, { GAP_3EB, "gap_3eb" }, { GAP_3F7, "gap_3f7" },
        { NP_WSEM_LO, "np_waitsem_lo" }, { NP_WSEM_HI, "np_waitsem_hi" },
        { NP_EOP_A_LO, "np_eop_addr_lo" }, { NP_EOP_A_HI, "np_eop_addr_hi" },
        { NP_EOP_D_LO, "np_eop_data_lo" }, { NP_EOP_D_HI, "np_eop_data_hi" },
        { NP_RPTR_WB_LO, "np_rptr_wb_lo" }, { NP_RPTR_WB_HI, "np_rptr_wb_hi" },
        { 0x821C, "cpf_status" }, /* bit 9 (0x200): OUTSTANDING_READ_TAGS. A flip across
                                     the WPTR doorbell means CP reads are issued and lost;
                                     a persistent clear favours the fetcher holding the
                                     door without issuing (addendum seven) */
    };
    uint32_t cur[sizeof(watch) / sizeof(watch[0])];
    struct timespec ts = { 0, 100000 }; /* 100 us between rounds */
    long t0, t_wb = 0;
    int wb_live = vbar != NULL;
    uint32_t wb_addr = 0, wb_cur = 0;

    signal(SIGTERM, onterm);
    signal(SIGINT, onterm);
    for (unsigned i = 0; i < sizeof(watch) / sizeof(watch[0]); i++)
        cur[i] = rd(bar, watch[i].off);
    /* launch E lesson: the address pair reads zero when the catch starts (before the
     * driver's resume), so it must be re-read every round, not captured once */
    wb_addr = rd(bar, NP_RPTR_WB_LO);
    if (wb_live && wb_addr < vlast - 0x10)
        wb_cur = vrd(wb_addr);
    t0 = now_us();
    while (!stop_seen && (now_us() - t0) < ms * 1000L) {
        uint32_t addr_now = rd(bar, NP_RPTR_WB_LO);
        if (addr_now != wb_addr) {
            wb_addr = addr_now;
            printf("semchg %ld vram_wb_addr 0x%08x\n", now_us() - t0, wb_addr);
            fflush(stdout);
            if (wb_addr < vlast - 0x10)
                wb_cur = vrd(wb_addr);
        }
        for (unsigned i = 0; i < sizeof(watch) / sizeof(watch[0]); i++) {
            uint32_t v = rd(bar, watch[i].off);
            if (v != cur[i]) {
                printf("semchg %ld %s 0x%08x\n", now_us() - t0, watch[i].nm, v);
                fflush(stdout);
                cur[i] = v;
            }
        }
        /* addendum eight's discriminator: timestamp the writeback word's flip against the
         * enable-window lines already emitted by the same loop */
        if (wb_live && wb_addr < vlast - 0x10 && (now_us() - t_wb) >= 1000) {
            uint32_t v = vrd(wb_addr);
            if (v != wb_cur) {
                printf("semchg %ld vram_wb_%08x 0x%08x\n", now_us() - t0, wb_addr, v);
                fflush(stdout);
                wb_cur = v;
            }
            t_wb = now_us();
        }
        nanosleep(&ts, NULL);
    }
    return 0;
}

/* The PCI config-space command register, watched across the driver load. The bus-master bit
 * (0x0004 word, bit 2) gates every CP-initiated memory transaction while leaving CPU MMIO
 * untouched, the one property that fits the campaign's split (placement and MMIO work, CP
 * memory traffic silent). The 8 s config dump cannot answer this: the driver's failure path
 * (amdgpu_device.c:5196) clears the bit at ~4 s, before any snapshot. Reads only. */
static int cfg_watch(const char *resfile, long ms)
{
    char path[512];
    struct timespec ts = { 0, 1000000 }; /* 1 ms */
    long t0;
    uint16_t cur;

    snprintf(path, sizeof(path), "%s", resfile);
    char *slash = strrchr(path, '/');
    if (slash) strcpy(slash + 1, "config");
    int fd = open(path, O_RDONLY);
    if (fd < 0) { perror(path); return 1; }
    unsigned char b[2] = { 0xff, 0xff };
    if (pread(fd, b, 2, 4) != 2) { perror("pread config 4"); close(fd); return 1; }
    cur = b[0] | (b[1] << 8);
    printf("cmdchg 0 cmd 0x%04x\n", cur);
    fflush(stdout);
    signal(SIGTERM, onterm);
    signal(SIGINT, onterm);
    t0 = now_us();
    while (!stop_seen && (now_us() - t0) < ms * 1000L) {
        if (pread(fd, b, 2, 4) == 2) {
            uint16_t v = b[0] | (b[1] << 8);
            if (v != cur) {
                printf("cmdchg %ld cmd 0x%04x\n", now_us() - t0, v);
                fflush(stdout);
                cur = v;
            }
        }
        nanosleep(&ts, NULL);
    }
    close(fd);
    return 0;
}

int main(int argc, char **argv)
{
    volatile uint8_t *bar;
    int fd;

    if (argc < 3) {
        return 2;
    }
    fd = open(argv[1], O_RDWR | O_SYNC);
    if (fd < 0) {
        perror("open");
        return 1;
    }
    bar = mmap(NULL, BAR_SIZE, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (bar == MAP_FAILED) {
        perror("mmap");
        return 1;
    }
    if (!strcmp(argv[2], "r") && argc == 4) {
        printf("0x%08x\n", rd(bar, (uint32_t)strtoul(argv[3], NULL, 0)));
    } else if (!strcmp(argv[2], "w") && argc == 5) {
        wr(bar, (uint32_t)strtoul(argv[3], NULL, 0), (uint32_t)strtoul(argv[4], NULL, 0));
    } else if (!strcmp(argv[2], "meram") && argc == 4) {
        dump(bar, ME_ADDR, ME_DATA, "meram", strtol(argv[3], NULL, 0));
    } else if (!strcmp(argv[2], "pfp") && argc == 4) {
        dump(bar, PFP_ADDR, PFP_DATA, "pfp", strtol(argv[3], NULL, 0));
    } else if (!strcmp(argv[2], "dump") && argc == 7) {
        dump(bar, (uint32_t)strtoul(argv[3], NULL, 0), (uint32_t)strtoul(argv[4], NULL, 0),
             argv[5], strtol(argv[6], NULL, 0));
    } else if (!strcmp(argv[2], "dumpro") && argc == 7) {
        dumpro(bar, (uint32_t)strtoul(argv[3], NULL, 0), (uint32_t)strtoul(argv[4], NULL, 0),
               argv[5], strtol(argv[6], NULL, 0));
    } else if (!strcmp(argv[2], "sem") && argc == 5) {
        if (strcmp(argv[4], "-")) vmap(argv[4]);
        sem_snapshot(bar, argv[3], vbar != NULL);
    } else if (!strcmp(argv[2], "waitsem") && argc == 5) {
        if (strcmp(argv[4], "-")) vmap(argv[4]);
        sem_wait(bar, strtol(argv[3], NULL, 0));
    } else if (!strcmp(argv[2], "cfgwatch") && argc == 4) {
        return cfg_watch(argv[1], strtol(argv[3], NULL, 0));
    } else {
        fprintf(stderr, "usage: pci-mmio RESOURCE r OFF | w OFF VAL | meram N | pfp N"
                        " | dump ADDR DATA NAME N | dumpro ADDR DATA NAME N"
                        " | sem NAME VRAMDIR | waitsem MS VRAMDIR | cfgwatch MS\n");
        return 2;
    }
    return 0;
}
