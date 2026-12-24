static inline int32_t scar_imod(int32_t a, int32_t b) {
    if (b == 0) {
        @@PANIC@@(SCAR_TR("modulo by zero (%d %% %d)", "módulo por cero (%d %% %d)"), a, b);
    }
    if (b == -1) return 0;  /* INT32_MIN % -1 is UB in C (SIGFPE on x86); the result is 0 */
    return a % b;
}
