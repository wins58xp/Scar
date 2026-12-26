/* The stack check of a fn that keeps big Arrays (codegen/statements.py, _array_frame_bytes). Its
   frame can be larger than SCAR_STACK_MARGIN, and once it is reserved the stack pointer may already
   be in the stack below, which looks like a stack with plenty left. So the check runs in a small fn
   before that one, with the bytes its frame may take. Only in a program that has Arrays. */
#if defined(_WIN32) || (defined(SCAR_LIBRARY) && !defined(SCAR_HAS_STACK_SWITCH))
#define SCAR_STACK_CHECK_BIG(bytes) ((void)0)
#define SCAR_STACK_CHECK_FRAME() ((void)0)
#else
#define SCAR_STACK_CHECK_BIG(bytes) do { \
    if (__builtin_expect((SCAR_STACK_SP() & scar_stack_mask) < SCAR_STACK_MARGIN + (uintptr_t)(bytes), 0)) \
        scar_stack_overflow(); \
} while (0)
/* main and the body of a task start their own stack: is their whole frame inside it? */
#define SCAR_STACK_CHECK_FRAME() do { \
    uintptr_t _top = (uintptr_t)__builtin_frame_address(0); \
    if ((_top & scar_stack_mask) < (_top - SCAR_STACK_SP()) + SCAR_STACK_MARGIN) \
        scar_stack_overflow(); \
} while (0)
#endif
