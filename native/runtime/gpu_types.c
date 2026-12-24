// Gpu and GpuVec: the types, before the Option/Result that hold
// them (Result<Gpu> from gpu_open). A Gpu is a handle with nothing to free (one per process).
// A GpuVec is a counted reference, like a Shared: the f32 live in the card's memory (buf) or,
// with the C fallback, in the CPU's (host).
#include <stdatomic.h>
typedef int32_t ScarGpu;
typedef struct ScarGpuVec {
    atomic_long refs;
    int32_t n;
    float *host;   // C fallback: the n numbers
    void *buf;     // Vulkan: the ScarGpuBuffer in VRAM
} ScarGpuVec;
