// Tablas de finales Syzygy para SCAR, con Fathom (native/fathom, licencia MIT,
// de Ronald de Man, basil00 y Jon Dart).
//
//   scar_tb_iniciar(ruta) -> i32        cuántas piezas cubren las tablas (0: ninguna)
//   scar_tb_wdl(blancas, negras, reyes, damas, torres, alfiles, caballos, peones,
//               al_paso, turno) -> i32  0 pierde, 1 pierde (50 jugadas), 2 tablas,
//                                       3 gana (50 jugadas), 4 gana; -1 no se sabe
//   scar_tb_raiz(... , medio, al_paso, turno) -> i32
//       la mejor jugada: desde | hasta << 6 | corona << 12 | wdl << 16, o -1
//
// Casillas: a1 = 0 ... h8 = 63 (bitboards de u64). turno: 0 blancas, 1 negras.
// al_paso: la casilla (0 si no hay).
#include <stdint.h>
#include <stdbool.h>
#include "fathom/tbprobe.c"

#include <pthread.h>
#include <string.h>

// Se puede llamar desde varias regiones a la vez: carga una sola vez por carpeta.
static pthread_mutex_t scar_tb_cerrojo = PTHREAD_MUTEX_INITIALIZER;
static char scar_tb_ruta[4096];

int scar_tb_iniciar(const char *ruta) {
    pthread_mutex_lock(&scar_tb_cerrojo);
    if (strcmp(ruta, scar_tb_ruta) != 0) {
        if (!tb_init(ruta)) {
            scar_tb_ruta[0] = 0;
            pthread_mutex_unlock(&scar_tb_cerrojo);
            return 0;
        }
        strncpy(scar_tb_ruta, ruta, sizeof scar_tb_ruta - 1);
    }
    int n = (int)TB_LARGEST;
    pthread_mutex_unlock(&scar_tb_cerrojo);
    return n;
}

// Fathom no revisa la posición (con algo raro, aborta): un rey de cada lado,
// no pegados, y sin peones en la primera ni la última fila.
static int scar_tb_valida(uint64_t b, uint64_t n, uint64_t k, uint64_t p) {
    if ((b & n) != 0) return 0;
    uint64_t kb = k & b, kn = k & n;
    if (kb == 0 || kn == 0 || (kb & (kb - 1)) != 0 || (kn & (kn - 1)) != 0) return 0;
    if (p & 0xFF000000000000FFULL) return 0;
    int x = __builtin_ctzll(kb), y = __builtin_ctzll(kn);
    int df = (x & 7) - (y & 7), dr = (x >> 3) - (y >> 3);
    if (df < 0) df = -df;
    if (dr < 0) dr = -dr;
    return df > 1 || dr > 1;
}

int scar_tb_wdl(uint64_t b, uint64_t n, uint64_t k, uint64_t q, uint64_t r, uint64_t a, uint64_t c, uint64_t p,
                int al_paso, int turno) {
    if (TB_LARGEST == 0 || !scar_tb_valida(b, n, k, p)) return -1;
    unsigned x = tb_probe_wdl(b, n, k, q, r, a, c, p, 0, 0, (unsigned)al_paso, turno == 0);
    if (x == TB_RESULT_FAILED) return -1;
    return (int)x;
}

int scar_tb_raiz(uint64_t b, uint64_t n, uint64_t k, uint64_t q, uint64_t r, uint64_t a, uint64_t c, uint64_t p,
                 int medio, int al_paso, int turno) {
    if (TB_LARGEST == 0 || !scar_tb_valida(b, n, k, p)) return -1;
    unsigned x = tb_probe_root(b, n, k, q, r, a, c, p, (unsigned)medio, 0, (unsigned)al_paso, turno == 0, NULL);
    if (x == TB_RESULT_FAILED || x == TB_RESULT_CHECKMATE || x == TB_RESULT_STALEMATE) return -1;
    return (int)(TB_GET_FROM(x) | (TB_GET_TO(x) << 6) | (TB_GET_PROMOTES(x) << 12) | (TB_GET_WDL(x) << 16));
}
