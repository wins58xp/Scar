#include <stdio.h>
#include <stdint.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <stdarg.h>
#include <malloc.h>
#if defined(__SANITIZE_ADDRESS__)
static volatile size_t scar_san_sink;
static inline const char *scar_san_str(const char *s) {
    if (s) scar_san_sink = strlen(s);
    return s;
}
#define SCAR_SAN_STR(s) scar_san_str(s)
#else
#define SCAR_SAN_STR(s) (s)
#endif

/* Language of the messages (i18n.py): SCAR_LANG=es or =en when running the
   binary; if it is not set (or is something else), SCAR_LANG_DEFAULT_ES, which the codegen
   sets the same as i18n.DEFAULT. It is read once and kept (atomic: several
   tasks may read it at once). That way the binary and the interpreter
   always print in the same language. */
#ifndef SCAR_LANG_DEFAULT_ES
#define SCAR_LANG_DEFAULT_ES 0
#endif
static int scar_lang_es_cache = -1;
static inline __attribute__((unused)) int scar_lang_es(void) {
    int v = __atomic_load_n(&scar_lang_es_cache, __ATOMIC_RELAXED);
    if (v < 0) {
        const char *l = getenv("SCAR_LANG");
        v = SCAR_LANG_DEFAULT_ES;
        if (l && (l[0] == 'e' || l[0] == 'E')) {
            if (l[1] == 's' || l[1] == 'S') v = 1;
            else if (l[1] == 'n' || l[1] == 'N') v = 0;
        }
        __atomic_store_n(&scar_lang_es_cache, v, __ATOMIC_RELAXED);
    }
    return v;
}
#define SCAR_TR(en, es) (scar_lang_es() ? (es) : (en))

/* An environment variable by its English name. The previous Spanish one
   (SCAR_TAREAS for SCAR_TASKS...) is no longer read since stage 6 of the
   English names: if it is set, a one-line notice says which one to use, so
   that a program run with the old name does not change behavior silently. */
static inline __attribute__((unused)) const char *scar_getenv_checked(const char *name, const char *old) {
    if (getenv(old))
        fprintf(stderr, SCAR_TR("SCAR: %s is the old name of %s and is no longer read: use %s\n",
                                "SCAR: %s es el nombre anterior de %s y ya no se lee: usa %s\n"),
                old, name, name);
    return getenv(name);
}

