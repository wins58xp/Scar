typedef struct { FILE* fp; int fd; uint32_t gen; int is_open; } ScarHSlot;
static ScarHSlot* scar_h_tab = NULL;
static int32_t scar_h_n = 0, scar_h_cap = 0;
@@MU@@static int64_t scar_h_new(FILE* fp, int fd) {
@@LOCK@@    int32_t i = 0;
    while (i < scar_h_n && scar_h_tab[i].is_open) i++;
    if (i == scar_h_n) {
        if (scar_h_n == scar_h_cap) {
            scar_h_cap = scar_h_cap ? scar_h_cap * 2 : 16;
            scar_h_tab = realloc(scar_h_tab, sizeof(ScarHSlot) * (size_t)scar_h_cap);
        }
        scar_h_tab[i].gen = 1;
        scar_h_n++;
    }
    scar_h_tab[i].fp = fp;
    scar_h_tab[i].fd = fd;
    scar_h_tab[i].is_open = 1;
    int64_t h = ((int64_t)scar_h_tab[i].gen << 32) | (int64_t)(i + 1);
@@UNLOCK@@    return h;
}
// with the lock held: h's slot if it is still open, otherwise NULL
static ScarHSlot* scar_h_slot(int64_t h) {
    int64_t i = (h & 0xffffffff) - 1;
    if (i < 0 || i >= scar_h_n) return NULL;
    ScarHSlot* s = &scar_h_tab[i];
    if (!s->is_open || s->gen != (uint32_t)((uint64_t)h >> 32)) return NULL;
    return s;
}
// 1 and what is inside if h is open; 0 if it is closed
static int scar_h_get(int64_t h, FILE** fp, int* fd) {
@@LOCK@@    ScarHSlot* s = scar_h_slot(h);
    if (s) { if (fp) *fp = s->fp; if (fd) *fd = s->fd; }
@@UNLOCK@@    return s != NULL;
}
// like scar_h_get, and it also closes it in the table (the caller closes
// the FILE*/fd it gets); 0 if it was already closed
static int scar_h_release(int64_t h, FILE** fp, int* fd) {
@@LOCK@@    ScarHSlot* s = scar_h_slot(h);
    if (s) {
        if (fp) *fp = s->fp;
        if (fd) *fd = s->fd;
        s->is_open = 0;
        s->gen++;
    }
@@UNLOCK@@    return s != NULL;
}
