#ifndef STRATEGY_SW_H
#define STRATEGY_SW_H

#include "protocol.h"

void sw_reset(void);
void sw_decide(const hft_cfg_t *c, const quote_msg_t *q, hft_out_t *o);

#endif
