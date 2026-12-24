typedef struct ScarLive { void *slot; void (*drop)(void*); const bool *flag; } ScarLive;
// scar_live, scar_n_live and scar_cap_live: in ScarThread (tls.c)
// idempotent registration: if the slot is already registered (from 'base', the
// start of the current function), it only updates how it is released
static void scar_live_add(void *slot, void (*drop)(void*), const bool *flag, int base) {
    for (int i = scar_n_live - 1; i >= base; i--) {
        if (scar_live[i].slot == slot) { scar_live[i].drop = drop; scar_live[i].flag = flag; return; }
    }
    if (scar_n_live == scar_cap_live) {
        int cap = scar_cap_live ? scar_cap_live * 2 : 32;
        ScarLive *nv = realloc(scar_live, (size_t)cap * sizeof(ScarLive));
        if (!nv) return;  // out of memory: at most it is lost on cancel
        scar_live = nv;
        scar_cap_live = cap;
    }
    scar_live[scar_n_live].slot = slot;
    scar_live[scar_n_live].drop = drop;
    scar_live[scar_n_live].flag = flag;
    scar_n_live++;
}
// registration of a newborn owner, which is surely not registered
static inline void scar_live_push(void *slot, void (*drop)(void*), const bool *flag) {
    if (__builtin_expect(scar_n_live == scar_cap_live, 0)) {
        scar_live_add(slot, drop, flag, scar_n_live);
        return;
    }
    ScarLive *e = &scar_live[scar_n_live++];
    e->slot = slot;
    e->drop = drop;
    e->flag = flag;
}
// idempotent removal; keeps the order (scopes close from the inside
// out and return truncates by count)
static void scar_live_drop_slow(void *slot, int base) {
    for (int i = scar_n_live - 1; i >= base; i--) {
        if (scar_live[i].slot == slot) {
            for (int j = i + 1; j < scar_n_live; j++) scar_live[j - 1] = scar_live[j];
            scar_n_live--;
            return;
        }
    }
}
static inline void scar_live_drop(void *slot, int base) {
    if (scar_n_live > base && scar_live[scar_n_live - 1].slot == slot) {
        scar_n_live--;
        return;
    }
    scar_live_drop_slow(slot, base);
}
static void scar_live_release(void) {
    int n = scar_n_live;
    scar_n_live = 0;
    for (int i = n - 1; i >= 0; i--) {
        ScarLive e = scar_live[i];
        if (!e.flag || *e.flag) e.drop(e.slot);
    }
}
static void scar_live_free_registry(void) {
    free(scar_live);
    scar_live = NULL;
    scar_n_live = 0;
    scar_cap_live = 0;
}

