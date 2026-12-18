#include "strategy_sw.h"
#include "pmu.h"

static int32_t  s_position;
static uint32_t s_win_start, s_win_count;

void sw_reset(void) { s_position = 0; s_win_start = 0; s_win_count = 0; }

#define STAMP(k)
void sw_decide(const hft_cfg_t *c, const quote_msg_t *q, hft_out_t *o)
{
#include "strategy_body.inc"
}
#undef STAMP

/* Same decision, with a cycle stamp around each stage: strategy, window, risk, output. */
#define STAMP(k) (t[k] = pmu_cycles())
void sw_decide_stages(const hft_cfg_t *c, const quote_msg_t *q, hft_out_t *o, uint32_t t[5])
{
#include "strategy_body.inc"
}
