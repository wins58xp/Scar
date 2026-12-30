// cpu_count(): the cores this program may use (its affinity, the same ones
// stacks.c reads to spread the tasks), with or without tasks. At least 1.
#if defined(_WIN32)
static __attribute__((unused)) int32_t scar_cpu_count(void) {
    const char *n = getenv("NUMBER_OF_PROCESSORS");
    int v = n ? atoi(n) : 0;
    return v > 0 ? (int32_t)v : 1;
}
#else
#include <unistd.h>
static __attribute__((unused)) int32_t scar_cpu_count(void) {
#if defined(__linux__) && defined(_GNU_SOURCE)
    scar_cores_read();
    if (scar_cores_n > 0) return (int32_t)scar_cores_n;
#endif
    long n = sysconf(_SC_NPROCESSORS_ONLN);
    return n > 0 ? (int32_t)n : 1;
}
#endif
