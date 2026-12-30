// Shared: n u64 that all the tasks holding it see (see COMP_MARK in
// types_.py). A single block: the reference count, the length and the data.
// Each read and write is a relaxed 64-bit atomic: an entry is never
// half written, but there is no order between different entries (whoever stores two
// values that go together validates them, for example with key ^ data). It only stores
// numbers, so a task is never left with freed memory inside.
#include <stdatomic.h>

typedef struct ScarShared {
    atomic_long refs;
    void *block;   // what calloc returned (for the free): t ends up aligned to 16 inside
    int32_t n;
    // aligned to 16: each pair (even i, i + 1) of set_pair/find_pair sits in 16
    // aligned bytes, which with AVX are read and written at once
    _Alignas(16) _Atomic uint64_t d[];
} ScarShared;

static ScarShared *scar_shared_new(int32_t n) {
    if (n < 0) {
        @@PANIC@@(SCAR_TR("compartida_nueva: the length cannot be negative (%d)", "compartida_nueva: el largo no puede ser negativo (%d)"), n);
    }
    // calloc: all zero (an _Atomic uint64_t at zero is all zero bits).
    // 16 extra bytes to leave it aligned to 16 inside, on any system
    // (aligned_alloc is not everywhere)
    void *block = calloc(1, sizeof(ScarShared) + (size_t)n * sizeof(uint64_t) + 16);
    ScarShared *t = block ? (ScarShared *)(((uintptr_t)block + 15) & ~(uintptr_t)15) : NULL;
    if (!t) {
        @@PANIC@@(SCAR_TR("compartida_nueva: there is no memory for %d u64", "compartida_nueva: no hay memoria para %d u64"), n);
    }
    atomic_init(&t->refs, 1);
    t->block = block;
    t->n = n;
    return t;
}

// another reference to the same array (t.clone(), when spawning a task, when copying a
// struct that has it in a field)
static ScarShared *scar_shared_incref(ScarShared *t) {
    if (t) atomic_fetch_add_explicit(&t->refs, 1, memory_order_relaxed);
    return t;
}

// whoever held it releases it; the last one frees it. acq_rel: what each
// task wrote is visible before the free (like a Chan's decref)
static void scar_shared_decref(ScarShared *t) {
    if (t && atomic_fetch_sub_explicit(&t->refs, 1, memory_order_acq_rel) == 1) free(t->block);
}

static inline uint64_t scar_shared_read(ScarShared *t, int32_t i) {
#ifndef SCAR_NO_INDEX_CHECK
    if (i < 0 || i >= t->n) {
        @@PANIC@@(SCAR_TR("index out of range: %d (length %d)", "índice fuera de rango: %d (longitud %d)"), i, t->n);
    }
#endif
    return atomic_load_explicit(&t->d[i], memory_order_relaxed);
}

// t.prefetch(i): asks the processor to bring entry i into the cache
// while the program goes on (a chess engine asks for it when making the move and
// reads it later, in the child node). It reads and writes nothing.
static inline void scar_shared_prefetch(ScarShared *t, int32_t i) {
#ifndef SCAR_NO_INDEX_CHECK
    if (i < 0 || i >= t->n) {
        @@PANIC@@(SCAR_TR("index out of range: %d (length %d)", "índice fuera de rango: %d (longitud %d)"), i, t->n);
    }
#endif
    __builtin_prefetch((const void *)&t->d[i], 0, 3);
}

static inline void scar_shared_put(ScarShared *t, int32_t i, uint64_t x) {
#ifndef SCAR_NO_INDEX_CHECK
    if (i < 0 || i >= t->n) {
        @@PANIC@@(SCAR_TR("index out of range: %d (length %d)", "índice fuera de rango: %d (longitud %d)"), i, t->n);
    }
#endif
    atomic_store_explicit(&t->d[i], x, memory_order_relaxed);
}

// t.set_pair(i, a, b) and t.find_pair(i, a): the two numbers of a pair (even i,
// i + 1) are written and read at once: whoever reads with find_pair sees both
// old ones or both new ones, never one from each write (a transposition
// table: the key and the data together, without the key ^ data trick).
// With AVX, on x86-64, a read or write of 16 aligned bytes is atomic
// (Intel and AMD guarantee it for processors with AVX): a single
// vmovdqa instruction (in asm, so the compiler does not split it in two). Without
// AVX, with TSan (which does not understand that instruction) or on another processor: a
// small lock per group of pairs (256 locks, pair i uses (i / 2) % 256).
// get and set (one at a time) do not take the lock: a pair that is also written one
// at a time may be seen half written, as always.
#if defined(__SANITIZE_THREAD__)
#define SCAR_LOCK_PAIR 1
#elif defined(__has_feature)
#if __has_feature(thread_sanitizer)
#define SCAR_LOCK_PAIR 1
#endif
#endif
#if !defined(SCAR_LOCK_PAIR) && !(defined(__x86_64__) && defined(__AVX__))
#define SCAR_LOCK_PAIR 1
#endif

static inline void scar_shared_check_pair(ScarShared *t, int32_t i, const char *what) {
#ifndef SCAR_NO_INDEX_CHECK
    if ((i & 1) != 0 || i < 0 || i >= t->n - 1) {
        @@PANIC@@(SCAR_TR("%s: the index must be even and have another one after it: %d (length %d)", "%s: el índice tiene que ser par y tener otro después: %d (longitud %d)"), what, i, t->n);
    }
#else
    (void)t; (void)i; (void)what;
#endif
}

#ifdef SCAR_LOCK_PAIR
static atomic_int scar_shared_locks[256];
static inline void scar_shared_take(int32_t i) {
    atomic_int *c = &scar_shared_locks[(i >> 1) & 255];
    while (atomic_exchange_explicit(c, 1, memory_order_acquire)) {
        while (atomic_load_explicit(c, memory_order_relaxed)) {
#if defined(__x86_64__) || defined(__i386__)
            __builtin_ia32_pause();
#endif
        }
    }
}
static inline void scar_shared_release(int32_t i) {
    atomic_store_explicit(&scar_shared_locks[(i >> 1) & 255], 0, memory_order_release);
}
#endif

static inline void scar_shared_put_pair(ScarShared *t, int32_t i, uint64_t a, uint64_t b) {
    scar_shared_check_pair(t, i, "poner_par");
#ifdef SCAR_LOCK_PAIR
    scar_shared_take(i);
    atomic_store_explicit(&t->d[i], a, memory_order_relaxed);
    atomic_store_explicit(&t->d[i + 1], b, memory_order_relaxed);
    scar_shared_release(i);
#else
    typedef long long scar_v2 __attribute__((vector_size(16)));
    scar_v2 v = {(long long)a, (long long)b};
    __asm__ volatile("vmovdqa %1, %0" : "=m"(*(scar_v2 *)&t->d[i]) : "x"(v));
#endif
}

static inline void scar_shared_read_pair(ScarShared *t, int32_t i, uint64_t *a, uint64_t *b,
                                            const char *what) {
    scar_shared_check_pair(t, i, what);
#ifdef SCAR_LOCK_PAIR
    scar_shared_take(i);
    *a = atomic_load_explicit(&t->d[i], memory_order_relaxed);
    *b = atomic_load_explicit(&t->d[i + 1], memory_order_relaxed);
    scar_shared_release(i);
#else
    typedef long long scar_v2 __attribute__((vector_size(16)));
    scar_v2 v;
    __asm__ volatile("vmovdqa %1, %0" : "=x"(v) : "m"(*(const scar_v2 *)&t->d[i]));
    *a = (uint64_t)v[0];
    *b = (uint64_t)v[1];
#endif
}
