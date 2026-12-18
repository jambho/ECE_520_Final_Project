#ifndef PROTOCOL_H
#define PROTOCOL_H

#include <stdint.h>

enum { MSG_QUOTE = 1, MSG_CONFIG = 2, MSG_CONFIG_ACK = 3, MSG_DECISION = 4,
       MSG_BENCH_REPORT = 5 };  /* msg_type, seq, then plain text; reply to a mode 99 CONFIG */
enum { ACT_NONE = 0, ACT_BUY = 1, ACT_SELL = 2 };
enum { REJ_SIZE = 1u << 0, REJ_POS = 1u << 1, REJ_RATE = 1u << 2, REJ_KILL = 1u << 3 };
enum { MODE_PS = 0, MODE_PL = 1, MODE_PROFILE = 2, MODE_PROFILE_REPORT = 98, MODE_BENCH = 99 };

/* Range rule limits from spec 2.1. */
#define MAX_THRESH     255u
#define MAX_QTY_LIMIT  (1u << 30)

/* Wire formats from spec 2.5; must match host/protocol.py. */
typedef struct {
    uint32_t msg_type, seq, ts_us, bid_px, bid_sz, ask_px, ask_sz, reserved;
} quote_msg_t;

typedef struct {
    uint32_t msg_type, seq, mode, thresh, max_spread, order_qty, max_order_sz,
             max_pos, rate_max, rate_win_us, enable, reset_state;
} config_msg_t;

typedef struct {
    uint32_t msg_type, seq, action, reject, price, qty;
    int32_t  position;
    uint32_t mode, t_decision_ticks, t_board_ticks, pl_cycles, reserved;
} decision_msg_t;

/* Config and decision output shared by the PS and PL paths. */
typedef struct {
    uint32_t thresh, max_spread, order_qty, max_order_sz, max_pos,
             rate_max, rate_win_us, enable;
} hft_cfg_t;

typedef struct {
    uint32_t action, reject, price, qty;
    int32_t  position;
} hft_out_t;

/* Fail the build if a packet layout changes size. */
_Static_assert(sizeof(quote_msg_t) == 32, "quote_msg_t must be 32 bytes");
_Static_assert(sizeof(config_msg_t) == 48, "config_msg_t must be 48 bytes");
_Static_assert(sizeof(decision_msg_t) == 48, "decision_msg_t must be 48 bytes");

#endif
