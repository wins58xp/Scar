// ---------------------------------------------------------------------------
// The C calls of an extern fn run on another stack.
//
// SCAR code checks its stack on entering each fn (stack.c), but a C
// library's code does not, and nobody knows how much stack it uses: on a task's stack, a
// deep recursion in the library could go past the bottom. That is why the call
// switches to a big C stack (8 MB, with its guard page, like that of any
// thread) and comes back when it ends.
//
// Each thread keeps one (the first time it calls C) and reuses it; if it is already
// using it (an extern that ends up calling another one), it takes another from a shared list.
// While the call lasts the task does not leave its thread, so the thread's stack does not
// change owner midway.
//
// The stack switch is stacks.c's (scar_run_on_stack). On another processor,
// or on Windows, the call stays on the same stack.
// ---------------------------------------------------------------------------
#if defined(SCAR_HAS_STACK_SWITCH)
#include <sys/mman.h>
#include <pthread.h>
#include <unistd.h>
#define SCAR_C_STACK_SIZE ((size_t)8 << 20)
static size_t scar_stack_c_page = 0;
static pthread_mutex_t scar_stacks_c_mu = PTHREAD_MUTEX_INITIALIZER;
static char **scar_stacks_c_free = NULL;
static size_t scar_n_stacks_c = 0, scar_cap_stacks_c = 0;
// the thread's own (taken once and kept), and whether it is in use now
static _Thread_local char *scar_stack_c_thread = NULL;
static _Thread_local int scar_stack_c_busy = 0;
static _Thread_local char *scar_stack_c_released = NULL;   // the one from the list, if one was used

static pthread_once_t scar_stack_c_page_once = PTHREAD_ONCE_INIT;
static void scar_stack_c_page_init(void) {
    long pg = sysconf(_SC_PAGESIZE);
    scar_stack_c_page = pg > 0 ? (size_t)pg : 4096;
}
static char *scar_stack_c_new(void) {
    pthread_once(&scar_stack_c_page_once, scar_stack_c_page_init);
    char *p = mmap(NULL, SCAR_C_STACK_SIZE, PROT_READ | PROT_WRITE,
                   MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
    if (p == MAP_FAILED) return NULL;
    if (mprotect(p, scar_stack_c_page, PROT_NONE) != 0) {
        munmap(p, SCAR_C_STACK_SIZE);
        return NULL;
    }
    return p;
}

static char *scar_stack_c_from_list(void) {
    char *p = NULL;
    pthread_mutex_lock(&scar_stacks_c_mu);
    if (scar_n_stacks_c) p = scar_stacks_c_free[--scar_n_stacks_c];
    pthread_mutex_unlock(&scar_stacks_c_mu);
    return p ? p : scar_stack_c_new();
}

static void scar_stack_c_to_list(char *p) {
    pthread_mutex_lock(&scar_stacks_c_mu);
    if (scar_n_stacks_c == scar_cap_stacks_c) {
        size_t cap = scar_cap_stacks_c ? scar_cap_stacks_c * 2 : 16;
        char **n = realloc(scar_stacks_c_free, cap * sizeof(char *));
        if (!n) {
            pthread_mutex_unlock(&scar_stacks_c_mu);
            munmap(p, SCAR_C_STACK_SIZE);
            return;
        }
        scar_stacks_c_free = n;
        scar_cap_stacks_c = cap;
    }
    scar_stacks_c_free[scar_n_stacks_c++] = p;
    pthread_mutex_unlock(&scar_stacks_c_mu);
}

// The thread's stack goes back to the list when the thread ends (a task in threads
// mode that called C): otherwise each thread would leave its own behind.
static pthread_key_t scar_stack_c_key;
static pthread_once_t scar_stack_c_once = PTHREAD_ONCE_INIT;
static void scar_stack_c_end_thread(void *p) { if (p) scar_stack_c_to_list(p); }
static void scar_stack_c_make_key(void) { pthread_key_create(&scar_stack_c_key, scar_stack_c_end_thread); }

// fn(arg) on a C stack; if there is no memory for one, on the usual one
__attribute__((unused))
static void scar_on_stack_c(void (*fn)(void *), void *arg) {
    char *p;
    int from_thread = !scar_stack_c_busy;
    if (from_thread) {
        if (!scar_stack_c_thread) {
            scar_stack_c_thread = scar_stack_c_from_list();
            if (scar_stack_c_thread) {
                pthread_once(&scar_stack_c_once, scar_stack_c_make_key);
                pthread_setspecific(scar_stack_c_key, scar_stack_c_thread);
            }
        }
        p = scar_stack_c_thread;
    } else {
        p = scar_stack_c_from_list();
    }
    if (!p) { fn(arg); return; }
    if (from_thread) scar_stack_c_busy = 1;
    char *released_before = scar_stack_c_released;
    if (!from_thread) scar_stack_c_released = p;
    scar_run_on_stack(fn, arg, p + scar_stack_c_page, SCAR_C_STACK_SIZE - scar_stack_c_page);
    if (from_thread) scar_stack_c_busy = 0;
    else { scar_stack_c_to_list(p); scar_stack_c_released = released_before; }
}

// An extern that crashed (the guard jumped with siglongjmp from the C stack to
// SCAR's): the C stack it was using is free again.
__attribute__((unused))
static void scar_stack_c_after_crash(void) {
    if (scar_stack_c_released) {
        scar_stack_c_to_list(scar_stack_c_released);
        scar_stack_c_released = NULL;
    } else {
        scar_stack_c_busy = 0;
    }
}
#else
__attribute__((unused))
static void scar_on_stack_c(void (*fn)(void *), void *arg) { fn(arg); }
__attribute__((unused))
static void scar_stack_c_after_crash(void) {}
#endif
