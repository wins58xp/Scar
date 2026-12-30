// `lend v { ... }` (lend.py): the tasks launched inside only read v, and the block does not end before
// them. It is one more live owner (live.c) of the function that lends: born after v, it goes before v
// in every way out, so v is never let go while a task reads it.
//   - out of the block, or with a return, a break or a `?` (scar_lend_end): it waits for all of them; if
//     one that nobody joined failed, whoever launched it fails too, as with its join();
//   - with a panic or a cancellation (scar_lend_drop, from scar_live_release): it cancels them first.
// Then the tasks go: nobody has their handles outside, so a block in a loop does not pile them up until
// the function that launched them ends.
typedef struct { TaskContext *ctx; int alone; } ScarLendKid;   // alone: nobody joined it, the block waited for it
// A slice of something lent with `mut` (`spawn t(c.px[a..b])`): where it is in memory, and its a. In order.
typedef struct { char *lo, *hi; int32_t a, b; } ScarLendPiece;
typedef struct { ScarLendKid *kids; int n, cap; ScarLendPiece *pieces; int np, capp; } ScarLend;

static void scar_lend_add(ScarLend *l, TaskContext *kid) {
    kid->lent = 1;
    if (l->n == l->cap) {
        int cap = l->cap ? l->cap * 2 : 8;
        ScarLendKid *more = realloc(l->kids, (size_t)cap * sizeof *more);
        if (!more) {
            fputs(SCAR_TR("SCAR: out of memory launching a task\n", "SCAR: sin memoria para lanzar una tarea\n"), stderr);
            exit(1);
        }
        l->kids = more;
        l->cap = cap;
    }
    l->kids[l->n++] = (ScarLendKid){ kid, 0 };
}

// Two tasks of a block never write the same place: a slice that overlaps one already given is a panic. By
// address, so the same Vec under two names is seen too. In increasing order (the usual) it is one comparison.
static __attribute__((unused)) void scar_lend_piece(ScarLend *l, void *data, size_t bytes, int32_t a, int32_t len) {
    if (!bytes) return;   // an empty one overlaps nothing
    char *lo = data, *hi = lo + bytes;
    int k = l->np;        // the first one that starts after it
    if (k && l->pieces[k - 1].lo > lo) {
        int from = 0;
        while (from < k) {
            int mid = from + (k - from) / 2;
            if (l->pieces[mid].lo > lo) k = mid; else from = mid + 1;
        }
    }
    const ScarLendPiece *other = k > 0 && l->pieces[k - 1].hi > lo ? &l->pieces[k - 1]
                               : k < l->np && l->pieces[k].lo < hi ? &l->pieces[k] : NULL;
    if (other)
        scar_panic(SCAR_TR("'lend mut': two tasks would write the same place: [%d..%d] and [%d..%d] overlap",
                           "'lend mut': dos tareas escribirían en el mismo lugar: [%d..%d] y [%d..%d] se cruzan"),
                   other->a, other->b, a, a + len);
    if (l->np == l->capp) {
        int cap = l->capp ? l->capp * 2 : 16;
        ScarLendPiece *more = realloc(l->pieces, (size_t)cap * sizeof *more);
        if (!more) {
            fputs(SCAR_TR("SCAR: out of memory launching a task\n", "SCAR: sin memoria para lanzar una tarea\n"), stderr);
            exit(1);
        }
        l->pieces = more;
        l->capp = cap;
    }
    memmove(l->pieces + k + 1, l->pieces + k, (size_t)(l->np - k) * sizeof *l->pieces);
    l->pieces[k] = (ScarLendPiece){ lo, hi, a, a + len };
    l->np++;
}

// They all ended
static void scar_lend_forget(ScarLend *l) {
    for (int i = 0; i < l->n; i++) scar_ctx_forget(l->kids[i].ctx);
    free(l->kids);
    free(l->pieces);
    *l = (ScarLend){ 0 };
}

static void scar_lend_end(ScarLend *l) {
    for (int i = 0; i < l->n; i++) {
        TaskContext *kid = l->kids[i].ctx;
        if (atomic_load(&kid->joined)) continue;
        void *retval = NULL;
        if (!scar_child_wait(kid, &retval)) continue;
        if (retval && kid->free_retval) kid->free_retval(retval);
        l->kids[i].alone = 1;
    }
    // first one that failed by itself: the others were cancelled because of it
    for (int i = 0; i < l->n; i++)
        if (l->kids[i].alone && atomic_load(&l->kids[i].ctx->panicked)) scar_child_check(l->kids[i].ctx);
    for (int i = 0; i < l->n; i++)
        if (l->kids[i].alone) scar_child_check(l->kids[i].ctx);
    if (l->n || l->np) scar_lend_forget(l);
}

static void scar_lend_drop(void *slot) {
    ScarLend *l = slot;
    for (int i = 0; i < l->n; i++) scar_cancel_notify(l->kids[i].ctx);
    for (int i = 0; i < l->n; i++) {
        int no = 0;
        if (!atomic_compare_exchange_strong(&l->kids[i].ctx->joined, &no, 1)) continue;
        scar_task_reap_alone(l->kids[i].ctx);
    }
    if (l->n || l->np) scar_lend_forget(l);
}
