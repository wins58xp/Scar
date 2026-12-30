/* The stack check on entering each SCAR fn.

   Every stack where SCAR code runs comes from stacks.c: it is scar_stack_size long and
   starts at a multiple of its size, so `sp & scar_stack_mask` is what
   is left down to the bottom, without reading anything from the thread or the task (measured on the
   Ryzen: it does not show, not even in a small recursive fn). If less than
   SCAR_STACK_MARGIN is left, an endless recursion turns into a panic. The margin is
   for what runs without the check: the runtime in C, libc and this very panic.
   The C calls of an extern fn run on another stack (stack_c.c).

   The stacks have no guard page: the check replaces it, and so each
   stack does not split its memory zone in two (before, 100,000 tasks required raising
   vm.max_map_count). */
#if defined(_WIN32) || (defined(SCAR_LIBRARY) && !defined(SCAR_HAS_STACK_SWITCH))
/* Windows: main and the tasks run on the system stacks (stacks.c does not
   switch stacks there). A library where the stack cannot be switched: it runs
   on the caller's. In both cases, without the check. */
#define SCAR_STACK_CHECK() ((void)0)
#else
__attribute__((noinline, cold))
static void scar_stack_overflow(void) {
    // of an endless recursion, only where: how many calls fit depends on each stack
    if (scar_frame) scar_frame->prev = NULL;
    scar_leaf = NULL;
    @@PANIC@@(SCAR_TR("stack overflow: recursion too deep (is a base case missing?)", "desbordamiento de pila: recursión demasiado profunda (¿falta un caso base?)"));
    abort();
}
#define SCAR_STACK_MARGIN ((uintptr_t)64 << 10)
#if defined(__x86_64__)
#define SCAR_STACK_SP() ({ uintptr_t _sp; __asm__("mov %%rsp, %0" : "=r"(_sp)); _sp; })
#elif defined(__aarch64__)
#define SCAR_STACK_SP() ({ uintptr_t _sp; __asm__("mov %0, sp" : "=r"(_sp)); _sp; })
#else
#define SCAR_STACK_SP() ((uintptr_t)__builtin_frame_address(0))
#endif
#define SCAR_STACK_CHECK() do { \
    if (__builtin_expect((SCAR_STACK_SP() & scar_stack_mask) < SCAR_STACK_MARGIN, 0)) \
        scar_stack_overflow(); \
} while (0)
#endif
