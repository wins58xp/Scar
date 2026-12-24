// SCAR_POOL_MIN_SHIFT/MAX_SHIFT/NUM_CLASSES and scar_pool_freelist: in ScarThread (tls.c)
typedef struct ScarPoolNode { struct ScarPoolNode *next; } ScarPoolNode;

@@SCAR_POOL_CLEANUP@@
// Pool allocator for small short-lived objects: strings returned
// by scar_str_concat/scar_str_index, buffers of scar_fmt_*/
// scar_repr_str, and the error messages (fixed 256 bytes) of the
// file/network/pipe/int() Result_*_Err. Bench 48 (parser) showed that
// the digit-by-digit pattern of a_str() does tens of millions of
// malloc()/free() of 2-16 bytes -- C++ does not suffer from this because
// std::string has SSO; here we avoid the same cost by recycling
// blocks by size class instead of going to the system allocator
// on every concat/index. Each block has a header of one size_t with
// its class (or SIZE_MAX if it went past SCAR_POOL_MAX_SHIFT and fell back to
// a real malloc()) -- scar_free() reads it to know which freelist to
// return it to, so it must NEVER be called with a pointer that did not
// come from scar_malloc(). The freelist is _Thread_local (one
// per pthread, without locks); scar_pool_touch_thread() (see above)
// registers the current thread the first time it goes through here so that
// its freelist is emptied with a real free() when the thread ends, instead
// of being left orphaned.
//
// 'inline' here (and in scar_free/scar_idiv/scar_str_index/
// scar_str_concat below) is the second half of the pool fix:
// without the hint, gcc -O2 was not inlining them despite being 'static'
// (they are a few lines with a branch, just below the inliner's default
// threshold) -- each scar_malloc()/scar_free() was still
// a real function call, not just the freelist push/pop. Measured
// on bench 48 (parser/tokenizer): adding 'inline' to these 5
// functions cut the run time by an additional ~30% over the pool
// alone, without changing any result of the 46-example suite
// (same stdout, same exit code) -- it does not touch semantics, it only asks
// gcc to go ahead and inline what it already could.
// The struct blocks (blk.c) come from the same lists, with their own
// header.
// Under ASan/TSan the pool is turned off: each scar_free() is a real free(),
// so the sanitizer sees a use-after-free or a double free on
// a str or a struct (with the pool, the block goes back to the freelist and for
// ASan it is still valid memory). Same header (tag SIZE_MAX).
#if defined(__SANITIZE_ADDRESS__) || defined(__SANITIZE_THREAD__)
#define SCAR_POOL_OFF 1
#endif
// The cap of each free list (bubble design).
// Without a cap, the list of a thread that releases more than it asks for grows
// forever: one task builds the structs it sends through a channel and another one, on another
// thread, releases them (bench/bubble/full.scar with SCAR_TASKS=threads: 314.8 MB
// against 2.3 MB). With the list full, the block being released goes back to the
// system with free(), as before the pool. -DSCAR_POOL_CAP=N changes it at
// compile time, for measuring.
#ifndef SCAR_POOL_CAP
#define SCAR_POOL_CAP 1024
#endif

// The size class of a block of 'total' bytes (header included), or
// -1 if it fits in none (or the pool is turned off): that one goes to malloc().
static inline int scar_pool_class(size_t total) {
#ifdef SCAR_POOL_OFF
    (void)total;
    return -1;
#else
    size_t cap = (size_t)1 << SCAR_POOL_MIN_SHIFT;
    int idx = 0;
    while (cap < total && idx < SCAR_POOL_NUM_CLASSES - 1) {
        cap <<= 1;
        idx++;
    }
    return cap < total ? -1 : idx;
#endif
}

@@SCAR_POOL_DEPOT@@
#if defined(SCAR_POOL_DEPOT) && !defined(SCAR_POOL_OFF) && SCAR_POOL_CAP >= 2
// The depot and the magazines.
// With several threads, each thread keeps per class two lists of up to
// SCAR_POOL_BATCH blocks (half the cap): the "loaded" one, where blocks are taken from and
// left in, and the "previous" one, full or empty (Bonwick and Adams' magazines,
// 2001). When the loaded one fills up, it becomes the previous one; if the previous one
// was already full, that one goes whole to a shared depot per class as a
// batch. When the loaded one runs empty, it takes the previous one if it is full, and otherwise a
// batch from the depot; only if there is none either, the block comes from the system. Passing
// a batch never walks the blocks: it is moving a pointer. It is the case of a
// task that builds structs and another one, on another thread, that releases them
// (bench/bubble/full.scar): the blocks go around without going through
// malloc/free. The depot also has a cap (SCAR_POOL_DEPOT_BATCHES batches
// per class): a batch that does not fit goes back to the system, so memory stays
// bounded (each thread keeps at most SCAR_POOL_CAP blocks per class between
// its two lists, as before). The lock is a spin lock and is taken once per
// batch, not per block. Inside a batch the blocks are linked by next;
// the first one of each batch keeps the next batch in its second word (every
// block has at least 16 bytes).
#include <stdatomic.h>
#ifndef SCAR_POOL_DEPOT_BATCHES
#define SCAR_POOL_DEPOT_BATCHES 4
#endif
#define SCAR_POOL_BATCH (SCAR_POOL_CAP / 2)
typedef struct { atomic_flag lock; ScarPoolNode *batches; int n; } ScarPoolDepot;
static ScarPoolDepot scar_pool_depot[SCAR_POOL_NUM_CLASSES];
static inline void scar_pool_depot_take_lock(ScarPoolDepot *d) {
    while (atomic_flag_test_and_set_explicit(&d->lock, memory_order_acquire)) {
#if defined(__x86_64__) || defined(__i386__)
        __builtin_ia32_pause();
#endif
    }
}
static inline void scar_pool_depot_release_lock(ScarPoolDepot *d) {
    atomic_flag_clear_explicit(&d->lock, memory_order_release);
}
#define SCAR_POOL_BATCH_NEXT(node) (((ScarPoolNode **)(node))[1])

// This thread's loaded list is empty: takes the previous one if it is full, or a batch
// from the depot. Returns the first block of the new loaded list, or NULL.
static inline ScarPoolNode *scar_pool_reload(int idx) {
    if (scar_pool_prev_n[idx] > 0) {
        scar_pool_freelist[idx] = scar_pool_prev[idx];
        scar_pool_n[idx] = scar_pool_prev_n[idx];
        scar_pool_prev[idx] = NULL;
        scar_pool_prev_n[idx] = 0;
        return scar_pool_freelist[idx];
    }
    ScarPoolDepot *d = &scar_pool_depot[idx];
    scar_pool_depot_take_lock(d);
    ScarPoolNode *batch = d->batches;
    if (batch != NULL) {
        d->batches = SCAR_POOL_BATCH_NEXT(batch);
        d->n--;
    }
    scar_pool_depot_release_lock(d);
    if (batch == NULL) return NULL;
    // this thread's lists now have blocks: they must be emptied when it ends
    scar_pool_touch_thread();
    scar_pool_freelist[idx] = batch;
    scar_pool_n[idx] = SCAR_POOL_BATCH;
    return batch;
}

// This thread's loaded list filled up: it becomes the previous one. If the previous one
// was already full, it goes whole to the depot (or to the system, if that is full).
static inline void scar_pool_unload(int idx) {
    ScarPoolNode *batch = scar_pool_prev_n[idx] > 0 ? scar_pool_prev[idx] : NULL;
    scar_pool_prev[idx] = scar_pool_freelist[idx];
    scar_pool_prev_n[idx] = scar_pool_n[idx];
    scar_pool_freelist[idx] = NULL;
    scar_pool_n[idx] = 0;
    if (batch == NULL) return;
    ScarPoolDepot *d = &scar_pool_depot[idx];
    scar_pool_depot_take_lock(d);
    int fits = d->n < SCAR_POOL_DEPOT_BATCHES;
    if (fits) {
        SCAR_POOL_BATCH_NEXT(batch) = d->batches;
        d->batches = batch;
        d->n++;
    }
    scar_pool_depot_release_lock(d);
    if (!fits) {
        while (batch != NULL) {
            ScarPoolNode *sig = batch->next;
            free(batch);
            batch = sig;
        }
    }
}

// The slow paths go apart (noinline), so that scar_pool_take and
// scar_pool_put, which are copied into every place that takes or releases a text, a
// struct or a Vec, keep the same code as without the depot: with the slow
// path inside, bench/channels/large_messages ran 6 % slower even though it never
// went through the depot (4.9).
static __attribute__((noinline)) void *scar_pool_take_slow(int idx) {
    ScarPoolNode *node = scar_pool_reload(idx);
    if (node != NULL) {
        scar_pool_freelist[idx] = node->next;
        scar_pool_n[idx]--;
        return (void *)node;
    }
    return malloc((size_t)1 << (SCAR_POOL_MIN_SHIFT + idx));
}
static __attribute__((noinline)) void scar_pool_stop_slow(void *base, int idx) {
    scar_pool_unload(idx);
    ScarPoolNode *node = (ScarPoolNode *)base;
    node->next = NULL;
    scar_pool_freelist[idx] = node;
    scar_pool_n[idx] = 1;
}
#define SCAR_POOL_WITH_DEPOT 1
#endif

// A raw block of class idx: the first one of this thread's free list;
// if it is empty, from the previous one or from a depot batch (with tasks); if
// there is none either, a new one from the system.
static inline void *scar_pool_take(int idx) {
    ScarPoolNode *node = scar_pool_freelist[idx];
    if (__builtin_expect(node != NULL, 1)) {
        scar_pool_freelist[idx] = node->next;
        scar_pool_n[idx]--;
        return (void *)node;
    }
#ifdef SCAR_POOL_WITH_DEPOT
    return scar_pool_take_slow(idx);
#else
    return malloc((size_t)1 << (SCAR_POOL_MIN_SHIFT + idx));
#endif
}

// Returns a raw block of class idx to this thread's free list.
// With tasks, a full list (SCAR_POOL_BATCH) becomes the previous one and the
// full previous one goes to the depot; without tasks (a single thread), with the list at the
// cap the block goes back to the system.
// (scar_pool_touch_thread() goes here and not in scar_pool_take(): a thread that
// never left a block has no list to empty when it ends.)
static inline void scar_pool_put(void *base, int idx) {
@@SCAR_POOL_TOUCH@@#ifdef SCAR_POOL_WITH_DEPOT
    if (__builtin_expect(scar_pool_n[idx] >= SCAR_POOL_BATCH, 0)) {
        scar_pool_stop_slow(base, idx);
        return;
    }
#else
    if (scar_pool_n[idx] >= SCAR_POOL_CAP) {
        free(base);
        return;
    }
#endif
    ScarPoolNode *node = (ScarPoolNode *)base;
    node->next = scar_pool_freelist[idx];
    scar_pool_freelist[idx] = node;
    scar_pool_n[idx]++;
}

static inline void *scar_malloc(size_t n) {
    size_t total = n + sizeof(size_t);
    int idx = scar_pool_class(total);
    size_t *base = idx < 0 ? malloc(total) : scar_pool_take(idx);
    base[0] = (size_t)idx;
    return (void *)(base + 1);
}

static inline void scar_free(void *p) {
    if (p == NULL) return;
    /*SCAR_STRC_FREE*/
    size_t *base = (size_t *)p - 1;
    if (base[0] == (size_t)-1) {
        free(base);
        return;
    }
    scar_pool_put(base, (int)base[0]);
}

// The Vec buffers come from the same lists: they used to go to
// glibc's malloc/realloc/free, and in a program with two regions that was
// some 23 million calls per run, many released on a thread other than
// the one that asked for them; that fight inside glibc put the threads to sleep (both
// task modes). The header is 16 bytes, not 8: that way the data
// stays aligned to 16 like malloc's. It keeps the class, or SIZE_MAX if
// the buffer comes from a direct malloc (bigger than the largest class, or the pool
// turned off under ASan/TSan). A buffer of class idx leaves room for
// 2^(MIN+idx) - 16 bytes, and the Vec uses all that room as its capacity.
#define SCAR_VBUF_HDR 16

// A buffer for at least n bytes; in *usable, how many really fit.
static inline void *scar_vbuf_get(size_t n, size_t *usable) {
    size_t total = n + SCAR_VBUF_HDR;
    int idx = scar_pool_class(total);
    size_t *base;
    if (idx < 0) {
        base = malloc(total);
        *usable = n;
    } else {
        base = scar_pool_take(idx);
        *usable = ((size_t)1 << (SCAR_POOL_MIN_SHIFT + idx)) - SCAR_VBUF_HDR;
    }
    if (base == NULL) {
        fputs(SCAR_TR("out of memory\n", "sin memoria\n"), stderr);
        abort();
    }
    base[0] = (size_t)idx;
    return (unsigned char *)base + SCAR_VBUF_HDR;
}

static inline void scar_vbuf_release(void *p) {
    if (p == NULL) return;
    size_t *base = (size_t *)((unsigned char *)p - SCAR_VBUF_HDR);
    if (base[0] == (size_t)-1) {
        free(base);
        return;
    }
    scar_pool_put(base, (int)base[0]);
}

// Takes buffer p (with 'used' bytes taken) to one of at least n bytes.
// One from a direct malloc that is still big grows with realloc; the
// rest is copied to a new buffer and the old one goes back to its list.
static inline void *scar_vbuf_grow(void *p, size_t used, size_t n, size_t *usable) {
    if (p != NULL) {
        size_t *base = (size_t *)((unsigned char *)p - SCAR_VBUF_HDR);
        if (base[0] == (size_t)-1 && scar_pool_class(n + SCAR_VBUF_HDR) < 0) {
            base = realloc(base, n + SCAR_VBUF_HDR);
            if (base == NULL) {
                fputs(SCAR_TR("out of memory\n", "sin memoria\n"), stderr);
                abort();
            }
            *usable = n;
            return (unsigned char *)base + SCAR_VBUF_HDR;
        }
    }
    void *q = scar_vbuf_get(n, usable);
    if (p != NULL) {
        if (used) memcpy(q, p, used);
        scar_vbuf_release(p);
    }
    return q;
}
@@TEXTO_SIN_TOPE_C@@
