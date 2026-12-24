#define SCAR_BLK_HDR 8
#define SCAR_BLK_HEAP 0x48454150u
#define SCAR_BLK_ARENA 0x4152454eu
// The header: where the block came from (4 bytes) and, for heap blocks, its
// class in the per-thread recycler (pool_allocator.c), or -1 if it comes from a direct
// malloc() (bigger than the largest class, or the pool turned off under ASan/TSan).
static inline void* scar_blk_tag(void* b, uint32_t origin, int cls) {
    ((uint32_t*)b)[0] = origin;
    ((int32_t*)b)[1] = (int32_t)cls;
    return (unsigned char*)b + SCAR_BLK_HDR;
}
// A struct is taken and released like a str: from this thread's free
// list, without going to the system. Who releases it and when
// does not change: scar_blk_release() is called in the same places.
static inline void* scar_blk_heap(size_t n) {
    size_t total = SCAR_BLK_HDR + n;
    int cls = scar_pool_class(total);
    return scar_blk_tag(cls < 0 ? malloc(total) : scar_pool_take(cls), SCAR_BLK_HEAP, cls);
}
static inline int scar_blk_is_heap(const void* p) {
    return *(const uint32_t*)((const unsigned char*)p - SCAR_BLK_HDR) == SCAR_BLK_HEAP;
}
static inline void scar_blk_release(void* p) {
    if (p == NULL || !scar_blk_is_heap(p)) return;
    unsigned char *b = (unsigned char*)p - SCAR_BLK_HDR;
    int cls = (int)((int32_t*)b)[1];
    if (cls < 0) free(b);
    else scar_pool_put(b, cls);
}
