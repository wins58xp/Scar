// Gpu and GpuVec: what g.method(...) does in the binary. With a card
// that promises to keep subnormals, the sign of zero and round to nearest (or the one SCAR_GPU
// names), the numbers live in its memory and the products run there (native/gpu/scar_gpu.c, the
// SPIR-V that SCAR builds in spirv/lib.py, recorded without waiting: a download, an upload or
// g.wait() sends them). Without one (or with SCAR_GPU=cpu), the C fallback does the same sums in
// the same order, so the interpreter, the fallback and the card give the same bits. The checks and
// their messages are the interpreter's (_gpu_strided_check, _accumulate_product).
//
// Only the task that owns the Gpu calls these, but the last decref of a GpuVec can happen in any
// task: a mutex keeps scar_gpu (one queue, one recording) to one thread at a time.
//
// What can fail for reasons outside the program (the card, its memory) is an Err, never a panic:
// what moves data or waits gives NULL or -1 and leaves the message in *err. A product is only
// recorded, so if the card fails there, the next call that moves data or waits says it. After a
// failure of the card that Gpu does nothing more (its GpuVec hold nothing to trust): the program
// closes it and gpu_open() gives the CPU for the rest of the process, with the same bits. Not
// having memory for a new GpuVec leaves the Gpu as it was; to go on in the CPU, it closes it and calls gpu_open_cpu().
#include <pthread.h>

static int scar_gpum_vk = 0;   // the Gpu open now. 1: Vulkan; 0: the C fallback
static int scar_gpum_card = 0;           // there is a card that works, for a gpu_open()
static int scar_gpum_ready = 0;          // the card was already looked for (the first gpu_open)
static int32_t scar_gpum_opened = 0;     // the number of the last Gpu given
static atomic_int scar_gpum_owner;       // the Gpu open now (0: none)
static pthread_mutex_t scar_gpum_lock = PTHREAD_MUTEX_INITIALIZER;
static char scar_gpum_name[300];
static char scar_gpum_why[400];          // why the card failed ("": it did not)
#if SCAR_GPU_VULKAN
static ScarGpuProgram *scar_gpum_prog;
#endif

static ScarGpuVec *scar_gpuvec_incref(ScarGpuVec *x) {
    if (x) atomic_fetch_add_explicit(&x->refs, 1, memory_order_relaxed);
    return x;
}

static void scar_gpuvec_decref(ScarGpuVec *x) {
    if (!x || atomic_fetch_sub_explicit(&x->refs, 1, memory_order_acq_rel) != 1) return;
#if SCAR_GPU_VULKAN
    if (x->buf) {
        pthread_mutex_lock(&scar_gpum_lock);
        scar_gpu_buffer_free((ScarGpuBuffer *)x->buf);   // after what is recorded, if anything
        pthread_mutex_unlock(&scar_gpum_lock);
    }
#endif
    free(x->host);
    free(x);
}

// The card failed: this Gpu does nothing more. With the lock held.
static void scar_gpum_broken(const char *why) {
    if (!scar_gpum_why[0]) snprintf(scar_gpum_why, sizeof scar_gpum_why, "%s", why);
}

// SCAR_GPU_FAIL=n: the n-th call that moves data or waits fails as if the card had failed;
// SCAR_GPU_FAIL=memory:n: the n-th GpuVec finds no memory. It is how a program tests what it does
// when that happens; the interpreter counts the same calls.
static int scar_gpum_forced(int memory) {
    static int want = -1, want_memory, seen;
    if (want < 0) {
        const char *t = getenv("SCAR_GPU_FAIL");
        want_memory = t && strncmp(t, "memory:", 7) == 0;
        want = t ? atoi(want_memory ? t + 7 : t) : 0;
        if (want < 0) want = 0;
    }
    return want && memory == want_memory && ++seen == want;
}

// Before a call that moves data or waits: 0 if the Gpu can work; if not, -1 and *err.
static int scar_gpum_begin(ScarGpu g, const char *what, const char **err) {
    if (g != atomic_load(&scar_gpum_owner)) {
        *err = scar_aprintf(SCAR_TR("gpu.%s: the Gpu is closed", "gpu.%s: la Gpu está cerrada"), what);
        return -1;
    }
    pthread_mutex_lock(&scar_gpum_lock);
    if (scar_gpum_forced(0)) scar_gpum_broken("SCAR_GPU_FAIL");
    int broken = scar_gpum_why[0] != 0;
    pthread_mutex_unlock(&scar_gpum_lock);
    if (!broken) return 0;
    *err = scar_aprintf(SCAR_TR("gpu.%s: the card failed: %s", "gpu.%s: falló la tarjeta: %s"), what, scar_gpum_why);
    return -1;
}

#if SCAR_GPU_VULKAN
// What the card answered to a call, with the lock held. Not having memory (for the copy in
// between) touches nothing: the Gpu goes on.
static int scar_gpum_answer(int r) {
    if (r != 0 && r != SCAR_GPU_SIN_MEMORIA) scar_gpum_broken(scar_gpu_error());
    return r;
}
#endif

// What a gpu fn found wrong on the card is a panic of the next call that sees it (gpu_launch.c);
// NULL without gpu fn. Without the lock: a panic does not come back.
static void (*scar_gpum_look)(void);
// What a launch in the CPU keeps for the next one (threads, memory) goes with the Gpu.
static void (*scar_gpum_closing)(void);

// The end of a call over n numbers: r is what the card answered.
static int scar_gpum_end(int r, const char *what, int32_t n, const char **err) {
    if (scar_gpum_look) scar_gpum_look();
    if (r == 0) return 0;
    if (!scar_gpum_why[0]) {
        *err = scar_aprintf(SCAR_TR("gpu.%s: there is no memory for %d numbers", "gpu.%s: no hay memoria para %d números"),
                            what, n);
        return -1;
    }
    *err = scar_aprintf(SCAR_TR("gpu.%s: the card failed: %s", "gpu.%s: falló la tarjeta: %s"), what, scar_gpum_why);
    return -1;
}

// A GpuVec works with the Gpu that made it (another one may not even be on the same card).
static void scar_gpum_own(ScarGpu g, const ScarGpuVec *x, const char *what) {
    if (x->gpu != g)
        @@PANIC@@(SCAR_TR("gpu.%s: this GpuVec was made by another Gpu (one that was closed)",
                          "gpu.%s: este GpuVec lo hizo otra Gpu (una que se cerró)"), what);
}

// The first gpu_open() looks for a card that can do the work.
static void scar_gpum_setup(void) {
    const char *asked = getenv("SCAR_GPU");
    int named = asked && *asked && strcmp(asked, "cpu") != 0;
    if (asked && strcmp(asked, "cpu") == 0) return;
#if SCAR_GPU_VULKAN
    if (scar_gpu_open() != 0) {
        if (named)
            fprintf(stderr, SCAR_TR("SCAR: SCAR_GPU=%s: %s; the C fallback is used\n",
                                    "SCAR: SCAR_GPU=%s: %s; se usa el respaldo en C\n"), asked, scar_gpu_error());
        return;
    }
    ScarGpuFloatControls fc = scar_gpu_float_controls();
    int promises = fc.denorm_preserve && fc.signed_zero_inf_nan && fc.rounding_rte;
    if (!named && (scar_gpu_is_software() || !promises)) {
        scar_gpu_close();   // a software card or one that does not promise the same bits
        return;
    }
    if (named && !promises)
        fprintf(stderr, SCAR_TR("SCAR: %s does not promise to keep subnormals, -0 and rounding to nearest: the "
                                "results may differ from the CPU's\n",
                                "SCAR: %s no promete conservar subnormales, -0 y el redondeo al más cercano: los "
                                "resultados pueden no ser los de la CPU\n"), scar_gpu_device_name());
    scar_gpum_prog = fc.denorm_preserve
        ? scar_gpu_program_new(scar_spv_product_denorm, sizeof scar_spv_product_denorm, 3, 19 * sizeof(uint32_t))
        : scar_gpu_program_new(scar_spv_product, sizeof scar_spv_product, 3, 19 * sizeof(uint32_t));
    if (!scar_gpum_prog) {
        if (named)
            fprintf(stderr, SCAR_TR("SCAR: SCAR_GPU=%s: %s; the C fallback is used\n",
                                    "SCAR: SCAR_GPU=%s: %s; se usa el respaldo en C\n"), asked, scar_gpu_error());
        scar_gpu_close();
        return;
    }
    scar_gpum_card = 1;
#else
    if (named)
        fprintf(stderr, SCAR_TR("SCAR: SCAR_GPU=%s: this binary was built without the Vulkan headers; the C "
                                "fallback is used\n",
                                "SCAR: SCAR_GPU=%s: este binario se armó sin las cabeceras de Vulkan; se usa el "
                                "respaldo en C\n"), asked);
#endif
}

// gpu_open(), and gpu_open_cpu() with cpu: the same Gpu without the card (nor looking for one). It says nothing
// about the next gpu_open(), which gives the card if it still works.
static Result_Gpu scar_gpu_m_open(int cpu) {
    pthread_mutex_lock(&scar_gpum_lock);
    if (atomic_load(&scar_gpum_owner)) {
        pthread_mutex_unlock(&scar_gpum_lock);
        return Result_Gpu_Err(scar_aprintf(SCAR_TR("%s: the Gpu is already open, and it has one owner at a time: "
                                                   "g.close() lets it be opened again",
                                                   "%s: la Gpu ya está abierta, y tiene una dueña a la vez: "
                                                   "con g.close() se puede volver a abrir"),
                                           cpu ? "gpu_open_cpu" : "gpu_open"));
    }
    if (!cpu && !scar_gpum_ready) {
        scar_gpum_ready = 1;
        scar_gpum_setup();
    }
    if (scar_gpum_why[0]) {   // the card failed before: the CPU, with the same bits
        scar_gpum_why[0] = 0;
        scar_gpum_card = 0;
    }
    scar_gpum_vk = !cpu && scar_gpum_card;
    snprintf(scar_gpum_name, sizeof scar_gpum_name, "%s", SCAR_TR("CPU (the C fallback)", "CPU (el respaldo en C)"));
#if SCAR_GPU_VULKAN
    if (scar_gpum_vk) snprintf(scar_gpum_name, sizeof scar_gpum_name, "%s", scar_gpu_device_name());
#endif
    ScarGpu g = ++scar_gpum_opened;
    atomic_store(&scar_gpum_owner, g);
    pthread_mutex_unlock(&scar_gpum_lock);
    return Result_Gpu_Ok(g);
}

// g.close(): another gpu_open() can open it. Its GpuVec keep their memory until their last
// reference goes. Closing it twice does nothing, like a File.
static void scar_gpu_m_close(ScarGpu g) {
    pthread_mutex_lock(&scar_gpum_lock);
    if (g == atomic_load(&scar_gpum_owner)) {
#if SCAR_GPU_VULKAN
        // what is recorded goes now, so the memory that waits for it is given back
        if (scar_gpum_vk && !scar_gpum_why[0] && scar_gpu_flush() != 0) scar_gpum_broken(scar_gpu_error());
#endif
        if (scar_gpum_closing) scar_gpum_closing();
        atomic_store(&scar_gpum_owner, 0);
    }
    pthread_mutex_unlock(&scar_gpum_lock);
    if (scar_gpum_look) scar_gpum_look();
}

static const char *scar_gpu_m_device_name(ScarGpu g) {
    if (g != atomic_load(&scar_gpum_owner)) return scar_aprintf("%s", SCAR_TR("closed", "cerrada"));
    return scar_aprintf("%s", scar_gpum_name);
}

static bool scar_gpu_m_on_gpu(ScarGpu g) {
    return g == atomic_load(&scar_gpum_owner) && scar_gpum_vk != 0;
}

static int scar_gpu_m_wait(ScarGpu g, const char **err) {
    if (scar_gpum_begin(g, "wait", err) != 0) return -1;
    int r = 0;
#if SCAR_GPU_VULKAN
    if (scar_gpum_vk) {
        pthread_mutex_lock(&scar_gpum_lock);
        r = scar_gpum_answer(scar_gpu_flush());
        pthread_mutex_unlock(&scar_gpum_lock);
    }
#endif
    return scar_gpum_end(r, "wait", 0, err);
}

// A new GpuVec of n numbers of 4 bytes (f32, u32 or i32: zero is all bits off in the three):
// zero, or a copy of src. NULL and *err if it cannot be.
static ScarGpuVec *scar_gpum_new(ScarGpu g, int32_t n, const void *src, const char *what, const char **err) {
    if (scar_gpum_begin(g, what, err) != 0) return NULL;
    size_t bytes = (size_t)n * sizeof(float);
    pthread_mutex_lock(&scar_gpum_lock);
    int no_memory = scar_gpum_forced(1);
    pthread_mutex_unlock(&scar_gpum_lock);
    ScarGpuVec *x = no_memory ? NULL : calloc(1, sizeof *x);
    if (!x) {
        scar_gpum_end(-1, what, n, err);
        return NULL;
    }
    atomic_init(&x->refs, 1);
    x->n = n;
    x->gpu = g;
    x->slot = -1;
    int r = 0;
#if SCAR_GPU_VULKAN
    if (scar_gpum_vk) {
        void *zero = src ? NULL : calloc(n ? (size_t)n : 1, sizeof(float));
        const void *from = src ? src : zero;
        size_t size = bytes ? bytes : sizeof(float);
        pthread_mutex_lock(&scar_gpum_lock);
        ScarGpuBuffer *b = from ? scar_gpu_buffer_new_device(size) : NULL;
        if (from && !b) {
            // the memory of the GpuVec already let go waits for what is recorded: send it and
            // ask again
            r = scar_gpu_flush();
            if (r == 0) b = scar_gpu_buffer_new_device(size);
        }
        if (r == 0) r = b ? scar_gpu_upload(b, from, bytes) : SCAR_GPU_SIN_MEMORIA;
        r = scar_gpum_answer(r);
        if (r != 0) {
            scar_gpu_buffer_free(b);
            b = NULL;
        }
        pthread_mutex_unlock(&scar_gpum_lock);
        free(zero);
        x->buf = b;
    } else
#endif
    {
        x->host = calloc(n ? (size_t)n : 1, sizeof(float));
        if (!x->host) r = -1;
        else if (src && n) memcpy(x->host, src, bytes);
    }
    if (scar_gpum_end(r, what, n, err) != 0) {
        free(x);
        return NULL;
    }
    return x;
}

static ScarGpuVec *scar_gpu_m_zeros(ScarGpu g, int32_t n, const char **err) {
    if (n < 0) @@PANIC@@(SCAR_TR("gpu.zeros: the length cannot be negative (%d)", "gpu.zeros: el largo no puede ser negativo (%d)"), n);
    return scar_gpum_new(g, n, NULL, "zeros", err);
}

// The Vec<T> side comes as (length, data): the same functions serve f32, u32 and i32 (the C
// generated for each call takes them out of its Vec_T). An empty Vec may have no data.
static ScarGpuVec *scar_gpu_m_upload(ScarGpu g, int32_t n, const void *data, const char **err) {
    return scar_gpum_new(g, n, n ? data : NULL, "upload", err);
}

static int scar_gpu_m_upload_into(ScarGpu g, ScarGpuVec *x, int32_t n, const void *data, const char **err) {
    if (n != x->n)
        @@PANIC@@(SCAR_TR("gpu.upload_into: the lengths are different (GpuVec %d, Vec %d)",
                          "gpu.upload_into: los largos son distintos (GpuVec %d, Vec %d)"), x->n, n);
    if (scar_gpum_begin(g, "upload_into", err) != 0) return -1;
    scar_gpum_own(g, x, "upload_into");
    int r = 0;
#if SCAR_GPU_VULKAN
    if (scar_gpum_vk) {
        pthread_mutex_lock(&scar_gpum_lock);
        r = scar_gpum_answer(scar_gpu_upload((ScarGpuBuffer *)x->buf, data, (size_t)n * sizeof(float)));
        pthread_mutex_unlock(&scar_gpum_lock);
    } else
#endif
    if (n) memcpy(x->host, data, (size_t)n * sizeof(float));
    return scar_gpum_end(r, "upload_into", n, err);
}

// The n numbers of x into out (download makes the Vec; download_into gives one that exists)
static int scar_gpum_get(ScarGpu g, ScarGpuVec *x, void *out, const char *what, const char **err) {
    if (scar_gpum_begin(g, what, err) != 0) return -1;
    scar_gpum_own(g, x, what);
    int r = 0;
#if SCAR_GPU_VULKAN
    if (scar_gpum_vk) {
        pthread_mutex_lock(&scar_gpum_lock);
        r = scar_gpum_answer(scar_gpu_download((ScarGpuBuffer *)x->buf, out, (size_t)x->n * sizeof(float)));
        pthread_mutex_unlock(&scar_gpum_lock);
    } else
#endif
    if (x->n) memcpy(out, x->host, (size_t)x->n * sizeof(float));
    return scar_gpum_end(r, what, x->n, err);
}

static int scar_gpu_m_download(ScarGpu g, ScarGpuVec *x, void *out, const char **err) {
    return scar_gpum_get(g, x, out, "download", err);
}

static int scar_gpu_m_download_into(ScarGpu g, ScarGpuVec *x, int32_t n, void *out, const char **err) {
    if (n != x->n)
        @@PANIC@@(SCAR_TR("gpu.download_into: the lengths are different (GpuVec %d, Vec %d)",
                          "gpu.download_into: los largos son distintos (GpuVec %d, Vec %d)"), x->n, n);
    return scar_gpum_get(g, x, out, "download_into", err);
}

// The 20 numbers of a batched product, in the order of the shader's push constants (after nz1)
typedef struct {
    uint32_t nz1, m, k, n, nz2;
    uint32_t a_off, a_z1, a_z2, a_i, a_p;
    uint32_t b_off, b_z1, b_z2, b_p, b_j;
    uint32_t c_off, c_z1, c_z2, c_i, c_j;
} ScarGpumSteps;

static const char *const scar_gpum_step_names[20] = {
    "nz1", "m", "k", "n", "nz2", "a_off", "a_z1", "a_z2", "a_i", "a_p",
    "b_off", "b_z1", "b_z2", "b_p", "b_j", "c_off", "c_z1", "c_z2", "c_i", "c_j"};

// The last place a, b or c touches, without overflow (the interpreter's numbers have no limit)
static scar_i128 scar_gpum_last(const ScarGpumSteps *s, uint32_t off, uint32_t z1, uint32_t z2, uint32_t r1,
                                uint32_t r2, uint32_t rows, uint32_t cols) {
    scar_i128 last = scar_i128_u64(off);
    last = scar_i128_add(last, scar_i128_u64((uint64_t)(s->nz1 - 1) * z1));
    last = scar_i128_add(last, scar_i128_u64((uint64_t)(s->nz2 - 1) * z2));
    last = scar_i128_add(last, scar_i128_u64((uint64_t)(rows - 1) * r1));
    return scar_i128_add(last, scar_i128_u64((uint64_t)(cols - 1) * r2));
}

static void scar_gpum_check(const ScarGpumSteps *s, const ScarGpuVec *c, const ScarGpuVec *a, const ScarGpuVec *b) {
    const char *name = "gpu.accumulate_product_strided";
    const uint32_t *p = (const uint32_t *)s;
    (void)p;
    if (c == a || c == b) @@PANIC@@(SCAR_TR("%s: c cannot be a or b", "%s: c no puede ser a ni b"), name);
    struct { const char *what; int32_t len; uint32_t off, z1, z2, r1, r2, rows, cols; } part[3] = {
        {"a", a->n, s->a_off, s->a_z1, s->a_z2, s->a_i, s->a_p, s->m, s->k},
        {"b", b->n, s->b_off, s->b_z1, s->b_z2, s->b_p, s->b_j, s->k, s->n},
        {"c", c->n, s->c_off, s->c_z1, s->c_z2, s->c_i, s->c_j, s->m, s->n},
    };
    for (int t = 0; t < 3; t++) {
        if (!(s->nz1 && s->nz2 && part[t].rows && part[t].cols)) continue;
        scar_i128 last = scar_gpum_last(s, part[t].off, part[t].z1, part[t].z2, part[t].r1, part[t].r2,
                                        part[t].rows, part[t].cols);
        if (!scar_i128_fits_i64(last) || (int64_t)scar_i128_low(last) >= part[t].len) {
            char txt[48];
            scar_i128_text(last, txt);
            @@PANIC@@(SCAR_TR("%s: %s goes past the end of its GpuVec (length %d, it reads up to %s)",
                              "%s: %s se pasa del final de su GpuVec (largo %d, lee hasta %s)"),
                      name, part[t].what, part[t].len, txt);
        }
    }
    // each element of c in its own place (if not, the order of the card would change the result)
    if (!(s->nz1 && s->nz2 && s->m && s->n)) return;
    unsigned char *seen = calloc((size_t)c->n, 1);
    if (!seen) @@PANIC@@(SCAR_TR("%s: there is no memory", "%s: no hay memoria"), name);
    for (uint32_t z1 = 0; z1 < s->nz1; z1++)
        for (uint32_t z2 = 0; z2 < s->nz2; z2++) {
            uint64_t base = s->c_off + (uint64_t)z1 * s->c_z1 + (uint64_t)z2 * s->c_z2;
            for (uint32_t i = 0; i < s->m; i++)
                for (uint32_t j = 0; j < s->n; j++) {
                    uint64_t x = base + (uint64_t)i * s->c_i + (uint64_t)j * s->c_j;
                    if (seen[x]) {
                        free(seen);
                        @@PANIC@@(SCAR_TR("%s: two elements of c fall on the same place (%llu): the steps of c have "
                                          "to give a different place to each one",
                                          "%s: dos elementos de c caen en el mismo lugar (%llu): los pasos de c "
                                          "tienen que darle un lugar distinto a cada uno"),
                                  name, (unsigned long long)x);
                    }
                    seen[x] = 1;
                }
        }
    free(seen);
}

#if SCAR_GPU_VULKAN
// Records the product on the card. A dispatch has at most 65535 groups on each axis (what every
// card promises): a bigger one goes in pieces, moving the offsets (each piece touches other
// elements of c, so the result is the same).
static int scar_gpum_record(ScarGpumSteps s, ScarGpuBuffer *const *bufs) {
    enum { LIM = 65535, TILE = 16 };
    if ((s.n + TILE - 1) / TILE > LIM) {
        uint32_t step = LIM * TILE, all = s.n;
        for (uint32_t j = 0; j < all; j += step) {
            ScarGpumSteps t = s;
            t.n = all - j < step ? all - j : step;
            t.b_off += j * s.b_j;
            t.c_off += j * s.c_j;
            if (scar_gpum_record(t, bufs) != 0) return -1;
        }
        return 0;
    }
    if ((s.m + TILE - 1) / TILE > LIM) {
        uint32_t step = LIM * TILE, all = s.m;
        for (uint32_t i = 0; i < all; i += step) {
            ScarGpumSteps t = s;
            t.m = all - i < step ? all - i : step;
            t.a_off += i * s.a_i;
            t.c_off += i * s.c_i;
            if (scar_gpum_record(t, bufs) != 0) return -1;
        }
        return 0;
    }
    if (s.nz2 > LIM) {
        uint32_t all = s.nz2;
        for (uint32_t z = 0; z < all; z += LIM) {
            ScarGpumSteps t = s;
            t.nz2 = all - z < LIM ? all - z : LIM;
            t.a_off += z * s.a_z2;
            t.b_off += z * s.b_z2;
            t.c_off += z * s.c_z2;
            if (scar_gpum_record(t, bufs) != 0) return -1;
        }
        return 0;
    }
    if ((uint64_t)s.nz1 * s.nz2 > LIM) {
        uint32_t per = LIM / s.nz2, all = s.nz1;
        for (uint32_t z = 0; z < all; z += per) {
            ScarGpumSteps t = s;
            t.nz1 = all - z < per ? all - z : per;
            t.a_off += z * s.a_z1;
            t.b_off += z * s.b_z1;
            t.c_off += z * s.c_z1;
            if (scar_gpum_record(t, bufs) != 0) return -1;
        }
        return 0;
    }
    return scar_gpu_record(scar_gpum_prog, bufs, 3, (const uint32_t *)&s + 1, 19 * sizeof(uint32_t), (s.n + TILE - 1) / TILE,
                           (s.m + TILE - 1) / TILE, s.nz1 * s.nz2);
}
#endif

static void scar_gpum_product(ScarGpu g, const char *what, const ScarGpumSteps *s, ScarGpuVec *c, ScarGpuVec *a,
                              ScarGpuVec *b) {
    // there is no Result here to say it: a closed Gpu is a mistake in the program
    if (g != atomic_load(&scar_gpum_owner))
        @@PANIC@@(SCAR_TR("gpu.%s: the Gpu is closed", "gpu.%s: la Gpu está cerrada"), what);
    scar_gpum_own(g, c, what);
    scar_gpum_own(g, a, what);
    scar_gpum_own(g, b, what);
    if (scar_gpum_why[0]) return;   // the card failed: the next call that moves data or waits says it
    if (!(s->nz1 && s->nz2 && s->m && s->n)) return;   // nothing to write
#if SCAR_GPU_VULKAN
    if (scar_gpum_vk) {
        ScarGpuBuffer *bufs[3] = {(ScarGpuBuffer *)c->buf, (ScarGpuBuffer *)a->buf, (ScarGpuBuffer *)b->buf};   // bindings 0, 1, 2 of the shader
        pthread_mutex_lock(&scar_gpum_lock);
        if (scar_gpum_record(*s, bufs) != 0) scar_gpum_broken(scar_gpu_error());
        pthread_mutex_unlock(&scar_gpum_lock);
        if (scar_gpum_look) scar_gpum_look();
        return;
    }
#endif
    // the fallback: each element of c adds its k products in order (p = 0, 1, ...), rounding each
    // product and each sum to f32 (scar build compiles without FMA): the shader's order
    const float *A = a->host, *B = b->host;
    float *C = c->host;
    for (uint32_t z1 = 0; z1 < s->nz1; z1++)
        for (uint32_t z2 = 0; z2 < s->nz2; z2++) {
            uint64_t ba = s->a_off + (uint64_t)z1 * s->a_z1 + (uint64_t)z2 * s->a_z2;
            uint64_t bb = s->b_off + (uint64_t)z1 * s->b_z1 + (uint64_t)z2 * s->b_z2;
            uint64_t bc = s->c_off + (uint64_t)z1 * s->c_z1 + (uint64_t)z2 * s->c_z2;
            for (uint32_t i = 0; i < s->m; i++)
                for (uint32_t j = 0; j < s->n; j++) {
                    float *dst = C + bc + (uint64_t)i * s->c_i + (uint64_t)j * s->c_j;
                    float acc = *dst;
                    const float *pa = A + ba + (uint64_t)i * s->a_i;
                    const float *pb = B + bb + (uint64_t)j * s->b_j;
                    for (uint32_t q = 0; q < s->k; q++) {
                        float prod = pa[(uint64_t)q * s->a_p] * pb[(uint64_t)q * s->b_p];
                        acc = acc + prod;
                    }
                    *dst = acc;
                }
        }
}

static void scar_gpu_m_accumulate_product(ScarGpu g, ScarGpuVec *c, ScarGpuVec *a, ScarGpuVec *b, int32_t m,
                                          int32_t k, int32_t n) {
    if (m < 0 || k < 0 || n < 0)
        @@PANIC@@(SCAR_TR("accumulate_product: m, k and n cannot be negative (%d, %d and %d)",
                          "accumulate_product: m, k y n no pueden ser negativos (%d, %d y %d)"), m, k, n);
    if ((int64_t)c->n != (int64_t)m * n || (int64_t)a->n != (int64_t)m * k || (int64_t)b->n != (int64_t)k * n)
        @@PANIC@@(SCAR_TR("accumulate_product: the lengths do not match m = %d, k = %d and n = %d (c: %d, a: %d, b: %d)",
                          "accumulate_product: los largos no calzan con m = %d, k = %d y n = %d (c: %d, a: %d, b: %d)"),
                  m, k, n, c->n, a->n, b->n);
    if (c->n > 0 && ((c == a && a->n > 0) || (c == b && b->n > 0)))
        @@PANIC@@(SCAR_TR("accumulate_product: c cannot overlap with a or b",
                          "accumulate_product: c no puede pisarse con a ni con b"));
    // row by row: the batched product with one batch
    ScarGpumSteps s = {1, (uint32_t)m, (uint32_t)k, (uint32_t)n, 1,
                       0, 0, 0, (uint32_t)k, 1,
                       0, 0, 0, (uint32_t)n, 1,
                       0, 0, 0, (uint32_t)n, 1};
    scar_gpum_product(g, "accumulate_product", &s, c, a, b);
}

static void scar_gpu_m_accumulate_product_strided(ScarGpu g, ScarGpuVec *c, ScarGpuVec *a, ScarGpuVec *b,
                                                  Vec_i32 p) {
    const char *name = "gpu.accumulate_product_strided";
    if (p.len != 20)
        @@PANIC@@(SCAR_TR("%s: expects 20 numbers (nz1, m, k, n, nz2, a_off, a_z1, a_z2, a_i, a_p, b_off, b_z1, b_z2, "
                          "b_p, b_j, c_off, c_z1, c_z2, c_i, c_j), got %d",
                          "%s: espera 20 números (nz1, m, k, n, nz2, a_off, a_z1, a_z2, a_i, a_p, b_off, b_z1, b_z2, "
                          "b_p, b_j, c_off, c_z1, c_z2, c_i, c_j), se dieron %d"), name, p.len);
    uint32_t v[20];
    for (int i = 0; i < 20; i++) {
        if (p.data[i] < 0)
            @@PANIC@@(SCAR_TR("%s: %s cannot be negative (%d)", "%s: %s no puede ser negativo (%d)"),
                      name, scar_gpum_step_names[i], p.data[i]);
        v[i] = (uint32_t)p.data[i];
    }
    ScarGpumSteps s;
    memcpy(&s, v, sizeof s);
    scar_gpum_check(&s, c, a, b);
    scar_gpum_product(g, "accumulate_product_strided", &s, c, a, b);
}
