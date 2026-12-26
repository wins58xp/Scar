// Gpu and GpuVec: the types, before the Option/Result that hold
// them (Result<Gpu> from gpu_open). A Gpu is a handle, like a File: the number of its gpu_open(),
// so one that was closed is told apart from the one open now (one owner at a time).
// A GpuVec is a counted reference, like a Shared: the f32 live in the card's memory (buf) or,
// with the C fallback, in the CPU's (host).
#include <stdatomic.h>
typedef int32_t ScarGpu;
typedef struct ScarGpuVec {
    atomic_long refs;
    int32_t n;
    int32_t gpu;   // the Gpu that made it
    float *host;   // C fallback: the n numbers
    void *buf;     // Vulkan: the ScarGpuBuffer in VRAM
    uint32_t *tags;   // during a launch in the CPU: which i touched each position (gpu_launch.c)
    int32_t home;     // with tags, which place of ScarGpul.home says what part of it each thread has
    int32_t slot;     // and its place in that launch, or -1 if it does not need to be put back
} ScarGpuVec;
