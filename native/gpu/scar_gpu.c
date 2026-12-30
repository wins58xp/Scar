/* native/gpu/scar_gpu.c -- la GPU de SCAR: Vulkan solo para calcular. Ver scar_gpu.h.
 *
 * Lo que se tomó del motor de Stigma OS (motor/render_vk.c, user/vkinfo.c): la única puerta
 * de entrada (vkGetInstanceProcAddr), elegir la tarjeta, el dispositivo con una cola, buscar el
 * tipo de memoria por sus propiedades y esperar con un fence. Lo nuevo es la parte de
 * cálculo: pipeline de compute, descriptores de buffers y vkCmdDispatch.
 *
 * En Stigma OS (sin cargador de Vulkan), compilar con -DSCAR_GPU_ICD: la puerta la da RADV
 * metido en el programa (vk_icdGetInstanceProcAddr), igual que el motor. */
#define _GNU_SOURCE
#include "scar_gpu.h"

#ifndef VK_NO_PROTOTYPES
#define VK_NO_PROTOTYPES
#endif
#include <vulkan/vulkan.h>

#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#ifndef SCAR_GPU_ICD
#include <dlfcn.h>
#endif

#ifdef SCAR_GPU_ICD
PFN_vkVoidFunction vk_icdGetInstanceProcAddr(VkInstance instance, const char *pName);
#endif

/* ---- las funciones de Vulkan que se usan ------------------------------------------------ */
#define VK_GLOBAL(X) X(vkCreateInstance) X(vkEnumerateInstanceVersion)
#define VK_INSTANCE(X) X(vkDestroyInstance) X(vkEnumeratePhysicalDevices) \
    X(vkGetPhysicalDeviceProperties) X(vkGetPhysicalDeviceProperties2) X(vkGetPhysicalDeviceFeatures) \
    X(vkGetPhysicalDeviceQueueFamilyProperties) X(vkGetPhysicalDeviceMemoryProperties) \
    X(vkCreateDevice) X(vkGetDeviceProcAddr)
#define VK_DEVICE(X) X(vkDestroyDevice) X(vkGetDeviceQueue) X(vkCreateCommandPool) \
    X(vkDestroyCommandPool) X(vkAllocateCommandBuffers) X(vkBeginCommandBuffer) \
    X(vkEndCommandBuffer) X(vkResetCommandBuffer) X(vkQueueSubmit) X(vkCreateFence) \
    X(vkDestroyFence) X(vkWaitForFences) X(vkResetFences) X(vkCreateBuffer) X(vkDestroyBuffer) \
    X(vkGetBufferMemoryRequirements) X(vkAllocateMemory) X(vkFreeMemory) X(vkBindBufferMemory) \
    X(vkMapMemory) X(vkUnmapMemory) X(vkCreateShaderModule) X(vkDestroyShaderModule) \
    X(vkCreateDescriptorSetLayout) X(vkDestroyDescriptorSetLayout) X(vkCreatePipelineLayout) \
    X(vkDestroyPipelineLayout) X(vkCreateComputePipelines) X(vkDestroyPipeline) \
    X(vkCreateDescriptorPool) X(vkDestroyDescriptorPool) X(vkResetDescriptorPool) \
    X(vkAllocateDescriptorSets) X(vkUpdateDescriptorSets) X(vkCmdBindPipeline) \
    X(vkCmdBindDescriptorSets) X(vkCmdPushConstants) X(vkCmdDispatch) X(vkCmdPipelineBarrier) \
    X(vkCmdCopyBuffer) X(vkCmdFillBuffer) \
    X(vkDeviceWaitIdle)

#define DECLARE(f) static PFN_##f f;
VK_GLOBAL(DECLARE)
VK_INSTANCE(DECLARE)
VK_DEVICE(DECLARE)
#undef DECLARE

static PFN_vkGetInstanceProcAddr entry;

/* ---- el estado: una sola GPU abierta por proceso ---------------------------------------- */
#define MAX_BUFFERS 64
/* Cuántos lanzamientos se pueden grabar antes de mandarlos (uno por conjunto de descriptores
 * del pool); al llegar al tope, scar_gpu_record manda lo grabado y sigue. */
#define MAX_RECORDED 4096
/* Lo que puede tardar un envío de gpu fn, en segundos (medido y estimado): lejos del límite del driver
 * (10 s en amdgpu) y corto para que la pantalla no se congele. */
#define SUBMIT_CAP 0.25
#define ROUNDS_CAP (1u << 20)   /* las i de un lanzamiento: entran en 20 bits (spirv/gpu_fn.py) */
#define FIRST_TIME 65536u        /* las i del primer envío de un programa, para medirlo */
#define ERR_WORDS 8               /* palabras por lanzamiento en el buffer de errores; el lugar 0, aparte */
#define ARGS_BYTES (1u << 20)

static struct {
    int is_open;
#ifndef SCAR_GPU_ICD
    void *lib;
#endif
    VkInstance inst;
    VkPhysicalDevice phys;
    VkDevice dev;
    VkQueue queue;
    uint32_t family;
    VkCommandPool pool;
    VkCommandBuffer cmd;
    VkFence fence;
    VkDescriptorPool dpool;
    /* los envíos agrupados: g.cmd está abierto con `grabados` lanzamientos sin mandar; los
     * buffers soltados mientras tanto se liberan después de mandar (la GPU todavía los usa) */
    int recording;
    int n_recorded;
    ScarGpuProgram *programs;   /* los que hizo: se sueltan al cerrarla */
    ScarGpuBuffer **to_free;
    int n_to_free, cap_to_free;
    VkPhysicalDeviceMemoryProperties memory;
    char name[VK_MAX_PHYSICAL_DEVICE_NAME_SIZE];
    char driver[VK_MAX_DRIVER_NAME_SIZE];
    ScarGpuFloatControls fc;
    int software;   /* la tarjeta es la CPU (llvmpipe/lavapipe) */
    /* un envío falló: lo que quedó en los buffers no vale, así que nada más anda hasta cerrar
     * (también si falló al soltar un buffer, donde no hay a quién decírselo) */
    int lost;
    VkDeviceSize max_buffer;   /* lo más que ve un shader de un buffer */
    uint32_t max_buffers;      /* cuántos ve a la vez */
    /* las gpu fn: los argumentos y los errores de lo que está grabado */
    ScarGpuBuffer *args, *err, *err_cpu;
    uint32_t args_used;      /* palabras */
    uint32_t n_launches;
    struct { ScarGpuProgram *p; uint32_t i0; const void *who; } launches[MAX_RECORDED];
    double cost;              /* lo que se estima que tarda lo grabado */
    int others;                 /* hay grabado algo que no es una gpu fn: el tiempo no es solo de ellas */
    uint32_t batch;             /* cuenta los envíos */
    int has_failure;
    ScarGpuLaunchError failure;
} g;

static char error_text[512];

static int fail(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(error_text, sizeof error_text, fmt, ap);
    va_end(ap);
    return -1;
}

const char *scar_gpu_error(void) { return error_text; }
const char *scar_gpu_device_name(void) { return g.is_open ? g.name : ""; }
const char *scar_gpu_driver_name(void) { return g.is_open ? g.driver : ""; }
ScarGpuFloatControls scar_gpu_float_controls(void) { return g.fc; }
int scar_gpu_is_software(void) { return g.is_open && g.software; }

struct ScarGpuBuffer {
    VkBuffer b;
    VkDeviceMemory m;
    void *data;
    size_t bytes;
};

struct ScarGpuProgram {
    VkShaderModule shader;
    VkDescriptorSetLayout dsl;
    VkPipelineLayout layout;
    VkPipeline pipe;
    int n_buffers;
    uint32_t push_bytes;
    ScarGpuProgram *next;   /* el siguiente de la tarjeta (g.programas) */
    const void *tag;       /* de una gpu fn: de quién es */
    double s_per_i;        /* cuánto tarda cada i, medido (0: todavía no corrió) */
    uint32_t in_batch;      /* las i grabadas sin mandar */
};

/* ---- abrir ------------------------------------------------------------------------------- */
static int load_entry(void) {
#ifdef SCAR_GPU_ICD
    entry = (PFN_vkGetInstanceProcAddr)vk_icdGetInstanceProcAddr;
#else
    g.lib = dlopen("libvulkan.so.1", RTLD_NOW | RTLD_LOCAL);
    if (!g.lib) g.lib = dlopen("libvulkan.so", RTLD_NOW | RTLD_LOCAL);
    if (!g.lib) return fail("no se encontró libvulkan.so.1 (instalar libvulkan1): %s", dlerror());
    entry = (PFN_vkGetInstanceProcAddr)dlsym(g.lib, "vkGetInstanceProcAddr");
    if (!entry) return fail("libvulkan.so.1 no tiene vkGetInstanceProcAddr");
#endif
    return 0;
}

/* La primera familia de colas que calcula; si hay una solo de cálculo (sin gráficos), esa:
 * en las AMD es una cola aparte, que no compite con la pantalla. */
static int pick_family(VkPhysicalDevice phys, uint32_t *family) {
    uint32_t n = 0;
    vkGetPhysicalDeviceQueueFamilyProperties(phys, &n, NULL);
    if (n == 0 || n > 64) return -1;
    VkQueueFamilyProperties qf[64];
    vkGetPhysicalDeviceQueueFamilyProperties(phys, &n, qf);
    int any_family = -1, compute_only = -1;
    for (uint32_t i = 0; i < n; i++) {
        if (!(qf[i].queueFlags & VK_QUEUE_COMPUTE_BIT) || qf[i].queueCount == 0) continue;
        if (any_family < 0) any_family = (int)i;
        if (!(qf[i].queueFlags & VK_QUEUE_GRAPHICS_BIT) && compute_only < 0) compute_only = (int)i;
    }
    int f = compute_only >= 0 ? compute_only : any_family;
    if (f < 0) return -1;
    *family = (uint32_t)f;
    return 0;
}

int scar_gpu_open(void) {
    if (g.is_open) return 0;
    memset(&g, 0, sizeof g);
    if (load_entry() != 0) return -1;
#define LOAD_GLOBAL(f) f = (PFN_##f)entry(VK_NULL_HANDLE, #f);
    VK_GLOBAL(LOAD_GLOBAL)
#undef LOAD_GLOBAL
    if (!vkCreateInstance) return fail("Vulkan no da vkCreateInstance");
    uint32_t version = VK_API_VERSION_1_0;
    if (vkEnumerateInstanceVersion) vkEnumerateInstanceVersion(&version);
    if (version < VK_API_VERSION_1_2)
        return fail("hace falta Vulkan 1.2 (float controls); el cargador da %u.%u",
                      VK_API_VERSION_MAJOR(version), VK_API_VERSION_MINOR(version));

    VkApplicationInfo app = {
        .sType = VK_STRUCTURE_TYPE_APPLICATION_INFO,
        .pApplicationName = "scar_gpu",
        .pEngineName = "SCAR",
        .apiVersion = VK_API_VERSION_1_2,
    };
    VkInstanceCreateInfo ici = { .sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &app };
    VkResult r = vkCreateInstance(&ici, NULL, &g.inst);
    if (r != VK_SUCCESS) return fail("vkCreateInstance (VkResult %d)", (int)r);
#define LOAD_INST(f) f = (PFN_##f)entry(g.inst, #f);
    VK_INSTANCE(LOAD_INST)
#undef LOAD_INST

    uint32_t n = 0;
    vkEnumeratePhysicalDevices(g.inst, &n, NULL);
    if (n == 0) { scar_gpu_close(); return fail("Vulkan no ve ninguna tarjeta"); }
    if (n > 16) n = 16;
    VkPhysicalDevice cards[16];
    vkEnumeratePhysicalDevices(g.inst, &n, cards);

    const char *wanted = getenv("SCAR_GPU");
    int chosen = -1;
    for (int pass = 0; pass < 3 && chosen < 0; pass++) {
        for (uint32_t i = 0; i < n; i++) {
            VkPhysicalDeviceProperties p;
            vkGetPhysicalDeviceProperties(cards[i], &p);
            uint32_t fam;
            if (p.apiVersion < VK_API_VERSION_1_2 || pick_family(cards[i], &fam) != 0) continue;
            int fits = pass == 0 ? (wanted && *wanted && strstr(p.deviceName, wanted) != NULL)
                      : pass == 1 ? (!(wanted && *wanted) && p.deviceType == VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU)
                      : !(wanted && *wanted);
            if (fits) { chosen = (int)i; break; }
        }
    }
    if (chosen < 0) {
        scar_gpu_close();
        return wanted && *wanted ? fail("ninguna tarjeta con Vulkan 1.2 y cola de cálculo se llama \"%s\"", wanted)
                                 : fail("ninguna tarjeta con Vulkan 1.2 y cola de cálculo");
    }
    g.phys = cards[chosen];
    pick_family(g.phys, &g.family);

    VkPhysicalDeviceDriverProperties drv = { .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DRIVER_PROPERTIES };
    VkPhysicalDeviceFloatControlsProperties fcp = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FLOAT_CONTROLS_PROPERTIES, .pNext = &drv };
    VkPhysicalDeviceProperties2 p2 = { .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2, .pNext = &fcp };
    vkGetPhysicalDeviceProperties2(g.phys, &p2);
    snprintf(g.name, sizeof g.name, "%s", p2.properties.deviceName);
    snprintf(g.driver, sizeof g.driver, "%s", drv.driverName);
    g.software = p2.properties.deviceType == VK_PHYSICAL_DEVICE_TYPE_CPU;
    g.fc.denorm_preserve = fcp.shaderDenormPreserveFloat32 == VK_TRUE;
    g.fc.signed_zero_inf_nan = fcp.shaderSignedZeroInfNanPreserveFloat32 == VK_TRUE;
    g.fc.rounding_rte = fcp.shaderRoundingModeRTEFloat32 == VK_TRUE;
    VkPhysicalDeviceFeatures has;
    vkGetPhysicalDeviceFeatures(g.phys, &has);
    g.fc.float64 = has.shaderFloat64 == VK_TRUE;
    g.fc.denorm_preserve64 = g.fc.float64 && fcp.shaderDenormPreserveFloat64 == VK_TRUE;
    g.fc.signed_zero_inf_nan64 = g.fc.float64 && fcp.shaderSignedZeroInfNanPreserveFloat64 == VK_TRUE;
    g.fc.rounding_rte64 = g.fc.float64 && fcp.shaderRoundingModeRTEFloat64 == VK_TRUE;
    vkGetPhysicalDeviceMemoryProperties(g.phys, &g.memory);
    g.max_buffer = p2.properties.limits.maxStorageBufferRange;
    g.max_buffers = p2.properties.limits.maxPerStageDescriptorStorageBuffers;
    if (p2.properties.limits.maxDescriptorSetStorageBuffers < g.max_buffers)
        g.max_buffers = p2.properties.limits.maxDescriptorSetStorageBuffers;
    if (p2.properties.limits.maxPerStageResources < g.max_buffers)
        g.max_buffers = p2.properties.limits.maxPerStageResources;
    if (g.max_buffers > MAX_BUFFERS) g.max_buffers = MAX_BUFFERS;

    float priority = 1.0f;
    VkDeviceQueueCreateInfo qci = {
        .sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
        .queueFamilyIndex = g.family, .queueCount = 1, .pQueuePriorities = &priority };
    // los doubles en los shaders (exp y ln de SCAR en la GPU), si la tarjeta los tiene
    VkPhysicalDeviceFeatures enable = { .shaderFloat64 = g.fc.float64 ? VK_TRUE : VK_FALSE };
    VkDeviceCreateInfo dci = {
        .sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, .queueCreateInfoCount = 1, .pQueueCreateInfos = &qci,
        .pEnabledFeatures = &enable };
    r = vkCreateDevice(g.phys, &dci, NULL, &g.dev);
    if (r != VK_SUCCESS) { scar_gpu_close(); return fail("vkCreateDevice (VkResult %d)", (int)r); }
#define LOAD_DEV(f) f = (PFN_##f)vkGetDeviceProcAddr(g.dev, #f);
    VK_DEVICE(LOAD_DEV)
#undef LOAD_DEV
    vkGetDeviceQueue(g.dev, g.family, 0, &g.queue);

    VkCommandPoolCreateInfo cpci = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
        .flags = VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT, .queueFamilyIndex = g.family };
    VkCommandBufferAllocateInfo cbai = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
        .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY, .commandBufferCount = 1 };
    VkFenceCreateInfo fci = { .sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO };
    VkDescriptorPoolSize pool_size = { .type = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER,
                                 .descriptorCount = MAX_BUFFERS * MAX_RECORDED };
    VkDescriptorPoolCreateInfo dpci = {
        .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO, .maxSets = MAX_RECORDED, .poolSizeCount = 1,
        .pPoolSizes = &pool_size };
    if (vkCreateCommandPool(g.dev, &cpci, NULL, &g.pool) != VK_SUCCESS
        || (cbai.commandPool = g.pool, vkAllocateCommandBuffers(g.dev, &cbai, &g.cmd)) != VK_SUCCESS
        || vkCreateFence(g.dev, &fci, NULL, &g.fence) != VK_SUCCESS
        || vkCreateDescriptorPool(g.dev, &dpci, NULL, &g.dpool) != VK_SUCCESS) {
        scar_gpu_close();
        return fail("no se pudo armar la cola de comandos");
    }
    g.is_open = 1;
    return 0;
}

static void release_now(ScarGpuBuffer *b);

void scar_gpu_close(void) {
    if (g.is_open) scar_gpu_flush();
    if (g.dev) {
        if (vkDeviceWaitIdle) vkDeviceWaitIdle(g.dev);
        while (g.programs) scar_gpu_program_free(g.programs);
        release_now(g.args);
        release_now(g.err);
        release_now(g.err_cpu);
        if (g.dpool) vkDestroyDescriptorPool(g.dev, g.dpool, NULL);
        if (g.fence) vkDestroyFence(g.dev, g.fence, NULL);
        if (g.pool) vkDestroyCommandPool(g.dev, g.pool, NULL);
        vkDestroyDevice(g.dev, NULL);
    }
    if (g.inst && vkDestroyInstance) vkDestroyInstance(g.inst, NULL);
#ifndef SCAR_GPU_ICD
    if (g.lib) dlclose(g.lib);
#endif
    free(g.to_free);
    memset(&g, 0, sizeof g);
}

/* ---- buffers ----------------------------------------------------------------------------- */
static int memory_type(uint32_t bits, VkMemoryPropertyFlags want) {
    for (uint32_t i = 0; i < g.memory.memoryTypeCount; i++)
        if ((bits & (1u << i)) && (g.memory.memoryTypes[i].propertyFlags & want) == want) return (int)i;
    return -1;
}

/* en_vram: 1, en la tarjeta; 2, en la tarjeta y a la vista de la CPU para escribir (si no hay, en la CPU) */
static ScarGpuBuffer *new_buffer(size_t bytes, int in_vram);

ScarGpuBuffer *scar_gpu_buffer_new(size_t bytes) { return new_buffer(bytes, 0); }
ScarGpuBuffer *scar_gpu_buffer_new_device(size_t bytes) { return new_buffer(bytes, 1); }

static ScarGpuBuffer *new_buffer(size_t bytes, int in_vram) {
    if (!g.is_open) { fail("la GPU no está abierta"); return NULL; }
    if (in_vram && g.max_buffer && bytes > g.max_buffer) {
        fail("la tarjeta no admite un buffer de %zu bytes", bytes);
        return NULL;
    }
    if (bytes == 0) bytes = 4;   /* Vulkan no acepta buffers vacíos; un Vec vacío igual tiene buffer */
    ScarGpuBuffer *b = calloc(1, sizeof *b);
    if (!b) { fail("sin memoria"); return NULL; }
    b->bytes = bytes;
    VkBufferCreateInfo bci = {
        .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = bytes,
        .usage = VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_TRANSFER_SRC_BIT
                 | VK_BUFFER_USAGE_TRANSFER_DST_BIT,
        .sharingMode = VK_SHARING_MODE_EXCLUSIVE };
    if (vkCreateBuffer(g.dev, &bci, NULL, &b->b) != VK_SUCCESS) { free(b); fail("vkCreateBuffer"); return NULL; }
    VkMemoryRequirements mr;
    vkGetBufferMemoryRequirements(g.dev, b->b, &mr);
    /* visible y coherente: lo que escribe la CPU lo ve la GPU sin vaciar cachés a mano;
     * si además es cacheada, leer el resultado desde la CPU es rápido */
    int t = -1;
    if (in_vram == 2) {
        t = memory_type(mr.memoryTypeBits, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT
                            | VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT);
        in_vram = 0;
    }
    if (t >= 0) {
    } else if (in_vram) {
        t = memory_type(mr.memoryTypeBits, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT);
        if (t < 0) t = memory_type(mr.memoryTypeBits, 0);
    } else {
        t = memory_type(mr.memoryTypeBits, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT
                            | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT | VK_MEMORY_PROPERTY_HOST_CACHED_BIT);
        if (t < 0) t = memory_type(mr.memoryTypeBits, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT
                                       | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT);
    }
    VkMemoryAllocateInfo mai = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = mr.size, .memoryTypeIndex = (uint32_t)t };
    if (t < 0 || vkAllocateMemory(g.dev, &mai, NULL, &b->m) != VK_SUCCESS) {
        vkDestroyBuffer(g.dev, b->b, NULL);
        free(b);
        fail("no hay memoria %s para %zu bytes", in_vram ? "de la tarjeta" : "visible desde la CPU", bytes);
        return NULL;
    }
    if (vkBindBufferMemory(g.dev, b->b, b->m, 0) != VK_SUCCESS
        || (!in_vram && vkMapMemory(g.dev, b->m, 0, VK_WHOLE_SIZE, 0, &b->data) != VK_SUCCESS)) {
        scar_gpu_buffer_free(b);
        fail("no se pudo mapear el buffer");
        return NULL;
    }
    return b;
}

void *scar_gpu_buffer_data(ScarGpuBuffer *b) { return b ? b->data : NULL; }
size_t scar_gpu_buffer_size(const ScarGpuBuffer *b) { return b ? b->bytes : 0; }

static void release_now(ScarGpuBuffer *b) {
    if (!b) return;
    if (g.dev) {
        if (b->data) vkUnmapMemory(g.dev, b->m);
        if (b->b) vkDestroyBuffer(g.dev, b->b, NULL);
        if (b->m) vkFreeMemory(g.dev, b->m, NULL);
    }
    free(b);
}

void scar_gpu_buffer_free(ScarGpuBuffer *b) {
    if (!b) return;
    if (!g.recording) { release_now(b); return; }
    /* lo grabado todavía puede usarlo: se suelta después de mandar */
    if (g.n_to_free == g.cap_to_free) {
        int cap = g.cap_to_free ? g.cap_to_free * 2 : 64;
        ScarGpuBuffer **fresh = realloc(g.to_free, sizeof *fresh * (size_t)cap);
        if (!fresh) { scar_gpu_flush(); release_now(b); return; }
        g.to_free = fresh;
        g.cap_to_free = cap;
    }
    g.to_free[g.n_to_free++] = b;
}

/* Una copia entre buffers en la GPU, esperando a que termine. */
static int copy_on_gpu(ScarGpuBuffer *src, ScarGpuBuffer *dst, size_t bytes) {
    if (scar_gpu_flush() != 0) return -1;   /* lo grabado antes, terminado antes de copiar */
    vkResetCommandBuffer(g.cmd, 0);
    VkCommandBufferBeginInfo bi = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO, .flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT };
    vkBeginCommandBuffer(g.cmd, &bi);
    /* lo que escribieron la CPU o un shader antes, terminado antes de copiar */
    VkMemoryBarrier before = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
        .srcAccessMask = VK_ACCESS_HOST_WRITE_BIT | VK_ACCESS_SHADER_WRITE_BIT,
        .dstAccessMask = VK_ACCESS_TRANSFER_READ_BIT | VK_ACCESS_TRANSFER_WRITE_BIT };
    vkCmdPipelineBarrier(g.cmd, VK_PIPELINE_STAGE_HOST_BIT | VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,
                         VK_PIPELINE_STAGE_TRANSFER_BIT, 0, 1, &before, 0, NULL, 0, NULL);
    VkBufferCopy region = { .srcOffset = 0, .dstOffset = 0, .size = bytes };
    vkCmdCopyBuffer(g.cmd, src->b, dst->b, 1, &region);
    VkMemoryBarrier after = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER, .srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT,
        .dstAccessMask = VK_ACCESS_HOST_READ_BIT | VK_ACCESS_SHADER_READ_BIT | VK_ACCESS_SHADER_WRITE_BIT };
    vkCmdPipelineBarrier(g.cmd, VK_PIPELINE_STAGE_TRANSFER_BIT,
                         VK_PIPELINE_STAGE_HOST_BIT | VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,
                         0, 1, &after, 0, NULL, 0, NULL);
    vkEndCommandBuffer(g.cmd);
    VkSubmitInfo si = { .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &g.cmd };
    vkResetFences(g.dev, 1, &g.fence);
    VkResult r = vkQueueSubmit(g.queue, 1, &si, g.fence);
    if (r != VK_SUCCESS) { g.lost = 1; return fail("vkQueueSubmit de la copia (VkResult %d)", (int)r); }
    r = vkWaitForFences(g.dev, 1, &g.fence, VK_TRUE, UINT64_MAX);
    if (r != VK_SUCCESS) { g.lost = 1; return fail("vkWaitForFences de la copia (VkResult %d)", (int)r); }
    return 0;
}

int scar_gpu_upload(ScarGpuBuffer *dst, const void *src, size_t bytes) {
    if (!dst || bytes > dst->bytes) return fail("upload: %zu bytes no caben en el buffer", bytes);
    if (bytes == 0) return 0;
    if (scar_gpu_flush() != 0) return -1;   /* que nada grabado lo esté usando todavía */
    if (dst->data) { memcpy(dst->data, src, bytes); return 0; }
    ScarGpuBuffer *staging = scar_gpu_buffer_new(bytes);
    if (!staging) return SCAR_GPU_NO_MEMORY;
    memcpy(staging->data, src, bytes);
    int r = copy_on_gpu(staging, dst, bytes);
    scar_gpu_buffer_free(staging);
    return r;
}

int scar_gpu_download(ScarGpuBuffer *src, void *dst, size_t bytes) {
    if (!src || bytes > src->bytes) return fail("download: el buffer tiene menos de %zu bytes", bytes);
    if (bytes == 0) return 0;
    if (scar_gpu_flush() != 0) return -1;   /* el resultado de lo grabado */
    if (src->data) { memcpy(dst, src->data, bytes); return 0; }
    ScarGpuBuffer *staging = scar_gpu_buffer_new(bytes);
    if (!staging) return SCAR_GPU_NO_MEMORY;
    int r = copy_on_gpu(src, staging, bytes);
    if (r == 0) memcpy(dst, staging->data, bytes);
    scar_gpu_buffer_free(staging);
    return r;
}

/* ---- programas --------------------------------------------------------------------------- */
static ScarGpuProgram *new_program(const uint32_t *spirv, size_t spirv_bytes, int n_buffers, uint32_t push_bytes,
                                      const VkSpecializationInfo *spec);

ScarGpuProgram *scar_gpu_program_new(const uint32_t *spirv, size_t spirv_bytes,
                                     int n_buffers, uint32_t push_bytes) {
    return new_program(spirv, spirv_bytes, n_buffers, push_bytes, NULL);
}

static ScarGpuProgram *new_program(const uint32_t *spirv, size_t spirv_bytes, int n_buffers, uint32_t push_bytes,
                                      const VkSpecializationInfo *spec) {
    if (!g.is_open) { fail("la GPU no está abierta"); return NULL; }
    if (n_buffers < 0 || n_buffers > MAX_BUFFERS) { fail("hasta %d buffers por programa", MAX_BUFFERS); return NULL; }
    ScarGpuProgram *p = calloc(1, sizeof *p);
    if (!p) { fail("sin memoria"); return NULL; }
    p->n_buffers = n_buffers;
    p->push_bytes = push_bytes;
    VkShaderModuleCreateInfo smci = {
        .sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO, .codeSize = spirv_bytes, .pCode = spirv };
    if (vkCreateShaderModule(g.dev, &smci, NULL, &p->shader) != VK_SUCCESS) {
        free(p); fail("vkCreateShaderModule"); return NULL;
    }
    VkDescriptorSetLayoutBinding bindings[MAX_BUFFERS];
    for (int i = 0; i < n_buffers; i++) {
        bindings[i] = (VkDescriptorSetLayoutBinding){
            .binding = (uint32_t)i, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER,
            .descriptorCount = 1, .stageFlags = VK_SHADER_STAGE_COMPUTE_BIT };
    }
    VkDescriptorSetLayoutCreateInfo dslci = {
        .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO,
        .bindingCount = (uint32_t)n_buffers, .pBindings = bindings };
    VkPushConstantRange push_range = { .stageFlags = VK_SHADER_STAGE_COMPUTE_BIT, .offset = 0, .size = push_bytes };
    VkPipelineLayoutCreateInfo plci = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, .setLayoutCount = 1,
        .pushConstantRangeCount = push_bytes ? 1u : 0u, .pPushConstantRanges = &push_range };
    if (vkCreateDescriptorSetLayout(g.dev, &dslci, NULL, &p->dsl) != VK_SUCCESS
        || (plci.pSetLayouts = &p->dsl, vkCreatePipelineLayout(g.dev, &plci, NULL, &p->layout)) != VK_SUCCESS) {
        scar_gpu_program_free(p); fail("no se pudo armar el layout del programa"); return NULL;
    }
    VkComputePipelineCreateInfo cpci = {
        .sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO,
        .stage = { .sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO,
                   .stage = VK_SHADER_STAGE_COMPUTE_BIT, .module = p->shader, .pName = "main",
                   .pSpecializationInfo = spec },
        .layout = p->layout };
    VkResult r = vkCreateComputePipelines(g.dev, VK_NULL_HANDLE, 1, &cpci, NULL, &p->pipe);
    if (r != VK_SUCCESS) { scar_gpu_program_free(p); fail("vkCreateComputePipelines (VkResult %d)", (int)r); return NULL; }
    p->next = g.programs;   /* la dueña es la tarjeta: lo suelta scar_gpu_close, lo use alguien o no */
    g.programs = p;
    return p;
}

void scar_gpu_program_free(ScarGpuProgram *p) {
    if (!p) return;
    for (ScarGpuProgram **q = &g.programs; *q; q = &(*q)->next)
        if (*q == p) { *q = p->next; break; }
    if (g.dev) {
        if (p->pipe) vkDestroyPipeline(g.dev, p->pipe, NULL);
        if (p->layout) vkDestroyPipelineLayout(g.dev, p->layout, NULL);
        if (p->dsl) vkDestroyDescriptorSetLayout(g.dev, p->dsl, NULL);
        if (p->shader) vkDestroyShaderModule(g.dev, p->shader, NULL);
    }
    free(p);
}

/* ---- correr ------------------------------------------------------------------------------ */
static void begin(void) {
    vkResetDescriptorPool(g.dev, g.dpool, 0);
    vkResetCommandBuffer(g.cmd, 0);
    VkCommandBufferBeginInfo bi = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO, .flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT };
    vkBeginCommandBuffer(g.cmd, &bi);
    g.recording = 1;
    g.n_recorded = 0;
    g.args_used = 0;
    g.n_launches = 0;
    g.cost = 0;
    g.others = 0;
    g.batch++;
}

static int record(ScarGpuProgram *p, ScarGpuBuffer *const *buffers, int n_buffers, const void *push, uint32_t push_bytes,
                  uint32_t groups_x, uint32_t groups_y, uint32_t groups_z);

int scar_gpu_record(ScarGpuProgram *p, ScarGpuBuffer *const *buffers, int n_buffers,
                    const void *push, uint32_t push_bytes,
                    uint32_t groups_x, uint32_t groups_y, uint32_t groups_z) {
    int r = record(p, buffers, n_buffers, push, push_bytes, groups_x, groups_y, groups_z);
    if (r == 0) g.others = 1;
    return r;
}

static int record(ScarGpuProgram *p, ScarGpuBuffer *const *buffers, int n_buffers, const void *push, uint32_t push_bytes,
                  uint32_t groups_x, uint32_t groups_y, uint32_t groups_z) {
    if (!g.is_open) return fail("la GPU no está abierta");
    if (g.lost) return -1;
    if (!p || n_buffers != p->n_buffers) return fail("el programa pide %d buffers y llegaron %d", p ? p->n_buffers : 0, n_buffers);
    if (push_bytes != p->push_bytes) return fail("el programa pide %u bytes de constantes y llegaron %u", p->push_bytes, push_bytes);
    if (g.recording && g.n_recorded >= MAX_RECORDED && scar_gpu_flush() != 0) return -1;
    if (!g.recording) begin();
    VkDescriptorSet set;
    VkDescriptorSetAllocateInfo dsai = {
        .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO, .descriptorPool = g.dpool,
        .descriptorSetCount = 1, .pSetLayouts = &p->dsl };
    if (vkAllocateDescriptorSets(g.dev, &dsai, &set) != VK_SUCCESS) return fail("vkAllocateDescriptorSets");
    VkDescriptorBufferInfo info[MAX_BUFFERS];
    VkWriteDescriptorSet writes[MAX_BUFFERS];
    for (int i = 0; i < n_buffers; i++) {
        info[i] = (VkDescriptorBufferInfo){ .buffer = buffers[i]->b, .offset = 0, .range = VK_WHOLE_SIZE };
        writes[i] = (VkWriteDescriptorSet){
            .sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstSet = set, .dstBinding = (uint32_t)i,
            .descriptorCount = 1, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .pBufferInfo = &info[i] };
    }
    vkUpdateDescriptorSets(g.dev, (uint32_t)n_buffers, writes, 0, NULL);
    vkCmdBindPipeline(g.cmd, VK_PIPELINE_BIND_POINT_COMPUTE, p->pipe);
    vkCmdBindDescriptorSets(g.cmd, VK_PIPELINE_BIND_POINT_COMPUTE, p->layout, 0, 1, &set, 0, NULL);
    if (push_bytes) vkCmdPushConstants(g.cmd, p->layout, VK_SHADER_STAGE_COMPUTE_BIT, 0, push_bytes, push);
    vkCmdDispatch(g.cmd, groups_x, groups_y, groups_z);
    /* el orden del programa: lo que escribió este lanzamiento, visible para el siguiente */
    VkMemoryBarrier mb = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
        .srcAccessMask = VK_ACCESS_SHADER_WRITE_BIT,
        .dstAccessMask = VK_ACCESS_SHADER_READ_BIT | VK_ACCESS_SHADER_WRITE_BIT };
    vkCmdPipelineBarrier(g.cmd, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,
                         0, 1, &mb, 0, NULL, 0, NULL);
    g.n_recorded++;
    return 0;
}

/* Al final de lo grabado: los errores de las gpu fn, a la vista de la CPU. */
static void fetch_errors(void) {
    VkMemoryBarrier a = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
        .srcAccessMask = VK_ACCESS_SHADER_WRITE_BIT, .dstAccessMask = VK_ACCESS_TRANSFER_READ_BIT };
    vkCmdPipelineBarrier(g.cmd, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT,
                         0, 1, &a, 0, NULL, 0, NULL);
    VkBufferCopy region = { .size = (VkDeviceSize)(g.n_launches + 1) * ERR_WORDS * 4 };
    vkCmdCopyBuffer(g.cmd, g.err->b, g.err_cpu->b, 1, &region);
    VkMemoryBarrier b = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
        .srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT, .dstAccessMask = VK_ACCESS_HOST_READ_BIT };
    vkCmdPipelineBarrier(g.cmd, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_HOST_BIT, 0, 1, &b, 0, NULL, 0, NULL);
}

/* Terminado un envío con gpu fn: cuánto tardó cada i de cada programa y el primer error, si hubo. */
static void check_launched(double seconds) {
    double estimate = 0;
    for (ScarGpuProgram *p = g.programs; p; p = p->next) estimate += p->in_batch * p->s_per_i;
    for (ScarGpuProgram *p = g.programs; p; p = p->next) {
        if (p->in_batch && p->s_per_i == 0) p->s_per_i = seconds / p->in_batch;   /* iba solo */
        else if (p->in_batch && !g.others) p->s_per_i *= seconds / estimate;
        if (p->in_batch && p->s_per_i < 1e-12) p->s_per_i = 1e-12;
        p->in_batch = 0;
    }
    const uint32_t *e = g.err_cpu->data;
    if (e[0] >= g.n_launches || g.has_failure) return;
    const uint32_t *w = e + (size_t)(e[0] + 1) * ERR_WORDS;
    g.has_failure = 1;
    g.failure.tag = g.launches[e[0]].p->tag;
    g.failure.who = g.launches[e[0]].who;
    g.failure.i = g.launches[e[0]].i0 + (w[0] >> 12);
    g.failure.site = w[0] & 0xfff;
    g.failure.a = (w[1] & 0xfff) | (w[2] & 0xfff) << 12 | (w[3] & 0xfff) << 24;
    g.failure.b = (w[4] & 0xfff) | (w[5] & 0xfff) << 12 | (w[6] & 0xfff) << 24;
}

static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (double)t.tv_sec + 1e-9 * (double)t.tv_nsec;
}

int scar_gpu_flush(void) {
    if (g.lost) return -1;
    if (!g.recording) return 0;
    /* lo que escribieron los shaders, visible para la CPU cuando termine */
    VkMemoryBarrier mb = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
        .srcAccessMask = VK_ACCESS_SHADER_WRITE_BIT, .dstAccessMask = VK_ACCESS_HOST_READ_BIT };
    vkCmdPipelineBarrier(g.cmd, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_PIPELINE_STAGE_HOST_BIT,
                         0, 1, &mb, 0, NULL, 0, NULL);
    if (g.n_launches) fetch_errors();
    vkEndCommandBuffer(g.cmd);
    g.recording = 0;
    VkSubmitInfo si = { .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &g.cmd };
    vkResetFences(g.dev, 1, &g.fence);
    double t0 = now();
    VkResult r = vkQueueSubmit(g.queue, 1, &si, g.fence);
    if (r == VK_SUCCESS) r = vkWaitForFences(g.dev, 1, &g.fence, VK_TRUE, UINT64_MAX);
    for (int i = 0; i < g.n_to_free; i++) release_now(g.to_free[i]);
    g.n_to_free = 0;
    if (r != VK_SUCCESS) { g.lost = 1; return fail("mandar lo grabado a la GPU (VkResult %d)", (int)r); }
    if (g.n_launches) check_launched(now() - t0);
    g.n_launches = 0;
    return 0;
}

/* ---- las gpu fn --------------------------------------------------------------------------- */
/* El módulo declara todo lo que SCAR necesita de los decimales; a una tarjeta que no lo tiene (solo se usa
 * si SCAR_GPU la nombra) se le saca lo que no conoce. */
static uint32_t *known_spirv(const uint32_t *w, size_t *n) {
    uint32_t *out = malloc(*n * sizeof *out);
    if (!out) return NULL;
    size_t k = 5;
    memcpy(out, w, 5 * sizeof *w);
    for (size_t i = 5; i < *n;) {
        uint32_t length = w[i] >> 16, op = w[i] & 0xffff;
        if (length == 0 || i + length > *n) break;
        if (op == 17 && w[i + 1] == 10 && !g.fc.float64) {   /* Float64: sin, cos, exp y ln (spirv/f32_math.py) */
            free(out);
            *n = 0;
            return NULL;
        }
        uint32_t kind = op == 17 ? w[i + 1] : op == 16 ? w[i + 2] + 5 : 0;   /* OpCapability, OpExecutionMode */
        int missing = (kind == 4464 && !g.fc.denorm_preserve) || (kind == 4466 && !g.fc.signed_zero_inf_nan)
                    || (kind == 4467 && !g.fc.rounding_rte);
        if (!missing) {
            memcpy(out + k, w + i, length * sizeof *w);
            k += length;
        }
        i += length;
    }
    *n = k;
    return out;
}

ScarGpuProgram *scar_gpu_launch_program(const uint32_t *spirv, size_t spirv_bytes, int n_vecs, int checked,
                                        const void *tag) {
    if (!g.is_open) { fail("la GPU no está abierta"); return NULL; }
    if ((uint32_t)n_vecs + 2 > g.max_buffers) {
        fail("la gpu fn pide %d buffers y la tarjeta ve %u a la vez", n_vecs + 2, g.max_buffers);
        return NULL;
    }
    size_t n = spirv_bytes / 4;
    uint32_t *w = known_spirv(spirv, &n);
    if (!w) { fail(n ? "sin memoria" : "la gpu fn usa sin, cos, exp o ln y la tarjeta no tiene f64"); return NULL; }
    VkBool32 value = checked ? VK_TRUE : VK_FALSE;
    VkSpecializationMapEntry entries = { .constantID = 0, .offset = 0, .size = sizeof value };
    VkSpecializationInfo spec = { .mapEntryCount = 1, .pMapEntries = &entries, .dataSize = sizeof value, .pData = &value };
    ScarGpuProgram *p = new_program(w, n * 4, n_vecs + 2, 16, &spec);
    free(w);
    if (p) p->tag = tag;
    return p;
}

int scar_gpu_launch(ScarGpuProgram *p, ScarGpuBuffer *const *vecs, const uint32_t *args, uint32_t n_args, uint32_t n,
                    const void *who) {
    if (!g.is_open) return fail("la GPU no está abierta");
    if (g.lost) return -1;
    if (!g.err) {
        size_t bytes = (MAX_RECORDED + 1) * ERR_WORDS * 4;
        g.err = new_buffer(bytes, 1);
        g.err_cpu = g.err ? new_buffer(bytes, 0) : NULL;
        if (!g.err_cpu) {
            release_now(g.err);
            g.err = NULL;
            return SCAR_GPU_NO_MEMORY;
        }
    }
    if (!g.args || g.args->bytes < (size_t)n_args * 4) {
        if (scar_gpu_flush() != 0) return -1;
        size_t bytes = (size_t)n_args * 4 > ARGS_BYTES ? (size_t)n_args * 4 : ARGS_BYTES;
        ScarGpuBuffer *fresh = new_buffer(bytes, 2);
        if (!fresh) return SCAR_GPU_NO_MEMORY;
        release_now(g.args);
        g.args = fresh;
    }
    ScarGpuBuffer *bufs[MAX_BUFFERS];
    bufs[0] = g.args;
    bufs[1] = g.err;
    for (int k = 2; k < p->n_buffers; k++) bufs[k] = vecs[k - 2];
    uint32_t at = 0, batch = 0;   /* dónde quedaron los argumentos, y en qué envío */
    for (uint32_t i = 0; i < n && !g.has_failure;) {
        uint32_t count = n - i < ROUNDS_CAP ? n - i : ROUNDS_CAP;
        int first = p->s_per_i == 0;
        if (first) {
            if (count > FIRST_TIME) count = FIRST_TIME;
            if (scar_gpu_flush() != 0) return -1;
        } else {
            double room = SUBMIT_CAP / p->s_per_i;
            if (room < 64) room = 64;
            if (count > room) count = (uint32_t)room;
            if (g.recording && g.n_launches && g.cost + count * p->s_per_i > SUBMIT_CAP && scar_gpu_flush() != 0) return -1;
        }
        if (g.recording && (g.n_recorded >= MAX_RECORDED
                           || (batch != g.batch && (size_t)(g.args_used + n_args) * 4 > g.args->bytes))
            && scar_gpu_flush() != 0) return -1;
        if (g.has_failure) break;
        if (!g.recording) begin();
        if (g.n_launches == 0) {
            vkCmdFillBuffer(g.cmd, g.err->b, 0, VK_WHOLE_SIZE, 0xffffffffu);
            VkMemoryBarrier mb = {
                .sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER, .srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT,
                .dstAccessMask = VK_ACCESS_SHADER_READ_BIT | VK_ACCESS_SHADER_WRITE_BIT };
            vkCmdPipelineBarrier(g.cmd, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,
                                 0, 1, &mb, 0, NULL, 0, NULL);
        }
        if (batch != g.batch) {
            batch = g.batch;
            at = g.args_used;
            memcpy((uint32_t *)g.args->data + at, args, (size_t)n_args * 4);
            g.args_used += n_args;
        }
        uint32_t push[4] = { at, g.n_launches, i, count };
        if (record(p, bufs, p->n_buffers, push, sizeof push, (count + 63) / 64, 1, 1) != 0) return -1;
        g.launches[g.n_launches].p = p;
        g.launches[g.n_launches].who = who;
        g.launches[g.n_launches++].i0 = i;
        p->in_batch += count;
        g.cost += count * p->s_per_i;
        i += count;
        if (first && scar_gpu_flush() != 0) return -1;
    }
    return 0;
}

int scar_gpu_launch_error(ScarGpuLaunchError *e) {
    if (!g.has_failure) return 0;
    *e = g.failure;
    g.has_failure = 0;
    return 1;
}

int scar_gpu_run(ScarGpuProgram *p, ScarGpuBuffer *const *buffers, int n_buffers,
                 const void *push, uint32_t push_bytes,
                 uint32_t groups_x, uint32_t groups_y, uint32_t groups_z) {
    if (scar_gpu_record(p, buffers, n_buffers, push, push_bytes, groups_x, groups_y, groups_z) != 0) return -1;
    return scar_gpu_flush();
}
