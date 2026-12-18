#ifndef PMU_H
#define PMU_H

#include <stdint.h>

/* Cortex-A9 performance counters: CPU cycles plus six events. */
enum { EV_INSTR, EV_BRANCH_MISS, EV_IMISS, EV_DMISS, EV_ISTALL, EV_DSTALL, N_EVENTS };
typedef struct { uint32_t cycles, ev[N_EVENTS]; } pmu_t;

static inline void pmu_isb(void) { __asm__ volatile("isb" ::: "memory"); }

/* CPU clock cycles, with a barrier so earlier work has finished. */
static inline uint32_t pmu_cycles(void)
{
    uint32_t v;
    pmu_isb();
    __asm__ volatile("mrc p15, 0, %0, c9, c13, 0" : "=r"(v));
    return v;
}

static inline void pmu_start(void)
{
    /* Enable, and reset the event and cycle counters. */
    __asm__ volatile("mcr p15, 0, %0, c9, c12, 0" :: "r"(7u) : "memory");
    pmu_isb();
}

static inline void pmu_stop(void)
{
    pmu_isb();
    __asm__ volatile("mcr p15, 0, %0, c9, c12, 0" :: "r"(0u) : "memory");
    pmu_isb();
}

static inline void pmu_select(uint32_t n)
{
    __asm__ volatile("mcr p15, 0, %0, c9, c12, 5" :: "r"(n));
    pmu_isb();
}

static inline void pmu_setup(void)
{
    /* Instructions, wrong branch guesses, instruction and data cache misses,
     * and cycles stalled on each cache (Cortex-A9 TRM event numbers). */
    static const uint32_t event[N_EVENTS] = { 0x68, 0x10, 0x01, 0x03, 0x60, 0x61 };
    for (uint32_t i = 0; i < N_EVENTS; i++) {
        pmu_select(i);
        __asm__ volatile("mcr p15, 0, %0, c9, c13, 1" :: "r"(event[i]));
    }
    __asm__ volatile("mcr p15, 0, %0, c9, c12, 1" :: "r"(0x8000003Fu));
    pmu_isb();
}

static inline void pmu_read(pmu_t *p)
{
    __asm__ volatile("mrc p15, 0, %0, c9, c13, 0" : "=r"(p->cycles));
    for (uint32_t i = 0; i < N_EVENTS; i++) {
        pmu_select(i);
        __asm__ volatile("mrc p15, 0, %0, c9, c13, 2" : "=r"(p->ev[i]));
    }
}

#endif
