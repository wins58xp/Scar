/* native/gpu/scar_gpu.h -- la GPU de SCAR: Vulkan solo para calcular.
 *
 * Abre Vulkan como el motor de Stigma OS (motor/render_vk.c): una sola puerta de entrada,
 * vkGetInstanceProcAddr, que en Linux sale de libvulkan.so.1 (dlopen, sin enlazar contra
 * nada) y en Stigma de RADV metido en el programa. Sin ventana, sin gráficos: una cola de
 * cálculo, buffers y programas SPIR-V ya compilados.
 *
 * La regla de SCAR: lo que calcula la GPU da lo mismo, bit a bit, que la CPU y el
 * intérprete. Para eso los shaders no fusionan multiplicación y suma (precise) y piden a la
 * tarjeta conservar subnormales, signo del cero, infinitos y NaN; lo que una tarjeta no
 * promete lo dice scar_gpu_float_controls(), para no dar por comprobado lo que no lo está.
 *
 * Envíos agrupados: scar_gpu_record() graba un lanzamiento sin esperar (con una barrera, así
 * cada uno ve lo que escribió el anterior) y scar_gpu_flush() manda todo lo grabado y espera
 * una sola vez. scar_gpu_run() es grabar y mandar. Subir, bajar y copiar mandan primero lo
 * grabado, así el orden es siempre el del programa. Un solo hilo usa la GPU a la vez (la tarea
 * dueña de la Gpu es la que la usa).
 */
#ifndef SCAR_GPU_H
#define SCAR_GPU_H
#include <stddef.h>
#include <stdint.h>

/* Abre Vulkan y elige la tarjeta. Si la variable SCAR_GPU tiene texto, elige la primera
 * tarjeta cuyo nombre lo contiene (por ejemplo SCAR_GPU=llvmpipe para la de software); si
 * no, la primera discreta, o la primera que haya. Devuelve 0 si quedó lista; si no, -1 y
 * scar_gpu_error() dice por qué. Llamarla de nuevo con la GPU abierta no hace nada. */
int scar_gpu_open(void);
void scar_gpu_close(void);
const char *scar_gpu_error(void);
/* El nombre de la tarjeta elegida y su driver ("AMD Radeon RX 5700 XT (RADV NAVI10)", "radv"). */
const char *scar_gpu_device_name(void);
const char *scar_gpu_driver_name(void);

/* Lo que la tarjeta promete de los decimales de 32 bits (VK_KHR_shader_float_controls, en
 * Vulkan 1.2). Si denorm_preserve es 0, los subnormales pueden volverse cero en la GPU y no
 * se puede prometer igualdad con la CPU para ellos. */
typedef struct {
    int denorm_preserve;      /* conserva los subnormales */
    int signed_zero_inf_nan;  /* conserva -0, ±inf y NaN (no los cambia al optimizar) */
    int rounding_rte;         /* redondeo al más cercano, como la CPU */
    /* Lo mismo para los de 64 bits; float64 dice si la tarjeta tiene doubles en los shaders
     * (scar_gpu_open los pide cuando están: shaderFloat64). */
    int float64;
    int denorm_preserve64;
    int signed_zero_inf_nan64;
    int rounding_rte64;
} ScarGpuFloatControls;
ScarGpuFloatControls scar_gpu_float_controls(void);
/* 1 si la tarjeta elegida es la CPU con Vulkan por software (llvmpipe, lavapipe): un programa
 * de SCAR no la usa salvo que SCAR_GPU la nombre (el respaldo en C es más rápido). */
int scar_gpu_is_software(void);

/* Un buffer en memoria que ven la CPU y la GPU: la CPU lo lee y escribe directo, pero la GPU
 * lo lee a través del PCIe (lento para lo grande). */
typedef struct ScarGpuBuffer ScarGpuBuffer;
ScarGpuBuffer *scar_gpu_buffer_new(size_t bytes);
/* Un buffer en la memoria de la tarjeta (VRAM): la GPU lo lee rápido, la CPU no lo ve; se llena
 * y se lee con scar_gpu_upload / scar_gpu_download. Para lo que se usa muchas veces (los pesos,
 * las matrices de un entrenamiento). Si la tarjeta no tiene memoria propia (lavapipe), queda
 * en la que haya. */
ScarGpuBuffer *scar_gpu_buffer_new_device(size_t bytes);
/* Copian bytes entre la CPU y un buffer (cualquiera de los dos tipos), esperando a que termine.
 * 0 si anduvo; SCAR_GPU_NO_MEMORY si no hubo memoria para el buffer de paso (no se tocó nada y
 * la tarjeta sigue bien); -1 si falló la tarjeta: desde ahí todo da -1 hasta scar_gpu_close(). */
#define SCAR_GPU_NO_MEMORY (-2)
int scar_gpu_upload(ScarGpuBuffer *dst, const void *src, size_t bytes);
int scar_gpu_download(ScarGpuBuffer *src, void *dst, size_t bytes);
void *scar_gpu_buffer_data(ScarGpuBuffer *b);   /* puntero para la CPU; NULL en uno de VRAM */
size_t scar_gpu_buffer_size(const ScarGpuBuffer *b);
/* Con lanzamientos grabados sin mandar, el buffer se libera recién después de mandarlos. */
void scar_gpu_buffer_free(ScarGpuBuffer *b);

/* Un programa de cálculo: SPIR-V ya compilado, que lee y escribe n_buffers buffers de
 * almacenamiento (binding 0..n-1 del set 0) y recibe push_bytes de constantes. */
typedef struct ScarGpuProgram ScarGpuProgram;
ScarGpuProgram *scar_gpu_program_new(const uint32_t *spirv, size_t spirv_bytes,
                                     int n_buffers, uint32_t push_bytes);
void scar_gpu_program_free(ScarGpuProgram *p);

/* Corre el programa con esos buffers y constantes, en groups_x * groups_y * groups_z grupos,
 * y espera a que termine. 0 si anduvo; -1 y scar_gpu_error() si no. */
int scar_gpu_run(ScarGpuProgram *p, ScarGpuBuffer *const *buffers, int n_buffers,
                 const void *push, uint32_t push_bytes,
                 uint32_t groups_x, uint32_t groups_y, uint32_t groups_z);
/* Lo mismo sin esperar: queda grabado y corre al mandar (scar_gpu_flush, o al subir, bajar o
 * copiar). Pasado un tope de lanzamientos grabados, manda lo anterior solo. */
int scar_gpu_record(ScarGpuProgram *p, ScarGpuBuffer *const *buffers, int n_buffers,
                    const void *push, uint32_t push_bytes,
                    uint32_t groups_x, uint32_t groups_y, uint32_t groups_z);
/* ---- las gpu fn de SCAR (spirv/gpu_fn.py arma el SPIR-V) ----
 * El programa de una gpu fn con n_vecs GpuVec. checked: 0 con --fast (sin las comprobaciones que el
 * C tampoco hace). NULL si esta tarjeta no puede correrla (pide más buffers de los que ve un shader)
 * o no se pudo armar: scar_gpu_error() dice por qué, y la tarjeta sigue bien. */
ScarGpuProgram *scar_gpu_launch_program(const uint32_t *spirv, size_t spirv_bytes, int n_vecs, int checked,
                                        const void *tag);
/* Graba f para i = 0..n-1. args: el largo de cada GpuVec y después los argumentos sueltos. Un
 * lanzamiento largo se parte en varios envíos, midiendo cuánto tarda cada programa, para no pasar
 * el límite de tiempo del driver ni congelar la pantalla. 0 si quedó grabado; SCAR_GPU_NO_MEMORY
 * si no hubo memoria para los argumentos (no se grabó nada); -1 si falló la tarjeta. */
/* who: lo que el que lanza quiere recibir de vuelta si este lanzamiento falla (ScarGpuLaunchError.who). */
int scar_gpu_launch(ScarGpuProgram *p, ScarGpuBuffer *const *vecs, const uint32_t *args, uint32_t n_args, uint32_t n,
                    const void *who);
/* El primer error de una gpu fn en lo que ya corrió: el del lanzamiento más viejo y, en él, el del
 * menor i. 1 si hay uno (y lo olvida); 0 si no. Con uno pendiente no se graba ningún lanzamiento. */
typedef struct {
    const void *tag;    /* el de scar_gpu_launch_program */
    const void *who;    /* el de scar_gpu_launch del lanzamiento que falló */
    uint32_t i, site, a, b;
} ScarGpuLaunchError;
int scar_gpu_launch_error(ScarGpuLaunchError *e);

/* Manda lo grabado y espera a que termine (sin nada grabado, no hace nada). */
int scar_gpu_flush(void);

#endif
