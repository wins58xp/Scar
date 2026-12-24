static inline int32_t scar_idiv(int32_t a, int32_t b) {
    if (b == 0) {
        @@PANIC@@(SCAR_TR("division by zero (%d / %d)", "división por cero (%d / %d)"), a, b);
    }
    if (a == INT32_MIN && b == -1) {
        @@PANIC@@(SCAR_TR("i32 overflow: %d / %d", "desbordamiento de i32: %d / %d"), a, b);
    }
    return a / b;
}
