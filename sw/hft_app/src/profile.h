#ifndef PROFILE_H
#define PROFILE_H

#include "protocol.h"

/* Profile mode: same decisions as sw_decide(), but counts where the CPU time goes. */
void profile_reset(void);
void profile_decide(const hft_cfg_t *c, const quote_msg_t *q, hft_out_t *o);

/* Replays the saved quotes with everything warmed up, then returns the report.
 * Clears the trading state. */
const char *profile_report(const hft_cfg_t *c, uint32_t *len);

#endif
