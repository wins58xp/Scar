#define SCAR_HAS_RAND 1
// __scar_rand_state, __scar_rand_base and __scar_rand_children: in ScarThread (tls.c)

static inline uint64_t scar_splitmix64(uint64_t z) {
    z += 0x9E3779B97F4A7C15ULL;
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ULL;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBULL;
    return z ^ (z >> 31);
}

static void scar_rand_init(uint64_t seed) {
    __scar_rand_base = seed;
    __scar_rand_children = 0;
    uint64_t s = scar_splitmix64(seed);
    __scar_rand_state = s ? s : 0x9E3779B97F4A7C15ULL;
}

static void scar_rand_startup(void) {
    const char *env = getenv("SCAR_SEED");
    if (env && *env) {
        scar_rand_init((uint64_t)strtoull(env, NULL, 10));
        return;
    }
    int probe;
    scar_rand_init((uint64_t)time(NULL) ^ (uint64_t)(uintptr_t)&probe);
}

// seed of the next task this thread creates (called when creating it)
static uint64_t scar_rand_seed_child(void) {
    if (__scar_rand_state == 0) scar_rand_startup();
    __scar_rand_children++;
    return scar_splitmix64(__scar_rand_base ^ (__scar_rand_children * 0xD1B54A32D192ED03ULL));
}

static inline double scar_rand(void) {
    if (__scar_rand_state == 0) scar_rand_startup();
    uint64_t x = __scar_rand_state;
    x ^= x << 13;
    x ^= x >> 7;
    x ^= x << 17;
    __scar_rand_state = x;
    return (double)(x >> 11) * (1.0 / (double)(1ULL << 53));
}
#define SCAR_RAND_CHILD_SEED() scar_rand_seed_child()
#define SCAR_RAND_THREAD(s) scar_rand_init(s)

