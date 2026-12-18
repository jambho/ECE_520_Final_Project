#include "profile.h"

#include <stdarg.h>
#include <stdio.h>

#include "xil_cache.h"

#include "pmu.h"
#include "strategy_sw.h"

#define MAX_SAVED  12500u
#define CAL_ITERS  1000u
#define N_STAGES   4
#define COLD_ITERS 300u

/* Live: during trading. Warm: the same quotes replayed in a row. Sorted: replayed grouped
 * by action, so branches are easy to guess. Cold: replayed with the caches emptied. */
enum { LIVE, WARM, SORTED, COLD, N_KINDS };

/* Totals, split by action (none, buy, sell). */
typedef struct { uint32_t n, cycles, ev[N_EVENTS]; } count_t;
typedef struct { uint32_t n, cycles[N_STAGES]; } stage_t;

static count_t s_count[N_KINDS][3];
static stage_t s_stage[3];
static quote_msg_t s_saved[MAX_SAVED];
static uint32_t s_n_saved, s_n_seen;

void profile_reset(void)
{
    for (int a = 0; a < 3; a++) {
        for (int k = 0; k < N_KINDS; k++) s_count[k][a] = (count_t){ 0 };
        s_stage[a] = (stage_t){ 0 };
    }
    s_n_saved = 0;
    s_n_seen = 0;
    pmu_setup();
}

static void count_add(count_t *t, const pmu_t *p)
{
    t->n++;
    t->cycles += p->cycles;
    for (int i = 0; i < N_EVENTS; i++) t->ev[i] += p->ev[i];
}

static void stage_add(stage_t *t, const uint32_t *stamp)
{
    t->n++;
    for (int i = 0; i < N_STAGES; i++) t->cycles[i] += stamp[i + 1] - stamp[i];
}

static void count_call(int kind, const hft_cfg_t *c, const quote_msg_t *q, hft_out_t *o)
{
    pmu_t p;
    pmu_start();
    sw_decide(c, q, o);
    pmu_stop();
    pmu_read(&p);
    count_add(&s_count[kind][o->action], &p);
}

static void stage_call(const hft_cfg_t *c, const quote_msg_t *q, hft_out_t *o)
{
    uint32_t stamp[N_STAGES + 1];
    pmu_start();
    sw_decide_stages(c, q, o, stamp);
    pmu_stop();
    stage_add(&s_stage[o->action], stamp);
}

/* Even quotes use the counters on the unchanged function; odd quotes time its stages. */
void profile_decide(const hft_cfg_t *c, const quote_msg_t *q, hft_out_t *o)
{
    if ((s_n_seen++ & 1u) == 0) count_call(LIVE, c, q, o);
    else                        stage_call(c, q, o);
    if (s_n_saved < MAX_SAVED) s_saved[s_n_saved++] = *q;
}

static char     s_text[1400];
static uint32_t s_len;

static void put(const char *fmt, ...)
{
    va_list ap;
    uint32_t room = sizeof s_text - s_len;
    va_start(ap, fmt);
    int n = vsnprintf(s_text + s_len, room, fmt, ap);
    va_end(ap);
    if (n > 0) s_len += ((uint32_t)n < room) ? (uint32_t)n : room - 1;
}

static void put_count(const char *name, const count_t *t)
{
    put("COUNT,%s,%lu,%lu", name, (unsigned long)t->n, (unsigned long)t->cycles);
    for (int i = 0; i < N_EVENTS; i++) put(",%lu", (unsigned long)t->ev[i]);
    put("\r\n");
}

static void put_stage(const char *name, const stage_t *t)
{
    put("STAGE,%s,%lu", name, (unsigned long)t->n);
    for (int i = 0; i < N_STAGES; i++) put(",%lu", (unsigned long)t->cycles[i]);
    put("\r\n");
}

static void replay(int kind, const hft_cfg_t *c, uint32_t n, int only_action)
{
    hft_out_t o;
    quote_msg_t q;
    for (uint32_t i = 0; i < n; i++) {
        q = s_saved[i];
        if (only_action >= 0) {
            /* The action depends only on the quote and config, so this picks the group. */
            int32_t imb = (int32_t)q.bid_sz - (int32_t)q.ask_sz;
            int32_t tot = (int32_t)(q.bid_sz + q.ask_sz);
            int act = ACT_NONE;
            if (q.ask_px > q.bid_px && tot > 0 && q.ask_px - q.bid_px <= c->max_spread) {
                if (imb * 256 > (int32_t)c->thresh * tot)       act = ACT_BUY;
                else if (-imb * 256 > (int32_t)c->thresh * tot) act = ACT_SELL;
            }
            if (act != only_action) continue;
        }
        if (kind == COLD) {
            Xil_DCacheFlush();
            Xil_ICacheInvalidate();
        }
        count_call(kind, c, &q, &o);
    }
}

const char *profile_report(const hft_cfg_t *c, uint32_t *len)
{
    static const char *const kind[N_KINDS] = { "live", "warm", "sorted", "cold" };
    static const char *const act[3] = { "none", "buy", "sell" };
    count_t cal = { 0 };
    stage_t scal = { 0 };
    pmu_t p;
    char name[16];

    for (int k = WARM; k < N_KINDS; k++)
        for (int a = 0; a < 3; a++) s_count[k][a] = (count_t){ 0 };

    sw_reset();
    replay(WARM, c, s_n_saved, -1);
    sw_reset();
    for (int a = 0; a < 3; a++) replay(SORTED, c, s_n_saved, a);
    sw_reset();
    replay(COLD, c, s_n_saved < COLD_ITERS ? s_n_saved : COLD_ITERS, -1);
    sw_reset();

    /* Cost of measuring: nothing between start and stop, and back-to-back stamps.
     * No call and no loop inside the measured part, so no extra branches are counted. */
    for (uint32_t i = 0; i < CAL_ITERS; i++) {
        uint32_t t[N_STAGES + 1];
        pmu_start();
        pmu_stop();
        pmu_read(&p);
        count_add(&cal, &p);
        pmu_start();
        t[0] = pmu_cycles();
        t[1] = pmu_cycles();
        t[2] = pmu_cycles();
        t[3] = pmu_cycles();
        t[4] = pmu_cycles();
        pmu_stop();
        stage_add(&scal, t);
    }

    s_len = 0;
    put("PROFILE_BEGIN\r\n");
    put_count("empty", &cal);
    put_stage("empty", &scal);
    for (int k = 0; k < N_KINDS; k++)
        for (int a = 0; a < 3; a++) {
            snprintf(name, sizeof name, "%s_%s", kind[k], act[a]);
            put_count(name, &s_count[k][a]);
            if (k == LIVE) put_stage(name, &s_stage[a]);
        }
    put("PROFILE_END\r\n");
    *len = s_len;
    return s_text;
}
