// ---------------------------------------------------------------------------
// The runtime's "per thread" state, all in one struct: the task's context, the
// registry of live owners, rand(), the memory of
// s[i], the pool of small blocks and the extern fn guard.
//
// Why a struct and not loose _Thread_local variables: with lightweight tasks
// (scheduler.c) a task may leave a thread and continue on another one. The
// compiler, inside a function, keeps the base address of the per-thread
// variables (%fs:0) in a register and reuses it after a call;
// if that call switched threads, what follows reads and writes the variables of the
// old thread (measured: clang -O3 hung bench/tasks/chain, gcc did not). Here each
// access goes through scar_tls(), which reads the address again every time (an asm
// volatile of one or two instructions) that the compiler cannot keep.
//
// Without tasks or channels the program has a single thread: scar_thread is an
// ordinary variable and scar_tls() is its address, at no cost.
// ---------------------------------------------------------------------------
#include <signal.h>
struct TaskContext;
struct ScarLive;
struct ScarPoolNode;
struct ScarWorker;
typedef struct { const char* p; size_t b0, bi; int32_t len, ci; int ascii; } ScarStrc;
#define SCAR_POOL_MIN_SHIFT 4
#define SCAR_POOL_MAX_SHIFT 11
#define SCAR_POOL_NUM_CLASSES (SCAR_POOL_MAX_SHIFT - SCAR_POOL_MIN_SHIFT + 1)
@@GUARD_TYPES@@
// Where each running SCAR fn is: one on the stack of each fn, chained from the
// innermost one (ScarThread.frame). A panic writes the chain under its message
// (scar_panic_trail), the same lines as the interpreter (panic_trail_lines).
typedef struct { const char *fn, *file; } ScarFnInfo;
typedef struct ScarFrame {
    struct ScarFrame *prev;
    const ScarFnInfo *info;
    int32_t line;
} ScarFrame;
typedef struct ScarThread {
    // of the task (the scheduler saves and restores it when switching tasks)
    struct TaskContext *ctx;
    ScarFrame *frame;
    const ScarFnInfo *leaf;
    int32_t leaf_line;
    ScarFrame *trail_instead;
    struct ScarLive *live;
    int n_live, cap_live;
    uint64_t rand_state, rand_base, rand_children;
    ScarStrc strc[2];
    int strc_ult;
    // of the thread
    unsigned int progress_local;
    struct ScarPoolNode *pool_freelist[SCAR_POOL_NUM_CLASSES];
    int pool_n[SCAR_POOL_NUM_CLASSES];
    // with several threads, the second list of each class (pool_allocator.c)
    struct ScarPoolNode *pool_prev[SCAR_POOL_NUM_CLASSES];
    int pool_prev_n[SCAR_POOL_NUM_CLASSES];
    int pool_registered;
    struct ScarWorker *worker;
    volatile sig_atomic_t guard_active;
    volatile sig_atomic_t guard_signum;
    const char *guard_fnname;
@@GUARD_ENV@@
} ScarThread;
@@TLS@@
// A call that may block the thread (reading a file or the network, an
// extern fn): with lightweight tasks, scheduler.c redefines it so that the
// task gives up its place meanwhile and the others go on in another thread
#define SCAR_BLOCKING(expr) (expr)
#define SCAR_BLOCKING_PINNED(expr) (expr)
#define scar_lock_enter() ((void)0)
#define scar_lock_exit() ((void)0)
#define scar_move_off_zero() ((void)0)
#define __scar_ctx (scar_tls()->ctx)
#define scar_frame (scar_tls()->frame)
// A fn that calls no other fn of the program (a leaf) does not chain a ScarFrame: it leaves
// who it is and its line in `leaf` and `leaf_line` (and only when something fails if all it can
// fail on is an index or an integer sum: SCAR_L_*). They live in ScarThread like the rest and are
// reached through scar_tls(): a plain __thread variable lets the compiler keep its address, and a
// task that continues on another thread would write the first thread's (TSan saw it).
#define scar_leaf (scar_tls()->leaf)
#define scar_leaf_line (scar_tls()->leaf_line)
// A panic seen later than where it happened (a gpu fn on the card: gpu_launch.c) shows the chain of
// the call that caused it, kept then (scar_trail_copy), instead of the one running now.
#define scar_trail_instead (scar_tls()->trail_instead)
#define scar_live (scar_tls()->live)
#define scar_n_live (scar_tls()->n_live)
#define scar_cap_live (scar_tls()->cap_live)
#define __scar_rand_state (scar_tls()->rand_state)
#define __scar_rand_base (scar_tls()->rand_base)
#define __scar_rand_children (scar_tls()->rand_children)
#define scar_strc (scar_tls()->strc)
#define scar_strc_ult (scar_tls()->strc_ult)
#define scar_progress_local (scar_tls()->progress_local)
#define scar_pool_freelist (scar_tls()->pool_freelist)
#define scar_pool_n (scar_tls()->pool_n)
#define scar_pool_prev (scar_tls()->pool_prev)
#define scar_pool_prev_n (scar_tls()->pool_prev_n)
#define scar_pool_registered (scar_tls()->pool_registered)
#define scar_me (scar_tls()->worker)
#define scar_extern_guard_active (scar_tls()->guard_active)
#define scar_extern_guard_signum (scar_tls()->guard_signum)
#define scar_extern_guard_fnname (scar_tls()->guard_fnname)
#define scar_extern_guard_env (scar_tls()->guard_env)

// The frame of each fn: it is pushed on entering (a task and main start a chain of
// their own), each statement leaves its line, and every way out pops it.
// --fast keeps none of it (it already has no checks that could panic).
#ifndef SCAR_NO_INDEX_CHECK
#define SCAR_FRAME(fn, file) static const ScarFnInfo __scar_fi = {fn, file}; \
    ScarFrame __scar_fr = {scar_frame, &__scar_fi, 0}; scar_frame = &__scar_fr
#define SCAR_ROOT_FRAME(fn, file) static const ScarFnInfo __scar_fi = {fn, file}; \
    ScarFrame __scar_fr = {NULL, &__scar_fi, 0}; scar_frame = &__scar_fr; scar_leaf = NULL
#define SCAR_AT(n) (__scar_fr.line = (n))
#define SCAR_FRAME_POP() (scar_frame = __scar_fr.prev)
#define SCAR_LEAF(fn, file) static const ScarFnInfo __scar_fi = {fn, file}; scar_leaf = &__scar_fi
#define SCAR_LEAF_AT(n) (scar_leaf_line = (n))
#define SCAR_LEAF_POP() (scar_leaf = NULL)
// The line of a statement whose only ways to a panic are an index or an integer sum, product or
// division: it is written only on the way to that panic, with `mark` (the frame's line, the leaf's line,
// or, in a leaf with nothing else that can fail, who it is and its line: then the leaf writes nothing
// at all while nothing fails, which matters in a fn called billions of times). Each condition is
// checked once: when it fails, the helper gives the panic with its own message and never returns
// (the compiler is told so: the fast path then keeps nothing alive for the failing one). An index is
// checked with one unsigned comparison (a length is never negative, so a negative index is also too big).
#define SCAR_FRAME_MARK(L) (__scar_fr.line = (L))
#define SCAR_LEAF_INFO(fn, file) static const ScarFnInfo __scar_fi = {fn, file}
// (out of line: the hot path of the leaf keeps no scar_tls(), whose asm the compiler cannot move)
static __attribute__((noinline, cold, unused)) void scar_leaf_mark(const ScarFnInfo *fi, int32_t line) {
    scar_leaf = fi;
    scar_leaf_line = line;
}
#define SCAR_LEAF_MARK(L) scar_leaf_mark(&__scar_fi, (L))
#define SCAR_L_IN(mark, L, f, v, i) ({ __typeof__(v) __scar_lv = (v); int32_t __scar_li = (i); \
    if (__builtin_expect((uint32_t)__scar_li >= (uint32_t)__scar_lv.len, 0)) { mark(L); f(__scar_lv, __scar_li); __builtin_unreachable(); } \
    __scar_lv.data[__scar_li]; })
#define SCAR_L_PLACE(mark, L, f, v, i) ({ __typeof__(v) __scar_lv = (v); int32_t __scar_li = (i); \
    if (__builtin_expect((uint32_t)__scar_li >= (uint32_t)__scar_lv.len, 0)) { mark(L); f(__scar_lv, __scar_li); __builtin_unreachable(); } \
    &__scar_lv.data[__scar_li]; })
#ifndef SCAR_NO_INT_CHECK
#define SCAR_L_ARITH(mark, L, op, f, T, a, b) ({ T __scar_lhs = (a), __scar_rhs = (b), __scar_res; \
    if (__builtin_expect(__builtin_##op##_overflow(__scar_lhs, __scar_rhs, &__scar_res), 0)) { mark(L); f(__scar_lhs, __scar_rhs); __builtin_unreachable(); } \
    __scar_res; })
#else
#define SCAR_L_ARITH(mark, L, op, f, T, a, b) f(a, b)
#endif
// a / b fails with b = 0 and with the least value over -1; a % b only with b = 0 (over -1 it is 0)
#define SCAR_L_DIV(mark, L, f, T, least, a, b) ({ T __scar_lhs = (a), __scar_rhs = (b); \
    if (__builtin_expect(__scar_rhs == 0 || (__scar_rhs == -1 && __scar_lhs == (least)), 0)) { mark(L); f(__scar_lhs, __scar_rhs); __builtin_unreachable(); } \
    __scar_lhs / __scar_rhs; })
#define SCAR_L_MOD(mark, L, f, T, least, a, b) ({ T __scar_lhs = (a), __scar_rhs = (b); \
    if (__builtin_expect(__scar_rhs == 0, 0)) { mark(L); f(__scar_lhs, __scar_rhs); __builtin_unreachable(); } \
    __scar_rhs == -1 ? (T)0 : __scar_lhs % __scar_rhs; })
#else
#define SCAR_FRAME(fn, file) ((void)0)
#define SCAR_ROOT_FRAME(fn, file) ((void)0)
#define SCAR_AT(n) ((void)0)
#define SCAR_FRAME_POP() ((void)0)
#define SCAR_LEAF(fn, file) ((void)0)
#define SCAR_LEAF_AT(n) ((void)0)
#define SCAR_LEAF_POP() ((void)0)
#define SCAR_LEAF_INFO(fn, file) ((void)0)
#define SCAR_L_IN(mark, L, f, v, i) f(v, i)
#define SCAR_L_PLACE(mark, L, f, v, i) f(v, i)
#define SCAR_L_ARITH(mark, L, op, f, T, a, b) f(a, b)
#define SCAR_L_DIV(mark, L, f, T, least, a, b) f(a, b)
#define SCAR_L_MOD(mark, L, f, T, least, a, b) f(a, b)
#endif

// How many lines of the chain a panic shows (the rest are counted), as
// PANIC_TRAIL_MAX of the interpreter.
#define SCAR_TRAIL_MAX 20

// The message of a panic (on the heap, it takes ownership of it) with where it
// happened and where it was called from underneath; the same calls in a row (a
// recursion) go in one line. The same text as panic_trail_lines (types_.py).
static __attribute__((unused, cold)) char *scar_panic_trail_add(char *out, size_t *len, size_t *cap, const char *line, int n) {
    if (!out || n < 0) return out;
    if (*len + (size_t)n + 1 > *cap) {
        *cap = (*len + (size_t)n + 1) * 2;
        char *grown = realloc(out, *cap);
        if (!grown) return out;
        out = grown;
    }
    memcpy(out + *len, line, (size_t)n + 1);
    *len += (size_t)n;
    return out;
}
// The chain as it is now, as frames linked from the innermost one (the leaf is one more frame): for a
// panic that will be seen later (scar_trail_instead). NULL without a chain or without memory.
static __attribute__((unused)) ScarFrame *scar_trail_copy(void) {
    int n = scar_leaf ? 1 : 0;
    for (ScarFrame *f = scar_frame; f; f = f->prev) n++;
    if (n == 0) return NULL;
    ScarFrame *copy = malloc((size_t)n * sizeof *copy), *at = copy;
    if (!copy) return NULL;
    if (scar_leaf) *at++ = (ScarFrame){NULL, scar_leaf, scar_leaf_line};
    for (ScarFrame *f = scar_frame; f; f = f->prev) *at++ = *f;
    for (int j = 0; j < n; j++) copy[j].prev = j + 1 < n ? &copy[j + 1] : NULL;
    return copy;
}
static __attribute__((unused, cold)) char *scar_panic_trail(char *msg) {
    ScarFrame *f = scar_frame;
    const ScarFnInfo *leaf = scar_leaf;
    if (scar_trail_instead) {
        f = scar_trail_instead;
        leaf = NULL;
    }
    if ((!f && !leaf) || !msg) return msg;
    size_t len = strlen(msg), cap = len + 256;
    char *out = malloc(cap);
    if (!out) return msg;
    memcpy(out, msg, len + 1);
    free(msg);
    char line[512];
    int lines = 0, k = 0;
    if (leaf) {
        int n = snprintf(line, sizeof line, SCAR_TR("\n  at %s (%s:%d)", "\n  en %s (%s:%d)"), leaf->fn, leaf->file, (int)scar_leaf_line);
        if (n >= (int)sizeof line) n = (int)sizeof line - 1;
        out = scar_panic_trail_add(out, &len, &cap, line, n);
        lines++;
        k++;
    }
    for (; f; k++) {
        if (lines == SCAR_TRAIL_MAX) {
            int rest = 0;
            for (; f; f = f->prev) rest++;
            int n = snprintf(line, sizeof line, SCAR_TR("\n  ... (%d more)", "\n  ... (%d más)"), rest);
            out = scar_panic_trail_add(out, &len, &cap, line, n);
            break;
        }
        int same = 0;
        ScarFrame *g = f->prev;
        while (g && g->info == f->info && g->line == f->line) { same++; g = g->prev; }
        int n = k == 0
            ? snprintf(line, sizeof line, SCAR_TR("\n  at %s (%s:%d)", "\n  en %s (%s:%d)"), f->info->fn, f->info->file, (int)f->line)
            : snprintf(line, sizeof line, SCAR_TR("\n  called from %s (%s:%d)", "\n  llamada desde %s (%s:%d)"), f->info->fn, f->info->file, (int)f->line);
        if (n >= (int)sizeof line) n = (int)sizeof line - 1;
        out = scar_panic_trail_add(out, &len, &cap, line, n);
        lines++;
        if (same) {
            n = snprintf(line, sizeof line, SCAR_TR("\n  ... (the same call %d more times)", "\n  ... (la misma llamada %d veces más)"), same);
            out = scar_panic_trail_add(out, &len, &cap, line, n);
        }
        f = g;
    }
    return out;
}
