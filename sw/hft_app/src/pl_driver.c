#include "pl_driver.h"
#include "xparameters.h"

/* Use the real driver only if the BSP defines the hft_engine base address. */
#if defined(XPAR_HFT_ENGINE_0_S00_AXI_BASEADDR)
#define HFT_BASE XPAR_HFT_ENGINE_0_S00_AXI_BASEADDR
#elif defined(XPAR_HFT_ENGINE_0_BASEADDR)
#define HFT_BASE XPAR_HFT_ENGINE_0_BASEADDR
#endif

#ifdef HFT_BASE
#include "xil_io.h"

enum { R_CTRL=0x00, R_STATUS=0x04, R_TS=0x08, R_BIDPX=0x0C, R_BIDSZ=0x10, R_ASKPX=0x14,
       R_ASKSZ=0x18, R_THRESH=0x1C, R_MAXSPR=0x20, R_OQTY=0x24, R_MAXOSZ=0x28, R_MAXPOS=0x2C,
       R_RMAX=0x30, R_RWIN=0x34, R_DACT=0x38, R_DPX=0x3C, R_DQTY=0x40, R_POS=0x44,
       R_CYC=0x48, R_VER=0x4C, R_SCRATCH=0x50 };
#define WR(o,v) Xil_Out32(HFT_BASE + (o), (v))
#define RD(o)   Xil_In32 (HFT_BASE + (o))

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

uint32_t pl_decide(const quote_msg_t *q, hft_out_t *o)
{
    WR(R_TS, q->ts_us); WR(R_BIDPX, q->bid_px); WR(R_BIDSZ, q->bid_sz);
    WR(R_ASKPX, q->ask_px); WR(R_ASKSZ, q->ask_sz);
    WR(R_CTRL, s_enable_bit | 1u);

    /* Poll DONE, giving up after POLL_LIMIT reads so a hung core can't hang the board. */
    uint32_t n = 0;
    while ((RD(R_STATUS) & 1u) == 0) {
        if (++n >= POLL_LIMIT) {
            o->action = 0; o->reject = 0; o->price = 0; o->qty = 0; o->position = 0;
            return CYCLES_TIMEOUT;
        }
    }
    uint32_t a = RD(R_DACT);
    o->action = a & 0x3; o->reject = (a >> 8) & 0xF;
    o->price = RD(R_DPX); o->qty = RD(R_DQTY); o->position = (int32_t)RD(R_POS);
    return RD(R_CYC);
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
#endif
