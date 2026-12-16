/* The decision itself. strategy_sw.c includes this twice: once with STAMP() empty for
 * sw_decide(), and once with cycle stamps for sw_decide_stages(). */
    STAMP(0);
    uint32_t action = ACT_NONE, price = 0, qty = 0, reject = 0;

    /* Strategy: trade when the size imbalance passes the threshold. */
    int32_t imb = (int32_t)q->bid_sz - (int32_t)q->ask_sz;
    int32_t tot = (int32_t)(q->bid_sz + q->ask_sz);
    int valid     = (q->ask_px > q->bid_px) && (tot > 0);
    int spread_ok = valid && ((q->ask_px - q->bid_px) <= c->max_spread);

    if (spread_ok) {
        int32_t lhs = imb * 256;
        int32_t rhs = (int32_t)c->thresh * tot;
        if (lhs > rhs)        { action = ACT_BUY;  price = q->ask_px; }
        else if (-lhs > rhs)  { action = ACT_SELL; price = q->bid_px; }
    }
    if (action != ACT_NONE) qty = c->order_qty;

    STAMP(1);

    /* Rate window update on every quote, using unsigned wrap-around. */
    if ((uint32_t)(q->ts_us - s_win_start) >= c->rate_win_us) {
        s_win_start = q->ts_us;
        s_win_count = 0;
    }

    STAMP(2);

    /* Risk checks in 64 bits, since position +- qty can reach 2^31. */
    if (action != ACT_NONE) {
        int64_t new_pos = (action == ACT_BUY) ? (int64_t)s_position + qty
                                              : (int64_t)s_position - qty;
        uint64_t abs_pos = (new_pos < 0) ? (uint64_t)(-new_pos) : (uint64_t)new_pos;

        if (!c->enable)                  reject |= REJ_KILL;
        if (qty > c->max_order_sz)       reject |= REJ_SIZE;
        if (abs_pos > c->max_pos)        reject |= REJ_POS;
        if (s_win_count >= c->rate_max)  reject |= REJ_RATE;

        if (reject == 0) {
            s_position = (int32_t)new_pos;
            s_win_count++;
        }
    }

    STAMP(3);

    o->action = action; o->reject = reject; o->price = price; o->qty = qty;
    o->position = s_position;
    STAMP(4);
