// Syzygy endgame tables for SCAR, with Fathom (native/fathom, MIT license,
// by Ronald de Man, basil00 and Jon Dart).
//
//   scar_tb_init(path) -> i32        how many pieces the tables cover (0: none)
//   scar_tb_wdl(white, black, kings, queens, rooks, bishops, knights, pawns,
//               en_passant, turn) -> i32  0 loses, 1 loses (50 moves), 2 draw,
//                                       3 wins (50 moves), 4 wins; -1 unknown
//   scar_tb_root(... , half_moves, en_passant, turn) -> i32
//       the best move: from | to << 6 | promotion << 12 | wdl << 16, or -1
//
// Squares: a1 = 0 ... h8 = 63 (u64 bitboards). turn: 0 white, 1 black.
// en_passant: the square (0 if there is none).
#include <stdint.h>
#include <stdbool.h>
#include "fathom/tbprobe.c"

#include <pthread.h>
#include <string.h>

// It may be called from several regions at once: it loads only once per folder.
static pthread_mutex_t scar_tb_lock = PTHREAD_MUTEX_INITIALIZER;
static char scar_tb_path[4096];

int scar_tb_init(const char *path) {
    pthread_mutex_lock(&scar_tb_lock);
    if (strcmp(path, scar_tb_path) != 0) {
        if (!tb_init(path)) {
            scar_tb_path[0] = 0;
            pthread_mutex_unlock(&scar_tb_lock);
            return 0;
        }
        strncpy(scar_tb_path, path, sizeof scar_tb_path - 1);
    }
    int n = (int)TB_LARGEST;
    pthread_mutex_unlock(&scar_tb_lock);
    return n;
}

// Fathom does not check the position (with something odd, it aborts): one king on each side,
// not adjacent, and no pawns on the first or last rank.
static int scar_tb_is_valid(uint64_t b, uint64_t n, uint64_t k, uint64_t p) {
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
                int en_passant, int turn) {
    if (TB_LARGEST == 0 || !scar_tb_is_valid(b, n, k, p)) return -1;
    unsigned x = tb_probe_wdl(b, n, k, q, r, a, c, p, 0, 0, (unsigned)en_passant, turn == 0);
    if (x == TB_RESULT_FAILED) return -1;
    return (int)x;
}

int scar_tb_root(uint64_t b, uint64_t n, uint64_t k, uint64_t q, uint64_t r, uint64_t a, uint64_t c, uint64_t p,
                 int middle, int en_passant, int turn) {
    if (TB_LARGEST == 0 || !scar_tb_is_valid(b, n, k, p)) return -1;
    unsigned x = tb_probe_root(b, n, k, q, r, a, c, p, (unsigned)middle, 0, (unsigned)en_passant, turn == 0, NULL);
    if (x == TB_RESULT_FAILED || x == TB_RESULT_CHECKMATE || x == TB_RESULT_STALEMATE) return -1;
    return (int)(TB_GET_FROM(x) | (TB_GET_TO(x) << 6) | (TB_GET_PROMOTES(x) << 12) | (TB_GET_WDL(x) << 16));
}
