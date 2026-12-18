#ifndef PL_DRIVER_H
#define PL_DRIVER_H

#include "protocol.h"
#include "xtime_l.h"

int pl_available(void);
int pl_check(void);
void pl_write_config(const hft_cfg_t *c);
void pl_reset(void);
uint32_t pl_decide(const quote_msg_t *q, hft_out_t *o);
uint32_t pl_decide_stages(const quote_msg_t *q, hft_out_t *o, XTime t[4]);

#endif
