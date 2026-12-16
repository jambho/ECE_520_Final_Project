#include <string.h>

#include "lwip/udp.h"
#include "lwip/pbuf.h"
#include "xtime_l.h"
#include "xil_printf.h"

#include "net_udp.h"
#include "protocol.h"
#include "strategy_sw.h"
#include "pl_driver.h"
#include "latency.h"
#include "profile.h"

#define QUOTE_PORT 5001

static struct udp_pcb *g_pcb;
static hft_cfg_t g_cfg;
static uint32_t  g_mode;

/* Copy a reply into a new pbuf and send it; drop it if no pbuf is free. */
static void send_reply(struct udp_pcb *pcb, const ip_addr_t *addr, u16_t port,
                       const void *data, u16_t len)
{
    struct pbuf *q = pbuf_alloc(PBUF_TRANSPORT, len, PBUF_RAM);
    if (!q) return;
    memcpy(q->payload, data, len);
    udp_sendto(pcb, q, addr, port);
    pbuf_free(q);
}

static const char *config_error(const config_msg_t *c)
{
    if (c->mode != MODE_PS && c->mode != MODE_PL && c->mode != MODE_PROFILE) return "unknown mode";
    if (c->thresh > MAX_THRESH)             return "thresh > 255";
    if (c->order_qty > MAX_QTY_LIMIT)       return "order_qty > 2^30";
    if (c->max_order_sz > MAX_QTY_LIMIT)    return "max_order_sz > 2^30";
    if (c->max_pos > MAX_QTY_LIMIT)         return "max_pos > 2^30";
    return NULL;
}

/* Mode 98 or 99: send a report, then put back the PL config and clear all state. */
static void handle_report(struct udp_pcb *pcb, const ip_addr_t *addr, u16_t port,
                         const config_msg_t *c)
{
    uint32_t len;
    const char *text = (c->mode == MODE_BENCH) ? latency_bench(&len)
                                               : profile_report(&g_cfg, &len);
    sw_reset();
    if (pl_available()) {
        pl_write_config(&g_cfg);
        pl_reset();
    }

    static struct { uint32_t msg_type, seq; char text[1400]; } rep;
    rep.msg_type = MSG_BENCH_REPORT;
    rep.seq = c->seq;
    memcpy(rep.text, text, len);
    send_reply(pcb, addr, port, &rep, (u16_t)(8 + len));

    /* The ACK goes out after the report, so it doubles as a "finished" signal. */
    config_msg_t ack = *c;
    ack.msg_type = MSG_CONFIG_ACK;
    send_reply(pcb, addr, port, &ack, sizeof ack);
}

/* Apply a valid config, reset state if asked, and ACK with the config in force. */
static void handle_config(struct udp_pcb *pcb, const ip_addr_t *addr, u16_t port,
                          const config_msg_t *c)
{
    const char *err = config_error(c);

    if (err) {
        xil_printf("CONFIG seq 0x%x rejected: %s\r\n", c->seq, err);
    } else {
        g_cfg.thresh       = c->thresh;
        g_cfg.max_spread   = c->max_spread;
        g_cfg.order_qty    = c->order_qty;
        g_cfg.max_order_sz = c->max_order_sz;
        g_cfg.max_pos      = c->max_pos;
        g_cfg.rate_max     = c->rate_max;
        g_cfg.rate_win_us  = c->rate_win_us;
        g_cfg.enable       = c->enable;

        g_mode = c->mode;
        if (g_mode == MODE_PL && !pl_available()) {
            xil_printf("CONFIG: mode 1 requested but the PL driver is a stub; using mode 0\r\n");
            g_mode = MODE_PS;
        }

        /* Write the PL config before the reset so CLEAR carries the new ENABLE bit. */
        if (pl_available())
            pl_write_config(&g_cfg);

        if (c->reset_state) {
            sw_reset();
            profile_reset();
            if (pl_available())
                pl_reset();
        }

        xil_printf("CONFIG seq 0x%x: mode %d reset %d | thresh %d spread %d qty %d "
                   "max_sz %d max_pos %d rate %d/%d us enable %d\r\n",
                   c->seq, g_mode, c->reset_state, g_cfg.thresh, g_cfg.max_spread,
                   g_cfg.order_qty, g_cfg.max_order_sz, g_cfg.max_pos,
                   g_cfg.rate_max, g_cfg.rate_win_us, g_cfg.enable);
    }

    config_msg_t ack = { MSG_CONFIG_ACK, c->seq, g_mode,
                         g_cfg.thresh, g_cfg.max_spread, g_cfg.order_qty, g_cfg.max_order_sz,
                         g_cfg.max_pos, g_cfg.rate_max, g_cfg.rate_win_us, g_cfg.enable,
                         c->reset_state };
    send_reply(pcb, addr, port, &ack, sizeof ack);
}

/* Handle one packet: decide on a QUOTE, apply a CONFIG, ignore anything else. */
static void udp_recv_cb(void *arg, struct udp_pcb *pcb, struct pbuf *p,
                        const ip_addr_t *addr, u16_t port)
{
    XTime t_rx, t0, t1, t_tx;
    XTime_GetTime(&t_rx);

    uint32_t type;
    if (p->tot_len < 4) { pbuf_free(p); return; }
    pbuf_copy_partial(p, &type, 4, 0);

    if (type == MSG_QUOTE && p->tot_len >= sizeof(quote_msg_t)) {
        quote_msg_t q; hft_out_t out; uint32_t cycles = 0;
        pbuf_copy_partial(p, &q, sizeof q, 0);
        pbuf_free(p);

        /* Timed decision: no printing in this path. */
        XTime_GetTime(&t0);
        if (g_mode == MODE_PS)
            sw_decide(&g_cfg, &q, &out);
        else if (g_mode == MODE_PL)
            cycles = pl_decide(&q, &out);
        else
            profile_decide(&g_cfg, &q, &out);
        XTime_GetTime(&t1);

        decision_msg_t d = { MSG_DECISION, q.seq, out.action, out.reject, out.price,
                             out.qty, out.position, g_mode, (uint32_t)(t1 - t0), 0, cycles, 0 };
        XTime_GetTime(&t_tx);
        d.t_board_ticks = (uint32_t)(t_tx - t_rx);
        send_reply(pcb, addr, port, &d, sizeof d);
    }
    else if (type == MSG_CONFIG && p->tot_len >= sizeof(config_msg_t)) {
        config_msg_t c;
        pbuf_copy_partial(p, &c, sizeof c, 0);
        pbuf_free(p);
        if (c.mode == MODE_BENCH || c.mode == MODE_PROFILE_REPORT)
            handle_report(pcb, addr, port, &c);
        else
            handle_config(pcb, addr, port, &c);
    }
    else {
        pbuf_free(p);
    }
}

/* Bind UDP port 5001 and register the receive callback. */
int start_udp_app(void)
{
    g_pcb = udp_new();
    if (!g_pcb) return -1;
    if (udp_bind(g_pcb, IP_ADDR_ANY, QUOTE_PORT) != ERR_OK) return -2;
    udp_recv(g_pcb, udp_recv_cb, NULL);
    xil_printf("PL driver: %s\r\n", pl_available() ? "real" : "stub (PS mode only)");
    return 0;
}
