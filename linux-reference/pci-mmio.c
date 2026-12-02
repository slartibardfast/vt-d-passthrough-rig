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
//
// The RAM is read the way gfx_v7_0 writes it: the address register, then the data register
// (mmCP_PFP_UCODE_ADDR 0x3054, mmCP_PFP_UCODE_DATA 0x3055, mmCP_ME_RAM_RADDR 0x3056, mmCP_ME_RAM_DATA
// 0x3058; cikd.h counts dwords, so each is four times that in the BAR).
// SPDX-License-Identifier: Unlicense
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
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
    } else {
        fprintf(stderr, "usage: pci-mmio RESOURCE r OFF | w OFF VAL | meram N | pfp N"
                        " | dump ADDR DATA NAME N | dumpro ADDR DATA NAME N\n");
        return 2;
    }
    return 0;
}
