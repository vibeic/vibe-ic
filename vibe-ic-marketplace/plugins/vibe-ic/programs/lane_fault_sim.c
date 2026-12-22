/*
 * lane_fault_sim: many faulty copies of one fault-grade bench per pass (gross-delay transition
 * faults selected through dut.__tf_fault, or stuck-at faults forced by the bench's inject table).
 *
 * Each bit lane of a 64-bit word is one fault, i.e. one of the vvp processes the plugin
 * would otherwise start. The engine replays Icarus vvp's own event semantics on the
 * network read from the compiled .vvp (lane_fault_sim_net.py): one shared FIFO per time slot
 * whose entries carry the set of lanes they belong to. Within a lane the order of
 * entries, the dedupe rules (gate functors schedule once until run, UDPs schedule on
 * every output change, concat8 on every input), the inertial delay functor and the net
 * filters (needs_init, force/release) follow vvp/logic.cc, vvp/udp.cc, vvp/delay.cc,
 * vvp/vvp_net_sig.cc and vvp/schedule.cc, so each lane sees exactly the event sequence of
 * its own single-fault vvp run.
 *
 * usage: lane_fault_sim [-c] net.txt bench.txt first last      faults first..last (at most 64)
 *        lane_fault_sim [-c] net.txt bench.txt @ids start count  faults listed in a file
 * prints one line per fault:
 *   FAULT_GRADE f hard0 hard1 soft first checks errors <tab> finish_ps [<tab> end=row] [<tab> chain=...]
 * -c: start-state check for processes that grade several faults back to back (see chain_check)
 */
#include <stdint.h>
#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint64_t W;
#define ALL (~(W)0)

enum { K_AND, K_OR, K_NAND, K_NOR, K_NOT, K_BUF, K_BUFZ, K_WCONST, K_MUXZ, K_CMPEQ,
       K_DELAY, K_UDP, K_CONCAT8, K_VAR1, K_VARW,
       /* fixed delay; and the strength-carrying nodes of three-state pads */
       K_FDELAY, K_SDELAY, K_BUFIF1, K_RNMOS, K_RESOLV, K_BUFT8,
       /* a vector port on such pads (island_tran.cc): the pad nets, and the island with its wide port */
       K_PADNET, K_ISLAND };
enum { E_RUN, E_UDP, E_DELAY, E_SET, E_WSET, E_THREAD, E_INITL, E_SET8 };

static void die(const char *m) { fprintf(stderr, "lane_fault_sim: %s\n", m); exit(2); }

/* ------------------------------------------------------------------ network */
static int N;
static void node_ok(int n) { if (n < 0 || n >= N) die("bench node index"); }
static uint8_t *kind, *fkind, *finit;
static int64_t *aux;
static int *aux2, *sub;
static int *fo_s, *fo_d;
static uint8_t *fo_p;

static W *in_a, *in_b, *pend;
static W *f_a, *f_b, *f_ninit, *f_fprop, *f_force_a, *f_force_b, *f_forced;  /* force state per lane */

/* comparators */
static uint8_t *cmp_bdef;
static uint32_t *cmp_bval;
/* fault selector variable */
static int varw = -1;
static uint32_t vw_val[64], vwf_val[64], vwp_val[64];
static W vw_known, vw_ninit = ALL, vwf_known, vwf_ninit = ALL, vwp_known;
static int cmp_undef;               /* comparators still without their constant */
static int *sel_pos_node; static uint32_t *sel_pos_const; static int nsel;  /* sorted by const */
static int *varw_pos;               /* fanout position of each comparator */
/* muxes */
static int nmux;
static uint8_t *mz_adef, *mz_bdef;
static uint32_t *mz_aval, *mz_bval, *mzf_a, *mzf_b;
static W *mz_p0, *mz_p1, *mz_run, *mzf_ninit;
/* delays */
static int ndel;
static W *dl_cur_a, *dl_cur_b, *dl_init, *dl_slow;
static int64_t *dl_rise, *dl_fall;
static int32_t *dl_head, *dl_tail;
typedef struct { int64_t t; int32_t next; uint8_t v; } DEv;
static DEv *pool; static int pool_n, pool_cap, pool_free = -1;
/* strength-carrying nodes: one vvp_scalar_t (raw byte) per lane */
static int nstr, *sx;               /* index of a strength-carrying node, else -1 */
static uint8_t *st_net;             /* vvp_wire_vec8 bits8_ */
static uint8_t *st_val;             /* RESOLV: driver values (port * 64); RNMOS: data at port 0 */
static W *st_have;                  /* which of those have arrived (a vvp vector of width 0 until then) */
static uint8_t *st_out;             /* RESOLV: last resolved value; SDELAY: current value */
static W *st_outhave;
static int island = -1;             /* its wide port is the vector net (ccnode) */
static uint8_t isl_in[8][64];       /* value the drivers of pad k give it */
static W isl_have[8];
static int isl_pad[8];              /* pad net k */
static void island_flag(W m);
/* udps */
static int nudp;
static uint8_t *ud_state, *ud_out;
static uint8_t *udp_table[8]; static int udp_np[8];
static int *ud_pow;
/* concat8 */
static int ccnode = -1;
static W cc_a[8], cc_b[8], ccf_a[8], ccf_b[8], ccf_ninit = ALL;
static W cc_forced[8], cc_force_a[8], cc_force_b[8];          /* per-bit force of the vector net */

/* ------------------------------------------------------------------ scheduler */
typedef struct { W m; int32_t n; uint8_t type, port, val; } Ev;
typedef struct { int64_t t; Ev *q; int head, len, cap; Ev *iq; int ilen, icap; } Slot;
static Slot slots[64]; static int nslots;
static int64_t now;
static Ev *initq; static int init_head, init_len, init_cap;
static int in_init;
static W active;

static void qpush(Ev **q, int *len, int *cap, Ev e) {
    if (*len == *cap) { *cap = *cap ? *cap * 2 : 1024; *q = realloc(*q, sizeof(Ev) * *cap); }
    (*q)[(*len)++] = e;
}
static Slot *slot_at(int64_t t) {
    int i;
    for (i = 0; i < nslots; i++) {
        if (slots[i].t == t) return &slots[i];
        if (slots[i].t > t) break;
    }
    if (nslots == 64) die("too many time slots");
    memmove(&slots[i + 1], &slots[i], sizeof(Slot) * (nslots - i));
    nslots++;
    memset(&slots[i], 0, sizeof(Slot));
    slots[i].t = t;
    return &slots[i];
}
static void sched_at(int64_t t, Ev e) { Slot *s = slot_at(t); qpush(&s->q, &s->len, &s->cap, e); }
/* schedule_functor: init list before the simulation starts, else current active queue */
static void sched_functor(int n, int type, W m) {
    Ev e = { m, n, (uint8_t)type, 0, 0 };
    if (in_init) qpush(&initq, &init_len, &init_cap, e);
    else sched_at(now, e);
}

/* ------------------------------------------------------------------ values */
#define IS1(a, b) ((a) & ~(b))
#define IS0(a, b) (~(a) & ~(b))
static inline int lane_code(W a, W b, int l) { return (int)(((a >> l) & 1) | (((b >> l) & 1) << 1)); }

static void send1(int n, W a, W b, W m);
static void recv1(int d, int p, W a, W b, W m);

static void send8(int n, const uint8_t *v, W m);
/* vvp_scalar_t raw bytes: bits 0-2 strength0, 3 and 7 the value's ends, 4-6 strength1 */
static inline uint8_t strong(int code) { static const uint8_t t[4] = { 0x66, 0xee, 0x00, 0xe6 }; return t[code]; }
static inline int scalar_code(uint8_t v) {   /* vvp_scalar_t::value(): 0, 1, 2 = z, 3 = x */
    if (!(v & 0x77)) return 2;
    return (v & 0x88) == 0 ? 0 : (v & 0x88) == 0x88 ? 1 : 3;
}
static void reduce(const uint8_t *v, W m, W *a, W *b) {
    *a = *b = 0;
    for (W t = m; t; t &= t - 1) {
        int l = __builtin_ctzll(t), c = scalar_code(v[l]);
        if (c & 1) *a |= (W)1 << l;
        if (c & 2) *b |= (W)1 << l;
    }
}
static void expand(uint8_t *v, W a, W b, W m) {
    for (W t = m; t; t &= t - 1) { int l = __builtin_ctzll(t); v[l] = strong(lane_code(a, b, l)); }
}

static void fanout1(int n, W a, W b, W m) {
    for (int k = fo_s[n]; k < fo_s[n + 1]; k++) recv1(fo_d[k], fo_p[k], a, b, m);
}

/* vvp_net_t::send_vec4 through a vvp_wire_vec4 filter (vvp_net_sig.cc filter_vec4/filter_mask_) */
static void send1(int n, W a, W b, W m) {
    if (!m) return;
    if (!fkind[n]) { fanout1(n, a, b, m); return; }
    if (fkind[n] == 2 && sx[n] >= 0) { uint8_t v[64]; expand(v, a, b, m); send8(n, v, m); return; }   /* filter_vec4 of a vec8 net */
    W unchanged = ~((f_a[n] ^ a) | (f_b[n] ^ b));
    W p = m & ~(unchanged & ~f_ninit[n]);
    if (!p) return;
    f_a[n] = (f_a[n] & ~p) | (a & p);
    f_b[n] = (f_b[n] & ~p) | (b & p);
    f_ninit[n] &= ~p;
    W fl = p & f_forced[n], u = p & ~fl;
    if (fl) {   /* forced lanes: REPL once after each force (force_propagate_), else STOP */
        W q = fl & f_fprop[n];
        f_fprop[n] &= ~fl;
        if (q) fanout1(n, f_force_a[n], f_force_b[n], q);
    }
    if (u) fanout1(n, a, b, u);
}

/* -------------------------------- gates (vvp_fun_boolean_, vvp_fun_buf_not_) */
static void gate_recv(int d, int p, W a, W b, W m) {
    W *ia = &in_a[4 * d + p], *ib = &in_b[4 * d + p];
    W ch = m & ((*ia ^ a) | (*ib ^ b));
    if (!ch) return;
    *ia = (*ia & ~ch) | (a & ch);
    *ib = (*ib & ~ch) | (b & ch);
    W nw = ch & ~pend[d];
    if (nw) { pend[d] |= nw; sched_functor(d, E_RUN, nw); }
}
static void gate_run(int n, W m) {
    pend[n] &= ~m;
    W r1, r0;
    W *a = &in_a[4 * n], *b = &in_b[4 * n];
    switch (kind[n]) {
    case K_AND: case K_NAND:
        r1 = IS1(a[0], b[0]) & IS1(a[1], b[1]) & IS1(a[2], b[2]) & IS1(a[3], b[3]);
        r0 = IS0(a[0], b[0]) | IS0(a[1], b[1]) | IS0(a[2], b[2]) | IS0(a[3], b[3]);
        break;
    case K_OR: case K_NOR:
        r1 = IS1(a[0], b[0]) | IS1(a[1], b[1]) | IS1(a[2], b[2]) | IS1(a[3], b[3]);
        r0 = IS0(a[0], b[0]) & IS0(a[1], b[1]) & IS0(a[2], b[2]) & IS0(a[3], b[3]);
        break;
    case K_NOT: r1 = IS0(a[0], b[0]); r0 = IS1(a[0], b[0]); break;
    default: r1 = IS1(a[0], b[0]); r0 = IS0(a[0], b[0]); break; /* BUF: z -> x */
    }
    if (kind[n] == K_NAND || kind[n] == K_NOR) { W t = r1; r1 = r0; r0 = t; }
    send1(n, ~r0, ~(r0 | r1), m);
}

/* -------------------------------- comparators (vvp_cmp_eq) */
static void cmp_send(int c, W m) {
    W a = 0, b = 0;
    if (!cmp_bdef[c]) { a = m; b = m; }
    else {
        W unk = m & ~vwp_known;
        a |= unk; b |= unk;
        W kn = m & vwp_known;
        uint32_t cv = cmp_bval[c];
        while (kn) {
            int l = __builtin_ctzll(kn); kn &= kn - 1;
            if (vwp_val[l] == cv) a |= (W)1 << l;
        }
    }
    send1(c, a, b, m);
}

/* -------------------------------- muxes (vvp_fun_muxz) */
static void mux_vec(int x, int l, uint32_t *ra, uint32_t *rb) {
    uint32_t aa = mz_adef[x] ? mz_aval[x] : 0, ab = mz_adef[x] ? 0 : 0xffffffffu;
    uint32_t ba = mz_bdef[x] ? mz_bval[x] : 0, bb = mz_bdef[x] ? 0 : 0xffffffffu;
    if ((mz_p0[x] >> l) & 1) { *ra = aa; *rb = ab; }
    else if ((mz_p1[x] >> l) & 1) { *ra = ba; *rb = bb; }
    else {
        uint32_t keq = ~ab & ~bb & ~(aa ^ ba);
        *ra = (aa & keq) | ~keq; *rb = ~keq;
    }
}
static void mux_wset(int d, int port, uint32_t val, W m) {
    int x = sub[d];
    uint8_t *def = port ? &mz_bdef[x] : &mz_adef[x];
    uint32_t *v = port ? &mz_bval[x] : &mz_aval[x];
    W eq = (*def && *v == val) ? mz_run[x] : 0;
    W go = m & ~eq;
    *def = 1; *v = val;
    go &= port ? ~mz_p0[x] : ~mz_p1[x];
    W nw = go & ~pend[d];
    if (nw) { pend[d] |= nw; sched_functor(d, E_RUN, nw); }
}
static void mux_sel(int d, W a, W b, W m) {
    int x = sub[d];
    W both = ~mz_p0[x] & ~mz_p1[x];
    W l0 = m & IS0(a, b) & ~mz_p0[x];
    W l1 = m & IS1(a, b) & ~mz_p1[x];
    W lx = m & b & ~(both & mz_run[x]);
    mz_p0[x] = (mz_p0[x] | l0) & ~(l1 | lx);
    mz_p1[x] = (mz_p1[x] | l1) & ~(l0 | lx);
    W ch = l0 | l1 | lx;
    W nw = ch & ~pend[d];
    if (nw) { pend[d] |= nw; sched_functor(d, E_RUN, nw); }
}
static void delay_setport(int d, int port, int l, uint32_t va, uint32_t vb);
static void mux_run(int n, W m) {
    int x = sub[n];
    pend[n] &= ~m;
    mz_run[x] |= m;
    uint32_t va[64], vb[64];
    W p = 0;
    for (W t = m; t; t &= t - 1) {
        int l = __builtin_ctzll(t);
        mux_vec(x, l, &va[l], &vb[l]);
        uint32_t *fa = &mzf_a[(size_t)x * 64 + l], *fb = &mzf_b[(size_t)x * 64 + l];
        if (*fa == va[l] && *fb == vb[l] && !((mzf_ninit[x] >> l) & 1)) continue;
        *fa = va[l]; *fb = vb[l];
        p |= (W)1 << l;
    }
    mzf_ninit[x] &= ~p;
    if (!p) return;
    for (int k = fo_s[n]; k < fo_s[n + 1]; k++)
        for (W t = p; t; t &= t - 1) {
            int l = __builtin_ctzll(t);
            delay_setport(fo_d[k], fo_p[k], l, va[l], vb[l]);
        }
}

/* -------------------------------- delays (vvp_fun_delay, vvp_delay_t with ignore_decay) */
static inline int64_t dmin(int64_t a, int64_t b) { return a < b ? a : b; }
static void delay_upd_slow(int x, int l) {
    W bit = (W)1 << l;
    size_t i = (size_t)x * 64 + l;
    if (dl_rise[i] || dl_fall[i] || dl_head[i] >= 0) dl_slow[x] |= bit; else dl_slow[x] &= ~bit;
}
static void delay_setport(int d, int port, int l, uint32_t va, uint32_t vb) {
    if (kind[d] != K_DELAY) die("delay value into a fixed delay");
    int x = sub[d];
    int64_t v = vb ? 0 : (int64_t)va;
    v *= aux[d];
    size_t i = (size_t)x * 64 + l;
    if (port == 1) dl_rise[i] = v; else dl_fall[i] = v;
    delay_upd_slow(x, l);
}
static int64_t get_delay(size_t i, int from, int to) {
    int64_t rise = dl_rise[i], fall = dl_fall[i], mn = dmin(rise, fall);
    if (from == to) return 0;
    if (to == 1) return rise;
    if (to == 0) return fall;
    return mn; /* to X or Z (decay follows the minimum) */
}
static int pool_new(void) {
    if (pool_free >= 0) { int k = pool_free; pool_free = pool[k].next; return k; }
    if (pool_n == pool_cap) { pool_cap = pool_cap ? pool_cap * 2 : 4096; pool = realloc(pool, sizeof(DEv) * pool_cap); }
    return pool_n++;
}
static void delay_recv(int n, W a, W b, W m) {
    int x = sub[n];
    W fast = m & ~dl_slow[x];
    W imm = fast;
    W slow = m & dl_slow[x];
    for (W t = slow; t; t &= t - 1) {
        int l = __builtin_ctzll(t);
        size_t i = (size_t)x * 64 + l;
        int bit = lane_code(a, b, l);
        int64_t use;
        if ((dl_init[x] >> l) & 1) {
            use = get_delay(i, lane_code(dl_cur_a[x], dl_cur_b[x], l), bit);
        } else {
            int ref = lane_code(dl_cur_a[x], dl_cur_b[x], l);
            if (dl_head[i] >= 0 && pool[dl_head[i]].t == now) ref = pool[dl_head[i]].v;
            use = get_delay(i, ref, bit);
        }
        if (dl_head[i] >= 0) {
            if (pool[dl_head[i]].v == bit) continue;          /* clean_pulse_events_: same value */
            while (dl_head[i] >= 0 && pool[dl_head[i]].t > now) {
                int k = dl_head[i];
                dl_head[i] = pool[k].next;
                if (dl_head[i] < 0) dl_tail[i] = -1;
                pool[k].next = pool_free; pool_free = k;
            }
        }
        if (use == 0 && dl_head[i] < 0) {
            imm |= (W)1 << l;
        } else {
            int k = pool_new();
            pool[k].t = now + use; pool[k].v = (uint8_t)bit; pool[k].next = -1;
            if (dl_tail[i] >= 0) pool[dl_tail[i]].next = k; else dl_head[i] = k;
            dl_tail[i] = k;
            Ev e = { (W)1 << l, n, E_DELAY, 0, 0 };
            sched_at(now + use, e);
        }
        delay_upd_slow(x, l);
    }
    if (imm) {
        dl_cur_a[x] = (dl_cur_a[x] & ~imm) | (a & imm);
        dl_cur_b[x] = (dl_cur_b[x] & ~imm) | (b & imm);
        dl_init[x] &= ~imm;
        send1(n, a, b, imm);
    }
}
static void delay_run(int n, W m) {
    int x = sub[n];
    W go = 0, va = 0, vb = 0;
    for (W t = m; t; t &= t - 1) {
        int l = __builtin_ctzll(t);
        size_t i = (size_t)x * 64 + l;
        int k = dl_head[i];
        if (k < 0 || pool[k].t > now) continue;
        dl_head[i] = pool[k].next;
        if (dl_head[i] < 0) dl_tail[i] = -1;
        int v = pool[k].v;
        pool[k].next = pool_free; pool_free = k;
        W bit = (W)1 << l;
        go |= bit;
        if (v & 1) va |= bit;
        if (v & 2) vb |= bit;
        delay_upd_slow(x, l);
    }
    if (!go) return;
    dl_cur_a[x] = (dl_cur_a[x] & ~go) | va;
    dl_cur_b[x] = (dl_cur_b[x] & ~go) | vb;
    dl_init[x] &= ~go;
    send1(n, va, vb, go);
}

/* -------------------------------- three-state pads (vvp/bufif.cc, npmos.cc, resolv.cc, delay.cc recv_vec8) */
static void recv8(int d, int p, const uint8_t *v, W m);
static void fanout8(int n, const uint8_t *v, W m) {
    for (int k = fo_s[n]; k < fo_s[n + 1]; k++) recv8(fo_d[k], fo_p[k], v, m);
}
/* vvp_net_t::send_vec8 through vvp_wire_vec4::filter_vec8 or vvp_wire_vec8::filter_vec8 */
static void send8(int n, const uint8_t *v, W m) {
    if (!m) return;
    if (!fkind[n]) { fanout8(n, v, m); return; }
    W a, b, p = m & f_ninit[n];
    reduce(v, m, &a, &b);
    if (fkind[n] == 2) {
        uint8_t *net = &st_net[(size_t)sx[n] * 64];
        for (W t = m; t; t &= t - 1) { int l = __builtin_ctzll(t); if (net[l] != v[l]) { p |= (W)1 << l; net[l] = v[l]; } }
    } else p |= m & ((f_a[n] ^ a) | (f_b[n] ^ b));
    if (!p) return;
    f_a[n] = (f_a[n] & ~p) | (a & p);
    f_b[n] = (f_b[n] & ~p) | (b & p);
    f_ninit[n] &= ~p;
    W fl = p & f_forced[n], u = p & ~fl;
    if (fl) {
        W q = fl & f_fprop[n];
        f_fprop[n] &= ~fl;
        if (q) { uint8_t w[64]; expand(w, f_force_a[n], f_force_b[n], q); fanout8(n, w, q); }
    }
    if (u) fanout8(n, v, u);
}
/* vvp_scalar_t resolve() and fully_featured_resolv_() */
static uint8_t resolve(uint8_t a, uint8_t b) {
#define UNAMBIG(v) (((v) & 0x0f) == (((v) >> 4) & 0x0f))
    if (!(a & 0x77)) return b;
    if (!(b & 0x77)) return a;
    if (a == b) return a;
    if (UNAMBIG(a) && UNAMBIG(b)) {
        if ((b & 0x07) > (a & 0x07)) return b;
        if ((b & 0x77) == (a & 0x77)) return (uint8_t)((a & 0x77) | 0x80);
        return a;
    }
    if (UNAMBIG(a) || UNAMBIG(b)) {
        uint8_t s = UNAMBIG(a) ? a : b, w = UNAMBIG(a) ? b : a;
        return (uint8_t)((((s & 0x70) > (w & 0x70) ? s : w) & 0xf0) | (((s & 0x07) > (w & 0x07) ? s : w) & 0x0f));
    }
    int e[4] = { (a & 0x80) ? (a >> 4) & 7 : -((a >> 4) & 7), (a & 0x08) ? a & 7 : -(a & 7),
                 (b & 0x80) ? (b >> 4) & 7 : -((b >> 4) & 7), (b & 0x08) ? b & 7 : -(b & 7) };
    int hi = e[0], lo = e[1];
    for (int i = 0; i < 4; i++) { if (e[i] > hi) hi = e[i]; if (e[i] < lo) lo = e[i]; }
    int r = hi > 0 ? 0x80 | hi << 4 : ((a & b & 0x80) | -hi << 4);
    r |= lo > 0 ? 0x08 | lo : -lo;
    return (uint8_t)((r & 0x77) ? r : 0);
#undef UNAMBIG
}
/* vvp_fun_bufif::recv_vec4: a new output is sent on every arrival, changed or not */
static uint8_t bufif1_out(int bit, int en) {
    if (en == 0) return 0;
    if (en == 1) return (bit & 2) ? 0xe6 : strong(bit);
    return bit == 0 ? 0x86 : bit == 1 ? 0xe0 : 0xe6;
}
static void bufif1_recv(int d, int p, W a, W b, W m) {
    if (p > 1) return;
    W *ia = &in_a[4 * d + p], *ib = &in_b[4 * d + p];
    *ia = (*ia & ~m) | (a & m);
    *ib = (*ib & ~m) | (b & m);
    uint8_t v[64];
    for (W t = m; t; t &= t - 1) {
        int l = __builtin_ctzll(t);
        v[l] = bufif1_out(lane_code(in_a[4 * d], in_b[4 * d], l), lane_code(in_a[4 * d + 1], in_b[4 * d + 1], l));
    }
    send8(d, v, m);
}
/* vvp_fun_rpmos with an inverted enable (rnmos) */
static uint8_t rnmos_out(uint8_t data, int en) {
    static const uint8_t map[8] = { 0, 1, 1, 2, 2, 3, 5, 5 };      /* vvp_switch_strength_map[1] */
    if (en == 0) return 0;
    int s0 = map[data & 7], s1 = map[(data >> 4) & 7], c = scalar_code(data);
    if (c == 2 || !(s0 | s1)) return 0;
    if (en == 1) return (uint8_t)(c == 0 ? s0 | s0 << 4 : c == 1 ? s1 | s1 << 4 | 0x88 : s0 | s1 << 4 | 0x80);
    if (c == 0) s1 = 0; else if (c == 1) s0 = 0;
    return (uint8_t)(s0 | s1 << 4 | 0x80);
}
static void rnmos_gen(int d, W m) {
    int x = sx[d];
    m &= st_have[(size_t)x * 4];        /* no data yet: an output vector of width 0, which is not sent */
    uint8_t v[64];
    for (W t = m; t; t &= t - 1) {
        int l = __builtin_ctzll(t);
        v[l] = rnmos_out(st_val[(size_t)x * 256 + l], lane_code(in_a[4 * d + 1], in_b[4 * d + 1], l));
    }
    send8(d, v, m);
}
static void resolv_recv(int d, int p, const uint8_t *v, W m) {
    int x = sx[d];
    uint8_t *val = &st_val[(size_t)x * 256], *out = &st_out[(size_t)x * 64], w[64];
    W go = 0;
    for (W t = m; t; t &= t - 1) {
        int l = __builtin_ctzll(t); W bit = (W)1 << l;
        if ((st_have[4 * x + p] & bit) && val[64 * p + l] == v[l]) continue;
        val[64 * p + l] = v[l]; st_have[4 * x + p] |= bit;
        int have = 0; uint8_t r = 0;
        for (int q = 0; q < aux2[d]; q++) {
            if (!(st_have[4 * x + q] & bit)) continue;
            r = have ? resolve(r, val[64 * q + l]) : val[64 * q + l];
            have = 1;
        }
        if ((st_outhave[x] & bit) && out[l] == r) continue;
        out[l] = w[l] = r; st_outhave[x] |= bit; go |= bit;
    }
    send8(d, w, go);
}
/* vvp_fun_delay::recv_vec8 / run_run_vec8_ with constant rise and fall */
static void sdelay_recv(int n, const uint8_t *v, W m) {
    int x = sub[n];
    uint8_t *cur = &st_out[(size_t)sx[n] * 64];
    W imm = 0;
    for (W t = m; t; t &= t - 1) {
        int l = __builtin_ctzll(t);
        size_t i = (size_t)x * 64 + l;
        uint8_t ref = cur[l];
        if (!((dl_init[x] >> l) & 1) && dl_head[i] >= 0 && pool[dl_head[i]].t == now) ref = pool[dl_head[i]].v;
        int64_t use = get_delay(i, scalar_code(ref), scalar_code(v[l]));
        if (dl_head[i] >= 0) {
            if (pool[dl_head[i]].v == v[l]) continue;
            while (dl_head[i] >= 0 && pool[dl_head[i]].t > now) {
                int k = dl_head[i];
                dl_head[i] = pool[k].next;
                if (dl_head[i] < 0) dl_tail[i] = -1;
                pool[k].next = pool_free; pool_free = k;
            }
        }
        if (use == 0 && dl_head[i] < 0) { imm |= (W)1 << l; continue; }
        int k = pool_new();
        pool[k].t = now + use; pool[k].v = v[l]; pool[k].next = -1;
        if (dl_tail[i] >= 0) pool[dl_tail[i]].next = k; else dl_head[i] = k;
        dl_tail[i] = k;
        Ev e = { (W)1 << l, n, E_DELAY, 0, 0 };
        sched_at(now + use, e);
    }
    for (W t = imm; t; t &= t - 1) { int l = __builtin_ctzll(t); cur[l] = v[l]; }
    dl_init[x] &= ~imm;
    send8(n, v, imm);
}
static void sdelay_run(int n, W m) {
    int x = sub[n];
    uint8_t *cur = &st_out[(size_t)sx[n] * 64], v[64];
    W go = 0;
    for (W t = m; t; t &= t - 1) {
        int l = __builtin_ctzll(t);
        size_t i = (size_t)x * 64 + l;
        int k = dl_head[i];
        if (k < 0 || pool[k].t > now) continue;
        dl_head[i] = pool[k].next;
        if (dl_head[i] < 0) dl_tail[i] = -1;
        cur[l] = v[l] = pool[k].v;
        pool[k].next = pool_free; pool_free = k;
        go |= (W)1 << l;
    }
    dl_init[x] &= ~go;
    send8(n, v, go);
}
/* vvp_island::flag_island (before the simulation starts it waits in the time-0 active list, see main) */
static void island_flag(W m) {
    W nw = m & ~pend[island];
    if (nw) { pend[island] |= nw; Ev e = { nw, island, E_RUN, 0, 0 }; sched_at(now, e); }
}
static void island_recv(int p, const uint8_t *v, W m) {
    W go = 0;
    for (W t = m; t; t &= t - 1) {
        int l = __builtin_ctzll(t); W bit = (W)1 << l;
        if ((isl_have[p] & bit) && isl_in[p][l] == v[l]) continue;
        isl_in[p][l] = v[l]; isl_have[p] |= bit; go |= bit;
    }
    island_flag(go);
}
/* vvp_island_tran::run_island: each bit is one wire between the wide port and its pad, each side
   giving its forced value where it is forced (island_get_value), else what drives it (the wide port: z) */
static void island_run(int n, W m) {
    static uint8_t out[8][64];
    W has[8];
    pend[n] &= ~m;
    for (int k = 0; k < aux2[n]; k++) {
        int d = isl_pad[k];
        W a = 0, b = 0;
        has[k] = 0;
        for (W t = m; t; t &= t - 1) {
            int l = __builtin_ctzll(t); W bit = (W)1 << l;
            uint8_t wide = (cc_forced[k] & bit) ? strong(lane_code(cc_force_a[k], cc_force_b[k], l)) : 0;
            if (isl_have[k] & bit) {
                uint8_t pad = (f_forced[d] & bit) ? strong(lane_code(f_force_a[d], f_force_b[d], l)) : isl_in[k][l];
                for (pad = resolve(pad, wide);;) {
                    uint8_t w = resolve(wide, pad);
                    if (w == wide) break;
                    wide = w;
                    uint8_t q = resolve(pad, wide);
                    if (q == pad) break;
                    pad = q;
                }
                out[k][l] = pad; has[k] |= bit;
            }
            int c = scalar_code(wide);
            if (c & 1) a |= bit;
            if (c & 2) b |= bit;
        }
        ccf_a[k] = (ccf_a[k] & ~m) | a;      /* the wide net drives nothing else */
        ccf_b[k] = (ccf_b[k] & ~m) | b;
    }
    for (int j = fo_s[n]; j < fo_s[n + 1]; j++) {       /* newest branch first */
        int d = fo_d[j], k = (int)aux[d], x = sx[d];
        uint8_t *sent = &st_out[(size_t)x * 64];
        W go = 0;
        for (W t = has[k]; t; t &= t - 1) {
            int l = __builtin_ctzll(t); W bit = (W)1 << l;
            if ((st_outhave[x] & bit) && sent[l] == out[k][l]) continue;
            sent[l] = out[k][l]; st_outhave[x] |= bit; go |= bit;
        }
        send8(d, out[k], go);
    }
}
static void recv8(int d, int p, const uint8_t *v, W m) {
    if (!m) return;
    switch (kind[d]) {
    case K_ISLAND: island_recv(p, v, m); return;
    case K_RESOLV: resolv_recv(d, p, v, m); return;
    case K_BUFT8: if (p == 0) send8(d, v, m); return;
    case K_SDELAY: if (p == 0) sdelay_recv(d, v, m); return;
    case K_RNMOS:
        if (p == 0) {
            int x = sx[d];
            for (W t = m; t; t &= t - 1) { int l = __builtin_ctzll(t); st_val[(size_t)x * 256 + l] = v[l]; }
            st_have[(size_t)x * 4] |= m;
            rnmos_gen(d, m);
            return;
        }
        break;
    default: break;
    }
    W a, b;
    reduce(v, m, &a, &b);
    recv1(d, p, a, b, m);
}

/* -------------------------------- UDPs (vvp_udp_fun_core with vvp_udp_seq_s tables) */
static void udp_recv(int n, int p, W a, W b, W m) {
    int x = sub[n], np = aux2[n];
    uint8_t *tab = udp_table[aux[n]];
    W ch = 0;
    for (W t = m; t; t &= t - 1) {
        int l = __builtin_ctzll(t);
        size_t i = (size_t)x * 64 + l;
        int c = lane_code(a, b, l);
        int nv = c == 0 ? 0 : c == 1 ? 1 : 2;
        int st = ud_state[i], out = ud_out[i];
        int old = (st / ud_pow[p]) % 3;
        int o2 = tab[((st * 3 + out) * np + p) * 3 + nv];
        ud_state[i] = (uint8_t)(st + (nv - old) * ud_pow[p]);
        if (o2 != out) { ud_out[i] = (uint8_t)o2; ch |= (W)1 << l; }
    }
    if (ch) sched_functor(n, E_UDP, ch);
}
static void udp_run(int n, W m) {
    int x = sub[n];
    W a = 0, b = 0;
    for (W t = m; t; t &= t - 1) {
        int l = __builtin_ctzll(t);
        int o = ud_out[(size_t)x * 64 + l];
        if (o == 1) a |= (W)1 << l;
        else if (o == 2) { a |= (W)1 << l; b |= (W)1 << l; }
    }
    send1(n, a, b, m);
}

/* -------------------------------- concat8 (vvp_fun_concat8 + vvp_wire_vec8) */
static void concat_recv(int d, int p, W a, W b, W m) {
    cc_a[p] = (cc_a[p] & ~m) | (a & m);
    cc_b[p] = (cc_b[p] & ~m) | (b & m);
    W nw = m & ~pend[d];
    if (nw) { pend[d] |= nw; sched_functor(d, E_RUN, nw); }
}
static void concat_run(int n, W m) {
    pend[n] &= ~m;
    W unchanged = ALL;
    for (int k = 0; k < aux2[n]; k++) unchanged &= ~((ccf_a[k] ^ cc_a[k]) | (ccf_b[k] ^ cc_b[k]));
    W p = m & ~(unchanged & ~ccf_ninit);
    for (int k = 0; k < aux2[n]; k++) {
        ccf_a[k] = (ccf_a[k] & ~p) | (cc_a[k] & p);
        ccf_b[k] = (ccf_b[k] & ~p) | (cc_b[k] & p);
    }
    ccf_ninit &= ~p;
}

/* -------------------------------- variables (vvp_fun_signal4_sa) */
static void var1_store(int n, W a, W b, W m) {
    W *va = &in_a[4 * n], *vb = &in_b[4 * n], *ni = &in_a[4 * n + 1];
    W p = m & (((*va ^ a) | (*vb ^ b)) | *ni);
    *va = (*va & ~p) | (a & p);
    *vb = (*vb & ~p) | (b & p);
    *ni &= ~p;
    send1(n, a, b, p);
}
static int cmp_const_lo(uint32_t c) {
    int lo = 0, hi = nsel;
    while (lo < hi) { int mid = (lo + hi) / 2; if (sel_pos_const[mid] < c) lo = mid + 1; else hi = mid; }
    return lo;
}
static int cmp_by_pos(const void *x, const void *y) {
    int a = varw_pos[*(const int *)x], b = varw_pos[*(const int *)y];
    return a - b;
}
static void varw_store(const uint32_t *val, W known, W m) {
    W p = 0;
    for (W t = m; t; t &= t - 1) {
        int l = __builtin_ctzll(t); W bit = (W)1 << l;
        int same = ((vw_known & bit) == (known & bit)) && (!(known & bit) || vw_val[l] == val[l]);
        if (!same || (vw_ninit & bit)) p |= bit;
    }
    if (!p) return;
    vw_ninit &= ~p;
    vw_known = (vw_known & ~p) | (known & p);
    for (W t = p; t; t &= t - 1) { int l = __builtin_ctzll(t); vw_val[l] = val[l]; }
    /* filter level */
    W q = 0;
    for (W t = p; t; t &= t - 1) {
        int l = __builtin_ctzll(t); W bit = (W)1 << l;
        int same = ((vwf_known & bit) == (known & bit)) && (!(known & bit) || vwf_val[l] == val[l]);
        if (!same || (vwf_ninit & bit)) q |= bit;
    }
    if (!q) return;
    if (f_forced[varw]) die("forced fault selector");
    vwf_ninit &= ~q;
    vwf_known = (vwf_known & ~q) | (known & q);
    uint32_t oldv[64]; W oldk = vwp_known;
    for (W t = q; t; t &= t - 1) {
        int l = __builtin_ctzll(t);
        vwf_val[l] = val[l]; oldv[l] = vwp_val[l]; vwp_val[l] = val[l];
    }
    vwp_known = (vwp_known & ~q) | (known & q);
    int fast = !cmp_undef && ((oldk & q) == q) && ((known & q) == q);
    if (!fast) {
        for (int k = fo_s[varw]; k < fo_s[varw + 1]; k++) cmp_send(fo_d[k], q);
        return;
    }
    /* Only comparators whose constant equals an old or new lane value can change; the
       rest send an unchanged 0 that their gate/mux consumers ignore (checked when the
       network was compiled). Visit the changing ones in vvp fan-out order. */
    static int *cand; static int ccap;
    int nc = 0;
    for (W t = q; t; t &= t - 1) {
        int l = __builtin_ctzll(t);
        uint32_t vals[2] = { oldv[l], val[l] };
        for (int j = 0; j < 2; j++) {
            for (int s = cmp_const_lo(vals[j]); s < nsel && sel_pos_const[s] == vals[j]; s++) {
                if (nc == ccap) { ccap = ccap ? ccap * 2 : 256; cand = realloc(cand, sizeof(int) * ccap); }
                cand[nc++] = sel_pos_node[s];
            }
        }
    }
    qsort(cand, nc, sizeof(int), cmp_by_pos);
    for (int k = 0; k < nc; k++) {
        if (k && cand[k] == cand[k - 1]) continue;
        cmp_send(cand[k], q);
    }
}

static void wset(int n) {
    W m = active;
    uint32_t v = (uint32_t)aux[n];
    for (int k = fo_s[n]; k < fo_s[n + 1]; k++) {
        int d = fo_d[k];
        if (kind[d] == K_CMPEQ) {
            if (!cmp_bdef[d]) cmp_undef--;
            cmp_bdef[d] = 1; cmp_bval[d] = v;
            cmp_send(d, m);
        } else mux_wset(d, fo_p[k], v, m);
    }
}

static void recv1(int d, int p, W a, W b, W m) {
    switch (kind[d]) {
    case K_AND: case K_OR: case K_NAND: case K_NOR: gate_recv(d, p, a, b, m); break;
    case K_NOT: case K_BUF: if (p == 0) gate_recv(d, 0, a, b, m); break;
    case K_BUFZ: if (p == 0) send1(d, a, b, m); break;
    case K_MUXZ: if (p == 2) mux_sel(d, a, b, m); else die("1-bit value into mux data"); break;
    case K_BUFIF1: bufif1_recv(d, p, a, b, m); break;
    case K_RNMOS:
        if (p == 1) {
            in_a[4 * d + 1] = (in_a[4 * d + 1] & ~m) | (a & m);
            in_b[4 * d + 1] = (in_b[4 * d + 1] & ~m) | (b & m);
            rnmos_gen(d, m);
        }
        if (p != 0) break;
        /* fall through */             /* its data arrives as a strong value */
    case K_RESOLV: case K_BUFT8: case K_SDELAY: case K_ISLAND: { uint8_t v[64]; expand(v, a, b, m); recv8(d, p, v, m); break; }
    case K_DELAY: case K_FDELAY: if (p == 0) delay_recv(d, a, b, m); else die("1-bit value into delay port"); break;
    case K_UDP: udp_recv(d, p, a, b, m); break;
    case K_CONCAT8: concat_recv(d, p, a, b, m); break;
    default: die("unsupported receiver");
    }
}

/* -------------------------------- thread-side net operations */
/* %force/vec4 and %release/net on a 1-bit net (vvp_net_t::force_vec4, vvp_wire_vec4::
   force_fil_vec4 / release), and %force/vec4/off + release on one bit of the vector net. */
static void force_node(int n, int bit, int v, W m) {
    if (!m) return;
    W a = (v & 1) ? m : 0;
    if (n == ccnode) {
        if (bit < 0 || bit >= aux2[n]) die("force bit");
        cc_forced[bit] |= m;
        cc_force_a[bit] = (cc_force_a[bit] & ~m) | a; cc_force_b[bit] &= ~m;
        if (kind[n] == K_ISLAND) island_flag(m);
        return;   /* the vector net drives nothing further (checked when compiled) */
    }
    if (!fkind[n] || bit >= 0) die("force on a node without a 1-bit net");
    f_forced[n] |= m; f_fprop[n] |= m;
    f_force_a[n] = (f_force_a[n] & ~m) | a; f_force_b[n] &= ~m;
    if (kind[n] == K_PADNET) island_flag(m);             /* vvp_island_port::force_flag */
    fanout1(n, a, 0, m);  /* vvp_net_t::force_vec4 sends straight to the fan-out */
}
static void release_node(int n, int bit, W m) {
    if (!m) return;
    if (n == ccnode) { if (bit < 0 || bit >= aux2[n]) die("release bit"); cc_forced[bit] &= ~m; if (kind[n] == K_ISLAND) island_flag(m); return; }
    f_forced[n] &= ~m;
    if (fkind[n] == 2 && sx[n] >= 0) {          /* vvp_wire_vec8::release */
        const uint8_t *net = &st_net[(size_t)sx[n] * 64];
        for (W t = m; t; t &= t - 1) {
            int l = __builtin_ctzll(t); W bit = (W)1 << l;
            if (strong(lane_code(f_force_a[n], f_force_b[n], l)) != net[l]) f_ninit[n] |= bit; else f_ninit[n] &= ~bit;
        }
        uint8_t v[64]; memcpy(v, net, 64);
        send8(n, v, m);
        if (kind[n] == K_PADNET) island_flag(m);
        return;
    }
    f_ninit[n] = (f_ninit[n] & ~m) | (m & ((f_force_a[n] ^ f_a[n]) | (f_force_b[n] ^ f_b[n])));
    send1(n, f_a[n], f_b[n], m);
}
static void read_net(int n, int bit, W *a, W *b) {
    if (n == ccnode) {
        W fm = cc_forced[bit];
        *a = (ccf_a[bit] & ~fm) | (cc_force_a[bit] & fm);
        *b = (ccf_b[bit] & ~fm) | (cc_force_b[bit] & fm);
        return;
    }
    if (!fkind[n]) die("read of a node without a net");
    W fm = f_forced[n];
    *a = (f_a[n] & ~fm) | (f_force_a[n] & fm);
    *b = (f_b[n] & ~fm) | (f_force_b[n] & fm);
}

/* ------------------------------------------------------------------ bench */
/* Bench kinds: 'P' = parallel scan-load bench (parallel_bench), 'S' = serial program bench
   (bench(): two warm states, each a quiet preload walk, inject, a walk that stops at the
   first hard mismatch, remove). */
typedef struct { int lo; char kind; int node, bit; int narms; int code[4], val[4]; } Nib;
static Nib nib[32]; static int nnib;
static char bench_kind = 'P';
static uint64_t *rows_ev; static int64_t *rows_wait; static int nrows;
static int npat; static int64_t *prow;
static int nregs, *reg_idx, *reg_node, nforce, *force_idx, *force_node_id, nrel, *rel_node;
static int nobs, *obs_idx, *obs_node;
static char **pd_known, **pd_in, **pd_load, **pd_mask, **pd_exp;
/* serial bench */
static int npre, pre_node[16], pre_val[16];
static int pre_from[2], pre_to[2], walk_from, walk_to;

static int nlanes; static int fault_id[64];
static W hit_hard, hit_soft;
static long errors_[64], first_[64], lane_checks[64]; static int64_t fin[64];
static W fin_mask;                  /* lanes whose record is final */
static int rec_hard0[64], rec_hard1[64], rec_soft[64], rec_end[64];
static W soft_any;
/* stuck-at force table (inject f: force one net or vector bit; remove f: release it) */
static int nff = 0, *ff_node, *ff_bit, *ff_val;

/* Start-state check. A bench process grades several faults one after another without
   restarting the simulation, so fault N starts from the state fault N-1 left. Every lane
   here starts from the time-0 state instead. That gives the same record exactly when the
   state at the wake-up of the last row of the first quiet walk (pattern 0's load walk, or
   warm state 0's preload walk) does not depend on where the walk started: from there on the
   bench does the same thing in both cases (the counters are reset at each fault, waits are
   relative, and no event is pending then). With chain checking on, every lane, after its
   own record is final, carries on exactly as its process would with the next fault (remove,
   then that first quiet walk) and its whole simulation state at that point is compared
   with the state every lane had there at the start. A difference is reported per fault. */
static int chain_check;
static W chain_done, chain_bad, snap_taken;
static W *s_in_a, *s_in_b, *s_pend, *s_fa, *s_fb, *s_fni, *s_ffo, *s_ffa, *s_ffb, *s_ffp;
static uint8_t *s_ud_state, *s_ud_out;
static W *s_dl[3], *s_sthave; static uint8_t *s_stnet, *s_stval, *s_stout;
static uint8_t s_isl[8]; static W s_islhave[8];
static W s_cc[8][6], s_cc_fa[8], s_cc_fb[8];

typedef struct { W mask; int live, step, state, phase, row, to, pk, quiet, verify; long checks; int64_t off; } Group;
static Group grp[65]; static int ngrp;
enum { G_START, G_PAT, G_WALK, G_ROW };

static inline W bcast(W w, int l) { return ((w >> l) & 1) ? ALL : 0; }
static void take_snapshot(int l) {
    size_t n4 = (size_t)N * 4;
    s_in_a = malloc(n4 * sizeof(W)); s_in_b = malloc(n4 * sizeof(W));
    for (size_t i = 0; i < n4; i++) { s_in_a[i] = bcast(in_a[i], l); s_in_b[i] = bcast(in_b[i], l); }
    W **dst[] = { &s_pend, &s_fa, &s_fb, &s_fni, &s_ffo, &s_ffa, &s_ffb, &s_ffp };
    W *src[] = { pend, f_a, f_b, f_ninit, f_forced, f_force_a, f_force_b, f_fprop };
    for (int k = 0; k < 8; k++) {
        *dst[k] = malloc((size_t)N * sizeof(W));
        for (int i = 0; i < N; i++) (*dst[k])[i] = bcast(src[k][i], l);
    }
    s_ud_state = malloc(nudp + 1); s_ud_out = malloc(nudp + 1);
    for (int x = 0; x < nudp; x++) { s_ud_state[x] = ud_state[(size_t)x * 64 + l]; s_ud_out[x] = ud_out[(size_t)x * 64 + l]; }
    W *dl[] = { dl_cur_a, dl_cur_b, dl_init };
    for (int k = 0; k < 3; k++) {
        s_dl[k] = malloc((size_t)(ndel + 1) * sizeof(W));
        for (int x = 0; x < ndel; x++) s_dl[k][x] = bcast(dl[k][x], l);
    }
    s_sthave = malloc((size_t)(nstr + 1) * 5 * sizeof(W));
    s_stnet = malloc(nstr + 1); s_stout = malloc(nstr + 1); s_stval = malloc((size_t)(nstr + 1) * 4);
    for (int x = 0; x < nstr; x++) {
        for (int q = 0; q < 4; q++) { s_sthave[5 * x + q] = bcast(st_have[4 * x + q], l); s_stval[4 * x + q] = st_val[(size_t)x * 256 + 64 * q + l]; }
        s_sthave[5 * x + 4] = bcast(st_outhave[x], l);
        s_stnet[x] = st_net[(size_t)x * 64 + l]; s_stout[x] = st_out[(size_t)x * 64 + l];
    }
    for (int k = 0; k < 8; k++) { s_isl[k] = isl_in[k][l]; s_islhave[k] = bcast(isl_have[k], l); }
    for (int k = 0; k < 8; k++) {
        W v[6] = { cc_a[k], cc_b[k], ccf_a[k], ccf_b[k], cc_forced[k], ccf_ninit };
        for (int j = 0; j < 6; j++) s_cc[k][j] = bcast(v[j], l);
        s_cc_fa[k] = bcast(cc_force_a[k], l); s_cc_fb[k] = bcast(cc_force_b[k], l);
    }
    snap_taken = 1;
}
/* lanes of m whose simulation state differs from the snapshot */
/* Would sending (a,b) from node n again, in lane l, change anything? Only a no-op if every
   receiver ignores an unchanged value: gates (vvp_fun_boolean_ eeq test), UDPs (the table
   gives the current output for an unchanged input), a filtered net that already holds the
   value with needs_init clear, the vector concat holding it. */
static int resend_noop8(int n, int l, uint8_t v, int depth);
static int resend_noop(int n, int l, int a, int b, int depth) {
    if (depth > 64) return 0;
    for (int k = fo_s[n]; k < fo_s[n + 1]; k++) {
        int d = fo_d[k], p = fo_p[k];
        switch (kind[d]) {
        case K_NOT: case K_BUF: if (p != 0) break; /* fall through */
        case K_AND: case K_OR: case K_NAND: case K_NOR:
            if ((int)((in_a[4 * d + p] >> l) & 1) != a || (int)((in_b[4 * d + p] >> l) & 1) != b) return 0;
            break;
        case K_BUFZ:
            if (p != 0) break;
            if (!fkind[d]) { if (!resend_noop(d, l, a, b, depth + 1)) return 0; break; }
            if ((int)((f_a[d] >> l) & 1) != a || (int)((f_b[d] >> l) & 1) != b || ((f_ninit[d] >> l) & 1)) return 0;
            break;
        case K_BUFIF1:
            if (p > 1) break;
            if ((int)((in_a[4 * d + p] >> l) & 1) != a || (int)((in_b[4 * d + p] >> l) & 1) != b) return 0;
            if (!resend_noop8(d, l, bufif1_out(lane_code(in_a[4 * d], in_b[4 * d], l), lane_code(in_a[4 * d + 1], in_b[4 * d + 1], l)), depth + 1)) return 0;
            break;
        case K_FDELAY: {            /* an unchanged value with none on its way is passed on at once */
            int x = sub[d];
            if (dl_head[(size_t)x * 64 + l] >= 0 || ((dl_init[x] >> l) & 1) || lane_code(dl_cur_a[x], dl_cur_b[x], l) != (a | b << 1)) return 0;
            if (fkind[d] ? ((f_ninit[d] >> l) & 1) || lane_code(f_a[d], f_b[d], l) != (a | b << 1) : !resend_noop(d, l, a, b, depth + 1)) return 0;
            break;
        }
        case K_UDP: {
            size_t i = (size_t)sub[d] * 64 + l;
            int nv = b ? 2 : a, st = ud_state[i], out = ud_out[i];
            if ((st / ud_pow[p]) % 3 != nv) return 0;
            if (udp_table[aux[d]][((st * 3 + out) * aux2[d] + p) * 3 + nv] != out) return 0;
            break;
        }
        case K_CONCAT8:
            if ((int)((cc_a[p] >> l) & 1) != a || (int)((cc_b[p] >> l) & 1) != b) return 0;
            if ((int)((ccf_a[p] >> l) & 1) != a || (int)((ccf_b[p] >> l) & 1) != b || ((ccf_ninit >> l) & 1)) return 0;
            break;
        default: return 0;
        }
    }
    return 1;
}
/* the same for a strength value sent from node n */
static int resend_noop8(int n, int l, uint8_t v, int depth) {
    if (depth > 64) return 0;
    if (fkind[n] == 2) return !((f_ninit[n] >> l) & 1) && st_net[(size_t)sx[n] * 64 + l] == v;
    if (fkind[n] == 1) return !((f_ninit[n] >> l) & 1) && lane_code(f_a[n], f_b[n], l) == scalar_code(v);
    for (int k = fo_s[n]; k < fo_s[n + 1]; k++) {
        int d = fo_d[k];
        if (kind[d] == K_SDELAY) {
            if (dl_head[(size_t)sub[d] * 64 + l] >= 0 || ((dl_init[sub[d]] >> l) & 1) || st_out[(size_t)sx[d] * 64 + l] != v
                || !resend_noop8(d, l, v, depth + 1)) return 0;
        } else if (kind[d] == K_BUFT8) { if (fo_p[k] == 0 && !resend_noop8(d, l, v, depth + 1)) return 0; }
        else if (kind[d] == K_RESOLV) {
            int x = sx[d], p = fo_p[k];
            if (!((st_have[4 * x + p] >> l) & 1) || st_val[(size_t)x * 256 + 64 * p + l] != v) return 0;
        } else if (kind[d] == K_ISLAND) {
            if (!((isl_have[fo_p[k]] >> l) & 1) || isl_in[fo_p[k]][l] != v) return 0;
        } else return 0;
    }
    return 1;
}
static W state_diff(W m) {
    W d = 0;
    for (size_t i = 0; i < (size_t)N * 4; i++) d |= (in_a[i] ^ s_in_a[i]) | (in_b[i] ^ s_in_b[i]);
    for (int i = 0; i < N; i++) {
        d |= pend[i] ^ s_pend[i];
        if (!fkind[i]) continue;
        d |= (f_a[i] ^ s_fa[i]) | (f_b[i] ^ s_fb[i]) | (f_ninit[i] ^ s_fni[i]) | (f_forced[i] ^ s_ffo[i]);
        /* the force value and force_propagate_ only act while the net is forced; every
           release in these benches follows a force of the same net in the same lane */
        W both = f_forced[i] & s_ffo[i] & m;
        d |= both & ((f_force_a[i] ^ s_ffa[i]) | (f_force_b[i] ^ s_ffb[i]));
        /* force_propagate_ only decides whether the next value reaching the forced net sends
           the forced value on once more; that counts only where a receiver would notice */
        for (W t = both & (f_fprop[i] ^ s_ffp[i]); t; t &= t - 1) {
            int l = __builtin_ctzll(t);
            if (!resend_noop(i, l, (int)((f_force_a[i] >> l) & 1), (int)((f_force_b[i] >> l) & 1), 0)) d |= (W)1 << l;
        }
    }
    for (int x = 0; x < nudp; x++)
        for (W t = m; t; t &= t - 1) {
            int l = __builtin_ctzll(t);
            if (ud_state[(size_t)x * 64 + l] != s_ud_state[x] || ud_out[(size_t)x * 64 + l] != s_ud_out[x]) d |= (W)1 << l;
        }
    W *dl[] = { dl_cur_a, dl_cur_b, dl_init };
    for (int x = 0; x < ndel; x++) {
        for (int k = 0; k < 3; k++) d |= dl[k][x] ^ s_dl[k][x];
        for (W t = m; t; t &= t - 1) { int l = __builtin_ctzll(t); if (dl_head[(size_t)x * 64 + l] >= 0) d |= (W)1 << l; }   /* a value still on its way */
    }
    for (int x = 0; x < nstr; x++) {
        for (int q = 0; q < 4; q++) d |= st_have[4 * x + q] ^ s_sthave[5 * x + q];
        d |= st_outhave[x] ^ s_sthave[5 * x + 4];
        for (W t = m; t; t &= t - 1) {
            int l = __builtin_ctzll(t), differ = st_net[(size_t)x * 64 + l] != s_stnet[x] || st_out[(size_t)x * 64 + l] != s_stout[x];
            for (int q = 0; q < 4; q++) differ |= st_val[(size_t)x * 256 + 64 * q + l] != s_stval[4 * x + q];
            if (differ) d |= (W)1 << l;
        }
    }
    for (int k = 0; k < 8; k++) {
        d |= isl_have[k] ^ s_islhave[k];
        for (W t = m; t; t &= t - 1) { int l = __builtin_ctzll(t); if (isl_in[k][l] != s_isl[k]) d |= (W)1 << l; }
    }
    for (int k = 0; k < 8; k++) {
        d |= (cc_a[k] ^ s_cc[k][0]) | (cc_b[k] ^ s_cc[k][1]) | (ccf_a[k] ^ s_cc[k][2]) | (ccf_b[k] ^ s_cc[k][3]);
        d |= cc_forced[k] ^ s_cc[k][4];
        /* lanes forced in both: compare the forced value */
        d |= cc_forced[k] & s_cc[k][4] & ((cc_force_a[k] ^ s_cc_fa[k]) | (cc_force_b[k] ^ s_cc_fb[k]));
    }
    d |= ccf_ninit ^ s_cc[0][5];
    return d & m;
}

static void store_reg(int node, int v, W m) { var1_store(node, v ? m : 0, 0, m); }
static void do_check(Group *g, W va, W vb, int exp) {
    if (g->quiet) return;
    g->checks++;
    W m = g->mask & active;
    W hard = (exp ? IS0(va, vb) : IS1(va, vb)) & m;
    W ne = (exp ? ~IS1(va, vb) : ~IS0(va, vb)) & m;
    hit_hard |= hard;
    hit_soft |= ne & ~hard;
    for (W t = ne; t; t &= t - 1) errors_[__builtin_ctzll(t)]++;
}
static void apply_row(Group *g, uint64_t ev) {
    for (int k = 0; k < nnib; k++) {
        int code = (int)((ev >> nib[k].lo) & 15);
        for (int j = 0; j < nib[k].narms; j++) {
            if (nib[k].code[j] != code) continue;
            if (nib[k].kind == 'A') store_reg(nib[k].node, nib[k].val[j], g->mask & active);
            else { W va, vb; read_net(nib[k].node, nib[k].bit, &va, &vb); do_check(g, va, vb, nib[k].val[j]); }
        }
    }
}
/* inject(fault) / remove(fault) for the lanes of m */
static void select_fault(W m, int inject) {
    if (!m) return;
    if (varw >= 0) {
        uint32_t vals[64];
        for (int l = 0; l < 64; l++) vals[l] = inject ? (uint32_t)fault_id[l] : 0xffffffffu;
        varw_store(vals, ALL, m);
        return;
    }
    for (W t = m; t; t &= t - 1) {
        int l = __builtin_ctzll(t), f = fault_id[l];
        if (f >= nff || ff_node[f] < 0) continue;      /* default: ; */
        if (inject) force_node(ff_node[f], ff_bit[f], ff_val[f], (W)1 << l);
        else release_node(ff_node[f], ff_bit[f], (W)1 << l);
    }
}
/* the record of these lanes is final */
static void finish_lanes(Group *g, W lanes) {
    for (W t = lanes; t; t &= t - 1) {
        int l = __builtin_ctzll(t);
        lane_checks[l] = g->checks; fin[l] = now;
    }
    fin_mask |= lanes;
    if (!chain_check) active &= ~lanes;
}
/* the lanes leave group gi into a new group with the same thread state */
static int split_group(int gi, W lanes) {
    int ni = -1;
    for (int k = 0; k < ngrp; k++) if (!grp[k].live) { ni = k; break; }
    if (ni < 0) { if (ngrp == 65) die("groups"); ni = ngrp++; }
    grp[ni] = grp[gi];
    grp[ni].mask = lanes; grp[ni].live = 1;
    grp[gi].mask &= ~lanes;
    return ni;
}
/* after the record: stop, or carry on with the next fault's first quiet walk */
static void next_fault(int gi) {
    Group *g = &grp[gi];
    if (!chain_check) { active &= ~g->mask; g->live = 0; return; }
    g->verify = 1; g->state = 0; g->pk = 0; g->step = G_PAT;
}
static void serial_end_state(int gi, W lanes, int row) {
    Group *g = &grp[gi];
    for (W t = lanes; t; t &= t - 1) {
        int l = __builtin_ctzll(t); W bit = (W)1 << l;
        if (g->state == 0) { rec_hard0[l] = (hit_hard & bit) != 0; first_[l] = row; }
        else { rec_hard1[l] = (hit_hard & bit) != 0; rec_end[l] = row; }
    }
    soft_any |= hit_soft & lanes;
    select_fault(lanes, 0);
}
static void group_run(int gi) {
    for (;;) {
        Group *g = &grp[gi];
        W m = g->mask & active;
        if (!m) { g->live = 0; return; }
        switch (g->step) {
        case G_START:
            g->state = 0; g->pk = 0; g->verify = 0;
            g->step = G_PAT;
            break;
        case G_PAT:
            if (bench_kind == 'P') {
                if (g->pk >= npat) {
                    for (W t = m; t; t &= t - 1) {
                        int l = __builtin_ctzll(t);
                        rec_hard0[l] = rec_hard1[l] = 0; first_[l] = 0;
                    }
                    soft_any |= hit_soft & m;
                    finish_lanes(g, m);
                    next_fault(gi);
                    if (!grp[gi].live) return;
                    break;
                }
                int pk = g->pk;
                g->off = prow[4 * pk + 3];
                g->quiet = 1;
                for (int i = 0; i < nregs; i++)
                    if (pd_known[pk][reg_idx[i]] == '1') store_reg(reg_node[i], pd_in[pk][reg_idx[i]] == '1', m);
                for (int j = 0; j < nforce; j++) force_node(force_node_id[j], -1, pd_load[pk][force_idx[j]] == '1', m);
                g->row = (int)prow[4 * pk]; g->to = (int)prow[4 * pk + 1]; g->phase = 0;
                g->step = G_WALK;
            } else {
                if (g->state == 2) {
                    for (W t = m; t; t &= t - 1) rec_soft[__builtin_ctzll(t)] = (soft_any >> __builtin_ctzll(t)) & 1;
                    finish_lanes(g, m);
                    next_fault(gi);
                    if (!grp[gi].live) return;
                    break;
                }
                g->quiet = 1;
                for (int i = 0; i < npre; i++) store_reg(pre_node[i], pre_val[i], m);
                g->row = pre_from[g->state]; g->to = pre_to[g->state]; g->off = 0; g->phase = 0;
                g->step = G_WALK;
            }
            break;
        case G_WALK:
            if (g->row < g->to) {
                Ev e = { 0, gi, E_THREAD, 0, 0 };
                int64_t w = rows_wait[g->row - g->off];
                if (w == 0) {           /* #0: schedule_inactive */
                    Slot *sl = slot_at(now);
                    qpush(&sl->iq, &sl->ilen, &sl->icap, e);
                } else sched_at(now + w, e);
                g->step = G_ROW; return;
            }
            if (g->phase == 0) {
                if (g->verify) die("chain check point not reached");
                if (bench_kind == 'P') {
                    for (int j = 0; j < nrel; j++) release_node(rel_node[j], -1, m);
                    select_fault(m, 1);
                    g->quiet = 0;
                    g->row = (int)prow[4 * g->pk + 1]; g->to = (int)prow[4 * g->pk + 2];
                } else {
                    select_fault(m, 1);
                    g->quiet = 0; g->checks = 0;
                    for (W t = m; t; t &= t - 1) errors_[__builtin_ctzll(t)] = 0;
                    hit_hard &= ~m; hit_soft &= ~m;
                    g->row = walk_from; g->to = walk_to;
                }
                g->phase = 1;
                break;
            }
            if (bench_kind == 'P') {
                int pk = g->pk;
                for (int j = 0; j < nobs; j++) {
                    if (pd_mask[pk][obs_idx[j]] != '1') continue;
                    W va, vb; read_net(obs_node[j], -1, &va, &vb);
                    do_check(g, va, vb, pd_exp[pk][obs_idx[j]] == '1');
                }
                W h = hit_hard & m;
                for (W t = h; t; t &= t - 1) { int l = __builtin_ctzll(t); rec_hard0[l] = rec_hard1[l] = 1; first_[l] = g->to; }
                soft_any |= hit_soft & h;
                select_fault(m, 0);
                g->pk++; g->step = G_PAT;
                if (h) {
                    finish_lanes(g, h);
                    if (h == m) { next_fault(gi); if (!grp[gi].live) return; break; }
                    int ni = split_group(gi, h);
                    next_fault(ni);
                    if (grp[ni].live) group_run(ni);
                }
            } else {
                serial_end_state(gi, m, g->row);
                g->state++; g->step = G_PAT;
            }
            break;
        case G_ROW: {
            if (chain_check && g->phase == 0 && g->row == g->to - 1 && (bench_kind == 'P' ? g->pk == 0 : g->state == 0)) {
                if (!g->verify) {
                    if (!snap_taken) take_snapshot(__builtin_ctzll(m));
                    if (state_diff(m)) die("lanes differ before any fault was injected");
                } else {
                    chain_bad |= state_diff(m);
                    chain_done |= m;
                    active &= ~m; g->live = 0;
                    return;
                }
            }
            apply_row(g, rows_ev[g->row - g->off]);
            W h = hit_hard & m;
            if (g->phase == 1 && h) {
                int left = g->row + 1;
                if (bench_kind == 'P') {
                    int first = left > g->to ? g->to : left;
                    for (W t = h; t; t &= t - 1) { int l = __builtin_ctzll(t); rec_hard0[l] = rec_hard1[l] = 1; first_[l] = first; }
                    soft_any |= hit_soft & h;
                    finish_lanes(g, h);
                    int ni = h == m ? gi : split_group(gi, h);
                    select_fault(h, 0);
                    next_fault(ni);
                    if (ni == gi) { if (!grp[gi].live) return; break; }
                    if (grp[ni].live) group_run(ni);
                    g = &grp[gi];
                } else if (h == m) {
                    g->row = left;
                    serial_end_state(gi, h, left);
                    g->state++; g->step = G_PAT;
                    break;
                } else {
                    /* the hit lanes leave the walk here; the rest keep walking */
                    int ni = split_group(gi, h);
                    grp[ni].row = left;
                    serial_end_state(ni, h, left);
                    grp[ni].state++; grp[ni].step = G_PAT;
                    group_run(ni);
                    g = &grp[gi];
                }
            }
            g->row++;
            g->step = G_WALK;
            break;
        }
        }
    }
}
static int all_done(void) { return !active; }

/* ------------------------------------------------------------------ loading */
static FILE *xopen(const char *p) { FILE *f = fopen(p, "r"); if (!f) die(p); return f; }
static void expect(FILE *f, const char *tag) { char b[64]; if (fscanf(f, "%63s", b) != 1 || strcmp(b, tag)) { fprintf(stderr, "want %s got %s\n", tag, b); die("format"); } }

typedef struct { char t; int n, p, v; int64_t big; } LEv;
static LEv *initl, *t0l; static int ninitl, nt0l;

static void load_net(const char *path) {
    FILE *f = xopen(path);
    int ver; expect(f, "FSIMNET"); if (fscanf(f, "%d", &ver) != 1) die("net");
    expect(f, "N"); if (fscanf(f, "%d", &N) != 1) die("net");
    kind = calloc(N, 1); fkind = calloc(N, 1); finit = calloc(N, 1);
    aux = calloc(N, sizeof(int64_t)); aux2 = calloc(N, sizeof(int)); sub = calloc(N, sizeof(int));
    for (int i = 0; i < N; i++) {
        int k, fk, fi, a2; long long a;
        if (fscanf(f, "%d %d %d %lld %d", &k, &fk, &fi, &a, &a2) != 5) die("node");
        kind[i] = (uint8_t)k; fkind[i] = (uint8_t)fk; finit[i] = (uint8_t)fi; aux[i] = a; aux2[i] = a2;
    }
    int tot; expect(f, "FANOUT"); if (fscanf(f, "%d", &tot) != 1) die("fanout");
    fo_s = calloc(N + 1, sizeof(int)); fo_d = calloc(tot ? tot : 1, sizeof(int)); fo_p = calloc(tot ? tot : 1, 1);
    int pos = 0;
    for (int i = 0; i < N; i++) {
        int c; if (fscanf(f, "%d", &c) != 1) die("fanout");
        fo_s[i] = pos;
        for (int j = 0; j < c; j++) { int d, p; if (fscanf(f, "%d %d", &d, &p) != 2) die("fanout"); fo_d[pos] = d; fo_p[pos] = (uint8_t)p; pos++; }
    }
    fo_s[N] = pos;
    expect(f, "INIT"); if (fscanf(f, "%d", &ninitl) != 1) die("init");
    initl = calloc(ninitl + 1, sizeof(LEv));
    for (int i = 0; i < ninitl; i++) {
        char t[4]; if (fscanf(f, "%3s", t) != 1) die("init");
        initl[i].t = t[0];
        if (t[0] == 'R' || t[0] == 'D' || t[0] == 'U') { if (fscanf(f, "%d", &initl[i].n) != 1) die("init"); }
        else if (t[0] == 'C') { if (fscanf(f, "%d %d", &initl[i].n, &initl[i].v) != 2) die("init"); }
        else if (t[0] == 'F') { long long v; if (fscanf(f, "%d %lld", &initl[i].n, &v) != 2) die("init"); initl[i].big = v; }
        else die("init kind");
    }
    expect(f, "T0"); if (fscanf(f, "%d", &nt0l) != 1) die("t0");
    t0l = calloc(nt0l + 1, sizeof(LEv));
    for (int i = 0; i < nt0l; i++) {
        char t[4]; if (fscanf(f, "%3s", t) != 1) die("t0");
        t0l[i].t = t[0];
        if (t[0] == 'S') { if (fscanf(f, "%d %d %d", &t0l[i].n, &t0l[i].p, &t0l[i].v) != 3) die("t0"); }
        else if (t[0] == 'X') { if (fscanf(f, "%d %d %d", &t0l[i].n, &t0l[i].p, &t0l[i].v) != 3) die("t0"); }
        else if (t[0] == 'W') { if (fscanf(f, "%d", &t0l[i].n) != 1) die("t0"); }
        else if (t[0] != 'M') die("t0 kind");
    }
    int nu; expect(f, "UDPS"); if (fscanf(f, "%d", &nu) != 1 || nu > 8) die("udps");
    for (int u = 0; u < nu; u++) {
        int np, len; if (fscanf(f, "%d %d", &np, &len) != 2) die("udp");
        udp_np[u] = np; udp_table[u] = malloc(len);
        char *s = malloc(len + 1); if (fscanf(f, "%s", s) != 1 || (int)strlen(s) != len) die("udp table");
        for (int j = 0; j < len; j++) udp_table[u][j] = (uint8_t)(s[j] - '0');
        free(s);
    }
    fclose(f);
}

static void setup_state(void) {
    in_a = calloc((size_t)N * 4, sizeof(W)); in_b = calloc((size_t)N * 4, sizeof(W)); pend = calloc(N, sizeof(W));
    f_a = calloc(N, sizeof(W)); f_b = calloc(N, sizeof(W)); f_ninit = calloc(N, sizeof(W));
    f_fprop = calloc(N, sizeof(W)); f_force_a = calloc(N, sizeof(W)); f_force_b = calloc(N, sizeof(W));
    f_forced = calloc(N, sizeof(W));
    cmp_bdef = calloc(N, 1); cmp_bval = calloc(N, sizeof(uint32_t));
    sx = calloc(N, sizeof(int));
    for (int i = 0; i < N; i++) sx[i] = kind[i] >= K_SDELAY && kind[i] != K_ISLAND ? nstr++ : -1;
    st_net = calloc((size_t)(nstr + 1) * 64, 1); st_out = calloc((size_t)(nstr + 1) * 64, 1);
    st_val = calloc((size_t)(nstr + 1) * 256, 1);
    st_have = calloc((size_t)(nstr + 1) * 4, sizeof(W)); st_outhave = calloc(nstr + 1, sizeof(W));
    for (int i = 0; i < N; i++) {
        /* functor inputs start at z; variables at x */
        for (int p = 0; p < 4; p++) { in_a[4 * i + p] = 0; in_b[4 * i + p] = ALL; }
        if (fkind[i]) {
            int c = finit[i]; /* 0,1,2=z,3=x */
            f_a[i] = (c & 1) ? ALL : 0; f_b[i] = (c & 2) ? ALL : 0; f_ninit[i] = ALL;
        }
        switch (kind[i]) {
        case K_MUXZ: sub[i] = nmux++; break;
        case K_DELAY: case K_FDELAY: case K_SDELAY: sub[i] = ndel++; break;
        case K_BUFIF1: case K_RNMOS:       /* their inputs read x until something arrives */
            for (int p = 0; p < 2; p++) { in_a[4 * i + p] = ALL; in_b[4 * i + p] = ALL; }
            break;
        case K_UDP: sub[i] = nudp++; break;
        case K_CMPEQ: cmp_undef++; break;
        case K_VARW: if (varw >= 0) die("two fault selectors"); varw = i; break;
        case K_CONCAT8: case K_ISLAND: if (ccnode >= 0) die("two vector nets"); ccnode = i; if (kind[i] == K_ISLAND) island = i; break;
        case K_PADNET: if (aux[i] < 0 || aux[i] > 7) die("pad bit"); isl_pad[aux[i]] = i; break;
        case K_VAR1: in_a[4 * i] = ALL; in_b[4 * i] = ALL; in_a[4 * i + 1] = ALL; break;
        default: break;
        }
    }
    for (int k = 0; k < 8; k++) { cc_a[k] = 0; cc_b[k] = ALL; ccf_a[k] = 0; ccf_b[k] = ALL; }
    mz_adef = calloc(nmux + 1, 1); mz_bdef = calloc(nmux + 1, 1);
    mz_aval = calloc(nmux + 1, 4); mz_bval = calloc(nmux + 1, 4);
    mzf_a = calloc((size_t)(nmux + 1) * 64, 4); mzf_b = calloc((size_t)(nmux + 1) * 64, 4);
    for (size_t i = 0; i < (size_t)(nmux + 1) * 64; i++) mzf_b[i] = 0xffffffffu;   /* z */
    mz_p0 = calloc(nmux + 1, sizeof(W)); mz_p1 = calloc(nmux + 1, sizeof(W)); mz_run = calloc(nmux + 1, sizeof(W));
    mzf_ninit = calloc(nmux + 1, sizeof(W));
    for (int i = 0; i <= nmux; i++) mzf_ninit[i] = ALL;
    dl_cur_a = calloc(ndel + 1, sizeof(W)); dl_cur_b = calloc(ndel + 1, sizeof(W));
    dl_init = calloc(ndel + 1, sizeof(W)); dl_slow = calloc(ndel + 1, sizeof(W));
    for (int i = 0; i <= ndel; i++) { dl_cur_a[i] = ALL; dl_cur_b[i] = ALL; dl_init[i] = ALL; }
    dl_rise = calloc((size_t)(ndel + 1) * 64, sizeof(int64_t)); dl_fall = calloc((size_t)(ndel + 1) * 64, sizeof(int64_t));
    dl_head = malloc(sizeof(int32_t) * (size_t)(ndel + 1) * 64); dl_tail = malloc(sizeof(int32_t) * (size_t)(ndel + 1) * 64);
    for (size_t i = 0; i < (size_t)(ndel + 1) * 64; i++) { dl_head[i] = -1; dl_tail[i] = -1; }
    for (int i = 0; i < N; i++) if (kind[i] == K_FDELAY || kind[i] == K_SDELAY) {
        dl_slow[sub[i]] = ALL;
        for (int l = 0; l < 64; l++) { dl_rise[(size_t)sub[i] * 64 + l] = aux[i]; dl_fall[(size_t)sub[i] * 64 + l] = aux2[i]; }
        if (kind[i] == K_SDELAY) memset(&st_out[(size_t)sx[i] * 64], strong(3), 64);
    }
    ud_state = calloc((size_t)(nudp + 1) * 64, 1); ud_out = calloc((size_t)(nudp + 1) * 64, 1);
    ud_pow = calloc(8, sizeof(int)); ud_pow[0] = 1; for (int p = 1; p < 8; p++) ud_pow[p] = ud_pow[p - 1] * 3;
    for (int i = 0; i < N; i++) if (kind[i] == K_UDP) {
        int x = sub[i], np = aux2[i], all2 = 0;
        if (np > 5) die("udp port count");
        for (int p = 0; p < np; p++) all2 += 2 * ud_pow[p];
        for (int l = 0; l < 64; l++) { ud_state[(size_t)x * 64 + l] = (uint8_t)all2; ud_out[(size_t)x * 64 + l] = 2; }
    }
    varw_pos = calloc(N, sizeof(int));
    nsel = varw >= 0 ? fo_s[varw + 1] - fo_s[varw] : 0;
    sel_pos_node = calloc(nsel + 1, sizeof(int)); sel_pos_const = calloc(nsel + 1, sizeof(uint32_t));
}

static int cmp_sel(const void *x, const void *y) {
    uint32_t a = sel_pos_const[*(const int *)x], b = sel_pos_const[*(const int *)y];
    return a < b ? -1 : a > b;
}
static void build_selector_index(void) {
    /* constant of each comparator = the WCONST feeding its port 1 */
    uint32_t *cval = calloc(N, sizeof(uint32_t));
    for (int i = 0; i < N; i++) if (kind[i] == K_WCONST)
        for (int k = fo_s[i]; k < fo_s[i + 1]; k++) if (kind[fo_d[k]] == K_CMPEQ) cval[fo_d[k]] = (uint32_t)aux[i];
    int *idx = calloc(nsel + 1, sizeof(int));
    uint32_t *tmpc = calloc(nsel + 1, sizeof(uint32_t)); int *tmpn = calloc(nsel + 1, sizeof(int));
    for (int j = 0; j < nsel; j++) {
        int c = fo_d[fo_s[varw] + j];
        varw_pos[c] = j; tmpn[j] = c; tmpc[j] = cval[c]; idx[j] = j;
    }
    uint32_t *save = sel_pos_const; sel_pos_const = tmpc;
    qsort(idx, nsel, sizeof(int), cmp_sel);
    sel_pos_const = save;
    for (int j = 0; j < nsel; j++) { sel_pos_node[j] = tmpn[idx[j]]; sel_pos_const[j] = tmpc[idx[j]]; }
    free(idx); free(tmpc); free(tmpn); free(cval);
}

static void read_faults(FILE *f) {
    char tag[32]; int c;
    if (fscanf(f, "%31s %d", tag, &c) != 2) die("fault selection");
    if (!strcmp(tag, "FAULTVAR")) return;            /* the selector node is in the network */
    if (strcmp(tag, "FAULTFORCE")) die("fault selection kind");
    int maxf = -1, *rf = calloc(c + 1, sizeof(int)), *rn = calloc(c + 1, sizeof(int)), *rb = calloc(c + 1, sizeof(int)), *rv = calloc(c + 1, sizeof(int));
    for (int i = 0; i < c; i++) {
        if (fscanf(f, "%d %d %d %d", &rf[i], &rn[i], &rb[i], &rv[i]) != 4 || rf[i] < 0 || rv[i] < 0 || rv[i] > 1) die("fault force");
        node_ok(rn[i]);
        if (rf[i] > maxf) maxf = rf[i];
    }
    nff = maxf + 1;
    ff_node = malloc(sizeof(int) * (nff + 1)); ff_bit = calloc(nff + 1, sizeof(int)); ff_val = calloc(nff + 1, sizeof(int));
    for (int i = 0; i <= nff; i++) ff_node[i] = -1;
    for (int i = 0; i < c; i++) { ff_node[rf[i]] = rn[i]; ff_bit[rf[i]] = rb[i]; ff_val[rf[i]] = rv[i]; }
    free(rf); free(rn); free(rb); free(rv);
}
/* one whitespace-separated token of any length; its length must be `want` ("-" for 0) */
static char *read_bits(FILE *f, int want) {
    size_t cap = 64, len = 0; char *b = malloc(cap); int c;
    while ((c = getc(f)) != EOF && isspace(c)) {}
    while (c != EOF && !isspace(c)) {
        if (len + 1 >= cap) b = realloc(b, cap *= 2);
        b[len++] = (char)c; c = getc(f);
    }
    b[len] = 0;
    if (want == 0 ? strcmp(b, "-") != 0 : (int)len != want) die("pattern data width");
    for (size_t i = 0; want && i < len; i++) if (b[i] != '0' && b[i] != '1') die("pattern data bit");
    return b;
}

static void load_bench(const char *path) {
    FILE *f = xopen(path);
    int ver; expect(f, "FSIMBENCH"); if (fscanf(f, "%d", &ver) != 1) die("bench");
    char kb[4]; expect(f, "KIND"); if (fscanf(f, "%3s", kb) != 1) die("kind"); bench_kind = kb[0];
    expect(f, "NIBBLES"); if (fscanf(f, "%d", &nnib) != 1 || nnib > 32) die("nib");
    for (int k = 0; k < nnib; k++) {
        char t[4];
        if (fscanf(f, "%d %3s %d %d %d", &nib[k].lo, t, &nib[k].node, &nib[k].bit, &nib[k].narms) != 5 || nib[k].narms > 4
            || nib[k].lo < 0 || nib[k].lo > 60) die("nib");
        node_ok(nib[k].node);
        nib[k].kind = t[0];
        for (int j = 0; j < nib[k].narms; j++) if (fscanf(f, "%d %d", &nib[k].code[j], &nib[k].val[j]) != 2) die("nib");
    }
    expect(f, "ROWS"); if (fscanf(f, "%d", &nrows) != 1) die("rows");
    rows_ev = calloc(nrows, sizeof(uint64_t)); rows_wait = calloc(nrows, sizeof(int64_t));
    for (int r = 0; r < nrows; r++) {
        unsigned long long e; long long w;
        if (fscanf(f, "%llx %lld", &e, &w) != 2) die("row");
        rows_ev[r] = e; rows_wait[r] = w;
    }
    if (bench_kind == 'S') {
        expect(f, "PRELOAD"); if (fscanf(f, "%d", &npre) != 1 || npre > 16) die("preload");
        for (int i = 0; i < npre; i++) { if (fscanf(f, "%d %d", &pre_node[i], &pre_val[i]) != 2) die("preload"); node_ok(pre_node[i]); }
        expect(f, "RANGES");
        if (fscanf(f, "%d %d %d %d %d %d", &pre_from[0], &pre_to[0], &pre_from[1], &pre_to[1], &walk_from, &walk_to) != 6) die("ranges");
        read_faults(f);
        fclose(f);
        return;
    }
    if (bench_kind != 'P') die("bench kind");
    expect(f, "PATTERNS"); if (fscanf(f, "%d", &npat) != 1) die("pat");
    prow = calloc((size_t)npat * 4, sizeof(int64_t));
    for (int i = 0; i < npat * 4; i++) { long long v; if (fscanf(f, "%lld", &v) != 1) die("prow"); prow[i] = v; }
    expect(f, "REGS"); if (fscanf(f, "%d", &nregs) != 1) die("regs");
    reg_idx = calloc(nregs + 1, sizeof(int)); reg_node = calloc(nregs + 1, sizeof(int));
    for (int i = 0; i < nregs; i++) {
        if (fscanf(f, "%d %d", &reg_idx[i], &reg_node[i]) != 2 || reg_idx[i] < 0 || reg_idx[i] >= nregs) die("regs");
        node_ok(reg_node[i]);
    }
    expect(f, "FORCES"); if (fscanf(f, "%d", &nforce) != 1) die("forces");
    force_idx = calloc(nforce + 1, sizeof(int)); force_node_id = calloc(nforce + 1, sizeof(int));
    for (int i = 0; i < nforce; i++) {
        if (fscanf(f, "%d %d", &force_idx[i], &force_node_id[i]) != 2 || force_idx[i] < 0 || force_idx[i] >= nforce) die("forces");
        node_ok(force_node_id[i]);
    }
    expect(f, "RELEASES"); if (fscanf(f, "%d", &nrel) != 1) die("rel");
    rel_node = calloc(nrel + 1, sizeof(int));
    for (int i = 0; i < nrel; i++) { if (fscanf(f, "%d", &rel_node[i]) != 1) die("rel"); node_ok(rel_node[i]); }
    expect(f, "OBSERVES"); if (fscanf(f, "%d", &nobs) != 1) die("obs");
    obs_idx = calloc(nobs + 1, sizeof(int)); obs_node = calloc(nobs + 1, sizeof(int));
    for (int i = 0; i < nobs; i++) {
        if (fscanf(f, "%d %d", &obs_idx[i], &obs_node[i]) != 2 || obs_idx[i] < 0 || obs_idx[i] >= nobs) die("obs");
        node_ok(obs_node[i]);
    }
    expect(f, "PDATA");
    pd_known = calloc(npat, sizeof(char *)); pd_in = calloc(npat, sizeof(char *)); pd_load = calloc(npat, sizeof(char *));
    pd_mask = calloc(npat, sizeof(char *)); pd_exp = calloc(npat, sizeof(char *));
    for (int k = 0; k < npat; k++) {
        pd_known[k] = read_bits(f, nregs); pd_in[k] = read_bits(f, nregs); pd_load[k] = read_bits(f, nforce);
        pd_mask[k] = read_bits(f, nobs); pd_exp[k] = read_bits(f, nobs);
    }
    read_faults(f);
    fclose(f);
}

/* ------------------------------------------------------------------ main loop */
static void run_event(Ev e) {
    W m = e.m & active;
    switch (e.type) {
    case E_RUN:
        if (!m) { pend[e.n] &= ~e.m; return; }
        if (kind[e.n] == K_MUXZ) mux_run(e.n, m);
        else if (kind[e.n] == K_CONCAT8) concat_run(e.n, m);
        else if (kind[e.n] == K_ISLAND) island_run(e.n, m);
        else gate_run(e.n, m);
        pend[e.n] &= ~e.m;
        break;
    case E_UDP: if (m) udp_run(e.n, m); break;
    case E_DELAY: if (m) { if (kind[e.n] == K_SDELAY) sdelay_run(e.n, m); else delay_run(e.n, m); } break;
    case E_THREAD: if (grp[e.n].live) group_run(e.n); break;
    default: die("event type");
    }
}

int main(int argc, char **argv) {
    if (argc > 1 && !strcmp(argv[1], "-c")) { chain_check = 1; argv++; argc--; }
    if (argc < 5) { fprintf(stderr, "usage: lane_fault_sim [-c] net.txt bench.txt first last | @ids start count\n"); return 2; }
    load_net(argv[1]);
    load_bench(argv[2]);
    if (argv[3][0] == '@') {
        /* @ids.txt start count: faults listed one per line */
        FILE *ids = xopen(argv[3] + 1);
        long start = atol(argv[4]), count = argc > 5 ? atol(argv[5]) : 64, idx = 0, v;
        nlanes = 0;
        while (fscanf(ids, "%ld", &v) == 1) {
            if (idx >= start && nlanes < count && nlanes < 64) fault_id[nlanes++] = (int)v;
            idx++;
        }
        fclose(ids);
        if (nlanes < 1) die("no faults selected");
        for (int l = nlanes; l < 64; l++) fault_id[l] = -1;
    } else {
        long first = atol(argv[3]), last = atol(argv[4]);
        nlanes = (int)(last - first + 1);
        if (nlanes < 1 || nlanes > 64) die("1..64 faults per pass");
        for (int l = 0; l < 64; l++) fault_id[l] = (int)(l < nlanes ? first + l : -1);
    }
    for (int l = 0; l < nlanes; l++) if (fault_id[l] < 0) die("fault ids must be >= 0");
    active = nlanes == 64 ? ALL : (((W)1 << nlanes) - 1);
    setup_state();
    if (varw >= 0) build_selector_index();
    else if (!nff) die("no fault selection in the bench");
    if (chain_check && (nmux || varw >= 0)) die("start-state check covers nets without selectable delays");
    W all = active;

    if (island >= 0) pend[island] = all;    /* its undriven wide port flags it before time 0 */

    /* initialisation list (schedule_simulate runs it before sim_started): one FIFO holding
       the compile-time entries in statement order; functors scheduled meanwhile join its tail */
    in_init = 1;
    for (int i = 0; i < ninitl; i++) {
        Ev ev = { all, i, E_INITL, 0, 0 };
        qpush(&initq, &init_len, &init_cap, ev);
    }
    while (init_head < init_len) {
        Ev ev = initq[init_head++];
        if (ev.type != E_INITL) { run_event(ev); continue; }
        LEv *e = &initl[ev.n];
        switch (e->t) {
        case 'R':
            if (kind[e->n] == K_VARW) { uint32_t v[64] = {0}; varw_store(v, 0, all); }
            else var1_store(e->n, all, all, all);
            break;
        case 'D': send1(e->n, all, all, all); break;             /* schedule_init_propagate(x) */
        case 'U': udp_run(e->n, all); break;                     /* schedule_functor at construction */
        case 'C': send1(e->n, (e->v & 1) ? all : 0, (e->v & 2) ? all : 0, all); break;
        case 'F': { uint32_t v[64]; for (int l = 0; l < 64; l++) v[l] = (uint32_t)e->big; varw_store(v, ALL, all); } break;
        }
    }
    in_init = 0;

    /* time-0 active list in compile order */
    now = 0;
    {
        Slot *s = slot_at(0);
        Slot tmp = *s; (void)tmp;
        for (int i = 0; i < nt0l; i++) {
            Ev ev = { all, t0l[i].n, 0, (uint8_t)t0l[i].p, (uint8_t)t0l[i].v };
            if (t0l[i].t == 'S') ev.type = E_SET;
            else if (t0l[i].t == 'X') ev.type = E_SET8;
            else if (t0l[i].t == 'W') ev.type = E_WSET;
            else { ev.type = E_THREAD; ev.n = 0; grp[0].mask = all; grp[0].live = 1; grp[0].step = G_START; ngrp = 1; }
            s = slot_at(0);
            qpush(&s->q, &s->len, &s->cap, ev);
        }
        if (island >= 0) { Ev ev = { all, island, E_RUN, 0, 0 }; sched_at(0, ev); }
    }
    while (nslots) {
        Slot *s = &slots[0];
        now = s->t;
        if (s->head == s->len && s->ilen) {
            /* active list empty: the inactive list becomes the active list */
            free(s->q);
            s->q = s->iq; s->len = s->ilen; s->cap = s->icap; s->head = 0;
            s->iq = NULL; s->ilen = s->icap = 0;
            continue;
        }
        if (s->head == s->len) {
            free(s->q);
            memmove(&slots[0], &slots[1], sizeof(Slot) * (nslots - 1));
            nslots--;
            continue;
        }
        Ev e = s->q[s->head++];
        if (e.type == E_SET) {
            W m = e.m & active;
            if (m) recv1(e.n, e.port, (e.val & 1) ? m : 0, (e.val & 2) ? m : 0, m);
        } else if (e.type == E_SET8) {
            uint8_t v[64]; memset(v, e.val, 64);
            recv8(e.n, e.port, v, e.m & active);
        } else if (e.type == E_WSET) {
            wset(e.n);
        } else run_event(e);
        if (all_done()) break;
    }
    if ((fin_mask & all) != all) die("a lane ended without its record");
    for (int l = 0; l < nlanes; l++) {
        int soft = bench_kind == 'P' ? (int)((soft_any >> l) & 1) : rec_soft[l];
        printf("FAULT_GRADE %d %d %d %d %ld %ld %ld\t%lld", fault_id[l], rec_hard0[l], rec_hard1[l], soft,
               first_[l], lane_checks[l], errors_[l], (long long)fin[l]);
        if (bench_kind == 'S') printf("\tend=%d", rec_end[l]);   /* the bench's `row` when it prints STIL_TIMED_REPLAY */
        if (chain_check) printf("\t%s", !((chain_done >> l) & 1) ? "chain=unchecked" : ((chain_bad >> l) & 1) ? "chain=differs" : "chain=same");
        printf("\n");
    }
    return 0;
}
