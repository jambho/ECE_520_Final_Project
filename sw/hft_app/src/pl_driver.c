#include "pl_driver.h"
#include "pl_regs.h"

#ifdef HFT_BASE

#define HFT_VERSION     0x48465401u
#define POLL_LIMIT      100000u
#define CYCLES_TIMEOUT  0xFFFFFFFFu

static uint32_t s_enable_bit;

int pl_available(void) { return 1; }

int pl_check(void) { return RD(R_VER) == HFT_VERSION; }

void pl_write_config(const hft_cfg_t *c)
{
    WR(R_THRESH, c->thresh);       WR(R_MAXSPR, c->max_spread); WR(R_OQTY, c->order_qty);
    WR(R_MAXOSZ, c->max_order_sz); WR(R_MAXPOS, c->max_pos);
    WR(R_RMAX, c->rate_max);       WR(R_RWIN, c->rate_win_us);
    s_enable_bit = c->enable ? (1u << 2) : 0;
    WR(R_CTRL, s_enable_bit);
}

void pl_reset(void) { WR(R_CTRL, s_enable_bit | (1u << 1)); }

/* pl_decide() in three stages, so the benchmarks can time the same code. */
static inline void write_quote(const quote_msg_t *q)
{
    WR(R_TS, q->ts_us); WR(R_BIDPX, q->bid_px); WR(R_BIDSZ, q->bid_sz);
    WR(R_ASKPX, q->ask_px); WR(R_ASKSZ, q->ask_sz);
}

/* Returns 0 after POLL_LIMIT reads without DONE, so a hung core can't hang the board. */
static inline int start_and_poll(void)
{
    uint32_t n = 0;
    WR(R_CTRL, s_enable_bit | 1u);
    while ((RD(R_STATUS) & 1u) == 0) {
        if (++n >= POLL_LIMIT) return 0;
    }
    return 1;
}

static inline uint32_t read_result(hft_out_t *o)
{
    uint32_t a = RD(R_DACT);
    o->action = a & 0x3; o->reject = (a >> 8) & 0xF;
    o->price = RD(R_DPX); o->qty = RD(R_DQTY); o->position = (int32_t)RD(R_POS);
    return RD(R_CYC);
}

static uint32_t timed_out(hft_out_t *o)
{
    o->action = 0; o->reject = 0; o->price = 0; o->qty = 0; o->position = 0;
    return CYCLES_TIMEOUT;
}

/* Timing choice: the CYCLES read is inside the timed region, because
 * net_udp.c times this whole call. PL decision times therefore include one extra AXI read. */
uint32_t pl_decide(const quote_msg_t *q, hft_out_t *o)
{
    write_quote(q);
    if (!start_and_poll()) return timed_out(o);
    return read_result(o);
}

/* Same work as pl_decide(), with a timestamp around each stage. */
uint32_t pl_decide_stages(const quote_msg_t *q, hft_out_t *o, XTime t[4])
{
    uint32_t cycles;
    int ok;
    XTime_GetTime(&t[0]);
    write_quote(q);
    XTime_GetTime(&t[1]);
    ok = start_and_poll();
    XTime_GetTime(&t[2]);
    cycles = ok ? read_result(o) : timed_out(o);
    XTime_GetTime(&t[3]);
    return cycles;
}

#else

int  pl_available(void) { return 0; }
int  pl_check(void) { return 0; }
void pl_write_config(const hft_cfg_t *c) { (void)c; }
void pl_reset(void) { }

uint32_t pl_decide(const quote_msg_t *q, hft_out_t *o)
{
    (void)q;
    o->action = 0; o->reject = 0; o->price = 0; o->qty = 0; o->position = 0;
    return 0;
}

uint32_t pl_decide_stages(const quote_msg_t *q, hft_out_t *o, XTime t[4])
{
    t[0] = t[1] = t[2] = t[3] = 0;
    return pl_decide(q, o);
}
#endif
