#include "latency.h"

#include <stdarg.h>
#include <stdio.h>

#include "xtime_l.h"
#include "xil_printf.h"
#include "xpseudo_asm.h"

#include "protocol.h"
#include "strategy_sw.h"
#include "pl_driver.h"
#include "pl_regs.h"

#define CAL_ITERS    1000u
#define BENCH_ITERS  10000u

typedef struct { uint64_t min, max, sum; uint32_t n; } stat_t;

static void stat_init(stat_t *s) { s->min = ~0ull; s->max = 0; s->sum = 0; s->n = 0; }

static void stat_add(stat_t *s, XTime t0, XTime t1)
{
    uint64_t d = t1 - t0;
    if (d < s->min) s->min = d;
    if (d > s->max) s->max = d;
    s->sum += d;
    s->n++;
}

/* Ticks to tenths of a ns, rounded; num/den lets the mean keep its fraction. */
static uint32_t tenth_ns(uint64_t ticks, uint32_t den)
{
    uint64_t d = (uint64_t)COUNTS_PER_SECOND * den;
    return (uint32_t)((ticks * 10000000000ull + d / 2) / d);
}

/* Benchmark report: printed on the UART and kept here so it can be sent to the host. */
static char     s_report[1024];
static uint32_t s_len;

static void report(const char *fmt, ...)
{
    va_list ap;
    uint32_t room = sizeof s_report - s_len;
    va_start(ap, fmt);
    int n = vsnprintf(s_report + s_len, room, fmt, ap);
    va_end(ap);
    if (n < 0) return;
    xil_printf("%s", s_report + s_len);
    s_len += ((uint32_t)n < room) ? (uint32_t)n : room - 1;
}

/* One parsable line: BENCH,<name>,<iterations>,<min ns>,<mean ns>,<max ns> */
static void stat_print(const char *name, const stat_t *s)
{
    uint32_t lo = tenth_ns(s->min, 1), me = tenth_ns(s->sum, s->n), hi = tenth_ns(s->max, 1);
    report("BENCH,%s,%lu,%lu.%lu,%lu.%lu,%lu.%lu\r\n", name, (unsigned long)s->n,
           (unsigned long)(lo / 10), (unsigned long)(lo % 10), (unsigned long)(me / 10),
           (unsigned long)(me % 10), (unsigned long)(hi / 10), (unsigned long)(hi % 10));
}

static void measure_timer(stat_t *s)
{
    XTime t0, t1;
    stat_init(s);
    for (uint32_t i = 0; i < CAL_ITERS; i++) {
        XTime_GetTime(&t0);
        XTime_GetTime(&t1);
        stat_add(s, t0, t1);
    }
}

void latency_calibrate(void)
{
    stat_t s;
    s_len = 0;
    xil_printf("Timer: %d ticks per second\r\n", (int)COUNTS_PER_SECOND);
    measure_timer(&s);
    stat_print("timer_overhead", &s);
}

/* Fixed config and a mix of quotes: BUY, SELL, balanced, wide spread, crossed, empty. */
static const hft_cfg_t s_cfg = { 77, 5, 10, 100, 100, 3, 1000, 1 };

static const quote_msg_t s_quotes[] = {
    { MSG_QUOTE, 0, 0, 10000, 900, 10002, 100, 0 },
    { MSG_QUOTE, 0, 0, 10000, 500, 10002, 500, 0 },
    { MSG_QUOTE, 0, 0, 10001, 100, 10003, 900, 0 },
    { MSG_QUOTE, 0, 0, 10000, 900, 10020, 100, 0 },
    { MSG_QUOTE, 0, 0, 10000, 800, 10001, 200, 0 },
    { MSG_QUOTE, 0, 0, 10005, 900, 10002, 100, 0 },
    { MSG_QUOTE, 0, 0, 10000, 200, 10004, 800, 0 },
    { MSG_QUOTE, 0, 0, 10000,   0, 10002,   0, 0 },
};
#define N_QUOTES (sizeof s_quotes / sizeof s_quotes[0])

/* Quote i of the mix, 100 us apart so the rate window keeps rolling over. */
static void next_quote(quote_msg_t *q, uint32_t i)
{
    *q = s_quotes[i % N_QUOTES];
    q->ts_us = i * 100u;
}

const char *latency_bench(uint32_t *len)
{
    stat_t s, st[3];
    XTime t0, t1;
    quote_msg_t q;
    hft_out_t out;

    s_len = 0;
    report("BENCH_BEGIN\r\n");
    report("BENCH_TICKS_PER_SECOND,%lu\r\n", (unsigned long)COUNTS_PER_SECOND);
#ifdef __OPTIMIZE__
    report("BENCH_BUILD,optimized\r\n");
#else
    report("BENCH_BUILD,debug\r\n");
#endif
    measure_timer(&s);
    stat_print("timer_overhead", &s);

#ifdef HFT_BASE
    stat_init(&s);
    for (uint32_t i = 0; i < BENCH_ITERS; i++) {
        XTime_GetTime(&t0);
        (void)RD(R_VER);
        XTime_GetTime(&t1);
        stat_add(&s, t0, t1);
    }
    stat_print("axi_read", &s);

    stat_init(&s);
    for (uint32_t i = 0; i < BENCH_ITERS; i++) {
        XTime_GetTime(&t0);
        WR(R_SCRATCH, i);
        XTime_GetTime(&t1);
        stat_add(&s, t0, t1);
    }
    stat_print("axi_write", &s);

    /* With a barrier, the time includes waiting for the write to finish. */
    stat_init(&s);
    for (uint32_t i = 0; i < BENCH_ITERS; i++) {
        XTime_GetTime(&t0);
        WR(R_SCRATCH, i);
        dsb();
        XTime_GetTime(&t1);
        stat_add(&s, t0, t1);
    }
    stat_print("axi_write_dsb", &s);

    pl_write_config(&s_cfg);
    pl_reset();
    stat_init(&st[0]); stat_init(&st[1]); stat_init(&st[2]);
    for (uint32_t i = 0; i < BENCH_ITERS; i++) {
        XTime t[4];
        next_quote(&q, i);
        pl_decide_stages(&q, &out, t);
        for (int k = 0; k < 3; k++) stat_add(&st[k], t[k], t[k + 1]);
    }
    stat_print("pl_quote_writes", &st[0]);
    stat_print("pl_start_poll", &st[1]);
    stat_print("pl_result_reads", &st[2]);

    pl_reset();
    stat_init(&s);
    for (uint32_t i = 0; i < BENCH_ITERS; i++) {
        next_quote(&q, i);
        XTime_GetTime(&t0);
        pl_decide(&q, &out);
        XTime_GetTime(&t1);
        stat_add(&s, t0, t1);
    }
    stat_print("pl_decide", &s);
#endif

    sw_reset();
    stat_init(&s);
    for (uint32_t i = 0; i < BENCH_ITERS; i++) {
        next_quote(&q, i);
        XTime_GetTime(&t0);
        sw_decide(&s_cfg, &q, &out);
        XTime_GetTime(&t1);
        stat_add(&s, t0, t1);
    }
    stat_print("sw_decide", &s);

    report("BENCH_END\r\n");
    *len = s_len;
    return s_report;
}
