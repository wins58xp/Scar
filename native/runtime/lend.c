// `lend v { ... }` (lend.py): the tasks launched inside only read v, and the block does not end before
// them. It is one more live owner (live.c) of the function that lends: born after v, it goes before v
// in every way out, so v is never let go while a task reads it.
//   - out of the block, or with a return, a break or a `?` (scar_lend_end): it waits for all of them; if
//     one that nobody joined failed, whoever launched it fails too, as with its join();
//   - with a panic or a cancellation (scar_lend_drop, from scar_live_release): it cancels them first.
// Then the tasks go: nobody has their handles outside, so a block in a loop does not pile them up until
// the function that launched them ends.
typedef struct { TaskContext *ctx; int alone; } ScarLendKid;   // alone: nobody joined it, the block waited for it
typedef struct { ScarLendKid *kids; int n, cap; } ScarLend;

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

// They all ended
static void scar_lend_forget(ScarLend *l) {
    for (int i = 0; i < l->n; i++) scar_ctx_forget(l->kids[i].ctx);
    free(l->kids);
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
    if (l->n) scar_lend_forget(l);
}

static void scar_lend_drop(void *slot) {
    ScarLend *l = slot;
    for (int i = 0; i < l->n; i++) scar_cancel_notify(l->kids[i].ctx);
    for (int i = 0; i < l->n; i++) {
        int no = 0;
        if (!atomic_compare_exchange_strong(&l->kids[i].ctx->joined, &no, 1)) continue;
        scar_task_reap_alone(l->kids[i].ctx);
    }
    if (l->n) scar_lend_forget(l);
}
