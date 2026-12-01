#ifndef PL_DRIVER_H
#define PL_DRIVER_H

#include "protocol.h"

int pl_available(void);
int pl_check(void);
void pl_write_config(const hft_cfg_t *c);
void pl_reset(void);
uint32_t pl_decide(const quote_msg_t *q, hft_out_t *o);

#endif
