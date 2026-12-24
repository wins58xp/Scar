
static pthread_key_t scar_pool_key;
static pthread_once_t scar_pool_once = PTHREAD_ONCE_INIT;

static void scar_pool_reclaim(void *unused) {
    (void)unused;
    for (int i = 0; i < SCAR_POOL_NUM_CLASSES; i++) {
        ScarPoolNode *node = scar_pool_freelist[i];
        while (node != NULL) {
            ScarPoolNode *next = node->next;
            free(node);
            node = next;
        }
        scar_pool_freelist[i] = NULL;
        scar_pool_n[i] = 0;
        node = scar_pool_prev[i];
        while (node != NULL) {
            ScarPoolNode *next = node->next;
            free(node);
            node = next;
        }
        scar_pool_prev[i] = NULL;
        scar_pool_prev_n[i] = 0;
    }
}

static void scar_pool_make_key(void) {
    pthread_key_create(&scar_pool_key, scar_pool_reclaim);
}

// scar_pool_touch_thread() is called on EVERY scar_malloc()/scar_free(),
// so the real cost (pthread_once + pthread_getspecific/
// pthread_setspecific, which are real calls into libpthread, not a
// native TLS access) has to be paid ONCE per thread, not once
// per alloc/free. It is cached in this _Thread_local flag: the fast
// path (after the first time on each thread) is just a native TLS
// read + a branch, without touching pthread at all. The sentinel
// key (scar_pool_key/scar_pool_reclaim, see above) is still
// needed as the only hook pthread offers to run
// code when the thread exits; this flag does not replace it, it only avoids
// touching it again on every call.
// scar_pool_registered: in ScarThread (tls.c)

static inline void scar_pool_touch_thread(void) {
    if (scar_pool_registered) return;
    scar_pool_registered = 1;
    pthread_once(&scar_pool_once, scar_pool_make_key);
    pthread_setspecific(scar_pool_key, (void *)(uintptr_t)1);
}

