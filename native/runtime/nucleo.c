// fijar_nucleo(k) y fijar_nucleo_libre(): la tarea que la llama queda en un
// núcleo del procesador, para no saltar de uno a otro y perder lo que tenía en
// la caché (una búsqueda en paralelo tipo Lazy SMP).
//
// fijar_nucleo(k): el k-ésimo de los núcleos que el proceso puede usar (dando
// la vuelta si k es más grande). fijar_nucleo_libre(): el primero que ninguna
// otra tarea ni otro proceso tenga tomado, y devuelve cuál (de 0 a n - 1), o -1
// si no quedó ninguno. Para eso cada núcleo tiene un archivo de bloqueo,
// /tmp/scar-nucleo-<n>.lock, con flock: el sistema lo suelta solo cuando el
// proceso termina, aunque sea por un panic o un kill, así que nunca queda un
// núcleo tomado por un proceso muerto. Así, 11 motores que corren a la vez,
// cada uno en su proceso, no se amontonan en los mismos núcleos.
//
// Con tareas livianas (planificador.c), la tarea queda primero en un trabajador
// propio (scar_fijar_fibra: como main en el 0, nadie se la roba) y después el
// hilo de ese trabajador queda fijo en el núcleo. Cuando la tarea termina, su
// núcleo se suelta y el hilo del trabajador vuelve a poder usarlos todos
// (scar_al_terminar_fija). Con SCAR_TAREAS=hilos se fija el hilo de la tarea, y
// el núcleo se suelta cuando ese hilo termina. Main y un programa sin tareas lo
// tienen hasta que el proceso termina.
//
// Es un pedido: no cambia lo que el programa calcula, y en scar run no hace
// nada (fijar_nucleo_libre da -1).
#if defined(__linux__) && defined(_GNU_SOURCE)
#include <fcntl.h>
#include <sys/file.h>
#include <unistd.h>

// el número de CPU del q-ésimo núcleo que el proceso puede usar, o -1
static int scar_nucleo_cpu(int q) {
    scar_nucleos_leer();
    if (scar_nucleos_n <= 0) return -1;
    q = (int)((((long long)q % scar_nucleos_n) + scar_nucleos_n) % scar_nucleos_n);
    for (int c = 0, visto = 0; c < CPU_SETSIZE; c++) {
        if (!CPU_ISSET(c, &scar_nucleos_todos)) continue;
        if (visto++ == q) return c;
    }
    return -1;
}

static void scar_fijar_hilo(int32_t k) {
    int c = scar_nucleo_cpu(k);
    if (c < 0) return;
    cpu_set_t uno;
    CPU_ZERO(&uno);
    CPU_SET(c, &uno);
    // antes de fijar: los hilos que se creen después vuelven a tenerlos todos
    atomic_store_explicit(&scar_nucleos_alguno_fijo, 1, memory_order_release);
    sched_setaffinity(0, sizeof uno, &uno);   // 0: el hilo que llama
}

// el hilo que llama vuelve a poder usar todos los núcleos
static __attribute__((unused)) void scar_soltar_hilo(void) {
    scar_nucleos_leer();
    if (scar_nucleos_n > 0) sched_setaffinity(0, sizeof scar_nucleos_todos, &scar_nucleos_todos);
}

// Los núcleos que este proceso tomó con fijar_nucleo_libre: el archivo de
// bloqueo abierto y quién lo tiene (la fibra, o el hilo con SCAR_TAREAS=hilos).
// Un candado de giro chico: nunca se cede el turno con él tomado.
static int scar_nucleo_fd[CPU_SETSIZE];
static void *scar_nucleo_dueno[CPU_SETSIZE];
static atomic_int scar_nucleo_mu;
static atomic_int scar_nucleo_tabla_lista;
static void scar_nucleo_tomar_mu(void) {
    while (atomic_exchange_explicit(&scar_nucleo_mu, 1, memory_order_acquire)) { }
}
static void scar_nucleo_soltar_mu(void) {
    atomic_store_explicit(&scar_nucleo_mu, 0, memory_order_release);
}
static void scar_nucleo_tabla(void) {
    if (atomic_load_explicit(&scar_nucleo_tabla_lista, memory_order_acquire)) return;
    scar_nucleo_tomar_mu();
    if (!atomic_load_explicit(&scar_nucleo_tabla_lista, memory_order_relaxed)) {
        for (int i = 0; i < CPU_SETSIZE; i++) scar_nucleo_fd[i] = -1;
        atomic_store_explicit(&scar_nucleo_tabla_lista, 1, memory_order_release);
    }
    scar_nucleo_soltar_mu();
}

// suelta el núcleo de `quien` (si tiene uno): el flock y el archivo
static void scar_nucleo_soltar_de(void *quien) {
    scar_nucleo_tabla();
    scar_nucleo_tomar_mu();
    for (int c = 0; c < CPU_SETSIZE; c++) {
        if (scar_nucleo_fd[c] >= 0 && scar_nucleo_dueno[c] == quien) {
            close(scar_nucleo_fd[c]);   // cerrar suelta el flock
            scar_nucleo_fd[c] = -1;
            scar_nucleo_dueno[c] = NULL;
        }
    }
    scar_nucleo_soltar_mu();
}

#ifdef SCAR_PLANIFICADOR
// termina una tarea fijada (planificador.c, en el hilo de su trabajador)
static void scar_nucleo_fin_de_fibra(void *f) {
    scar_nucleo_soltar_de(f);
    scar_soltar_hilo();
}
#endif

// con SCAR_TAREAS=hilos: cuando termina el hilo de una tarea, su núcleo
static pthread_key_t scar_nucleo_llave;
static pthread_once_t scar_nucleo_llave_una = PTHREAD_ONCE_INIT;
static void scar_nucleo_fin_de_hilo(void *quien) { scar_nucleo_soltar_de(quien); }
static void scar_nucleo_hacer_llave(void) { pthread_key_create(&scar_nucleo_llave, scar_nucleo_fin_de_hilo); }

// quién pide: la fibra (tareas livianas, salvo main) o el hilo; *fibra = 1 si
// es una fibra (la suelta scar_al_terminar_fija)
static void *scar_nucleo_quien(int *fibra) {
#ifdef SCAR_PLANIFICADOR
    if (scar_livianas && scar_yo && scar_yo->actual && scar_yo->actual->anclada != 1) {
        *fibra = 1;
        return scar_yo->actual;
    }
#endif
    *fibra = 0;
    return (void *)(uintptr_t)pthread_self();
}

static int scar_fijar_fibra_o_hilo(int32_t k);

static int32_t scar_fijar_nucleo_libre(void) {
    scar_nucleos_leer();
    scar_nucleo_tabla();
    int fibra;
    void *quien = scar_nucleo_quien(&fibra);
    // ¿ya tiene uno? (otra llamada de la misma tarea): ése
    for (int q = 0; q < scar_nucleos_n; q++) {
        int c = scar_nucleo_cpu(q);
        scar_nucleo_tomar_mu();
        int mio = c >= 0 && scar_nucleo_fd[c] >= 0 && scar_nucleo_dueno[c] == quien;
        scar_nucleo_soltar_mu();
        if (mio) return q;
    }
    for (int q = 0; q < scar_nucleos_n; q++) {
        int c = scar_nucleo_cpu(q);
        if (c < 0) break;
        scar_nucleo_tomar_mu();
        int ocupado = scar_nucleo_fd[c] >= 0;   // de otra tarea de este proceso
        scar_nucleo_soltar_mu();
        if (ocupado) continue;
        char ruta[64];
        snprintf(ruta, sizeof ruta, "/tmp/scar-nucleo-%d.lock", c);
        int fd = open(ruta, O_RDONLY | O_CREAT | O_CLOEXEC, 0644);
        if (fd < 0) continue;
        if (flock(fd, LOCK_EX | LOCK_NB) != 0) { close(fd); continue; }   // de otro proceso
        scar_nucleo_tomar_mu();
        if (scar_nucleo_fd[c] >= 0) {   // otra tarea de este proceso ganó
            scar_nucleo_soltar_mu();
            close(fd);
            continue;
        }
        scar_nucleo_fd[c] = fd;
        scar_nucleo_dueno[c] = quien;
        scar_nucleo_soltar_mu();
        // fijarse (esto puede ceder el turno: sin el candado tomado)
        if (!scar_fijar_fibra_o_hilo(q)) {
            scar_nucleo_soltar_de(quien);
            continue;
        }
        if (!fibra) {
            pthread_once(&scar_nucleo_llave_una, scar_nucleo_hacer_llave);
            pthread_setspecific(scar_nucleo_llave, quien);
        }
        return q;
    }
    return -1;
}
#else
static void scar_fijar_hilo(int32_t k) { (void)k; }
static __attribute__((unused)) void scar_soltar_hilo(void) { }
static int scar_fijar_fibra_o_hilo(int32_t k);
static int32_t scar_fijar_nucleo_libre(void) { return -1; }
#endif

// 1 si quedó fija (la tarea en su trabajador y el hilo en el núcleo k)
static int scar_fijar_fibra_o_hilo(int32_t k) {
#ifdef SCAR_PLANIFICADOR
    // cuando termine una tarea fijada: soltar su núcleo y su hilo
#if defined(__linux__) && defined(_GNU_SOURCE)
    atomic_store(&scar_al_terminar_fija, scar_nucleo_fin_de_fibra);
#endif
    // 0: otra tarea ya está fija en ese trabajador, o hay un solo trabajador:
    // no se fija el hilo (correría cualquier otra tarea ahí)
    if (scar_fijar_fibra(k) == 0) return 0;
#endif
    scar_fijar_hilo(k);
    return 1;
}

static void scar_fijar_nucleo(int32_t k) { (void)scar_fijar_fibra_o_hilo(k); }
