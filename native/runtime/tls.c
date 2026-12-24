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
@@GUARD_TIPOS@@
typedef struct ScarThread {
    // of the task (the scheduler saves and restores it when switching tasks)
    struct TaskContext *ctx;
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
