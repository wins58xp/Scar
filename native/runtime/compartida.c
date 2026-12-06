// Compartida: n u64 que ven todas las tareas que la tienen (ver COMP_MARK en
// types_.py). Un solo bloque: el contador de referencias, el largo y los datos.
// Cada lectura y escritura es un atómico relajado de 64 bits: una entrada nunca
// queda a medias, pero no hay orden entre entradas distintas (quien guarda dos
// valores que van juntos los valida, por ejemplo con clave ^ dato). Solo guarda
// números, así que una tarea nunca queda con memoria liberada adentro.
#include <stdatomic.h>

typedef struct ScarCompartida {
    atomic_long refs;
    void *bloque;   // lo que devolvió calloc (para el free): t queda alineada a 16 adentro
    int32_t n;
    // alineado a 16: cada par (i par, i + 1) de poner_par/buscar_par queda en 16
    // bytes alineados, que con AVX se leen y escriben de una vez
    _Alignas(16) _Atomic uint64_t d[];
} ScarCompartida;

static ScarCompartida *scar_compartida_nueva(int32_t n) {
    if (n < 0) {
        @@PANIC@@("compartida_nueva: el largo no puede ser negativo (%d)", n);
    }
    // calloc: todas en cero (un _Atomic uint64_t en cero es todo bits en cero).
    // 16 bytes de más para dejarla alineada a 16 adentro, en cualquier sistema
    // (aligned_alloc no está en todos)
    void *bloque = calloc(1, sizeof(ScarCompartida) + (size_t)n * sizeof(uint64_t) + 16);
    ScarCompartida *t = bloque ? (ScarCompartida *)(((uintptr_t)bloque + 15) & ~(uintptr_t)15) : NULL;
    if (!t) {
        @@PANIC@@("compartida_nueva: no hay memoria para %d u64", n);
    }
    atomic_init(&t->refs, 1);
    t->bloque = bloque;
    t->n = n;
    return t;
}

// otra referencia al mismo arreglo (t.clonar(), al lanzar una tarea, al copiar un
// struct que la tiene en un campo)
static ScarCompartida *scar_compartida_incref(ScarCompartida *t) {
    if (t) atomic_fetch_add_explicit(&t->refs, 1, memory_order_relaxed);
    return t;
}

// la suelta quien la tenía; la última la libera. acq_rel: lo que escribió cada
// tarea se ve antes del free (como el decref de un Chan)
static void scar_compartida_decref(ScarCompartida *t) {
    if (t && atomic_fetch_sub_explicit(&t->refs, 1, memory_order_acq_rel) == 1) free(t->bloque);
}

static inline uint64_t scar_compartida_leer(ScarCompartida *t, int32_t i) {
#ifndef SCAR_RAPIDO
    if (i < 0 || i >= t->n) {
        @@PANIC@@("índice fuera de rango: %d (longitud %d)", i, t->n);
    }
#endif
    return atomic_load_explicit(&t->d[i], memory_order_relaxed);
}

// t.precargar(i): le pide al procesador que traiga la entrada i a la caché
// mientras el programa sigue (un motor de ajedrez la pide al hacer la jugada y
// la lee después, en el nodo hijo). No lee ni escribe nada.
static inline void scar_compartida_precargar(ScarCompartida *t, int32_t i) {
#ifndef SCAR_RAPIDO
    if (i < 0 || i >= t->n) {
        @@PANIC@@("índice fuera de rango: %d (longitud %d)", i, t->n);
    }
#endif
    __builtin_prefetch((const void *)&t->d[i], 0, 3);
}

static inline void scar_compartida_poner(ScarCompartida *t, int32_t i, uint64_t x) {
#ifndef SCAR_RAPIDO
    if (i < 0 || i >= t->n) {
        @@PANIC@@("índice fuera de rango: %d (longitud %d)", i, t->n);
    }
#endif
    atomic_store_explicit(&t->d[i], x, memory_order_relaxed);
}

// t.poner_par(i, a, b) y t.buscar_par(i, a): los dos números de un par (i par,
// i + 1) se escriben y se leen de una vez: quien lee con buscar_par ve los dos
// de antes o los dos nuevos, nunca uno de cada escritura (una tabla de
// transposición: la clave y el dato juntos, sin la cuenta clave ^ dato).
// Con AVX, en x86-64, una lectura o escritura de 16 bytes alineados es atómica
// (lo garantizan Intel y AMD para los procesadores con AVX): una sola
// instrucción vmovdqa (en asm, para que el compilador no la parta en dos). Sin
// AVX, con TSan (que no entiende esa instrucción) o en otro procesador: un
// candado chico por grupo de pares (256 candados, el par i usa el (i / 2) % 256).
// leer y poner (de a uno) no toman el candado: un par que también se escribe de
// a uno puede verse a medias, como siempre.
#if defined(__SANITIZE_THREAD__)
#define SCAR_PAR_CANDADO 1
#elif defined(__has_feature)
#if __has_feature(thread_sanitizer)
#define SCAR_PAR_CANDADO 1
#endif
#endif
#if !defined(SCAR_PAR_CANDADO) && !(defined(__x86_64__) && defined(__AVX__))
#define SCAR_PAR_CANDADO 1
#endif

static inline void scar_compartida_revisar_par(ScarCompartida *t, int32_t i, const char *que) {
#ifndef SCAR_RAPIDO
    if ((i & 1) != 0 || i < 0 || i >= t->n - 1) {
        @@PANIC@@("%s: el índice tiene que ser par y tener otro después: %d (longitud %d)", que, i, t->n);
    }
#else
    (void)t; (void)i; (void)que;
#endif
}

#ifdef SCAR_PAR_CANDADO
static atomic_int scar_compartida_candados[256];
static inline void scar_compartida_tomar(int32_t i) {
    atomic_int *c = &scar_compartida_candados[(i >> 1) & 255];
    while (atomic_exchange_explicit(c, 1, memory_order_acquire)) {
        while (atomic_load_explicit(c, memory_order_relaxed)) {
#if defined(__x86_64__) || defined(__i386__)
            __builtin_ia32_pause();
#endif
        }
    }
}
static inline void scar_compartida_soltar(int32_t i) {
    atomic_store_explicit(&scar_compartida_candados[(i >> 1) & 255], 0, memory_order_release);
}
#endif

static inline void scar_compartida_poner_par(ScarCompartida *t, int32_t i, uint64_t a, uint64_t b) {
    scar_compartida_revisar_par(t, i, "poner_par");
#ifdef SCAR_PAR_CANDADO
    scar_compartida_tomar(i);
    atomic_store_explicit(&t->d[i], a, memory_order_relaxed);
    atomic_store_explicit(&t->d[i + 1], b, memory_order_relaxed);
    scar_compartida_soltar(i);
#else
    typedef long long scar_v2 __attribute__((vector_size(16)));
    scar_v2 v = {(long long)a, (long long)b};
    __asm__ volatile("vmovdqa %1, %0" : "=m"(*(scar_v2 *)&t->d[i]) : "x"(v));
#endif
}

static inline void scar_compartida_leer_par(ScarCompartida *t, int32_t i, uint64_t *a, uint64_t *b,
                                            const char *que) {
    scar_compartida_revisar_par(t, i, que);
#ifdef SCAR_PAR_CANDADO
    scar_compartida_tomar(i);
    *a = atomic_load_explicit(&t->d[i], memory_order_relaxed);
    *b = atomic_load_explicit(&t->d[i + 1], memory_order_relaxed);
    scar_compartida_soltar(i);
#else
    typedef long long scar_v2 __attribute__((vector_size(16)));
    scar_v2 v;
    __asm__ volatile("vmovdqa %1, %0" : "=x"(v) : "m"(*(const scar_v2 *)&t->d[i]));
    *a = (uint64_t)v[0];
    *b = (uint64_t)v[1];
#endif
}
