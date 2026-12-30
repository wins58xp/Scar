#ifdef SCAR_SCHEDULER
// The part of ScarThread (tls.c) that belongs to each task: with lightweight tasks, the
// scheduler saves it in the fiber when leaving it and restores it when resuming it
// (scar_switch_to_fiber).
static void scar_tls_save(ScarFiber *f) {
    f->tls_ctx = __scar_ctx;
    f->tls_frame = scar_frame;
    f->tls_leaf = scar_leaf;
    f->tls_leaf_line = scar_leaf_line;
    f->tls_live = scar_live;
    f->tls_n_live = scar_n_live;
    f->tls_cap_live = scar_cap_live;
    f->tls_rand[0] = __scar_rand_state;
    f->tls_rand[1] = __scar_rand_base;
    f->tls_rand[2] = __scar_rand_children;
}

static void scar_tls_restore(ScarFiber *f) {
    __scar_ctx = f->tls_ctx;
    scar_frame = f->tls_frame;
    scar_leaf = f->tls_leaf;
    scar_leaf_line = f->tls_leaf_line;
    scar_live = f->tls_live;
    scar_n_live = f->tls_n_live;
    scar_cap_live = f->tls_cap_live;
    __scar_rand_state = f->tls_rand[0];
    __scar_rand_base = f->tls_rand[1];
    __scar_rand_children = f->tls_rand[2];
    // the last two measured strs belonged to another task
    scar_strc[0].p = scar_strc[1].p = NULL;
}
#endif
