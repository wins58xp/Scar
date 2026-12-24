// ---------------------------------------------------------------------------
// The stacks where SCAR code runs.
//
// All of them have the same size, a power of 2 (scar_stack_size), and start at an
// address that is a multiple of their size. That way the bottom of the stack comes from the address
// itself: `sp & scar_stack_mask` is how much is left down to the bottom, without reading anything
// from the thread or the task. That is the check each fn does on entering.
//
// The size: 8 MB, or what `ulimit -s` says if it is more, or SCAR_STACK_KB; it is
// rounded up to a power of 2, capped at 1 GB. It is reserved memory,
// not used memory (MAP_NORESERVE): a task only spends what its stack touches.
//
// They are requested in blocks of SCAR_STACKS_PER_BLOCK contiguous stacks and reused from a
// free list. They have no guard page: the stack check on entering
// each fn (stack.c) replaces it, and so a whole block is a single memory zone
// for Linux (with a guard, each stack split its own in two, and 100,000
// tasks required raising vm.max_map_count).
// ---------------------------------------------------------------------------
#include <pthread.h>
#include <errno.h>
#if !defined(_WIN32)
#include <unistd.h>
#include <sys/mman.h>
#include <sys/resource.h>
static size_t scar_stack_size = 0;
static uintptr_t scar_stack_mask = 0;   // scar_stack_size - 1; 0: not initialized
static size_t scar_stack_page = 4096;
#define SCAR_STACKS_PER_BLOCK 64
// more free ones than this: their memory goes back to the system (madvise), their slot stays
#define SCAR_FREE_STACKS_WITH_MEMORY 16384
static pthread_mutex_t scar_stacks_mu = PTHREAD_MUTEX_INITIALIZER;
static char **scar_stacks_free = NULL;
static size_t scar_n_stacks_free = 0, scar_cap_stacks_free = 0;
static char *scar_stacks_block = NULL;    // the ones of the last block not used yet
static int scar_stacks_left = 0;

static void scar_stacks_init_once(void) {
    long pg = sysconf(_SC_PAGESIZE);
    if (pg > 0) scar_stack_page = (size_t)pg;
    size_t size = (size_t)8 << 20;
    struct rlimit rl;
    if (getrlimit(RLIMIT_STACK, &rl) == 0 && rl.rlim_cur != RLIM_INFINITY && rl.rlim_cur > size)
        size = (size_t)rl.rlim_cur;
    const char *kb = scar_getenv_checked("SCAR_STACK_KB", "SCAR_PILA_KB");
    if (kb && atol(kb) >= 256) size = (size_t)atol(kb) * 1024;
    if (size > ((size_t)1 << 30)) size = (size_t)1 << 30;
    size_t p2 = (size_t)1 << 16;
    while (p2 < size) p2 <<= 1;
    scar_stack_size = p2;
    scar_stack_mask = (uintptr_t)p2 - 1;
}
// only once (in a library, several threads of the program that
// loads it may ask for it at the same time)
static pthread_once_t scar_stacks_once = PTHREAD_ONCE_INIT;
__attribute__((unused))
static void scar_stacks_init(void) {
    pthread_once(&scar_stacks_once, scar_stacks_init_once);
}

// a new block, aligned to the size of a stack (more is requested and then trimmed)
static int scar_stacks_block_new(void) {
    size_t size = scar_stack_size, total = size * SCAR_STACKS_PER_BLOCK;
    char *p = mmap(NULL, total + size, PROT_READ | PROT_WRITE,
                   MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
    if (p == MAP_FAILED) return 0;
    uintptr_t start = ((uintptr_t)p + size - 1) & ~(uintptr_t)(size - 1);
    size_t before = start - (uintptr_t)p, after = size - before;
    if (before) munmap(p, before);
    if (after) munmap((char *)start + total, after);
    scar_stacks_block = (char *)start;
    scar_stacks_left = SCAR_STACKS_PER_BLOCK;
    return 1;
}

// a stack: its lowest address (aligned to scar_stack_size); NULL without memory
__attribute__((unused))
static char *scar_stack_take(void) {
    char *p = NULL;
    pthread_mutex_lock(&scar_stacks_mu);
    if (scar_n_stacks_free) {
        p = scar_stacks_free[--scar_n_stacks_free];
    } else if (scar_stacks_left || scar_stacks_block_new()) {
        p = scar_stacks_block;
        scar_stacks_block += scar_stack_size;
        scar_stacks_left--;
    }
    pthread_mutex_unlock(&scar_stacks_mu);
    return p;
}

__attribute__((unused))
static void scar_stack_release(char *p) {
    pthread_mutex_lock(&scar_stacks_mu);
    if (scar_n_stacks_free >= SCAR_FREE_STACKS_WITH_MEMORY)
        madvise(p, scar_stack_size, MADV_DONTNEED);
    if (scar_n_stacks_free == scar_cap_stacks_free) {
        size_t cap = scar_cap_stacks_free ? scar_cap_stacks_free * 2 : 256;
        char **n = realloc(scar_stacks_free, cap * sizeof(char *));
        if (!n) {   // no room in the list: the stack is lost, but nothing is overwritten
            pthread_mutex_unlock(&scar_stacks_mu);
            return;
        }
        scar_stacks_free = n;
        scar_cap_stacks_free = cap;
    }
    scar_stacks_free[scar_n_stacks_free++] = p;
    pthread_mutex_unlock(&scar_stacks_mu);
}
#endif

// ---- running a function on another stack ----
// scar_call_on_stack (assembly): calls fn(arg) with the stack at `top` and
// goes back to the previous one. scar_run_on_stack adds the notices for ASan (otherwise it
// confuses one stack with the other). Used by the extern fns (stack_c.c) and the export
// fns of a library (scar_lib_on_stack, below).
#if !defined(_WIN32) && (defined(__x86_64__) || defined(__aarch64__))
#define SCAR_HAS_STACK_SWITCH 1
#define SCAR_PC_SYM2(x) #x
#define SCAR_PC_SYM(x) SCAR_PC_SYM2(x)
#define SCAR_PC_LABEL(n) SCAR_PC_SYM(__USER_LABEL_PREFIX__) #n
void scar_call_on_stack(void (*fn)(void *), void *arg, char *top);
#if defined(__x86_64__)
// %rbp is preserved across the call (the convention requires it): that is where
// the previous stack stays
__asm__(
    ".text\n"
    ".globl " SCAR_PC_LABEL(scar_call_on_stack) "\n"
    SCAR_PC_LABEL(scar_call_on_stack) ":\n"
    "    pushq %rbp\n"
    "    movq %rsp, %rbp\n"
    "    movq %rdx, %rsp\n"
    "    movq %rdi, %rax\n"
    "    movq %rsi, %rdi\n"
    "    call *%rax\n"
    "    movq %rbp, %rsp\n"
    "    popq %rbp\n"
    "    ret\n");
#else
__asm__(
    ".text\n"
    ".globl " SCAR_PC_LABEL(scar_call_on_stack) "\n"
    SCAR_PC_LABEL(scar_call_on_stack) ":\n"
    "    stp x29, x30, [sp, #-16]!\n"
    "    mov x29, sp\n"
    "    mov sp, x2\n"
    "    mov x3, x0\n"
    "    mov x0, x1\n"
    "    blr x3\n"
    "    mov sp, x29\n"
    "    ldp x29, x30, [sp], #16\n"
    "    ret\n");
#endif
#if defined(__SANITIZE_ADDRESS__)
void __sanitizer_start_switch_fiber(void **fake_stack_save, const void *bottom, size_t size);
void __sanitizer_finish_switch_fiber(void *fake_stack_save, const void **bottom_old, size_t *size_old);
#endif

typedef struct {
    void (*fn)(void *);
    void *arg;
#if defined(__SANITIZE_ADDRESS__)
    void *fake;
    const void *bottom;
    size_t size;
#endif
} ScarOnStack;

static void scar_on_stack_entry(void *p) {
    ScarOnStack *e = p;
#if defined(__SANITIZE_ADDRESS__)
    __sanitizer_finish_switch_fiber(e->fake, &e->bottom, &e->size);
#endif
    e->fn(e->arg);
#if defined(__SANITIZE_ADDRESS__)
    __sanitizer_start_switch_fiber(&e->fake, e->bottom, e->size);
#endif
}

// fn(arg) on the stack [bottom, bottom + size)
__attribute__((unused))
static void scar_run_on_stack(void (*fn)(void *), void *arg, char *bottom, size_t size) {
    ScarOnStack e;
    e.fn = fn;
    e.arg = arg;
#if defined(__SANITIZE_ADDRESS__)
    __sanitizer_start_switch_fiber(&e.fake, bottom, size);
#endif
    scar_call_on_stack(scar_on_stack_entry, &e, bottom + size);
#if defined(__SANITIZE_ADDRESS__)
    __sanitizer_finish_switch_fiber(e.fake, NULL, NULL);
#endif
}
#endif

// ---- the export fns of a library ----
// An export fn is called by another program, from its own stack; SCAR
// code has to run on one of the stacks from here (the stack check comes from the
// address). Each caller thread keeps one (the first time) and reuses it; if
// it is already using it (an export that, through a C callback, ends up calling
// another one), it takes another one. They go back to the list when the thread ends.
#if defined(SCAR_LIBRARY) && defined(SCAR_HAS_STACK_SWITCH)
static _Thread_local char *scar_lib_stack = NULL;
static _Thread_local int scar_lib_stack_busy = 0;
static pthread_key_t scar_lib_stack_key;
static pthread_once_t scar_lib_stack_once = PTHREAD_ONCE_INIT;
static void scar_lib_stack_end_thread(void *p) { if (p) scar_stack_release(p); }
static void scar_lib_stack_make_key(void) { pthread_key_create(&scar_lib_stack_key, scar_lib_stack_end_thread); }
__attribute__((unused))
static int scar_lib_on_stack(void (*fn)(void *), void *arg) {
    scar_stacks_init();
    char *p;
    int from_thread = !scar_lib_stack_busy;
    if (from_thread) {
        if (!scar_lib_stack) {
            scar_lib_stack = scar_stack_take();
            if (!scar_lib_stack) return 0;
            pthread_once(&scar_lib_stack_once, scar_lib_stack_make_key);
            pthread_setspecific(scar_lib_stack_key, scar_lib_stack);
        }
        p = scar_lib_stack;
        scar_lib_stack_busy = 1;
    } else {
        p = scar_stack_take();
        if (!p) return 0;
    }
    scar_run_on_stack(fn, arg, p, scar_stack_size);
    if (from_thread) scar_lib_stack_busy = 0;
    else scar_stack_release(p);
    return 1;
}
#endif

// The cores the process may use, looked up only once, before
// pin_core (core.c) narrows those of some thread. A new thread inherits the
// cores of whoever creates it: after pinning one, each thread that is created (a
// worker, a task with SCAR_TASKS=threads) gets all of them again
// (scar_thread_all_cores); otherwise a task spawned by main pinned to
// core 0 also stayed on 0. Without pthread_once attributes: a program
// without tasks also pins main.
#if defined(__linux__) && defined(_GNU_SOURCE)
#include <sched.h>
#include <stdatomic.h>
static cpu_set_t scar_cores_all;
static int scar_cores_n;
static atomic_int scar_cores_state;   // 0 not looked up, 1 looking, 2 ready
static atomic_int scar_cores_any_pinned;
static __attribute__((unused)) void scar_cores_read(void) {
    int e = 0;
    if (atomic_compare_exchange_strong(&scar_cores_state, &e, 1)) {
        CPU_ZERO(&scar_cores_all);
        scar_cores_n = sched_getaffinity(0, sizeof scar_cores_all, &scar_cores_all) == 0
            ? CPU_COUNT(&scar_cores_all) : 0;
        atomic_store(&scar_cores_state, 2);
    }
    while (atomic_load(&scar_cores_state) != 2) { }
}
static __attribute__((unused)) void scar_thread_all_cores(pthread_attr_t *a) {
    if (atomic_load_explicit(&scar_cores_any_pinned, memory_order_acquire) && scar_cores_n > 0)
        pthread_attr_setaffinity_np(a, sizeof scar_cores_all, &scar_cores_all);
}
#else
static __attribute__((unused)) void scar_thread_all_cores(pthread_attr_t *a) { (void)a; }
#endif

// A system thread that runs SCAR code (main, or a task with
// SCAR_TASKS=threads): with one of these stacks, not with glibc's. Leaves in *stack
// which one it gave it, to release it after the pthread_join.
__attribute__((unused))
static int scar_thread_spawn(pthread_t *h, char **stack, void *(*fn)(void *), void *arg) {
#if !defined(_WIN32)
    scar_stacks_init();
    *stack = scar_stack_take();
    if (!*stack) return ENOMEM;
    pthread_attr_t at;
    int rc = pthread_attr_init(&at);
    if (rc == 0) {
        rc = pthread_attr_setstack(&at, *stack, scar_stack_size);
        scar_thread_all_cores(&at);
        if (rc == 0) rc = pthread_create(h, &at, fn, arg);
        pthread_attr_destroy(&at);
    }
    if (rc != 0) {
        scar_stack_release(*stack);
        *stack = NULL;
    }
    return rc;
#else
    *stack = NULL;
    return pthread_create(h, NULL, fn, arg);
#endif
}

__attribute__((unused))
static void scar_thread_stack_release(char **stack) {
#if !defined(_WIN32)
    if (*stack) scar_stack_release(*stack);
#endif
    *stack = NULL;
}

// SCAR's main on a thread with one of these stacks; the usual thread only
// waits for it. That way all SCAR code runs on a SCAR stack.
typedef struct { int (*fn)(int, char **); int argc; char **argv; int rc; } ScarMainOnStack;
// What the main thread tidies up before ending: the main thread used to
// never end (the process went first), and now it does. Without tasks
// the registry of live owners, which belongs to the thread, is released (otherwise LeakSanitizer
// sees it as lost). In the reverse order of registration.
static void (*scar_main_on_finish[4])(void);
static int scar_n_main_on_finish = 0;
__attribute__((unused))
static void scar_main_on_finish_set(void (*f)(void)) {
    for (int i = 0; i < scar_n_main_on_finish; i++)
        if (scar_main_on_finish[i] == f) return;
    if (scar_n_main_on_finish < 4) scar_main_on_finish[scar_n_main_on_finish++] = f;
}
static void *scar_main_on_stack_thread(void *p) {
    ScarMainOnStack *m = p;
    m->rc = m->fn(m->argc, m->argv);
    for (int i = scar_n_main_on_finish - 1; i >= 0; i--) scar_main_on_finish[i]();
    return NULL;
}
__attribute__((unused))
static int scar_main_on_stack(int (*fn)(int, char **), int argc, char **argv) {
#if defined(_WIN32)
    return fn(argc, argv);   // without the stack check (stack.c): the system's stack is enough
#endif
    static ScarMainOnStack m;
    m.fn = fn; m.argc = argc; m.argv = argv; m.rc = 1;
    pthread_t h;
    char *stack;
    int rc = scar_thread_spawn(&h, &stack, scar_main_on_stack_thread, &m);
    if (rc != 0) {
        fprintf(stderr, SCAR_TR("[PANIC] main died: its stack could not be given to it (%s)\n", "[PANIC] main murió: no se pudo darle su pila (%s)\n"), strerror(rc));
        return 1;
    }
    pthread_join(h, NULL);
    scar_thread_stack_release(&stack);
    return m.rc;
}
