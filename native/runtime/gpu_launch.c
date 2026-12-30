// gpu fn and g.launch(f, n, args...): f for i = 0..n-1 (docs of the language, chapter 17).
// With the card (scar_gpum_vk), f is its SPIR-V (spirv/gpu_fn.py): it is recorded like a product and
// what it finds wrong comes back as the same panic in the next call that moves data or waits.
// Without it, or if that card cannot run f, a loop in C shared among the cores (gpu_threads.c), with
// the same checks and the same panics as the interpreter, that goes in order (_gpu_launch and _Launch):
//   - v[x] out of range is a panic (not with SCAR_FAST, like a Vec);
//   - a clash: in a GpuVec that f writes, a position written by one i cannot be read or written by
//     another i (they go at the same time and the result would depend on the order). Not checked with
//     SCAR_FAST, nor on the card;
//   - any panic inside says where: " (gpu fn f, line L, i = I)" (scar_panic_where).
//
// How the clashes are seen without losing the speed:
//   - where the compiler proved that there are none (gpu_fn.py, disjoint_params: f touches only v[i],
//     or v[4*i + c]), nothing is noted;
//   - the others have a tag per position: which i touched it and if it wrote, or that several read it.
//     The rule does not depend on the order, so neither does finding a clash. An atomic operation per
//     touch would cost more than most f, and an i almost always touches what is near it (in the same
//     proportion: with n rows, row i is around i * length / n): only the thread that owns that share of
//     the positions touches their first tags, so it does it with plain writes. The others touch the
//     second tags, with atomic ones, and note the position: at the end the two are compared there.
//   - what is not touched costs nothing: the tags are numbers that grow from one launch to the next, so
//     those of the ones before are told apart without cleaning them.
// If something fails, the message has to be the one of the first i that fails in order:
//   - without tags no i sees what another one does, and it is the lowest i that failed (the pieces before
//     it still run: one of them may fail too);
//   - with tags, what f wrote goes back to how it was (each thread notes what it replaces) and f runs
//     again in order, noting for each position who wrote it and the first two that read it
//     (scar_gpul_exact): that one gives the panic.
#include <setjmp.h>

typedef struct {
    ScarGpuVec *v;
    int written;
    int watched;                        // it has tags: the compiler could not prove that it has no clash
    int32_t *writer, *first, *second;   // running again in order; -1: nobody
} ScarGpulSeen;

// The positions of a GpuVec whose first tags are of this thread: from, from+1, ... (count)
typedef struct { uint32_t from, count; } ScarGpulHome;
#ifndef SCAR_GPUL_HOMES
#define SCAR_GPUL_HOMES 16   // looked at in every touch, so they are in the thread. The last one is always
#endif                       // empty: the GpuVec with tags from there on take the path of the others' positions

// What a thread notes in a launch with tags: the numbers that it replaced (to put them back) and the
// positions of other threads that it touched first (to compare their tags). Kept for the next one.
typedef struct { int32_t slot, x; uint32_t old; } ScarGpulNote;
typedef struct { _Alignas(128) ScarGpulNote *at; size_t n, cap; } ScarGpulNotes;   // (each thread, its own cache line)

typedef struct {
    int on;
    const char *fn;     // the gpu fn launched
    const char *file;   // the .scar of the statement, if it is not the main one
    int32_t line;       // the statement running (each gpu fn sets it; its wrapper restores it)
    int32_t i;
    uint32_t me;        // with tags, the one of this i: base + i * 2
    int nseen;
    ScarGpulSeen *seen;
    int exact;          // running again in order
    uint32_t base;      // the tags of this launch start here: a lower one is of a launch before
    uint32_t many;      // the tag of a position that several i read and nobody writes
    ScarGpulHome home[SCAR_GPUL_HOMES];   // by the home of each GpuVec with tags
    ScarGpulNotes *old, *away;  // of this thread
    jmp_buf *jump;      // running a piece: a panic comes back here
    char *msg;          // the panic of that piece; NULL: a clash
} ScarGpul;

static _Thread_local ScarGpul scar_gpul;

// The memory of the launch (with the card, also the copies in the CPU): at its end, or in a panic,
// that ends a task but not always the program.
static void scar_gpul_release(void) {
    scar_gpul.exact = 0;
    for (int q = 0; q < scar_gpul.nseen; q++) {
        ScarGpulSeen *s = &scar_gpul.seen[q];
        s->v->tags = NULL;
        s->v->slot = -1;
#if SCAR_GPU_VULKAN
        if (scar_gpum_vk) {
            free(s->v->host);
            s->v->host = NULL;
        }
#endif
        free(s->writer);
        free(s->first);
        free(s->second);
    }
    free(scar_gpul.seen);
    scar_gpul.seen = NULL;
    scar_gpul.nseen = 0;
}

// what a panic during a launch adds to its message
static char *scar_gpul_where(char *msg) {
    if (!scar_gpul.on) return msg;
    if (!scar_gpul.jump) {
        scar_gpul.on = 0;
        scar_gpul_release();
    }
    const char *file = scar_gpul.file;
    const char *fmt = SCAR_TR("%s (gpu fn %s, %s%sline %d, i = %d)", "%s (gpu fn %s, %s%slínea %d, i = %d)");
    // with malloc, not scar_aprintf (scar_malloc): the panic gives it back with free
    int n = snprintf(NULL, 0, fmt, msg, scar_gpul.fn, file ? file : "", file ? ", " : "", scar_gpul.line, scar_gpul.i);
    char *r = n < 0 ? NULL : malloc((size_t)n + 1);
    if (r) {   // without memory, at least what happened
        snprintf(r, (size_t)n + 1, fmt, msg, scar_gpul.fn, file ? file : "", file ? ", " : "", scar_gpul.line, scar_gpul.i);
        free(msg);
        msg = r;
    }
    if (scar_gpul.jump) {
        scar_gpul.msg = msg;
        longjmp(*scar_gpul.jump, 1);
    }
    return msg;
}

__attribute__((noinline, cold))
static void scar_gpul_range(int32_t x, int32_t n) {
    @@PANIC@@(SCAR_TR("index out of range: %d (length %d)", "índice fuera de rango: %d (longitud %d)"), x, n);
}

// Running again in order: who touched each position, for the message.
__attribute__((noinline, cold))
static void scar_gpul_exact(const ScarGpuVec *v, int32_t x, int write) {
    ScarGpulSeen *s = NULL;
    for (int k = 0; k < scar_gpul.nseen; k++)
        if (scar_gpul.seen[k].v == v) {
            s = &scar_gpul.seen[k];
            break;
        }
    if (!s || !s->written) return;   // nobody writes it: reading it from every i is fine
    int32_t i = scar_gpul.i, w = s->writer[x];
    if (w >= 0 && w != i) {
        if (write)
            @@PANIC@@(SCAR_TR("clash: i = %d writes position %d of a GpuVec and i = %d writes it too: on the card they "
                              "go at the same time and the result would change",
                              "choque: i = %d escribe la posición %d de un GpuVec e i = %d también la escribe: en la "
                              "tarjeta van a la vez y el resultado cambiaría"), w, x, i);
        @@PANIC@@(SCAR_TR("clash: i = %d writes position %d of a GpuVec and i = %d reads it too: on the card they "
                          "go at the same time and the result would change",
                          "choque: i = %d escribe la posición %d de un GpuVec e i = %d también la lee: en la "
                          "tarjeta van a la vez y el resultado cambiaría"), w, x, i);
    }
    if (write) {
        int32_t r = s->first[x];
        if (r >= 0 && r == i) r = s->second[x];
        if (r >= 0)
            @@PANIC@@(SCAR_TR("clash: i = %d reads position %d of a GpuVec and i = %d writes it: on the card they go "
                              "at the same time and the result would change",
                              "choque: i = %d lee la posición %d de un GpuVec e i = %d la escribe: en la tarjeta van a "
                              "la vez y el resultado cambiaría"), r, x, i);
        s->writer[x] = i;
    } else if (s->first[x] < 0) {
        s->first[x] = i;
    } else if (s->first[x] != i && s->second[x] < 0) {
        s->second[x] = i;
    }
}

// The tag of a position: base + i * 2, and + 1 if that i also wrote it; or many. base is even.
__attribute__((noinline, cold, noreturn))
static void scar_gpul_clash(void) {
    scar_gpul.msg = NULL;
    longjmp(*scar_gpul.jump, 1);
}

static void scar_gpul_no_memory(void);

static inline void scar_gpul_note(ScarGpulNotes *l, int32_t slot, int32_t x, uint32_t old) {
    if (__builtin_expect(l->n == l->cap, 0)) {
        size_t cap = l->cap ? l->cap * 2 : 1024;
        ScarGpulNote *more = realloc(l->at, cap * sizeof *more);
        if (!more) scar_gpul_no_memory();
        l->at = more;
        l->cap = cap;
    }
    l->at[l->n++] = (ScarGpulNote){ slot, x, old };
}

static inline uint32_t scar_gpul_bits_at(const ScarGpuVec *v, int32_t x);

// The tag after a touch by `me` (base + i * 2), or a clash
static inline uint32_t scar_gpul_next(uint32_t t, uint32_t me, uint32_t write) {
    if ((t | 1) == (me | 1)) return t | write;
    if (t < scar_gpul.base) return me | write;
    if (write || (t != scar_gpul.many && (t & 1))) scar_gpul_clash();
    return scar_gpul.many;
}

// A position of another thread
__attribute__((noinline))
static void scar_gpul_away(const ScarGpuVec *v, int32_t x, int write) {
    if (scar_gpul.exact) {
        scar_gpul_exact(v, x, write);
        return;
    }
    _Atomic uint32_t *at = (_Atomic uint32_t *)&v->tags[(size_t)v->n + (size_t)x];
    uint32_t t = atomic_load_explicit(at, memory_order_relaxed), next;
    do next = scar_gpul_next(t, scar_gpul.me, (uint32_t)write);
    while (next != t && !atomic_compare_exchange_weak_explicit(at, &t, next, memory_order_relaxed, memory_order_relaxed));
    if (t < scar_gpul.base) scar_gpul_note(scar_gpul.away, v->slot, x, 0);
    if (write && next != t) scar_gpul_note(scar_gpul.old, v->slot, x, scar_gpul_bits_at(v, x));
}

static inline void scar_gpul_tag(const ScarGpuVec *v, int32_t x, int write) {
    const ScarGpulHome *h = &scar_gpul.home[v->home];
    if (__builtin_expect((uint32_t)x - h->from < h->count, 1)) {
        uint32_t t = v->tags[x], next = scar_gpul_next(t, scar_gpul.me, (uint32_t)write);
        if (next != t) {
            v->tags[x] = next;
            if (write) scar_gpul_note(scar_gpul.old, v->slot, x, scar_gpul_bits_at(v, x));
        }
    } else {
        scar_gpul_away(v, x, write);
    }
}

// v[x] and v[x] = y in a gpu fn: f32, u32 and i32 are 4 bytes in the same place (gpu_types.c). Every gpu fn
// is compiled twice (gen_fn): with watch 1, for the launches with some GpuVec that may clash, and as f_free,
// with watch 0, for the ones where the compiler proved that none does: only the range is left to check, and
// the C compiler keeps no test of the tags in its loops.
// With tags, a clash may be seen after two threads went to the same number: then what they did is thrown
// away, but the access has to be atomic (a plain mov) for it to be defined.
typedef _Atomic uint32_t __attribute__((may_alias)) ScarGpulWord;
static inline uint32_t scar_gpul_bits_at(const ScarGpuVec *v, int32_t x) {
    return atomic_load_explicit((ScarGpulWord *)&v->host[x], memory_order_relaxed);
}
#define SCAR_GPUL_IN static inline __attribute__((always_inline, unused))
SCAR_GPUL_IN void scar_gpul_touch(const ScarGpuVec *v, int32_t x, int write, int watch) {
#ifndef SCAR_NO_INDEX_CHECK
    if (__builtin_expect((uint32_t)x >= (uint32_t)v->n, 0)) scar_gpul_range(x, v->n);
    if (!watch) return;
    if (v->tags) scar_gpul_tag(v, x, write);
    else if (write && v->slot >= 0 && !scar_gpul.exact)   // proved without clashes, in a launch that may have to be undone
        scar_gpul_note(scar_gpul.old, v->slot, x, scar_gpul_bits_at(v, x));
#else
    (void)v;
    (void)x;
    (void)write;
    (void)watch;
#endif
}
SCAR_GPUL_IN uint32_t scar_gpul_read(const ScarGpuVec *v, int32_t x, int watch) {
    scar_gpul_touch(v, x, 0, watch);
    if (watch && v->tags) return scar_gpul_bits_at(v, x);
    uint32_t w;
    memcpy(&w, &v->host[x], sizeof w);
    return w;
}
SCAR_GPUL_IN void scar_gpul_write(ScarGpuVec *v, int32_t x, uint32_t w, int watch) {
    scar_gpul_touch(v, x, 1, watch);
    if (watch && v->tags) atomic_store_explicit((ScarGpulWord *)&v->host[x], w, memory_order_relaxed);
    else memcpy(&v->host[x], &w, sizeof w);
}
SCAR_GPUL_IN float scar_gpul_f32_of(uint32_t w) {
    float r;
    memcpy(&r, &w, sizeof r);
    return r;
}
SCAR_GPUL_IN uint32_t scar_gpul_f32_bits(float y) {
    uint32_t w;
    memcpy(&w, &y, sizeof w);
    return w;
}
#define scar_gpul_get_f32(v, x) scar_gpul_f32_of(scar_gpul_read(v, x, 1))
#define scar_gpul_get_i32(v, x) ((int32_t)scar_gpul_read(v, x, 1))
#define scar_gpul_get_u32(v, x) scar_gpul_read(v, x, 1)
#define scar_gpul_set_f32(v, x, y) scar_gpul_write(v, x, scar_gpul_f32_bits(y), 1)
#define scar_gpul_set_i32(v, x, y) scar_gpul_write(v, x, (uint32_t)(y), 1)
#define scar_gpul_set_u32(v, x, y) scar_gpul_write(v, x, y, 1)
#define scar_gpul_free_get_f32(v, x) scar_gpul_f32_of(scar_gpul_read(v, x, 0))
#define scar_gpul_free_get_i32(v, x) ((int32_t)scar_gpul_read(v, x, 0))
#define scar_gpul_free_get_u32(v, x) scar_gpul_read(v, x, 0)
#define scar_gpul_free_set_f32(v, x, y) scar_gpul_write(v, x, scar_gpul_f32_bits(y), 0)
#define scar_gpul_free_set_i32(v, x, y) scar_gpul_write(v, x, (uint32_t)(y), 0)
#define scar_gpul_free_set_u32(v, x, y) scar_gpul_write(v, x, y, 0)

// a / b and a % b of i32 in a gpu fn: b is almost always a size, the same for every i, and dividing costs
// more than the rest of the position. The second time that a place of the program divides by the same b,
// it keeps m = ceil(2^s / b), and a / b is a * m >> s: exact for 0 <= a < 2^31 and 2 <= b, with
// s = 31 + ceil(log2 b) (m < 2^32, so it fits in 64 bits). The rest is divided as always.
typedef struct { int32_t b, last; uint32_t s; uint64_t m; } ScarGpulInv;

__attribute__((noinline, unused))
static void scar_gpul_inv_learn(int32_t b, ScarGpulInv *v) {
    if (b == v->last && b != v->b && b >= 2) {
        uint32_t s = 31;
        while (((uint64_t)1 << (s - 31)) < (uint64_t)b) s++;
        v->s = s;
        v->m = (((uint64_t)1 << s) + (uint64_t)b - 1) / (uint64_t)b;
        v->b = b;
    }
    v->last = b;
}
// whole: scar_idiv or scar_imod, that also has the panics. v->b starts at 0 and only learns a b of 2
// or more: b != 0 keeps a division by zero from taking the fast path (it gave 0 instead of the panic).
static inline __attribute__((unused)) int32_t scar_gpul_div(int32_t a, int32_t b, ScarGpulInv *v, int32_t (*whole)(int32_t, int32_t)) {
    if (__builtin_expect(b == v->b && b != 0 && a >= 0, 1)) return (int32_t)(((uint64_t)a * v->m) >> v->s);
    scar_gpul_inv_learn(b, v);
    return whole(a, b);
}
static inline __attribute__((unused)) int32_t scar_gpul_mod(int32_t a, int32_t b, ScarGpulInv *v, int32_t (*whole)(int32_t, int32_t)) {
    if (__builtin_expect(b == v->b && b != 0 && a >= 0, 1)) return a - (int32_t)(((uint64_t)a * v->m) >> v->s) * b;
    scar_gpul_inv_learn(b, v);
    return whole(a, b);
}

static void scar_gpul_no_memory(void) {
    @@PANIC@@("%s", SCAR_TR("gpu.launch: there is no memory to check the clashes",
                            "gpu.launch: no hay memoria para revisar los choques"));
}

#if SCAR_GPU_VULKAN
// The numbers of v from the card to v->host (up: back). It is not a call of the program: it does not
// count for SCAR_GPU_FAIL, which fails the same calls in the three sides.
static int scar_gpul_move(ScarGpuVec *v, int up) {
    size_t bytes = (size_t)v->n * sizeof(float);
    pthread_mutex_lock(&scar_gpum_lock);
    int r = scar_gpum_why[0] ? -1 : scar_gpum_answer(up ? scar_gpu_upload((ScarGpuBuffer *)v->buf, v->host, bytes)
                                                       : scar_gpu_download((ScarGpuBuffer *)v->buf, v->host, bytes));
    pthread_mutex_unlock(&scar_gpum_lock);
    return r;
}
#endif

// The gpu fn that a program launches: its name and, for the card, its SPIR-V and the C call that gives
// the panic of each of its checks (the same helpers as in the CPU: the messages are one).
typedef struct {
    const char *name;
    int32_t shared;          // in the CPU: with this many i, or more, it was worth more than one core
#if SCAR_GPU_VULKAN
    const uint32_t *spirv;   // NULL: it cannot be the same on the card, so it runs in the CPU
    size_t bytes;
    int n_vecs;
    void (*blame)(uint32_t site, uint32_t a, uint32_t b);
    ScarGpuProgram *program;
    int tried;
#endif
} ScarGpulCard;

// Can f be launched? In the interpreter's order: how many times, the Gpu closed, each GpuVec of this
// Gpu; 0 if the card already failed (the next call that moves data or waits says it) or there is
// nothing to do.
static int scar_gpul_ready(ScarGpu g, int32_t n, int k, ScarGpuVec **vs) {
    if (n < 0)
        @@PANIC@@(SCAR_TR("gpu.launch: how many times cannot be negative (%d)",
                          "gpu.launch: cuántas veces no puede ser negativo (%d)"), n);
    if (g != atomic_load(&scar_gpum_owner)) @@PANIC@@("%s", SCAR_TR("gpu.launch: the Gpu is closed", "gpu.launch: la Gpu está cerrada"));
    for (int j = 0; j < k; j++) scar_gpum_own(g, vs[j], "launch");
    return !scar_gpum_why[0] && n > 0;
}

#if SCAR_GPU_VULKAN
static inline __attribute__((unused)) float scar_gpul_f32(uint32_t bits) {
    float x;
    memcpy(&x, &bits, sizeof x);
    return x;
}

static inline __attribute__((unused)) uint32_t scar_gpul_bits(float x) {
    uint32_t bits;
    memcpy(&bits, &x, sizeof bits);
    return bits;
}

// What f found wrong on the card: the same panic as in the CPU, with its line and its i.
static void scar_gpul_look(void) {
    ScarGpuLaunchError e;
    pthread_mutex_lock(&scar_gpum_lock);
    int bad = scar_gpu_launch_error(&e);
    pthread_mutex_unlock(&scar_gpum_lock);
    if (!bad) return;
    const ScarGpulCard *c = e.tag;
    scar_panic_where = scar_gpul_where;
    scar_gpul.fn = c->name;
    scar_gpul.i = (int32_t)e.i;
    scar_gpul.nseen = 0;
    scar_gpul.on = 1;
    scar_trail_instead = (ScarFrame *)e.who;
    c->blame(e.site, e.a, e.b);
    @@PANIC@@(SCAR_TR("gpu.launch: a check failed on the card (%u, %u)", "gpu.launch: falló una comprobación en la tarjeta (%u, %u)"), e.a, e.b);
}

// The words where a launch leaves its arguments: the length of each GpuVec and then the rest. NULL if
// f does not run on this card, and then it runs in the CPU.
static uint32_t *scar_gpul_words(ScarGpulCard *c, int k, ScarGpuVec **vs, uint32_t n_args) {
    static uint32_t *words;
    static uint32_t cap;
    if (!c->tried) {
        c->tried = 1;
        if (c->spirv) {
#ifdef SCAR_NO_INDEX_CHECK
            int checked = 0;
#else
            int checked = 1;
#endif
            pthread_mutex_lock(&scar_gpum_lock);
            c->program = scar_gpu_launch_program(c->spirv, c->bytes, c->n_vecs, checked, c);
            pthread_mutex_unlock(&scar_gpum_lock);
            scar_gpum_look = scar_gpul_look;
        }
    }
    if (!c->program) return NULL;
    if (cap < (uint32_t)k + n_args) {
        uint32_t *more = realloc(words, ((size_t)k + n_args) * sizeof *words);
        if (!more) return NULL;
        words = more;
        cap = (uint32_t)k + n_args;
    }
    for (int j = 0; j < k; j++) words[j] = (uint32_t)vs[j]->n;
    return words;
}

// 1 if it was recorded (or the card failed: the next call that moves data or waits says it)
// A launch on the card that fails is seen later (the next call that moves data or waits), but its
// panic says where it was launched, as in the CPU: each launch keeps the chain of calls of that moment
// (scar_trail_copy), the same copy while the chain is the same. The card holds at most 4096 launches
// until it says how they went, and each one is seen right after its call: 8192 copies are enough.
#define SCAR_GPUL_CHAINS 8192
static ScarFrame *scar_gpul_chains[SCAR_GPUL_CHAINS];
static unsigned scar_gpul_n_chains;
static int scar_gpul_same_chain(const ScarFrame *a, const ScarFrame *b) {
    for (; a && b; a = a->prev, b = b->prev)
        if (a->info != b->info || a->line != b->line) return 0;
    return !a && !b;
}
static ScarFrame *scar_gpul_keep(void) {
    ScarFrame *now = scar_trail_copy();
    if (!now) return NULL;
    ScarFrame **last = &scar_gpul_chains[(scar_gpul_n_chains - 1) % SCAR_GPUL_CHAINS];
    if (scar_gpul_n_chains && *last && scar_gpul_same_chain(*last, now)) {
        free(now);
        return *last;
    }
    ScarFrame **slot = &scar_gpul_chains[scar_gpul_n_chains++ % SCAR_GPUL_CHAINS];
    free(*slot);
    *slot = now;
    return now;
}

static int scar_gpul_card(ScarGpulCard *c, int k, ScarGpuVec **vs, const uint32_t *words, uint32_t n_args, int32_t n) {
    ScarGpuBuffer *bufs[64];
    for (int j = 0; j < k; j++) bufs[j] = (ScarGpuBuffer *)vs[j]->buf;
    pthread_mutex_lock(&scar_gpum_lock);
    int r = scar_gpu_launch(c->program, bufs, words, (uint32_t)k + n_args, (uint32_t)n, scar_gpul_keep());
    (void)scar_gpum_answer(r);
    pthread_mutex_unlock(&scar_gpum_lock);
    scar_gpul_look();
    return r != SCAR_GPU_NO_MEMORY;
}
#endif

// ---- in the CPU ----

// f for i = from..to-1 (the C generated for each gpu fn that is launched)
typedef void (*ScarGpulBody)(const void *args, int32_t from, int32_t to);

typedef struct { ScarGpulSeen *seen; int nseen; } ScarGpulReady;

typedef struct {
    ScarGpulBody body;
    const void *args;
    const char *fn;
    int64_t n;
    const ScarGpulSeen *seen;   // with tags: its GpuVec (NULL: without)
    int nseen;
    int threads;
    atomic_int stop;
    pthread_mutex_t m;     // the lowest i that failed (n: none), and its panic (NULL: a clash)
    atomic_llong bad_i;
    char *bad;
} ScarGpulJob;

// One piece. 0 if something failed: scar_gpul.i and scar_gpul.msg say what.
static __attribute__((noinline)) int scar_gpul_piece(ScarGpulJob *j, int32_t from, int32_t to) {
    jmp_buf here;
    scar_gpul.jump = &here;
    if (setjmp(here) != 0) {
        scar_gpul.jump = NULL;
        return 0;
    }
    j->body(j->args, from, to);
    scar_gpul.jump = NULL;
    return 1;
}

// The i of a launch are split in as many shares as threads, always the same way. Each thread begins with
// its own, so launch after launch it works on the same positions, which are already in the cache of its
// core. Then it takes the ones that nobody began (their thread is busy or asleep), and at the end it helps
// with the ones that are not finished.
static struct { _Alignas(64) atomic_llong next; atomic_int taken; long long start, end; } scar_gpul_share[SCAR_GPUH_MAX];

// f for i = from..to-1
static void scar_gpul_do(ScarGpulJob *j, long long from, long long to) {
    if (scar_gpul_piece(j, (int32_t)from, (int32_t)to)) return;
    char *msg = scar_gpul.msg;
    pthread_mutex_lock(&j->m);
    if (scar_gpul.i < atomic_load_explicit(&j->bad_i, memory_order_relaxed)) {
        char *other = j->bad;
        j->bad = msg;
        msg = other;
        atomic_store_explicit(&j->bad_i, scar_gpul.i, memory_order_relaxed);
    }
    atomic_store_explicit(&j->stop, 1, memory_order_relaxed);
    pthread_mutex_unlock(&j->m);
    free(msg);
}

// The pieces that are left of share q
static void scar_gpul_run_share(ScarGpulJob *j, int q) {
    long long piece = j->n / (j->threads * 32LL) + 1, end = scar_gpul_share[q].end;
    while (atomic_load_explicit(&scar_gpul_share[q].next, memory_order_relaxed) < end) {
        long long from = atomic_fetch_add_explicit(&scar_gpul_share[q].next, piece, memory_order_relaxed);
        // after a failure, only what goes before it
        if (from >= end || from > atomic_load_explicit(&j->bad_i, memory_order_relaxed)) break;
        scar_gpul_do(j, from, from + piece < end ? from + piece : end);
    }
}

// The tags of the launches: the next one starts where this one ends, and when the numbers run out all of
// them are cleaned (scar_gpul_tags).
#ifndef SCAR_GPUL_FIRST
#define SCAR_GPUL_FIRST 2   // the tests build with one near the end, to see them run out
#endif
static uint32_t scar_gpul_base = SCAR_GPUL_FIRST;
static ScarGpulNotes scar_gpul_old[SCAR_GPUH_MAX], scar_gpul_far[SCAR_GPUH_MAX];

// This thread, before its part of the job: what it notes, and that no position is its own yet
static void scar_gpul_enter(ScarGpulJob *j, int who) {
    scar_gpul.fn = j->fn;
    scar_gpul.on = 1;
    if (!j->seen) return;
    scar_gpul.base = scar_gpul_base;
    scar_gpul.many = scar_gpul_base + (uint32_t)j->n * 2;
    scar_gpul.old = &scar_gpul_old[who];
    scar_gpul.away = &scar_gpul_far[who];
    memset(scar_gpul.home, 0, sizeof scar_gpul.home);
}

// The positions that go with the i from..to-1, in each GpuVec
static void scar_gpul_settle(ScarGpulJob *j, long long from, long long to) {
    for (int q = 0; j->seen && q < j->nseen; q++) {
        const ScarGpuVec *v = j->seen[q].v;
        if (!j->seen[q].watched || v->home == SCAR_GPUL_HOMES - 1) continue;
        long long len = v->n, a = len * from / j->n, b = len * to / j->n;
        scar_gpul.home[v->home] = (ScarGpulHome){ (uint32_t)a, (uint32_t)(b - a) };
    }
}

static void scar_gpul_help(void *job, int who) {
    ScarGpulJob *j = job;
    scar_gpul_enter(j, who);
    for (int k = 0; k < j->threads; k++) {
        int q = (who + k) % j->threads;
        if (atomic_exchange_explicit(&scar_gpul_share[q].taken, 1, memory_order_relaxed)) continue;
        // the first tags of its positions are of whoever takes it, until the end of the launch
        scar_gpul_settle(j, scar_gpul_share[q].start, scar_gpul_share[q].end);
        scar_gpul_run_share(j, q);
    }
    scar_gpul_settle(j, 0, 0);
    for (int k = 1; k < j->threads; k++) scar_gpul_run_share(j, (who + k) % j->threads);
    scar_gpul.on = 0;
}

#ifndef SCAR_GPUL_ALONE_NS
#define SCAR_GPUL_ALONE_NS 20000   // the tests build with 0: every launch is shared
#endif

// body for i = 0..n-1, among the cores if there is work for them; 1 if they worked on it. *shared: with how many it was worth it
// (0: not known yet); the launcher starts alone and, if it is not ending soon, calls the others.
static int scar_gpul_split(ScarGpulJob *j, int32_t *shared) {
    int many = 0;
    long long from = 0;
    j->threads = scar_gpuh_count();
    atomic_init(&j->stop, 0);
    atomic_init(&j->bad_i, j->n);
    j->bad = NULL;
    pthread_mutex_init(&j->m, NULL);
    int64_t start_ns = scar_gpuh_now();
    if (j->threads == 1 || j->n == 1 || (SCAR_GPUL_ALONE_NS && (!*shared || j->n < *shared))) {
        int64_t until = start_ns + SCAR_GPUL_ALONE_NS;
        long long piece = j->threads == 1 ? j->n : 1;   // an i may be a point or a whole row
        scar_gpul_enter(j, 0);
        scar_gpul_settle(j, 0, j->n);   // no other thread is working on it: every position is of this one
        while (from < j->n && !atomic_load_explicit(&j->stop, memory_order_relaxed)) {
            long long to = from + piece < j->n ? from + piece : j->n;
            scar_gpul_do(j, from, to);
            from = to;
            piece *= 2;
            if (j->threads > 1 && scar_gpuh_now() > until) {
                if (!*shared || j->n < *shared) *shared = (int32_t)j->n;   // the next one, among all from the start
                break;
            }
        }
        scar_gpul.on = 0;
    }
    if (from < j->n && !atomic_load(&j->stop)) {
        if (!*shared || j->n < *shared) *shared = (int32_t)j->n;
        for (int k = 0; k < j->threads; k++) {
            long long start = j->n * k / j->threads;
            atomic_init(&scar_gpul_share[k].next, start < from ? from : start);
            atomic_init(&scar_gpul_share[k].taken, 0);
            scar_gpul_share[k].start = start;
            scar_gpul_share[k].end = j->n * (k + 1) / j->threads;
        }
        scar_gpuh_open(scar_gpul_help, j);
        scar_gpul_help(j, 0);
        scar_gpuh_close();
        many = 1;
        // so little work that waking up the others was not worth it
        if (SCAR_GPUL_ALONE_NS && scar_gpuh_now() - start_ns < SCAR_GPUL_ALONE_NS / 2) *shared = j->n < INT32_MAX ? (int32_t)j->n + 1 : 0;
    }
    pthread_mutex_destroy(&j->m);
    return many;
}

// The memory of the tags, kept for the next launch: asking the system for it each time costs as much as
// the launch. New memory is all 0, that is, tags of a launch before.
static struct { uint32_t *p; size_t n; } *scar_gpul_kept;
static int scar_gpul_nkept;

static uint32_t *scar_gpul_tags(int k, size_t n) {
    if (k >= scar_gpul_nkept) {
        void *more = realloc(scar_gpul_kept, (size_t)(k + 1) * sizeof *scar_gpul_kept);
        if (!more) scar_gpul_no_memory();
        scar_gpul_kept = more;
        memset(scar_gpul_kept + scar_gpul_nkept, 0, (size_t)(k + 1 - scar_gpul_nkept) * sizeof *scar_gpul_kept);
        scar_gpul_nkept = k + 1;
    }
    if (scar_gpul_kept[k].n < n) {
        free(scar_gpul_kept[k].p);
        scar_gpul_kept[k].p = calloc(n, sizeof(uint32_t));
        scar_gpul_kept[k].n = scar_gpul_kept[k].p ? n : 0;
        if (!scar_gpul_kept[k].p) scar_gpul_no_memory();
    }
    return scar_gpul_kept[k].p;
}

// g.close()
static void scar_gpul_closing(void) {
    scar_gpuh_end();
    for (int k = 0; k < scar_gpul_nkept; k++) free(scar_gpul_kept[k].p);
    free(scar_gpul_kept);
    scar_gpul_kept = NULL;
    scar_gpul_nkept = 0;
    for (int k = 0; k < SCAR_GPUH_MAX; k++) {
        free(scar_gpul_old[k].at);
        free(scar_gpul_far[k].at);
        scar_gpul_old[k] = scar_gpul_far[k] = (ScarGpulNotes){ 0 };
    }
}

// Before a launch with tags of n i: the numbers for its tags, and nothing noted
static void scar_gpul_prepare(int64_t n) {
    if ((uint64_t)scar_gpul_base + (uint64_t)n * 2 + 2 > 0xffffffffu) {
        for (int k = 0; k < scar_gpul_nkept; k++) memset(scar_gpul_kept[k].p, 0, scar_gpul_kept[k].n * sizeof(uint32_t));
        scar_gpul_base = 2;
    }
    for (int k = 0; k < scar_gpuh_count(); k++) {
        scar_gpul_old[k].n = scar_gpul_far[k].n = 0;
    }
}

// After it: does what a thread did in the positions of another clash with what that one did there? The
// notes of the threads from..to-1.
typedef struct { const ScarGpulSeen *seen; uint32_t base, many; } ScarGpulCompare;
static void scar_gpul_compare(const void *args, int32_t from, int32_t to) {
    const ScarGpulCompare *c = args;
    const uint32_t base = c->base, many = c->many;
    for (int32_t k = from; k < to; k++)
        for (size_t e = 0; e < scar_gpul_far[k].n; e++) {
            ScarGpulNote at = scar_gpul_far[k].at[e];
            const ScarGpuVec *v = c->seen[at.slot].v;
            uint32_t t = v->tags[at.x], u = v->tags[(size_t)v->n + (size_t)at.x];
            if (t < base || (t != many && u != many && (t | 1) == (u | 1))) continue;
            if ((t != many && (t & 1)) || (u != many && (u & 1))) scar_gpul_clash();
        }
}

// What the launch wrote, back to how it was. A position that no other i touches may be noted several times:
// the first one, the last to go back, is the good one.
static void scar_gpul_undo(const ScarGpulSeen *seen) {
    for (int k = 0; k < scar_gpuh_count(); k++)
        for (size_t e = scar_gpul_old[k].n; e-- > 0;) {
            ScarGpulNote at = scar_gpul_old[k].at[e];
            memcpy(&seen[at.slot].v->host[at.x], &at.old, sizeof at.old);
        }
}

// The launch: k GpuVec (vs), which ones f writes and in which ones the compiler proved no clash. body and
// free_body are the two versions of f (scar_gpul_read).
static void scar_gpul_cpu(ScarGpulCard *c, int k, ScarGpuVec **vs, const unsigned char *written,
                          const unsigned char *proved, ScarGpulBody body, ScarGpulBody free_body, const void *args,
                          int32_t n) {
    ScarGpulSeen *seen = calloc((size_t)k + 1, sizeof *seen);
    if (!seen) scar_gpul_no_memory();
    int m = 0;
    for (int j = 0; j < k; j++) {   // the same GpuVec may come twice: one entry, written if any says so
        int at = -1;
        for (int q = 0; q < m; q++)
            if (seen[q].v == vs[j]) at = q;
        if (at < 0) {
            at = m++;
            seen[at].v = vs[j];
        } else {
            seen[at].watched = 1;   // what was proved is that each parameter does not clash with itself
        }
        seen[at].written |= written[j];
        seen[at].watched |= !proved[j];
    }
    int watched = 0;
    for (int q = 0; q < m; q++) {
        ScarGpuVec *v = seen[q].v;
#ifdef SCAR_NO_INDEX_CHECK
        seen[q].watched = 0;
#else
        seen[q].watched = seen[q].watched && seen[q].written && v->n > 0;
#endif
        watched |= seen[q].watched;
#if SCAR_GPU_VULKAN
        if (scar_gpum_vk) {   // this card cannot run f: the numbers come to the CPU
            v->host = calloc(v->n ? (size_t)v->n : 1, sizeof(float));
            if (!v->host) scar_gpul_no_memory();
            if (scar_gpul_move(v, 0) != 0) {
                // the card failed: nothing is done, and the next call that moves data or waits says it
                for (int z = 0; z <= q; z++) {
                    free(seen[z].v->host);
                    seen[z].v->host = NULL;
                }
                free(seen);
                return;
            }
        }
#endif
    }
    scar_gpum_closing = scar_gpul_closing;
    scar_panic_where = scar_gpul_where;
    ScarGpulJob j = { .fn = c->name, .body = watched ? body : free_body, .args = args, .n = n };
    if (watched) {
        scar_gpul_prepare(n);
        int used = 0;
        for (int q = 0; q < m; q++) {
            if (seen[q].watched) {
                seen[q].v->home = used < SCAR_GPUL_HOMES - 1 ? used : SCAR_GPUL_HOMES - 1;
                seen[q].v->tags = scar_gpul_tags(used++, 2 * (size_t)seen[q].v->n);
            }
            if (seen[q].written) seen[q].v->slot = q;
        }
        j.seen = seen;
        j.nseen = m;
    }
    scar_gpul.seen = NULL;
    scar_gpul.nseen = 0;
    scar_gpul.file = NULL;
    scar_gpul.line = 0;
    if (watched && n > INT32_MAX - 4) {   // there are no tags for so many: in order
        atomic_init(&j.stop, 1);
        j.bad = NULL;
    } else if (scar_gpul_split(&j, &c->shared) && watched && !atomic_load(&j.stop)) {
        static int32_t shared;
        size_t notes = 0;
        for (int k = 0; k < j.threads; k++) notes += scar_gpul_far[k].n;
        shared = notes > 50000 ? 1 : INT32_MAX;   // a few are not worth waking up the others
        ScarGpulCompare all = { seen, scar_gpul_base, scar_gpul_base + (uint32_t)n * 2 };
        ScarGpulJob after = { .fn = c->name, .body = scar_gpul_compare, .args = &all, .n = j.threads };
        scar_gpul_split(&after, &shared);
        atomic_store(&j.stop, atomic_load(&after.stop));
    }
    if (watched && n <= INT32_MAX - 4) scar_gpul_base += (uint32_t)n * 2 + 2;
    scar_gpul.seen = seen;
    scar_gpul.nseen = m;
    if (atomic_load(&j.stop) && !watched) {
        scar_gpul_release();
        @@PANIC@@_own(j.bad);
    }
    if (atomic_load(&j.stop)) {
        free(j.bad);
        scar_gpul_undo(seen);
        for (int q = 0; q < m; q++) {
            ScarGpulSeen *s = &seen[q];
            size_t bytes = (size_t)s->v->n * 4;
            if (!s->watched) continue;
            s->writer = malloc(bytes);
            s->first = malloc(bytes);
            s->second = malloc(bytes);
            if (!s->writer || !s->first || !s->second) scar_gpul_no_memory();
            memset(s->writer, 0xff, bytes);
            memset(s->first, 0xff, bytes);
            memset(s->second, 0xff, bytes);
        }
        scar_gpul.on = 1;
        scar_gpul.exact = 1;
        memset(scar_gpul.home, 0, sizeof scar_gpul.home);
        body(args, 0, n);
        scar_gpul.on = 0;
    }
#if SCAR_GPU_VULKAN
    // if the card fails it is kept, and the next call that moves data or waits says it
    for (int q = 0; q < m; q++)
        if (scar_gpum_vk && seen[q].written) (void)scar_gpul_move(seen[q].v, 1);
#endif
    scar_gpul_release();
}
