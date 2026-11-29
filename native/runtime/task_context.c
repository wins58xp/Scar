// Condvars de espera con reloj monotonico (un cambio de la
// hora del sistema no adelanta ni atrasa un sleep o un join).
static void scar_cond_init_mono(ScarCond *c) { scar_cond_init(c, 1); }

// instante absoluto (CLOCK_MONOTONIC) dentro de 'secs' segundos
static struct timespec scar_abs_mono(double secs) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    if (secs < 0) secs = 0;
    time_t whole = (time_t)secs;
    long nsec = ts.tv_nsec + (long)((secs - (double)whole) * 1e9);
    ts.tv_sec += whole + nsec / 1000000000L;
    ts.tv_nsec = nsec % 1000000000L;
    return ts;
}

static TaskContext* scar_ctx_new(const char *name, TaskContext *parent) {
    TaskContext *ctx = malloc(sizeof(TaskContext));
    ctx->name = name;
    ctx->rand_semilla = SCAR_RAND_SEMILLA_HIJA();  // en el hilo de la madre
    atomic_init(&ctx->cancelled, 0);
    atomic_init(&ctx->panicked, 0);
    atomic_init(&ctx->joined, 0);
    atomic_init(&ctx->completed, 0);
    atomic_init(&ctx->finished, 0);
    pthread_mutex_init(&ctx->injected_lock, NULL);
    ctx->injected_slots = NULL;  // ver TaskContext
    ctx->inyectar = NULL;
    ctx->panic_msg = NULL;
    ctx->free_retval = NULL;
    ctx->parent = parent;
    ctx->children = NULL;
    ctx->n_children = 0;
    ctx->cap_children = 0;
    pthread_mutex_init(&ctx->children_mu, NULL);
    pthread_mutex_init(&ctx->wait_lock, NULL);
    ctx->wait_mu = NULL;
    ctx->wait_cond = NULL;
    pthread_mutex_init(&ctx->done_mu, NULL);
    scar_cond_init_mono(&ctx->done_cond);
    ctx->done = 0;
    pthread_mutex_init(&ctx->sleep_mu, NULL);
    scar_cond_init_mono(&ctx->sleep_cond);
    scar_arena_init(&ctx->arena);
    ctx->retval_fibra = NULL;
    atomic_init(&ctx->fibra_terminada, 0);
    return ctx;
}

// Un texto armado de tres partes, guardado una sola vez por combinación y nunca
// soltado (vive lo que el programa): los Err de inject_chan sobre un Task<T> sin
// nombre llevan el nombre de la tarea, que recién se sabe al correr, y un
// Result guarda su texto sin copiarlo.
typedef struct ScarTextoFijo { struct ScarTextoFijo *sig; char texto[]; } ScarTextoFijo;
static ScarTextoFijo *scar_textos_fijos = NULL;
static pthread_mutex_t scar_textos_fijos_mu = PTHREAD_MUTEX_INITIALIZER;
__attribute__((unused))
static const char *scar_texto_fijo(const char *a, const char *b, const char *c) {
    size_t la = strlen(a), lb = strlen(b), lc = strlen(c);
    pthread_mutex_lock(&scar_textos_fijos_mu);
    for (ScarTextoFijo *t = scar_textos_fijos; t; t = t->sig) {
        if (strncmp(t->texto, a, la) == 0 && strncmp(t->texto + la, b, lb) == 0
                && strcmp(t->texto + la + lb, c) == 0) {
            pthread_mutex_unlock(&scar_textos_fijos_mu);
            return t->texto;
        }
    }
    ScarTextoFijo *t = malloc(sizeof(ScarTextoFijo) + la + lb + lc + 1);
    const char *r = "inject_chan: sin memoria";
    if (t) {
        memcpy(t->texto, a, la);
        memcpy(t->texto + la, b, lb);
        memcpy(t->texto + la + lb, c, lc + 1);
        t->sig = scar_textos_fijos;
        scar_textos_fijos = t;
        r = t->texto;
    }
    pthread_mutex_unlock(&scar_textos_fijos_mu);
    return r;
}

static void scar_panic(const char *fmt, ...) __attribute__((noreturn));
static _Atomic int scar_hilos_vivos;

// Arranca la tarea: un hilo del sistema (SCAR_TAREAS=hilos) o una fibra del
// planificador (livianas). Si no se puede (sin hilos o sin memoria para la
// pila), la tarea queda como terminada sin correr (así ningún join ni la
// limpieza de la madre la espera) y es un panic de quien la lanzaba, con la
// causa: antes pthread_create fallaba en silencio y el join decía "probable
// deadlock" a los 8 s.
static void scar_tarea_lanzar(TaskContext *ctx, void *(*fn)(void *), void *args) {
    int rc = 0;
#ifdef SCAR_PLANIFICADOR
    if (scar_livianas) {
        ScarFibra *f = scar_fibra_nueva(fn, args, ctx);
        // la tarea nueva queda de "siguiente" en este mismo trabajador (como el
        // runnext de Go): un spawn seguido de join corre sin cruzar de núcleo.
        // Si la madre sigue trabajando, la hija pasa a la cola con el próximo
        // spawn o cuando la madre cede el turno, y ahí otro trabajador la toma.
        if (f) { scar_listo(f, 1); return; }
        rc = errno ? errno : ENOMEM;
    } else
#endif
    rc = scar_hilo_lanzar(&ctx->thread, &ctx->pila, fn, args);
    if (rc == 0) return;
    atomic_fetch_sub(&scar_hilos_vivos, 1);
    atomic_store(&ctx->joined, 1);
    atomic_store(&ctx->finished, 1);
    atomic_store(&ctx->fibra_terminada, 1);
    pthread_mutex_lock(&ctx->done_mu);
    ctx->done = 1;
    pthread_mutex_unlock(&ctx->done_mu);
    free(args);
#ifdef SCAR_PLANIFICADOR
    if (scar_livianas)
        scar_panic("no se pudo lanzar la tarea '%s': no hay memoria para su pila (%s)",
                   ctx->name, strerror(rc));
#endif
    scar_panic("no se pudo lanzar la tarea '%s': el sistema no da más hilos (%s). "
               "Cada tarea es un hilo: el límite es ulimit -u; con "
               "SCAR_TAREAS=livianas muchas tareas comparten pocos hilos",
               ctx->name, strerror(rc));
}

// La fibra de una tarea terminó (ya no corre en su pila): su resultado.
__attribute__((unused))
static void scar_tarea_fibra_termino(void *tarea, void *resultado) {
    TaskContext *ctx = tarea;
    ctx->retval_fibra = resultado;
    atomic_store_explicit(&ctx->fibra_terminada, 1, memory_order_release);
}

// El gemelo de pthread_join: espera a que la tarea ya no corra (después de
// scar_ctx_mark_done le quedan unas líneas) y da su resultado.
static void scar_tarea_recoger(TaskContext *ctx, void **retval) {
#ifdef SCAR_PLANIFICADOR
    if (scar_livianas) {
        while (!atomic_load_explicit(&ctx->fibra_terminada, memory_order_acquire)) scar_ceder();
        *retval = ctx->retval_fibra;
        return;
    }
#endif
    pthread_join(ctx->thread, retval);
    scar_hilo_pila_soltar(&ctx->pila);
}

// Ultimo paso del wrapper de una task (normal, panic o
// cancelacion). Despierta a quien este en join() sobre ella.
static void scar_ctx_mark_done(TaskContext *ctx) {
    pthread_mutex_lock(&ctx->done_mu);
    ctx->done = 1;
    scar_cond_broadcast(&ctx->done_cond);
    pthread_mutex_unlock(&ctx->done_mu);
}

static void scar_ctx_add_child(TaskContext *parent, TaskContext *child) {
    pthread_mutex_lock(&parent->children_mu);
    if (parent->n_children == parent->cap_children) {
        parent->cap_children = parent->cap_children ? parent->cap_children * 2 : 4;
        parent->children = realloc(parent->children,
            parent->cap_children * sizeof(TaskContext*));
    }
    parent->children[parent->n_children++] = child;
    pthread_mutex_unlock(&parent->children_mu);
}

// libera un TaskContext YA reapado/joineado (ver scar_cancel_children
// mas abajo, unico lugar que la llama): para ese punto el hilo del
// hijo ya termino (pthread_join lo garantiza) y sus propios hijos ya
// fueron liberados por el propio scar_cancel_children() del hijo antes
// de retornar -- nadie mas puede tocar este ctx despues de esto.
static void scar_ctx_free(TaskContext *ctx) {
    pthread_mutex_destroy(&ctx->children_mu);
    pthread_mutex_destroy(&ctx->wait_lock);
    pthread_mutex_destroy(&ctx->injected_lock);
    pthread_mutex_destroy(&ctx->done_mu);
    scar_cond_destroy(&ctx->done_cond);
    pthread_mutex_destroy(&ctx->sleep_mu);
    scar_cond_destroy(&ctx->sleep_cond);
    free(ctx->injected_slots);  // NULL si la task no tiene 'accepts'
    free(ctx->children);
    free(ctx->panic_msg);
    free(ctx);
}

// Unico punto de entrada para cancelar un TaskContext (lo usan
// scar_cancel_siblings, scar_cancel_children y el timeout de
// scar_join_wait): ademas de marcar 'cancelled', si ese ctx
// esta bloqueado AHORA MISMO en un scar_cond_wait() sin timeout de
// scar_chan_send_*/recv_* (ver wait_mu/wait_cond en TaskContext), lo
// despierta al toque en vez de dejarlo dormido hasta que otro
// send()/recv()/close() en ese mismo canal lo despierte por su cuenta
// (que podria no pasar nunca -- ya no hay deadline de 200us de respaldo).
//
// El lock+broadcast+unlock de abajo se hace primero bajo wait_lock (para
// leer wait_mu/wait_cond de forma segura) y despues bajo el propio mutex
// del canal apuntado por wait_mu (requisito de POSIX para que
// scar_cond_broadcast() tenga garantizado despertar a quien esta en
// scar_cond_wait() sobre ese mismo par mutex/cond -- broadcastear sin
// tener el mutex tomado es una carrera clasica de "signal perdido").
// Si el ctx no esta bloqueado en ningun canal (wait_mu NULL, el caso
// comun), esto es solo el atomic_store de antes mas un lock/unlock chico
// de wait_lock que nunca tiene contencion real.
// (condicion de carrera real hallada por TSan en
// prototipo_router_verificado, 1 de cada ~40 corridas): antes se leia
// wait_mu/wait_cond bajo wait_lock, se SOLTABA wait_lock y recien
// despues se tomaba el mutex del canal. En ese hueco la tarea
// cancelada podia despertar, desregistrarse, desenrollar y liberar el
// canal (decref): use-after-free sobre su mutex/condvar. Ahora
// wait_lock se mantiene mientras se avisa: la tarea no puede
// desregistrarse (necesita wait_lock), asi que no puede llegar a
// liberar el canal en medio. El mutex del canal se toma con trylock:
// la tarea toma mu -> wait_lock al registrarse, y bloquearse aca en
// wait_lock -> mu seria un deadlock por orden de candados. Si esta
// ocupado, se suelta todo y se reintenta.
static void scar_cancel_notify(TaskContext *ctx) {
    atomic_store(&ctx->cancelled, 1);
    for (;;) {
        pthread_mutex_lock(&ctx->wait_lock);
        pthread_mutex_t *mu = ctx->wait_mu;
        ScarCond *cond = ctx->wait_cond;
        if (!mu || !cond) {
            pthread_mutex_unlock(&ctx->wait_lock);
            return;
        }
        if (pthread_mutex_trylock(mu) == 0) {
            scar_cond_broadcast(cond);
            pthread_mutex_unlock(mu);
            pthread_mutex_unlock(&ctx->wait_lock);
            return;
        }
        pthread_mutex_unlock(&ctx->wait_lock);
        struct timespec espera = { .tv_sec = 0, .tv_nsec = 1000 };
        nanosleep(&espera, NULL);
    }
}

// semantica "nursery": cuando 'ctx' panickea, cancela de
// inmediato a sus hermanas (los otros hijos de su mismo padre) -- no
// hace falta esperar a que el padre termine o haga join() para dejar
// de trabajar en vano.
static void scar_cancel_siblings(TaskContext *ctx) {
    if (!ctx->parent) return;
    TaskContext *parent = ctx->parent;
    pthread_mutex_lock(&parent->children_mu);
    for (int i = 0; i < parent->n_children; i++) {
        TaskContext *sib = parent->children[i];
        if (sib != ctx) scar_cancel_notify(sib);
    }
    pthread_mutex_unlock(&parent->children_mu);
}

// concurrencia estructurada: al terminar 'ctx' (por la razon que sea),
// sus hijos que sigan vivos sin join() se cancelan y se reapan aca --
// nunca quedan huerfanos trabajando sin supervision (ver run_main()/
// spawn_task() en el interprete).
static void scar_cancel_children(TaskContext *ctx) {
    pthread_mutex_lock(&ctx->children_mu);
    int n = ctx->n_children;
    TaskContext **kids = ctx->children;
    for (int i = 0; i < n; i++) scar_cancel_notify(kids[i]);
    pthread_mutex_unlock(&ctx->children_mu);
    for (int i = 0; i < n; i++) {
        int expected = 0;
        if (atomic_compare_exchange_strong(&kids[i]->joined, &expected, 1)) {
            // Nadie mas va a ver este retval (ganamos la carrera contra
            // un .join() de usuario -- 'joined' pasa de 0 a 1 aca mismo):
            // liberarlo ahora evita perderlo en un spawn sin join
            // (fire-and-forget). Si SI hubiera .join() de usuario,
            // este compare_exchange falla y el retval sigue siendo su
            // responsabilidad -- sin cambio para ese camino.
            void *__scar_orphan_retval = NULL;
            scar_tarea_recoger(kids[i], &__scar_orphan_retval);
            if (__scar_orphan_retval && kids[i]->free_retval) {
                kids[i]->free_retval(__scar_orphan_retval);
            }
        }
    }
    // Recien aca, con los 'n' hilos hijos YA confirmados muertos (el
    // 'join' de arriba, sea el reap o el que ya habia hecho el
    // codigo de usuario via '.join()', garantiza que terminaron), es
    // seguro liberar cada TaskContext. Tiene que ser una segunda
    // pasada, separada de la de arriba: si se liberara adentro del
    // mismo loop que reapa, un hermano TODAVIA VIVO (que el loop no
    // alcanzo todavia) podria panickear por su cuenta entre medio y
    // llamar a scar_cancel_siblings(), que lee este mismo array
    // 'children' del padre -- leyendo un hermano ya liberado unas
    // iteraciones antes (use-after-free). Este es el UNICO lugar del
    // programa que recorre ctx->children, asi que es el unico lugar
    // seguro para liberar cada hijo, exactamente una vez.
    for (int i = 0; i < n; i++) {
        scar_ctx_free(kids[i]);
    }
}

// Deliberadamente NO inline: es el camino frio (solo se toma cuando
// de verdad hay que cancelar), asi que sacarlo del cuerpo de
// scar_cancel_check() lo mantiene chico -- ver el comentario de ahi
// abajo sobre por que eso importa para el loop que lo llama.
// Registro de dueñas vivas del hilo. Cancelar o panickear
// desenrolla con siglongjmp hasta el wrapper de la task, y eso se saltea
// los free() que el codegen emite al cerrar cada scope: todo str/Vec/Map
// (y los campos de los structs de la arena) que estuviera vivo se perdia.
// Ahora cada dueña se da de alta al nacer (direccion de su variable +
// como soltarla) y de baja al morir (free, movimiento, fin de su scope;
// un return trunca el registro a lo que habia al entrar a la funcion).
// Antes del siglongjmp, scar_vivos_soltar() suelta todo lo registrado,
// todavia desde el punto mas profundo, con todos los frames vivos.
@@VIVOS_RUNTIME_C@@
static __attribute__((noinline)) void scar_cancel_unwind(void) {
    TaskContext *ctx = __scar_ctx;
    if (ctx) {
        scar_vivos_soltar();
        siglongjmp(ctx->panic_env, 2);
    }
}

// el safepoint: se llama en el back-edge de cada loop, en
// el prologo del hilo de cada tarea, y en el prologo de cada `fn`
// normal (cubre recursion sin loops). Nunca en ningun
// otro lado.
//
// 'static inline': medido con push/pop de Vec (16M iteraciones entre 4
// tareas), gcc -O2 no
// desenrollaba el loop del caller cuando este chequeo era una llamada
// real fuera de linea -- aun revisando cada 256 vueltas en vez de cada
// una (ver el comentario en WhileStmt/WhileLetStmt de mas arriba),
// un 'call' de verdad en el medio del loop le basta al compilador
// para tratar todo lo que sigue como opaco y no reordenar/desenrollar
// alrededor. El cuerpo de esta funcion es solo una lectura TLS +
// comparacion + un branch raramente tomado (al camino frio de arriba,
// que se queda fuera de linea a proposito) -- chico a proposito para
// que 'inline' sea una sugerencia realista, no solo cosmetica.
static inline void scar_cancel_check(void) {
    TaskContext *ctx = __scar_ctx;
    if (ctx && atomic_load(&ctx->cancelled)) scar_cancel_unwind();
}

// Progreso global del programa (gemelo de _PROGRESO en interpreter.py):
// cada safepoint de trabajo real (back-edge de loop cada 256 vueltas,
// prologo de fn/task, paso de sleep) lo incrementa. scar_join_wait solo
// declara 'probable deadlock' si NINGUNA task avanzo durante
// SCAR_JOIN_TIMEOUT_SECONDS seguidos. Las esperas bloqueadas (canal,
// join, I/O) usan scar_cancel_check a secas y no cuentan.
// Los safepoints calientes (loops, prologos) cuentan en un contador
// propio del hilo y publican al global cada 64: un contador global
// tocado en cada llamada se disputaba entre hilos (46_ tardaba 1,16x).
// Los eventos raros (pasar un mensaje, dormir) publican siempre.
static _Atomic unsigned long scar_progreso = 0;
// Cuantas tasks estan ahora en sleep(). sleep() duerme de una vez (no
// en pasos que cuenten como avance), asi que join() considera que hay progreso mientras
// alguna duerma (va a despertar sola).
static _Atomic int scar_durmiendo = 0;
// scar_progreso_local: en ScarHilo (tls.c)
static inline void scar_avance(void) {
    atomic_fetch_add_explicit(&scar_progreso, 1, memory_order_relaxed);
}
static inline void scar_safepoint(void) {
    if ((++scar_progreso_local & 0x3Fu) == 0) {
        scar_avance();
#ifdef SCAR_PLANIFICADOR
        // con tareas livianas nadie le quita el hilo a una tarea que no espera:
        // en un bucle largo, cede el turno de vez en cuando si hay otras listas
        // (y si venció un plazo -el sleep de otra tarea- y nadie más lo va a
        // ver: los plazos se disparan al buscar trabajo. Sin esto, una tarea
        // que nunca espera dejaba dormida para siempre a la que hizo sleep:
        // 39_cancelacion_durante_send llenaba la memoria.)
        if (scar_livianas && (scar_progreso_local & 0xFFFu) == 0
            && (scar_hay_otras() || scar_plazo_vencido())) scar_ceder();
        // main espera el trabajador 0 (el único donde corre): no hacerla
        // esperar 4096 safepoints, que en una ventana se ve
        else scar_ceder_a_main();
#endif
    }
    scar_cancel_check();
}

// Deadlock SEGURO en canales. Cuantas
// tareas viven (main incluida) y cuantas estan trabadas esperando un
// canal o un join(). Si todas esperan, ninguna duerme y nada avanza en
// dos vueltas seguidas de 250 ms, ninguna va a poder seguir nunca: el
// send()/recv() que lo nota hace panic en vez de colgarse para siempre.
// Una tarea que duerme, lee la red o el teclado, o corre codigo, no
// cuenta como esperando: no hay falsos positivos. Gemelo de
// _EsperaCanal en interpreter.py.
static _Atomic int scar_hilos_vivos = 1;  // declarado arriba (scar_tarea_lanzar)
static _Atomic int scar_hilos_esperando = 0;
// Giro antes de dormir en un canal: antes de dormirse de verdad, la tarea
// prueba un rato si llegó un mensaje (o se liberó lugar). El rato se mide en
// tiempo, no en vueltas: una pausa de CPU dura muy distinto según el
// procesador (medido: en un Ryzen el presupuesto en pausas se agotaba casi al
// instante y el giro dejaba de servir). SCAR_GIRO es el máximo, en
// microsegundos (0 = no girar, el comportamiento de antes); se lee una vez.
// Cada canal ajusta su propio presupuesto dentro de ese máximo (ver
// scar_giro_ajustar). Medirlo con scripts/medir_canales.py.
#ifndef SCAR_GIRO_DEFECTO_US
#define SCAR_GIRO_DEFECTO_US 20
#endif
static int scar_giro_us(void) {
    static _Atomic int us = -1;
    int v = atomic_load_explicit(&us, memory_order_relaxed);
    if (v < 0) {
        const char *e = getenv("SCAR_GIRO");
        v = e ? atoi(e) : SCAR_GIRO_DEFECTO_US;
        if (v < 0) v = 0;
        if (v > 1000000) v = 1000000;   // a lo más 1 s
        atomic_store_explicit(&us, v, memory_order_relaxed);
    }
    return v;
}
static inline long long scar_ahora_ns(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (long long)t.tv_sec * 1000000000LL + t.tv_nsec;
}
// Girar solo sirve si hay un núcleo libre para quien va a mandar el mensaje:
// con más hilos vivos que núcleos, el que gira le roba el procesador justo a
// ese hilo (medido: muchos_a_uno y pool empeoraban en una máquina de 2).
static int scar_nucleos(void) {
    static _Atomic int n = 0;
    int v = atomic_load_explicit(&n, memory_order_relaxed);
    if (v <= 0) {
        long c = sysconf(_SC_NPROCESSORS_ONLN);
        v = c > 0 ? (int)c : 1;
        atomic_store_explicit(&n, v, memory_order_relaxed);
    }
    return v;
}
static inline int scar_conviene_girar(void) {
    if (scar_giro_us() <= 0) return 0;
    if (atomic_load_explicit(&scar_hilos_vivos, memory_order_relaxed) > scar_nucleos()) return 0;
#ifdef SCAR_PLANIFICADOR
    // con tareas livianas, además, solo si este trabajador no tiene otra tarea
    // lista: si la tiene (la pareja de una ida y vuelta, que acaba de quedar
    // de "siguiente"), dormirse y dejarla correr acá cuesta menos que girar.
    // Sin otra lista, la que falta está corriendo en otro núcleo (varios
    // productores y consumidores): ahí girar un momento gana, como con hilos.
    if (scar_livianas) return !scar_hay_otras();
#endif
    return 1;
}
// mientras gira le pueden dejar una tarea lista en su trabajador: deja de girar
static inline int scar_dejar_de_girar(void) {
#ifdef SCAR_PLANIFICADOR
    return scar_livianas && scar_hay_otras();
#else
    return 0;
#endif
}
// El presupuesto de giro de un canal (en nanosegundos) aprende de lo que pasó:
// si el giro sirvió (llegó algo mientras giraba) se duplica, hasta SCAR_GIRO;
// si no sirvió (igual hubo que dormir) baja a la mitad, hasta un mínimo de
// 10 µs. El mínimo tiene que ser mayor que lo que tarda en despertar un hilo
// dormido: con 1 µs, una ida y vuelta que caía una vez a «los dos duermen»
// quedaba ahí para siempre (cada respuesta tardaba lo que tarda despertar al
// otro, más que el giro, así que el giro fallaba y el presupuesto no subía:
// medido en 12 núcleos, corridas de 0.3 µs y de 1-4 µs según cómo empezara).
// Con 10 µs, el que espera alcanza a ver la respuesta del que despertó y la
// ida y vuelta vuelve sola al modo rápido. Lo escriben solo los que esperan,
// y solo si cambia: el que manda no paga nada, y en el modo rápido (presupuesto
// al máximo) nadie escribe esa línea de caché.
//
// Lo de los dos estados estables pasa solo al esperar un mensaje (recv). Al
// esperar lugar en un canal lleno (send) el mínimo es 1 µs, con un presupuesto
// aparte: con 10 µs, ocho productores girando sobre un canal lleno le quitaban
// procesador al consumidor (medido: muchos_a_uno un 8.7 % más lento).
#define SCAR_GIRO_MINIMO_NS 10000
#define SCAR_GIRO_MINIMO_ENVIO_NS 1000
static inline void scar_giro_ajustar(_Atomic int32_t *presupuesto, int sirvio, long long minimo_ns) {
    int32_t v = atomic_load_explicit(presupuesto, memory_order_relaxed);
    long long maximo = (long long)scar_giro_us() * 1000;
    if (maximo > 2000000000LL) maximo = 2000000000LL;
    long long minimo = maximo < minimo_ns ? maximo : minimo_ns;
    long long nuevo = sirvio ? (long long)v * 2 : v / 2;
    if (nuevo > maximo) nuevo = maximo;
    if (nuevo < minimo) nuevo = minimo;
    if (nuevo != v) atomic_store_explicit(presupuesto, (int32_t)nuevo, memory_order_relaxed);
}
static inline void scar_pausa_cpu(void) {
#if defined(__x86_64__) || defined(__i386__)
    __builtin_ia32_pause();
#elif defined(__aarch64__)
    __asm__ __volatile__("yield");
#endif
}

// Una espera de canal (send a uno lleno, recv de uno vacío). Los dos primeros
// campos son de la confirmación del deadlock; los demás, de la lista de los que
// esperan en modo hilos (abajo). El codegen la arma con {~0UL, 0}: el resto en 0.
typedef struct ScarEspera {
    unsigned long visto;
    int quietas;
    ScarCond *cv;
    pthread_mutex_t *mu;
    struct ScarEspera *ant, *sig;
    int vigilar;  // la despertaron para que se ofrezca de vigía
} ScarEspera;

// Deadlock en modo hilos (SCAR_TAREAS=hilos), por eventos. Antes cada hilo que
// esperaba se despertaba cada 250 ms para mirar si todos estaban trabados: con
// 10.000 esperando eran 40.000 despertares por segundo, cada uno peleando el
// candado de su canal, y el sistema no hacía otra cosa. Ahora UNO solo vigila:
// el que, al ponerse a esperar, ve que ya esperan todos (scar_hilos_esperando
// >= scar_hilos_vivos). Ese espera con plazo de 250 ms y confirma como siempre
// (dos plazos seguidos sin progreso, nadie durmiendo, todos esperando); si se
// confirma, él es el que da el deadlock. Los demás esperan sin plazo: los
// despierta solo un mensaje, un lugar libre, una cancelación o el relevo. Si
// todos quedan esperando porque una tarea TERMINÓ (y nadie se puso a esperar
// después), la que termina despierta a una de la lista para que se ofrezca de
// vigía (scar_vigia_relevo). Con pocos hilos da lo mismo que antes; con miles,
// nadie se despierta por reloj salvo la vigía.
#define SCAR_ESPERA_PLAZO_NS 250000000LL
static _Atomic int scar_vigia = 0;          // 1 si alguien vigila
static pthread_mutex_t scar_vigia_mu = PTHREAD_MUTEX_INITIALIZER;
static ScarEspera *scar_vigia_cab = NULL;   // los que esperan sin plazo

static int scar_todos_esperan(void) {
    return atomic_load(&scar_durmiendo) == 0
        && atomic_load(&scar_hilos_esperando) >= atomic_load(&scar_hilos_vivos);
}

// Cuando todos quedan esperando sin que nadie vigile (lo deja así una tarea
// que termina), despierta a una de la lista: se vuelve a poner a esperar y, al
// ver que esperan todos, toma la vigía. El candado de su canal se prueba con
// trylock (quien lo tiene puede estar esperando scar_vigia_mu para salir de la
// lista): si no se puede, se suelta todo y se reintenta.
static void scar_vigia_relevo(void) {
    for (;;) {
        if (!scar_todos_esperan() || atomic_load(&scar_vigia) != 0) return;
        pthread_mutex_lock(&scar_vigia_mu);
        ScarEspera *e = scar_vigia_cab;
        if (!e) { pthread_mutex_unlock(&scar_vigia_mu); return; }
        if (pthread_mutex_trylock(e->mu) == 0) {
            // mientras esté en la lista no puede salir de su espera: su canal vive
            e->vigilar = 1;
            scar_cond_broadcast(e->cv);
            pthread_mutex_unlock(e->mu);
            pthread_mutex_unlock(&scar_vigia_mu);
            return;
        }
        pthread_mutex_unlock(&scar_vigia_mu);
        struct timespec espera = { .tv_sec = 0, .tv_nsec = 1000 };
        nanosleep(&espera, NULL);
    }
}

static int scar_esperar_cond(ScarCond *cv, pthread_mutex_t *mu, ScarEspera *e) {
    atomic_fetch_add(&scar_hilos_esperando, 1);
    int trabado = 0;
#ifdef SCAR_PLANIFICADOR
    // con tareas livianas la espera no tiene plazo: el deadlock lo ve el
    // planificador (scar_detectar_deadlock) y despierta a una como trabada
    if (scar_livianas && scar_fibra_actual()) {
        if (scar_cond_timedwait(cv, mu, NULL) == SCAR_TRABADA) trabado = 1;
        atomic_fetch_sub(&scar_hilos_esperando, 1);
        return trabado;
    }
#endif
    int libre = 0;
    if (scar_todos_esperan() && atomic_compare_exchange_strong(&scar_vigia, &libre, 1)) {
        // la vigía: espera con plazo y confirma
        struct timespec ts;
        clock_gettime(CLOCK_REALTIME, &ts);  // las condvars de canal usan el reloj por defecto
        ts.tv_nsec += (long)SCAR_ESPERA_PLAZO_NS;
        if (ts.tv_nsec >= 1000000000L) { ts.tv_sec++; ts.tv_nsec -= 1000000000L; }
        if (scar_cond_timedwait(cv, mu, &ts) == ETIMEDOUT) {
            unsigned long p = atomic_load_explicit(&scar_progreso, memory_order_relaxed);
            if (p == e->visto && scar_todos_esperan()) {
                if (++e->quietas >= 2) trabado = 1;
            } else {
                e->quietas = 0;
                e->visto = p;
            }
        } else {
            e->quietas = 0;  // la despertó algo de verdad
        }
        atomic_store(&scar_vigia, 0);
    } else {
        // sin plazo: la despierta un mensaje, un lugar libre, una cancelación o
        // el relevo. Se anota bajo su candado (lo tiene: nadie la puede
        // despertar antes de que esté esperando).
        e->cv = cv;
        e->mu = mu;
        e->vigilar = 0;
        pthread_mutex_lock(&scar_vigia_mu);
        e->ant = NULL;
        e->sig = scar_vigia_cab;
        if (scar_vigia_cab) scar_vigia_cab->ant = e;
        scar_vigia_cab = e;
        pthread_mutex_unlock(&scar_vigia_mu);
        scar_cond_timedwait(cv, mu, NULL);
        pthread_mutex_lock(&scar_vigia_mu);
        if (e->ant) e->ant->sig = e->sig; else scar_vigia_cab = e->sig;
        if (e->sig) e->sig->ant = e->ant;
        pthread_mutex_unlock(&scar_vigia_mu);
        e->quietas = 0;
        e->visto = ~0UL;
    }
    atomic_fetch_sub(&scar_hilos_esperando, 1);
    return trabado;
}

static void scar_panic_propio(char *buf) __attribute__((noreturn));
// gcc 13 con -fsanitize=undefined avisa "null format string" en los vsnprintf
// de abajo (falso positivo de -Wformat-truncation: sin UBSan no aparece, y fmt
// nunca es NULL); se apaga solo acá, igual que en scar_aprintf.
#if defined(__GNUC__) && !defined(__clang__)
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wformat-truncation"
#endif
static void scar_panic(const char *fmt, ...) {
    // sin tope (antes buf[256] cortaba el mensaje). Mide, reserva
    // lo justo y le pasa el bloque a scar_panic_propio.
    va_list ap, ap2;
    char medir[1];
    va_start(ap, fmt);
    va_copy(ap2, ap);
    int n = vsnprintf(medir, sizeof medir, fmt, ap);
    va_end(ap);
    if (n < 0) n = 0;
    char *buf = malloc((size_t)n + 1);
    if (!buf) { fputs("[PANIC] sin memoria para el mensaje\n", stderr); exit(1); }
    vsnprintf(buf, (size_t)n + 1, fmt, ap2);
    va_end(ap2);
    scar_panic_propio(buf);
}
#if defined(__GNUC__) && !defined(__clang__)
#pragma GCC diagnostic pop
#endif

// El panic con un mensaje ya armado en el heap (malloc), del que
// pasa a ser dueño: con ctx lo guarda el contexto; sin ctx se libera
// antes de salir. Lo usa también panic(...) del usuario (sin copiar el
// mensaje a la pila: un arreglo de largo variable con un texto muy largo
// podía desbordar la pila de la task).
static void scar_panic_propio(char *buf) {
    TaskContext *ctx = __scar_ctx;
    fflush(stdout);
#ifndef SCAR_LIBRERIA  // en una librería lo da scar_error()
    // main (el contexto raíz, sin madre) se nombra igual que sin tareas
    if (!ctx || !ctx->parent)
        fprintf(stderr, "[PANIC] main murió: %s\n", buf);
    else
        fprintf(stderr, "[PANIC] la tarea '%s' murió: %s\n", ctx->name, buf);
    fflush(stderr);
#endif
    if (ctx) {
        free(ctx->panic_msg);
        ctx->panic_msg = buf;  // el contexto es el dueño
        atomic_store(&ctx->panicked, 1);
        scar_cancel_siblings(ctx);
        scar_vivos_soltar();
        siglongjmp(ctx->panic_env, 1);
    } else {
        free(buf);
        exit(1);
    }
}

// join() sobre una tarea que panickeo re-lanza ese panic en quien la
// joinea -- si 'quien' es otra tarea, esto se vuelve un
// panic de esa tarea tambien, y sigue subiendo la cadena.
static void scar_propagate_panic(TaskContext *child_ctx) {
    TaskContext *ctx = __scar_ctx;
    fflush(stdout);
#ifndef SCAR_LIBRERIA  // en una librería lo da scar_error()
    if (!ctx || !ctx->parent)
        fprintf(stderr, "[PANIC] main murió porque su hija '%s' panickeó: %s\n",
            child_ctx->name, child_ctx->panic_msg ? child_ctx->panic_msg : "");
    else
        fprintf(stderr,
            "[PANIC] la tarea '%s' murió porque su hija '%s' panickeó: %s\n",
            ctx->name, child_ctx->name, child_ctx->panic_msg ? child_ctx->panic_msg : "");
    fflush(stderr);
#endif
    if (ctx) {
        atomic_store(&ctx->panicked, 1);
        free(ctx->panic_msg);
        ctx->panic_msg = strdup(child_ctx->panic_msg ? child_ctx->panic_msg : "");
        scar_cancel_siblings(ctx);
        scar_vivos_soltar();
        siglongjmp(ctx->panic_env, 1);
    } else {
        exit(1);
    }
}

// mismo valor por defecto que DEFAULT_JOIN_TIMEOUT en interpreter.py:
// deliberadamente generoso para no dar falsos positivos con los sleep()
// de los ejemplos (hasta ~3s). Se ajusta con
// '-DSCAR_JOIN_TIMEOUT_SECONDS=<valor>' -- compile_file() ya pasa esa flag
// siempre, con el mismo valor que lee
// SCAR_JOIN_TIMEOUT del intérprete; el literal de abajo es solo el
// fallback si alguien compila el .c generado a mano, sin pasar por cli.py.
#ifndef SCAR_JOIN_TIMEOUT_SECONDS
#define SCAR_JOIN_TIMEOUT_SECONDS 8.0
#endif

static double scar_monotonic_now(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}

// join() consciente de la cancelacion de quien espera (cascada
// de mas de un nivel): en vez de un pthread_join() ciego, espera en
// pasos cortos revisando en cada paso si a quien esta haciendo join()
// lo cancelaron mientras tanto -- si es asi, scar_cancel_check() hace
// unwind y esta funcion nunca vuelve. Si la tarea joineada panickeo,
// re-lanza ese panic aca.
//
// Timeout de deadlock (calcado de join_task()/ScarDeadlock en
// interpreter.py): si la hija no termino dentro de SCAR_JOIN_TIMEOUT_SECONDS,
// esto NO es una prueba de que hay un deadlock (indecidible en general) --
// es un timeout que dice "esto tardo demasiado, algo esta mal". Se cancela
// a la hija (best-effort, se le da hasta 1s para reaccionar en su propio
// safepoint) y se reporta via scar_panic(), que hace que ESTE join() se
// vuelva un panic propio de quien esta esperando -- mismo mecanismo que
// cualquier otro panic, nunca nos colgamos en silencio.
static void* scar_join_wait(TaskContext *child_ctx) {
    // Un segundo .join() sobre el mismo TaskHandle no esta prohibido por
    // el checker (a diferencia de un struct no-Copy, TaskHandle no se
    // marca como movido). El interprete lo tolera gratis porque
    // Thread.join() de Python es idempotente; pthread_tryjoin_np() NO
    // lo es -- llamarlo dos veces sobre el mismo pthread_t es UB una
    // vez que el primero ya reaped el thread (confirmado: ASan aborta
    // con 'CheckUnwind' en sanitizer_thread_arg_retval; sin ASan, la
    // segunda llamada nunca ve rc==0 y termina en 'probable deadlock'
    // a los 8s -- un diagnostico enganoso para lo que es un bug
    // distinto). Se corta ahi mismo, alto y claro, en vez de arriesgar
    // el UB o el falso 'deadlock': la primera exitosa ya dejo
    // 'joined' en 1 (ver mas abajo).
    if (atomic_load(&child_ctx->joined)) {
        scar_panic(
            "join() llamado más de una vez sobre '%s' -- una tarea "
            "solo puede joinearse una vez",
            child_ctx->name);
    }
    // Espera en la condvar 'done' de la hija (ver
    // scar_ctx_mark_done) en vez de sondear pthread_tryjoin_np cada
    // 200us -- antes main se despertaba ~4000 veces por segundo mientras
    // esperaba. Se registra en wait_mu/wait_cond como un recv() de canal,
    // asi que scar_cancel_notify() la despierta si la cancelan. La espera
    // tiene tope (un cuarto del plazo, maximo 1 s) solo para revisar el
    // progreso del programa: el plazo de 'probable deadlock' se cuenta
    // desde la ultima vez que alguna task avanzo o mientras haya alguna
    // durmiendo (scar_durmiendo), igual que antes.
    void *retval = NULL;
    double deadline = scar_monotonic_now() + SCAR_JOIN_TIMEOUT_SECONDS;
    unsigned long visto = atomic_load_explicit(&scar_progreso, memory_order_relaxed);
    double tramo = SCAR_JOIN_TIMEOUT_SECONDS / 4.0;
    if (tramo > 1.0) tramo = 1.0;
    TaskContext *yo = __scar_ctx;
    scar_cancel_check();
    pthread_mutex_lock(&child_ctx->done_mu);
    while (!child_ctx->done) {
        double ahora_t = scar_monotonic_now();
        unsigned long ahora = atomic_load_explicit(&scar_progreso, memory_order_relaxed);
        if (ahora != visto || atomic_load(&scar_durmiendo) > 0) {
            // alguna task avanzo (o duerme, y va a terminar sola):
            // el plazo se cuenta desde aca
            visto = ahora;
            deadline = ahora_t + SCAR_JOIN_TIMEOUT_SECONDS;
        }
        if (ahora_t >= deadline) {
            pthread_mutex_unlock(&child_ctx->done_mu);
            scar_cancel_notify(child_ctx);
            struct timespec giveup = scar_abs_mono(1.0);
            pthread_mutex_lock(&child_ctx->done_mu);
            while (!child_ctx->done) {
                if (scar_cond_timedwait_k(&child_ctx->done_cond, &child_ctx->done_mu, &giveup, 1) == ETIMEDOUT) break;
            }
            int termino = child_ctx->done;
            pthread_mutex_unlock(&child_ctx->done_mu);
            if (termino) {
                scar_tarea_recoger(child_ctx, &retval);
                atomic_store(&child_ctx->joined, 1);
            }
            scar_panic(
                "join() sobre '%s' no termino tras %.1fs - probable deadlock "
                "(tarea cancelada, no se pudo confirmar la causa)",
                child_ctx->name, SCAR_JOIN_TIMEOUT_SECONDS);
        }
        double resta = deadline - ahora_t;
        struct timespec hasta = scar_abs_mono(resta < tramo ? resta : tramo);
        if (yo) {
            pthread_mutex_lock(&yo->wait_lock);
            yo->wait_mu = &child_ctx->done_mu;
            yo->wait_cond = &child_ctx->done_cond;
            pthread_mutex_unlock(&yo->wait_lock);
            // despues de registrarse: una cancelacion anterior al
            // registro no encontro a quien despertar, se ve aca
            if (atomic_load(&yo->cancelled)) {
                pthread_mutex_lock(&yo->wait_lock);
                yo->wait_mu = NULL;
                yo->wait_cond = NULL;
                pthread_mutex_unlock(&yo->wait_lock);
                pthread_mutex_unlock(&child_ctx->done_mu);
                scar_cancel_unwind();
            }
        }
        atomic_fetch_add(&scar_hilos_esperando, 1);  // Join() tambien espera
        // si con este join quedan todos esperando y nadie vigila (las tareas se
        // pusieron a esperar antes, mientras esta corría), que alguien vigile:
        // si no, el deadlock lo daría recién el plazo de join
        scar_vigia_relevo();
        scar_cond_timedwait_k(&child_ctx->done_cond, &child_ctx->done_mu, &hasta, 1);
        atomic_fetch_sub(&scar_hilos_esperando, 1);
        if (yo) {
            pthread_mutex_lock(&yo->wait_lock);
            yo->wait_mu = NULL;
            yo->wait_cond = NULL;
            pthread_mutex_unlock(&yo->wait_lock);
        }
    }
    pthread_mutex_unlock(&child_ctx->done_mu);
    // la hija ya hizo su ultimo paso: este join es inmediato
    scar_tarea_recoger(child_ctx, &retval);
    atomic_store(&child_ctx->joined, 1);
    if (atomic_load(&child_ctx->panicked)) {
        scar_propagate_panic(child_ctx);
    } else if (!atomic_load(&child_ctx->completed)) {
        // La hija nunca corrio su cuerpo hasta el final: no panickeo
        // (eso ya se cubrio arriba) pero tampoco termino -- fue
        // cancelada mientras estaba en vuelo (tipicamente por la
        // cascada 'nursery' de una hermana que panickeo). 'retval'
        // es NULL/basura en ese caso: no hay ningun i32/struct/Result
        // real que devolver, asi que esto NO puede tratarse como un
        // join() exitoso. En vez de que quien llama a .join() reciba
        // ese NULL y lo desreferencie a ciegas, este join() se vuelve
        // un panic propio de quien esta esperando -- mismo mecanismo
        // (scar_panic -> cascada a hermanas -> siglongjmp) que
        // cualquier otro panic.
        scar_panic(
            "join() sobre '%s' nunca completo -- fue cancelada antes "
            "de terminar (probablemente por la cascada de una tarea "
            "hermana que panickeó)",
            child_ctx->name);
    }
    return retval;
}
