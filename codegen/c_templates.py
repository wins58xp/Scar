"""Mixin Plantillas de Codegen (paso C8): el texto de C de las funciones de
Chan, Vec y Map, por pieza (new, send/push, recv/get, free...). Cada pieza
devuelve su texto; _chan_c_type, _vec_c_type y _map_c_type (TiposC) las suman.
"""

from types_ import SCALAR_TYPES, FLOAT_TYPES, NUMERIC_TYPES  # familias de tipos (types_.py)
from types_ import T_I32, TypeAnn, CRELU_RESULT

from .common import panic_c, C_LIMITS, C_EXACT_WIDTH



# Con AVX2 (scar build compila con -march=native), acumular y punto_crelu de
# i16 van con intrínsecos, de a 16 elementos, sea clang o gcc el que compila;
# sin AVX2, el bucle de C de abajo (que el compilador vectoriza como pueda).
# Dan exactamente lo mismo: son cuentas enteras exactas.
_INCLUDE_AVX2 = "#if defined(__AVX2__)\n#include <immintrin.h>\n#endif\n"

# acumular con k = 1 o k = -1: suma (o resta) de a 16, y el desborde por los
# signos, como el bucle de C de abajo; el bit alto de cada i16 juntado en m
_ACCUMULATE_I16_AVX2 = (
    "#if defined(__AVX2__)\n"
    "    if (k == 1 || k == -1) {\n"
    "        __m256i m = _mm256_setzero_si256();\n"
    "        int32_t i = 0;\n"
    "        if (k == 1) {\n"
    "            for (; i + 16 <= n; i += 16) {\n"
    "                __m256i x = _mm256_loadu_si256((const __m256i *)(a + i));\n"
    "                __m256i y = @LOAD_B@;\n"
    "                __m256i r = _mm256_add_epi16(x, y);\n"
    "                m = _mm256_or_si256(m, _mm256_and_si256(_mm256_xor_si256(x, r), _mm256_xor_si256(y, r)));\n"
    "                _mm256_storeu_si256((__m256i *)(a + i), r);\n"
    "            }\n"
    "        } else {\n"
    "            for (; i + 16 <= n; i += 16) {\n"
    "                __m256i x = _mm256_loadu_si256((const __m256i *)(a + i));\n"
    "                __m256i y = @LOAD_B@;\n"
    "                __m256i r = _mm256_sub_epi16(x, y);\n"
    "                m = _mm256_or_si256(m, _mm256_and_si256(_mm256_xor_si256(x, y), _mm256_xor_si256(x, r)));\n"
    "                _mm256_storeu_si256((__m256i *)(a + i), r);\n"
    "            }\n"
    "        }\n"
    "        int bad = (_mm256_movemask_epi8(m) & (int)0xAAAAAAAAu) != 0;\n"
    "        for (; i < n; i++) {\n"
    "            int16_t r = (int16_t)(uint32_t)((uint32_t)a[i] + (uint32_t)k * (uint32_t)b[i]);\n"
    "            bad |= k == 1 ? ((a[i] ^ r) & (b[i] ^ r)) < 0 : ((a[i] ^ b[i]) & (a[i] ^ r)) < 0;\n"
    "            a[i] = r;\n"
    "        }\n"
    "        return bad;\n"
    "    }\n"
    "#endif\n"
)

# cómo se cargan 16 elementos de b como i16 en el camino AVX2 de acumular:
# de un Vec<i16> tal cual, de un Vec<i8> (pesos de 8 bits) ensanchando
_LOAD_I16 = {
    "i16": "_mm256_loadu_si256((const __m256i *)(b + i))",
    "i8": "_mm256_cvtepi8_epi16(_mm_loadu_si128((const __m128i *)(b + i)))",
}

# punto_crelu de i16: clamp con max/min de a 16, vpmaddwd (de a dos productos
# en cada carril de 32 bits) y bloques de un múltiplo de 16 que caben en
# int32; lo que sobra al final, de a uno en int64
_CRELU_I16_AVX2 = (
    "#if defined(__AVX2__)\n"
    "    if (block >= 16) {\n"
    "        block &= ~15;\n"
    "        const __m256i zero = _mm256_setzero_si256(), vt = _mm256_set1_epi16(top);\n"
    "        int32_t i = 0;\n"
    "        while (n - i >= 16) {\n"
    "            int32_t end = n - i >= block ? i + block : i + ((n - i) & ~15);\n"
    "            __m256i p = _mm256_setzero_si256();\n"
    "            for (; i < end; i += 16) {\n"
    "                __m256i x = _mm256_loadu_si256((const __m256i *)(pa + i));\n"
    "                x = _mm256_min_epi16(_mm256_max_epi16(x, zero), vt);\n"
    "                p = _mm256_add_epi32(p, _mm256_madd_epi16(x, _mm256_loadu_si256((const __m256i *)(pw + i))));\n"
    "            }\n"
    "            __m128i q = _mm_add_epi32(_mm256_castsi256_si128(p), _mm256_extracti128_si256(p, 1));\n"
    "            q = _mm_add_epi32(q, _mm_shuffle_epi32(q, 0x4e));\n"
    "            q = _mm_add_epi32(q, _mm_shuffle_epi32(q, 0xb1));\n"
    "            s += _mm_cvtsi128_si32(q);\n"
    "        }\n"
    "        for (; i < n; i++) {\n"
    "            int32_t c = pa[i] < 0 ? 0 : (pa[i] > top ? top : pa[i]);\n"
    "            s += (int64_t)c * pw[i];\n"
    "        }\n"
    "        n = 0;  /* already done: the loop below does nothing */\n"
    "    }\n"
    "#endif\n"
)

# acumular_desde de i16 con cada s en -1, 0 o 1, de a 16 (lo que sobra, de a
# uno). `cabe` solo lee: la cuenta en 32 bits (dos mitades de 8) y si alguna
# no cabe en i16. `avx2` escribe dando la vuelta (ya se sabe que cabe, o es
# --fast). @NP@ es el nombre del tipo.
_FROM_I16_AVX2 = (
    "static inline __attribute__((always_inline)) __m256i scar_from_step_@NP@(__m256i r, const @TW@ *w, int16_t s) {\n"
    "    __m256i x = @LOAD16@;\n"
    "    return s == 1 ? _mm256_add_epi16(r, x) : s == -1 ? _mm256_sub_epi16(r, x) : r;\n"
    "}\n\n"
    "static inline __attribute__((always_inline)) __m256i scar_from_step32_@NP@(__m256i r, const @TW@ *w, int16_t s) {\n"
    "    __m256i x = @LOAD8@;\n"
    "    return s == 1 ? _mm256_add_epi32(r, x) : s == -1 ? _mm256_sub_epi32(r, x) : r;\n"
    "}\n\n"
    "static inline __attribute__((always_inline)) int scar_vec_accumulate_from_fits_@NP@(int32_t n, const int16_t *o,\n"
    "        const @TW@ *w1, int16_t s1, const @TW@ *w2, int16_t s2, const @TW@ *w3, int16_t s3) {\n"
    "    const __m256i lo = _mm256_set1_epi32(-32768), hi = _mm256_set1_epi32(32767);\n"
    "    __m256i bad = _mm256_setzero_si256();\n"
    "    int32_t i = 0;\n"
    "    for (; i + 8 <= n; i += 8) {\n"
    "        __m256i r = _mm256_cvtepi16_epi32(_mm_loadu_si128((const __m128i *)(o + i)));\n"
    "        r = scar_from_step32_@NP@(r, w1 + i, s1);\n"
    "        r = scar_from_step32_@NP@(r, w2 + i, s2);\n"
    "        r = scar_from_step32_@NP@(r, w3 + i, s3);\n"
    "        bad = _mm256_or_si256(bad, _mm256_or_si256(_mm256_cmpgt_epi32(r, hi), _mm256_cmpgt_epi32(lo, r)));\n"
    "    }\n"
    "    int m = !_mm256_testz_si256(bad, bad);\n"
    "    for (; i < n; i++) {\n"
    "        int32_t r = (int32_t)o[i] + s1 * w1[i] + s2 * w2[i] + s3 * w3[i];\n"
    "        m |= r < -32768 || r > 32767;\n"
    "    }\n"
    "    return !m;\n"
    "}\n\n"
    "static inline __attribute__((always_inline)) void scar_vec_accumulate_from_avx2_@NP@(int32_t n, int16_t *d,\n"
    "        const int16_t *o, const @TW@ *w1, int16_t s1, const @TW@ *w2, int16_t s2, const @TW@ *w3,\n"
    "        int16_t s3) {\n"
    "    int32_t i = 0;\n"
    "    for (; i + 16 <= n; i += 16) {\n"
    "        __m256i r = _mm256_loadu_si256((const __m256i *)(o + i));\n"
    "        r = scar_from_step_@NP@(r, w1 + i, s1);\n"
    "        r = scar_from_step_@NP@(r, w2 + i, s2);\n"
    "        r = scar_from_step_@NP@(r, w3 + i, s3);\n"
    "        _mm256_storeu_si256((__m256i *)(d + i), r);\n"
    "    }\n"
    "    for (; i < n; i++) {\n"
    "        d[i] = (int16_t)(uint16_t)((uint32_t)o[i] + (uint32_t)(s1 * w1[i]) + (uint32_t)(s2 * w2[i])\n"
    "            + (uint32_t)(s3 * w3[i]));\n"
    "    }\n"
    "}\n\n"
)

# cómo cargan las filas de acumular_desde: 16 como i16 (@LOAD16@) y 8 como
# i32 (@LOAD8@, para la pasada que revisa), de un Vec<i16> o de un Vec<i8>
_LOAD_FROM16 = {
    "i16": "_mm256_loadu_si256((const __m256i *)w)",
    "i8": "_mm256_cvtepi8_epi16(_mm_loadu_si128((const __m128i *)w))",
}
_LOAD_FROM8 = {
    "i16": "_mm256_cvtepi16_epi32(_mm_loadu_si128((const __m128i *)w))",
    "i8": "_mm256_cvtepi8_epi32(_mm_loadl_epi64((const __m128i *)w))",
}

class Templates:
    def _chan_c_new_send(self, c_name, suf, impl_name, send_cancel_line, inner_c,
                         node_name, inner_is_struct, node_value_stmt, send_wait_block):
        """scar_chan_new (cap = 0: sin límite) y scar_chan_send, que espera lugar
        si el canal está lleno."""
        return (
            # cap es un valor de runtime (cualquier i32); 0 = sin límite
            f"static {c_name} scar_chan_new_{suf}(int32_t cap) {{\n"
            f"    {c_name} c = malloc(sizeof({impl_name}));\n"
            f"    c->head = NULL;\n"
            f"    c->tail = NULL;\n"
            f"    c->closed = 0;\n"
            f"    c->cap = cap;\n"
            f"    c->count = 0;\n"
            f"    atomic_init(&c->spin, 10000);  // spin budget of recv(): 10 µs\n"
            f"    atomic_init(&c->spin_send, 4000);  // the one of send() to a full channel: 4 µs\n"
            f"    c->free_list = NULL;\n"
            f"    c->n_free = 0;\n"
            f"    atomic_init(&c->has_free, 0);\n"
            f"    atomic_init(&c->has_messages, 0);\n"
            f"    atomic_init(&c->full, 0);\n"
            f"    pthread_mutex_init(&c->mu, NULL);\n"
            f"    scar_cond_init(&c->not_empty, 0);\n"
            f"    scar_cond_init(&c->not_full, 0);\n"
            f"    atomic_init(&c->refcount, 1);\n"
            f"    return c;\n"
            f"}}\n"
            f"\n"
            # Canal acotado lleno (cap > 0 y count >= cap): esperar en not_full hasta
            # que haya lugar o el canal se cierre. Cerrado es una condición más para
            # despertar: el valor se encola igual (como un send() a un canal cerrado
            # con lugar), en vez de descartarlo o esperar para siempre. Cada vuelta
            # revisa la cancelación (send_cancel_line, que suelta el nodo). signal() y
            # no broadcast(): cada mensaje encolado libera lugar para un solo send().
            "#ifndef SCAR_DEADLOCK_MSG\n"
            "#define SCAR_DEADLOCK_MSG SCAR_TR(\"deadlock: all the tasks are waiting on a channel or a join() \" \\\n"
            "    \"and none can go on (a send() to a full channel or a recv() from an empty one that nobody \" \\\n"
            "    \"will fill; is a ch.close() or a task that reads missing?)\", \\\n"
            "    \"deadlock: todas las tareas están esperando un canal o un join() \" \\\n"
            "    \"y ninguna puede seguir (un send() a un canal lleno o un recv() de uno vacío que nadie \" \\\n"
            "    \"va a llenar; ¿falta un ch.close() o una tarea que lea?)\")\n"
            "#endif\n"
            f"static void scar_chan_send_{suf}({c_name} c, {inner_c} value) {{\n"
            "    /*SCAR_STRC*/\n"
            + (f"    {node_name} *node = scar_blk_heap(sizeof({node_name}));\n"
               if inner_is_struct else
               # Canal de valores: el valor se arma en un nodo local y el nodo de
               # verdad se toma recién bajo el candado, de la lista de libres si
               # hay uno (el que dejó un recv anterior) o con malloc si no. Un
               # malloc y un free por mensaje costaban ~40 % del rendimiento de un
               # flujo (bench/channels/prototypes/send.c).
               f"    {node_name} __scar_local;\n"
               f"    {node_name} *node = &__scar_local;\n"
               # sin nodos guardados (lo normal en una ida y vuelta): malloc acá,
               # fuera del candado, como siempre; con nodos guardados, se toma
               # uno bajo el candado
               f"    {node_name} *__scar_node = atomic_load_explicit(&c->has_free, memory_order_relaxed)\n"
               f"        ? NULL : malloc(sizeof({node_name}));\n")
            + ""
            f"{node_value_stmt}"
            f"    node->next = NULL;\n"
            + ("    ScarWait __scar_wait = {~0UL, 0};\n    int __scar_spin = 0;\n" if self.has_tasks else "")
            + f"    for (;;) {{\n"
            f"{send_cancel_line}"
            f"        pthread_mutex_lock(&c->mu);\n"
            f"        if (c->cap > 0 && c->count >= c->cap && !c->closed) {{\n"
            f"{send_wait_block}"
            f"            pthread_mutex_unlock(&c->mu);\n"
            f"            continue;\n"
            f"        }}\n"
            + ("" if inner_is_struct else
               f"        if (!__scar_node) {{\n"
               f"            if (c->free_list) {{\n"
               f"                __scar_node = c->free_list;\n"
               f"                c->free_list = __scar_node->next;\n"
               f"                if (--c->n_free == 0)\n"
               f"                    atomic_store_explicit(&c->has_free, 0, memory_order_relaxed);\n"
               f"            }} else {{\n"
               # sin nodos libres: malloc fuera del candado, y otra vuelta (mientras
               # tanto el canal puede haberse llenado)
               f"                pthread_mutex_unlock(&c->mu);\n"
               f"                __scar_node = malloc(sizeof({node_name}));\n"
               f"                continue;\n"
               f"            }}\n"
               f"        }}\n"
               f"        *__scar_node = __scar_local;\n"
               f"        node = __scar_node;\n")
            + f"        if (c->tail) {{ c->tail->next = node; }} else {{ c->head = node; }}\n"
            f"        c->tail = node;\n"
            f"        c->count++;\n"
            # los avisos para el que gira, solo cuando cambian
            f"        if (c->head == node) atomic_store_explicit(&c->has_messages, 1, memory_order_relaxed);\n"
            f"        if (c->cap > 0 && c->count == c->cap) atomic_store_explicit(&c->full, 1, memory_order_relaxed);\n"
            + ("        scar_mark_progress();  // passing a message is progress\n" if self.has_tasks else "")
            + f""
            f"        pthread_mutex_unlock(&c->mu);\n"
            f"        scar_cond_signal(&c->not_empty);\n"
            f"        return;\n"
            f"    }}\n"
            f"}}\n"
            f"\n"
            # Cerrar despierta a todos, en las dos direcciones: con esperas sin
            # timeout, un recv()/send() bloqueado se quedaría dormido para siempre.
        )

    def _chan_c_close_recv(self, suf, c_name, recv_wait_block, opt_c_name, cancel_line,
                           node_name, inner_is_struct, inner_c):
        """scar_chan_close y scar_chan_recv, que espera un mensaje o el cierre."""
        return (
            f"static void scar_chan_close_{suf}({c_name} c) {{\n"
            f"    pthread_mutex_lock(&c->mu);\n"
            f"    c->closed = 1;\n"
            # que el que gira pruebe el candado y vea `closed`
            f"    atomic_store_explicit(&c->has_messages, 1, memory_order_relaxed);\n"
            f"    atomic_store_explicit(&c->full, 0, memory_order_relaxed);\n"
            f"    pthread_mutex_unlock(&c->mu);\n"
            f"    scar_cond_broadcast(&c->not_empty);\n"
            f"    scar_cond_broadcast(&c->not_full);\n"
            f"}}\n"
            f"\n"
            f"// Waits with pthread_cond_wait() without a timeout (see recv_wait_block\n"
            f"// further above): it really sleeps, without periodic wakeups. That is\n"
            f"// why the cancellation cannot depend on polling:\n"
            f"// scar_cancel_notify() (TaskContext) wakes this recv() on\n"
            f"// purpose as soon as it is cancelled while asleep.\n"
            f"// It only returns None when the queue is empty AND closed, read\n"
            f"// atomically under the same lock as .send().\n"
            f"//\n"
            f"// It waits on `not_empty` (not on a `cond` shared with send()) and,\n"
            f"// when dequeuing, uses pthread_cond_signal() on `not_full` -- not\n"
            f"// broadcast() -- because freeing one slot in the queue enables at\n"
            f"// most a single blocked send(); with broadcast() the N workers\n"
            f"// of a pool sharing the channel would ALL wake up on each\n"
            f"// message even though only one would consume it.\n"
            f"static {opt_c_name} scar_chan_recv_{suf}({c_name} c) {{\n"
            + ("    ScarWait __scar_wait = {~0UL, 0};\n    int __scar_spin = 0;\n" if self.has_tasks else "")
            + f"    for (;;) {{\n"
            f"{cancel_line}"
            f"        pthread_mutex_lock(&c->mu);\n"
            f"        if (c->head) {{\n"
            f"            {node_name} *node = c->head;\n"
            f"            c->head = node->next;\n"
            f"            if (!c->head) c->tail = NULL;\n"
            f"            c->count--;\n"
            f"            if (!c->head && !c->closed) atomic_store_explicit(&c->has_messages, 0, memory_order_relaxed);\n"
            f"            if (c->cap > 0 && c->count == c->cap - 1) atomic_store_explicit(&c->full, 0, memory_order_relaxed);\n"
            + ("            scar_mark_progress();\n" if self.has_tasks else "")
            + ("" if inner_is_struct else
               # Canal de valores: el valor sale del nodo y el nodo vacío queda
               # para el próximo send() (hasta 256; los demás se liberan). Un
               # canal de structs no reusa: ahí el nodo ES el struct que recibe
               # el receptor, y pasa a ser suyo.
               f"            {inner_c} v = node->value;\n"
               # solo con cola: en una ida y vuelta la cola queda vacía, el nodo
               # se libera y el próximo send() pide uno con malloc, que le da
               # al hilo un nodo que acaba de tocar él (en su caché). Reusar ahí
               # traía el nodo del otro núcleo en cada mensaje (medido: la ida
               # y vuelta pasó de 0.30 a 0.40 us en 12 núcleos).
               f"            if (c->head != NULL && c->n_free < 256) {{\n"
               f"                node->next = c->free_list;\n"
               f"                c->free_list = node;\n"
               f"                if (c->n_free++ == 0)\n"
               f"                    atomic_store_explicit(&c->has_free, 1, memory_order_relaxed);\n"
               f"                node = NULL;\n"
               f"            }}\n")
            + f"            pthread_mutex_unlock(&c->mu);\n"
            f"            scar_cond_signal(&c->not_full);\n"
            + (
                # Struct: no se libera el nodo acá. node->value es su primer miembro, así
                # que el nodo es el struct, y se libera entero cuando el receptor llame a
                # {Struct}_free (misma dirección).
                f"            return {opt_c_name}_Some(({suf}*)node);\n"
                if inner_is_struct else
                f"            free(node);  // NULL if it was kept for reuse\n"
                f"            return {opt_c_name}_Some(v);\n"
            )
            + f"        }}\n"
            f"        if (c->closed) {{\n"
            f"            pthread_mutex_unlock(&c->mu);\n"
            f"            return {opt_c_name}_None();\n"
            f"        }}\n"
            f"{recv_wait_block}"
            f"        pthread_mutex_unlock(&c->mu);\n"
            f"    }}\n"
            f"}}\n"
            f"\n"
            # try_recv() no espera: Some si hay un valor encolado ahora, None si no.
            # El valor se saca igual que en recv().
        )

    def _chan_c_try_recv(self, opt_c_name, c_name, suf, node_name, inner_is_struct,
                         inner_c):
        """scar_chan_try_recv: un mensaje si hay, sin esperar."""
        return (
            f"static {opt_c_name} scar_chan_try_recv_{suf}({c_name} c) {{\n"
            f"    pthread_mutex_lock(&c->mu);\n"
            f"    if (c->head) {{\n"
            f"        {node_name} *node = c->head;\n"
            f"        c->head = node->next;\n"
            f"        if (!c->head) c->tail = NULL;\n"
            f"        c->count--;\n"
            f"        if (!c->head && !c->closed) atomic_store_explicit(&c->has_messages, 0, memory_order_relaxed);\n"
            f"        if (c->cap > 0 && c->count == c->cap - 1) atomic_store_explicit(&c->full, 0, memory_order_relaxed);\n"
            + ("        scar_mark_progress();\n" if self.has_tasks else "")
            + ("" if inner_is_struct else
               # como en recv: el nodo vacío queda para reusar
               f"        {inner_c} v = node->value;\n"
               # solo con cola: en una ida y vuelta la cola queda vacía, el nodo
               # se libera y el próximo send() pide uno con malloc, que le da
               # al hilo un nodo que acaba de tocar él (en su caché). Reusar ahí
               # traía el nodo del otro núcleo en cada mensaje (medido: la ida
               # y vuelta pasó de 0.30 a 0.40 us en 12 núcleos).
               f"        if (c->head != NULL && c->n_free < 256) {{\n"
               f"            node->next = c->free_list;\n"
               f"            c->free_list = node;\n"
               f"            if (c->n_free++ == 0)\n"
               f"                atomic_store_explicit(&c->has_free, 1, memory_order_relaxed);\n"
               f"            node = NULL;\n"
               f"        }}\n")
            + f"        pthread_mutex_unlock(&c->mu);\n"
            f"        scar_cond_signal(&c->not_full);\n"
            + (
                f"        return {opt_c_name}_Some(({suf}*)node);\n"
                if inner_is_struct else
                f"        free(node);  // NULL if it was kept for reuse\n"
                f"        return {opt_c_name}_Some(v);\n"
            )
            + f"    }}\n"
            f"    pthread_mutex_unlock(&c->mu);\n"
            f"    return {opt_c_name}_None();\n"
            f"}}\n"
            f"\n"
            # Libera la cola y cada nodo pendiente con su valor. Solo la llama
            # scar_chan_decref cuando el contador llega a 0. Sin guardia de tareas: el
            # valor de un nodo nunca está en una arena (send() lo sacó de ahí).
        )

    def _chan_c_refs(self, suf, c_name):
        """scar_chan_incref y scar_chan_decref (el canal se libera con la última
        referencia)."""
        return (
            f"static {c_name} scar_chan_incref_{suf}({c_name} c) {{\n"
            f"    if (c) atomic_fetch_add(&c->refcount, 1);\n"
            f"    return c;\n"
            f"}}\n"
            f"\n"
            # Cada dueña (la variable del `let` y cada parámetro Chan<T> de una task)
            # resta uno al cerrar su scope. fetch_sub devuelve el valor de antes: la
            # llamada que lo bajó de 1 a 0 es la que libera. Un canal vacío (NULL: lo
            # que queda en la casilla de un dato que se movió, `{0}`) no se suelta,
            # como free(NULL): el vacío de todo tipo se puede liberar.
            f"static void scar_chan_decref_{suf}({c_name} c) {{\n"
            f"    if (c == NULL) return;\n"
            f"    if (atomic_fetch_sub(&c->refcount, 1) == 1) {{\n"
            f"        scar_chan_free_{suf}(c);\n"
            f"    }}\n"
            f"}}"
        )

    def _vec_c_new_grow(self, c_name, name_part, inner_c):
        """scar_vec_new y scar_vec_grow (que duplica la capacidad, fuera de línea)."""
        return (
            f"static {c_name} scar_vec_new_{name_part}(int32_t cap) {{\n"
            f"    {c_name} v;\n"
            # el buffer sale del reciclador (scar_vbuf_get, pool_allocator.c) y
            # la capacidad es todo lo que entra en el bloque, al menos cap
            f"    if (cap > 0) {{\n"
            f"        size_t usable;\n"
            f"        v.data = scar_vbuf_get(sizeof({inner_c}) * (size_t)cap, &usable);\n"
            f"        v.cap = (int32_t)(usable / sizeof({inner_c}));\n"
            f"    }} else {{\n"
            f"        v.data = NULL;\n"
            f"        v.cap = 0;\n"
            f"    }}\n"
            f"    v.len = 0;\n"
            f"    return v;\n"
            f"}}\n"
            f"\n"
            # push es inline y el realloc va aparte, en scar_vec_grow_<T> (noinline):
            # con el realloc adentro gcc nunca inlineaba push (visto en objdump). grow
            # corre O(log n) veces por Vec, al doblar la capacidad.
            f"static __attribute__((noinline)) void scar_vec_grow_{name_part}({c_name}* v) {{\n"
            f"    int32_t cap = v->cap ? v->cap * 2 : 4;\n"
            f"    size_t usable;\n"
            f"    v->data = scar_vbuf_grow(v->data, sizeof({inner_c}) * (size_t)v->len,\n"
            f"                                 sizeof({inner_c}) * (size_t)cap, &usable);\n"
            f"    v->cap = (int32_t)(usable / sizeof({inner_c}));\n"
            f"}}\n"
            f"\n"
        )

    def _vec_c_push(self, name_part, c_name, inner_c, inner, inner_is_struct,
                    inner_is_chan, inner_vec_part, inner_is_vec, opt_with_owner,
                    inner_is_map):
        """scar_vec_push: mueve el valor al Vec (y lo da de baja de las vivas si
        es un struct o un contenedor)."""
        return (
            f"static inline void scar_vec_push_{name_part}({c_name}* v, {inner_c} value) {{\n"
            f"    if (__builtin_expect(v->len == v->cap, 0)) {{\n"
            f"        scar_vec_grow_{name_part}(v);\n"
            f"    }}\n"
            f"    v->data[v->len++] = value;\n"
            f"}}\n"
            f"\n"
            # set(i, x): el índice tiene que existir (panic si no) y no cambia len.
            # Antes de pisar el slot se libera lo que había: un struct embebido, con
            # {T}_free_fields (sin tasks) o {T}_free_heap_fields (con tasks: lo de la
            # arena lo libera la arena); un str, con scar_free; un Chan, con decref.
            + (
                f"static inline void scar_vec_set_{name_part}({c_name}* v, int32_t index, {inner_c} value) {{\n"
                # con --fast, como v[i] al leer: sin chequeo si no hay que liberar
                # lo que había (un número, un bool), que es el caso de los bucles calientes
                + self._vec_index_check(fast=not (inner_is_struct or inner.name == "str" or inner_is_chan
                                                       or inner_is_vec or opt_with_owner or inner_is_map))
                + (
                    f"    {inner.name}_{'free_heap_fields' if self.has_tasks else 'free_fields'}(&v->data[index]);\n"
                    if inner_is_struct else
                    f"    scar_free((char*)v->data[index]);\n"
                    if inner.name == "str" else
                    f"    scar_chan_decref_"
                    f"{self._mangled_name(inner.args[0] if inner.args else T_I32)}(v->data[index]);\n"
                    if inner_is_chan else
                    f"    scar_vec_free_{inner_vec_part}(v->data[index]);\n"
                    if inner_is_vec else
                    "".join(l + "\n" for l in self._free_owner_lines(inner, "v->data[index]", "    "))
                    if opt_with_owner or inner_is_map else ""
                )
                + f"    v->data[index] = value;\n"
                f"}}\n"
                f"\n"
            )
            # replace(i, x): como set, pero el valor viejo no se libera: se devuelve
            # y es de quien llama. Un struct embebido se traslada a un bloque propio,
            # como en pop, sin copiar sus campos.
            + (
                f"static inline {self._compound_c_type(inner.name) if inner_is_struct else inner_c} "
                f"scar_vec_replace_{name_part}({c_name}* v, int32_t index, {inner_c} value) {{\n"
                + self._vec_index_check()
                + (
                    "".join(l + "\n" for l in self._slot_take_lines(
                        inner.name, "__scar_old", "v->data[index]", "    "))
                    if inner_is_struct else
                    f"    {inner_c} __scar_old = v->data[index];\n"
                )
                + f"    v->data[index] = value;\n"
                f"    return __scar_old;\n"
                f"}}\n"
                f"\n"
            )
        )

    def _vec_c_chunk(self, name_part, c_name):
        """v[a..b]: la vista del pedazo, que se lee y se escribe como
        un Vec cualquiera (suma y punto dan lo de un Vec con esos elementos).
        cap = 0: no es dueña de nada, nadie la libera."""
        pnc = panic_c(self.has_tasks)
        return (
            f"static inline __attribute__((unused)) {c_name} scar_vec_chunk_{name_part}({c_name} v, int32_t a, int32_t b) {{\n"
            f"    if (__builtin_expect(a < 0 || a > b || b > v.len, 0)) {{\n"
            f'        {pnc}(SCAR_TR("slice out of range: [%d..%d] (length %d)", "pedazo fuera de rango: [%d..%d] (longitud %d)"), a, b, v.len);\n'
            f"    }}\n"
            f"    {c_name} r = v;\n"
            f"    r.data = v.data + a;\n"
            f"    r.len = b - a;\n"
            f"    r.cap = 0;\n"
            f"    return r;\n"
            f"}}\n\n"
        )

    def _vec_c_fill(self, name_part, c_name, inner):
        """v.fill(x): cada elemento queda en x. Un bucle
        sin chequeos por elemento, que el compilador hace con SIMD o memset. Sale
        solo si el programa lo usa."""
        t = self.c_type(inner)
        return (
            f"static __attribute__((unused)) void scar_vec_fill_{name_part}({c_name} v, {t} x) {{\n"
            f"    for (int32_t i = 0; i < v.len; i++) v.data[i] = x;\n"
            f"}}\n\n"
        )

    # el ancho en que cabe exacto a + k * b de cada tipo entero chico, para el
    # camino rápido de acumular (los dos pasos se hacen con SIMD)
    _ACCUMULATE_FAST = {"i16": ("int32_t", "uint32_t"), "u8": ("int32_t", "uint32_t"), "i8": ("int32_t", "uint32_t"),
                        "i32": ("int64_t", "uint32_t")}

    def _vec_c_accumulate_int(self, name_part, c_name, inner, other=None, c_other=None):
        """a.accumulate(b, k) con enteros: a[i] = a[i] + k * b[i], la cuenta exacta
        (en 64 bits para i32, en 128 para i64), y panic en el primer elemento que
        no cabe en el tipo. En orden, como el intérprete (si a y b se pisan, da
        lo mismo). Sale solo si el programa lo usa.

        Con i16, u8 e i32, si a y b no se pisan (lo normal: el acumulador de una
        red y una columna de pesos), va en una sola pasada sin saltos por
        elemento, que sale con SIMD (AVX2 con -march=native): escribe el
        resultado dando la vuelta y junta si alguno no cabía. Con k = 1 y k = -1
        (sumar o restar una columna) ni siquiera ensancha: el desborde se ve en
        los signos. Si alguno no cabía, deshace la pasada (dar la vuelta se
        deshace exacto) y va el bucle en orden de siempre, que da el mismo panic
        (la misma posición, los anteriores ya escritos) que el intérprete. Con
        --fast (SCAR_FAST) no deshace: un desborde da la vuelta."""
        # b puede ser de un entero más angosto que pasa solo al de a (pesos de
        # i8 en un acumulador de i16): cada b[i] se ensancha al leerlo
        other = other if other is not None else inner
        c_other = c_other if c_other is not None else c_name
        tb = self.c_type(other)
        if other.name != inner.name:
            name_part = f"{name_part}_of_{other.name}"
        t = self.c_type(inner)
        pnc = panic_c(self.has_tasks)
        lo, hi = C_LIMITS[inner.name]
        fast = ""
        if inner.name in self._ACCUMULATE_FAST:
            w, u = self._ACCUMULATE_FAST[inner.name]
            # en sin signo: da la vuelta sin UB
            iteration = f"({t})({u})(({u})a[i] {{op}} ({u}){{kb}})"
            signs = ""
            if inner.name in ("i16", "i32", "i8"):
                m = t  # el signo de cada carril, del ancho del elemento
                signs = (
                    # a + b no cabe si a y b tienen el mismo signo y r otro; a - b,
                    # si a y b tienen signos distintos y r no tiene el de a
                    f"    if (k == 1) {{\n"
                    f"        {m} m = 0;\n"
                    f"        for (int32_t i = 0; i < n; i++) {{\n"
                    f"            {t} r = {iteration.format(op='+', kb='b[i]')};\n"
                    f"            m |= (a[i] ^ r) & (b[i] ^ r);\n"
                    f"            a[i] = r;\n"
                    f"        }}\n"
                    f"        return m < 0;\n"
                    f"    }}\n"
                    f"    if (k == -1) {{\n"
                    f"        {m} m = 0;\n"
                    f"        for (int32_t i = 0; i < n; i++) {{\n"
                    f"            {t} r = {iteration.format(op='-', kb='b[i]')};\n"
                    f"            m |= (a[i] ^ b[i]) & (a[i] ^ r);\n"
                    f"            a[i] = r;\n"
                    f"        }}\n"
                    f"        return m < 0;\n"
                    f"    }}\n"
                )
            fast = (
                (_INCLUDE_AVX2 if inner.name == "i16" else "") +
                f"static inline __attribute__((always_inline)) int scar_vec_accumulate_no_{name_part}({t} *restrict a, "
                f"const {tb} *restrict b, "
                f"int32_t n, {t} k) {{\n"
                + (_ACCUMULATE_I16_AVX2.replace("@LOAD_B@", _LOAD_I16[other.name])
                   if inner.name == "i16" and other.name in _LOAD_I16 else "")
                + signs +
                f"    int bad = 0;\n"
                f"    for (int32_t i = 0; i < n; i++) {{\n"
                f"        {w} r = ({w})a[i] + ({w})k * ({w})b[i];\n"
                f"        bad |= (r < ({w}){lo}) | (r > ({w}){hi});\n"
                f"        a[i] = {iteration.format(op='+', kb='k * (' + u + ')b[i]')};\n"
                f"    }}\n"
                f"    return bad;\n"
                f"}}\n\n"
                f"static inline void scar_vec_accumulate_undo_{name_part}({t} *restrict a, const {tb} *restrict b, "
                f"int32_t n, {t} k) {{\n"
                f"    for (int32_t i = 0; i < n; i++) a[i] = {iteration.format(op='-', kb='k * (' + u + ')b[i]')};\n"
                f"}}\n\n"
            )
        width = C_EXACT_WIDTH.get(inner.name)
        if width is not None:
            exact, bad = f"        {width} r = ({width})a.data[i] + ({width})k * b.data[i];\n", \
                f"r < ({width}){lo} || r > ({width}){hi}"
        elif inner.name == "u64":
            exact, bad = "        uint64_t r;\n", "scar_u64_add_mul(a.data[i], k, b.data[i], &r)"
        else:
            exact, bad = ("        scar_i128 x = scar_i128_i64(a.data[i]);\n"
                          "        scar_i128_add_mul(&x, k, b.data[i]);\n"
                          "        int64_t r = (int64_t)scar_i128_low(x);\n"), "!scar_i128_fits_i64(x)"
        slow = (
            f"    for (int32_t i = 0; i < a.len; i++) {{\n"
            + exact +
            f"        if (__builtin_expect({bad}, 0)) {{\n"
            f'            {pnc}(SCAR_TR("accumulate: the result does not fit in {inner.name} (position %d)", "accumulate: el resultado no cabe en {inner.name} (posición %d)"), i);\n'
            f"        }}\n"
            f"        a.data[i] = ({t})r;\n"
            f"    }}\n"
        )
        long = (
            f"    if (__builtin_expect(a.len != b.len, 0)) {{\n"
            f'        {pnc}(SCAR_TR("accumulate: the Vecs have different lengths (%d and %d)", "accumulate: los Vec tienen largos distintos (%d y %d)"), a.len, b.len);\n'
            f"    }}\n"
        )
        if not fast:
            return (
                f"static __attribute__((unused)) void scar_vec_accumulate_{name_part}({c_name} a, {c_other} b, {t} k) {{\n"
                + long + slow +
                f"}}\n\n"
            )
        # El camino de siempre va entero en el que llama (always_inline: con
        # el k escrito en la llamada, el compilador deja solo el bucle de ese
        # k, y con --fast borra la cuenta del desborde); lo raro (que se
        # pisen, o que algo no quepa) va aparte, en una función fría, para que
        # no lo agrande (medido con un acumulador de 32: sin esto la llamada no
        # se metía en el que llama y costaba más que el bucle).
        return fast + (
            f"static __attribute__((noinline, cold)) void scar_vec_accumulate_slow_{name_part}({c_name} a, "
            f"{c_other} b, {t} k, int undo) {{\n"
            f"    if (undo) scar_vec_accumulate_undo_{name_part}(a.data, b.data, a.len, k);\n"
            + slow +
            f"}}\n\n"
            f"static inline __attribute__((always_inline, unused)) void scar_vec_accumulate_{name_part}({c_name} a, "
            f"{c_other} b, {t} k) {{\n"
            + long +
            f"    uintptr_t xa = (uintptr_t)a.data, xb = (uintptr_t)b.data;\n"
            f"    uintptr_t na = (uintptr_t)a.len * sizeof({t}), nb = (uintptr_t)b.len * sizeof({tb});\n"
            f"    if (__builtin_expect(xa + na <= xb || xb + nb <= xa, 1)) {{\n"
            f"        int bad = scar_vec_accumulate_no_{name_part}(a.data, b.data, a.len, k);\n"
            f"#ifdef SCAR_NO_INT_CHECK\n"
            f"        (void)bad;\n"
            f"        return;\n"
            f"#else\n"
            f"        if (__builtin_expect(!bad, 1)) return;\n"
            f"        scar_vec_accumulate_slow_{name_part}(a, b, k, 1);\n"
            f"        return;\n"
            f"#endif\n"
            f"    }}\n"
            f"    scar_vec_accumulate_slow_{name_part}(a, b, k, 0);\n"
            f"}}\n\n"
        )

    def _vec_c_copy(self, name_part, c_name, inner):
        """a.copy_from(b): a[i] = b[i] con memmove (si son dos pedazos del mismo Vec
        que se pisan, da lo mismo que el intérprete, que copia b aparte primero).
        Panic si los largos no son iguales. Sale solo si el programa lo usa."""
        t = self.c_type(inner)
        pnc = panic_c(self.has_tasks)
        return (
            f"static __attribute__((unused)) void scar_vec_copy_from_{name_part}({c_name} a, {c_name} b) {{\n"
            f"    if (a.len != b.len) {{\n"
            f'        {pnc}(SCAR_TR("copy_from: the Vecs have different lengths (%d and %d)", "copy_from: los Vec tienen largos distintos (%d y %d)"), a.len, b.len);\n'
            f"    }}\n"
            f"    if (a.len > 0) memmove(a.data, b.data, (size_t)a.len * sizeof({t}));\n"
            f"}}\n\n"
        )

    def _vec_c_crelu_sum(self, name_part, inner):
        """La suma exacta de clamp(a[i], 0, tope) * w[i], sin chequeos (la usan
        punto_crelu y punto_crelu2). Con i16 cada término cabe en tope * 32768,
        así que va por bloques de los términos que caben juntos en un int32 (con
        tope 255, de a 257; con AVX2, de un múltiplo de 16) y cada bloque se suma
        a un int64. Con i32, cada término en int64 y la suma en 128 bits. Con una
        guarda, para salir una sola vez aunque la usen los dos."""
        t = self.c_type(inner)
        guard = f"SCAR_CRELU_SUM_{name_part.upper()}"
        if inner.name == "i16":
            rt = "int64_t"
            body = (
                f"    int32_t block = top == 0 ? (n > 0 ? n : 1) : (int32_t)(INT32_MAX / ((int64_t)top * 32768));\n"
                f"    int64_t s = 0;\n"
                + _CRELU_I16_AVX2 +
                f"    for (int32_t i = 0; i < n;) {{\n"
                f"        int32_t end = n - i > block ? i + block : n;\n"
                f"        int32_t p = 0;\n"
                f"        for (int32_t j = i; j < end; j++) {{\n"
                f"            int32_t c = pa[j] < 0 ? 0 : (pa[j] > top ? top : pa[j]);\n"
                f"            p += c * (int32_t)pw[j];\n"
                f"        }}\n"
                f"        s += p;\n"
                f"        i = end;\n"
                f"    }}\n"
                f"    return s;\n"
            )
        else:
            rt = "scar_i128"
            body = (
                f"    scar_i128 s = scar_i128_i64(0);\n"
                f"    for (int32_t i = 0; i < n; i++) {{\n"
                f"        int64_t c = pa[i] < 0 ? 0 : (pa[i] > top ? top : pa[i]);\n"
                f"        s = scar_i128_add(s, scar_i128_i64(c * (int64_t)pw[i]));\n"
                f"    }}\n"
                f"    return s;\n"
            )
        return (
            f"#ifndef {guard}\n#define {guard}\n"
            + (_INCLUDE_AVX2 if inner.name == "i16" else "") +
            f"static inline {rt} scar_vec_crelu_sum_{name_part}(const {t} *restrict pa, const {t} *restrict pw, "
            f"int32_t n, {t} top) {{\n"
            + body +
            f"}}\n#endif\n\n"
        )

    def _vec_c_dot_crelu(self, name_part, c_name, inner):
        """a.dot_crelu(w, tope): la suma exacta de clamp(a[i], 0, tope) * w[i]
        (la salida de una red NNUE). Vec<i16> da i32 y Vec<i32> da i64 (la cuenta,
        en _vec_c_crelu_suma). Panic si tope < 0, si los largos no son iguales o
        si el resultado no cabe; los mismos mensajes que el intérprete. Sale solo
        si el programa lo usa."""
        t = self.c_type(inner)
        pnc = panic_c(self.has_tasks)
        res = CRELU_RESULT[inner.name]
        rt = self.c_type(TypeAnn(res))
        lo, hi = C_LIMITS[res]
        if inner.name == "i16":
            width, bad, low = "int64_t", f"s < (int64_t){lo} || s > (int64_t){hi}", "s"
        else:       # i32 da i64: la suma, en 128 bits
            width, bad, low = "scar_i128", "!scar_i128_fits_i64(s)", "scar_i128_low(s)"
        return (
            self._vec_c_crelu_sum(name_part, inner) +
            f"static inline __attribute__((unused)) {rt} scar_vec_dot_crelu_{name_part}({c_name} a, {c_name} w, "
            f"{t} top) {{\n"
            f"    if (top < 0) {{\n"
            f'        {pnc}(SCAR_TR("dot_crelu: the cap cannot be negative (%d)", "dot_crelu: el top no puede ser negativo (%d)"), (int)top);\n'
            f"    }}\n"
            f"    if (a.len != w.len) {{\n"
            f'        {pnc}(SCAR_TR("dot_crelu: the Vecs have different lengths (%d and %d)", "dot_crelu: los Vec tienen largos distintos (%d y %d)"), a.len, w.len);\n'
            f"    }}\n"
            f"    {width} s = scar_vec_crelu_sum_{name_part}(a.data, w.data, a.len, top);\n"
            f"    if ({bad}) {{\n"
            f'        {pnc}(SCAR_TR("dot_crelu: the result does not fit in {res}", "dot_crelu: el resultado no cabe en {res}"));\n'
            f"    }}\n"
            f"    return ({rt}){low};\n"
            f"}}\n\n"
        )

    def _vec_c_dot_crelu2(self, name_part, c_name, inner):
        """a.dot_crelu2(wa, b, wb, tope): a.dot_crelu(wa, tope) +
        b.dot_crelu(wb, tope) de una vez (la salida de una red NNUE con los dos
        bandos); exacta, y solo la suma tiene que caber. Mismos mensajes que el
        intérprete."""
        t = self.c_type(inner)
        pnc = panic_c(self.has_tasks)
        res = CRELU_RESULT[inner.name]
        rt = self.c_type(TypeAnn(res))
        lo, hi = C_LIMITS[res]
        if inner.name == "i16":
            width, bad, low = "int64_t", f"s < (int64_t){lo} || s > (int64_t){hi}", "s"
        else:       # i32 da i64: la suma, en 128 bits
            width, bad, low = "scar_i128", "!scar_i128_fits_i64(s)", "scar_i128_low(s)"
        return (
            self._vec_c_crelu_sum(name_part, inner) +
            f"static inline __attribute__((unused)) {rt} scar_vec_dot_crelu2_{name_part}({c_name} a, "
            f"{c_name} wa, {c_name} b, {c_name} wb, {t} top) {{\n"
            f"    if (top < 0) {{\n"
            f'        {pnc}(SCAR_TR("dot_crelu2: the cap cannot be negative (%d)", "dot_crelu2: el top no puede ser negativo (%d)"), (int)top);\n'
            f"    }}\n"
            f"    if (a.len != wa.len) {{\n"
            f'        {pnc}(SCAR_TR("dot_crelu2: the Vecs have different lengths (%d and %d)", "dot_crelu2: los Vec tienen largos distintos (%d y %d)"), a.len, wa.len);\n'
            f"    }}\n"
            f"    if (b.len != wb.len) {{\n"
            f'        {pnc}(SCAR_TR("dot_crelu2: the Vecs have different lengths (%d and %d)", "dot_crelu2: los Vec tienen largos distintos (%d y %d)"), b.len, wb.len);\n'
            f"    }}\n"
            + (f"    int64_t s = scar_vec_crelu_sum_{name_part}(a.data, wa.data, a.len, top)\n"
               f"        + scar_vec_crelu_sum_{name_part}(b.data, wb.data, b.len, top);\n" if inner.name == "i16" else
               f"    scar_i128 s = scar_i128_add(scar_vec_crelu_sum_{name_part}(a.data, wa.data, a.len, top),\n"
               f"        scar_vec_crelu_sum_{name_part}(b.data, wb.data, b.len, top));\n") +
            f"    if ({bad}) {{\n"
            f'        {pnc}(SCAR_TR("dot_crelu2: the result does not fit in {res}", "dot_crelu2: el resultado no cabe en {res}"));\n'
            f"    }}\n"
            f"    return ({rt}){low};\n"
            f"}}\n\n"
        )

    def _vec_c_prefetch(self, name_part, c_name, inner):
        """v.prefetch() (o de un pedazo): le pide al procesador que vaya
        trayendo a la caché cada línea de 64 bytes del Vec; no lee ni cambia
        nada (en el intérprete no hace nada)."""
        t = self.c_type(inner)
        return (
            f"static inline __attribute__((unused)) void scar_vec_prefetch_{name_part}({c_name} v) {{\n"
            f"    const char *p = (const char *)v.data;\n"
            f"    size_t nb = (size_t)v.len * sizeof({t});\n"
            f"    for (size_t k = 0; k < nb; k += 64) __builtin_prefetch(p + k, 0, 3);\n"
            f"}}\n\n"
        )

    def _vec_c_accumulate_from(self, name_part, c_name, inner, row=None, c_row=None):
        """d.accumulate_from(o, w1, s1, w2, s2, w3, s3): d[i] = o[i] + s1 * w1[i] +
        s2 * w2[i] + s3 * w3[i] (copiar y tres acumular de una pasada: la jugada de
        una red NNUE, que saca una pieza y pone otra, o dos y una). La cuenta es
        exacta y solo el resultado tiene que caber: si no, panic en el primer
        elemento que no cabe, con los anteriores escritos, como el intérprete.

        El bucle de C va en orden y lee cada o[i] y w[i] justo antes de escribir
        d[i], así que da lo mismo que el intérprete aunque d se pise con otro.
        Con AVX2, i16 y cada s en -1, 0 o 1, si d no se pisa con ningún w (y o es
        d mismo, o tampoco se pisa), va de a 16: sin --fast, primero una pasada
        que solo lee y revisa que todo quepa (en 32 bits), y si cabe la que
        escribe; si no cabe, el bucle en orden da el panic. Con --fast, solo la
        que escribe (un desborde da la vuelta)."""
        # las filas pueden ser de un entero más angosto (pesos de i8): cada w[i]
        # se ensancha al leerlo
        row = row if row is not None else inner
        c_row = c_row if c_row is not None else c_name
        tw = self.c_type(row)
        if row.name != inner.name:
            name_part = f"{name_part}_of_{row.name}"
        t = self.c_type(inner)
        pnc = panic_c(self.has_tasks)
        lo, hi = C_LIMITS[inner.name]
        if inner.name == "i16":
            exact = ("        int64_t r = (int64_t)o.data[i] + (int64_t)s1 * w1.data[i] + (int64_t)s2 * w2.data[i]\n"
                     "            + (int64_t)s3 * w3.data[i];\n")
            bad, low = f"r < (int64_t){lo} || r > (int64_t){hi}", "r"
        else:       # tres productos de i32 y el número pueden pasar de 64 bits
            exact = ("        scar_i128 r = scar_i128_i64((int64_t)o.data[i] + (int64_t)s1 * w1.data[i]);\n"
                     "        r = scar_i128_add(r, scar_i128_i64((int64_t)s2 * w2.data[i]));\n"
                     "        r = scar_i128_add(r, scar_i128_i64((int64_t)s3 * w3.data[i]));\n")
            low = "scar_i128_low(r)"
            bad = f"!scar_i128_fits_i64(r) || (int64_t){low} < {lo} || (int64_t){low} > {hi}"
        u = "uint16_t" if inner.name == "i16" else "uint32_t"
        slow = (
            f"static __attribute__((unused)) void scar_vec_accumulate_from_slow_{name_part}({c_name} d, {c_name} o, "
            f"{c_row} w1, {t} s1, {c_row} w2, {t} s2, {c_row} w3, {t} s3) {{\n"
            f"    for (int32_t i = 0; i < d.len; i++) {{\n"
            + exact +
            f"#ifndef SCAR_NO_INT_CHECK\n"
            f"        if (__builtin_expect({bad}, 0)) {{\n"
            f'            {pnc}(SCAR_TR("accumulate_from: the result does not fit in {inner.name} (position %d)", "accumulate_from: el resultado no cabe en {inner.name} (posición %d)"), i);\n'
            f"        }}\n"
            f"#endif\n"
            f"        d.data[i] = ({t})({u}){low};\n"
            f"    }}\n"
            f"}}\n\n"
        )
        fast = ""
        if inner.name == "i16" and row.name in _LOAD_I16:
            fast = (
                "#if defined(__AVX2__)\n"
                f"static inline __attribute__((always_inline)) int scar_vec_accumulate_from_free_{name_part}("
                f"{c_name} d, {c_name} o, {c_row} w1, {c_row} w2, {c_row} w3) {{\n"
                f"    uintptr_t xd = (uintptr_t)d.data, nb = (uintptr_t)d.len * sizeof({t});\n"
                f"#define SCAR_APART(x) (xd + nb <= (uintptr_t)(x).data \\\n"
                f"    || (uintptr_t)(x).data + (uintptr_t)(x).len * sizeof(*(x).data) <= xd)\n"
                f"    int r = SCAR_APART(w1) && SCAR_APART(w2) && SCAR_APART(w3)\n"
                f"        && ((uintptr_t)o.data == xd || SCAR_APART(o));\n"
                f"#undef SCAR_APART\n"
                f"    return r;\n"
                f"}}\n\n"
                + _FROM_I16_AVX2.replace("@NP@", name_part).replace("@TW@", tw)
                .replace("@LOAD16@", _LOAD_FROM16[row.name]).replace("@LOAD8@", _LOAD_FROM8[row.name]) +
                "#endif\n"
            )
        fast_body = ""
        if fast:
            fast_body = (
                "#if defined(__AVX2__)\n"
                f"    if ((s1 >= -1 && s1 <= 1) && (s2 >= -1 && s2 <= 1) && (s3 >= -1 && s3 <= 1)\n"
                f"        && scar_vec_accumulate_from_free_{name_part}(d, o, w1, w2, w3)) {{\n"
                f"#ifndef SCAR_NO_INT_CHECK\n"
                f"        if (scar_vec_accumulate_from_fits_{name_part}(d.len, o.data, w1.data, s1, w2.data, s2, "
                f"w3.data, s3))\n"
                f"#endif\n"
                f"        {{\n"
                f"            scar_vec_accumulate_from_avx2_{name_part}(d.len, d.data, o.data, w1.data, s1, w2.data, s2, "
                f"w3.data, s3);\n"
                f"            return;\n"
                f"        }}\n"
                f"    }}\n"
                "#endif\n"
            )
        return (
            (_INCLUDE_AVX2 if inner.name == "i16" else "") + slow + fast +
            f"static inline __attribute__((always_inline, unused)) void scar_vec_accumulate_from_{name_part}("
            f"{c_name} d, {c_name} o, {c_row} w1, {t} s1, {c_row} w2, {t} s2, {c_row} w3, {t} s3) {{\n"
            f"    if (__builtin_expect(o.len != d.len || w1.len != d.len || w2.len != d.len || w3.len != d.len, 0)) {{\n"
            f'        {pnc}(SCAR_TR("accumulate_from: the Vecs have different lengths (%d, %d, %d, %d and %d)", "accumulate_from: los Vec tienen largos distintos (%d, %d, %d, %d y %d)"), d.len, o.len, '
            f"w1.len, w2.len, w3.len);\n"
            f"    }}\n"
            + fast_body +
            f"    scar_vec_accumulate_from_slow_{name_part}(d, o, w1, s1, w2, s2, w3, s3);\n"
            f"}}\n\n"
        )

    def _vec_c_sum_dot(self, name_part, c_name, inner):
        """v.sum() y a.dot(b) de un Vec de números. Decimales: el elemento i va al carril i % 16, cada carril
        suma en orden, y al final se juntan de a pares (k + 8, k + 4, k + 2, k + 1);
        cada cuenta se redondea al tipo, sin FMA (-ffp-contract=off). Los 16
        carriles son independientes, así que el compilador los hace con SIMD sin
        cambiar el resultado: el intérprete hace las mismas cuentas en el mismo
        orden. Enteros: la suma exacta y panic si no cabe en el tipo
        (el orden no importa); en i64.punto, también si una suma parcial pasa de
        128 bits. Mismos mensajes que el intérprete."""
        if inner.name not in NUMERIC_TYPES:
            return ""
        t = self.c_type(inner)
        pnc = panic_c(self.has_tasks)
        long = (
            f"    if (a.len != b.len) {{\n"
            f'        {pnc}(SCAR_TR("dot: the Vecs have different lengths (%d and %d)", "dot: los Vec tienen largos distintos (%d y %d)"), a.len, b.len);\n'
            f"    }}\n"
        )
        chunk = self._vec_c_chunk(name_part, c_name)
        if inner.name in FLOAT_TYPES:
            def lanes(name, params, ended, prev=""):
                return (
                    f"static __attribute__((unused)) {t} scar_vec_{name}_{name_part}({params}) {{\n"
                    + prev
                    + f"    {t} s[16] = {{0}};\n"
                    f"    int32_t i = 0;\n"
                    f"    for (; i + 16 <= {ended[0]}; i += 16) {{\n"
                    f"        for (int k = 0; k < 16; k++) s[k] = s[k] + {ended[1].format(j="i + k")};\n"
                    f"    }}\n"
                    f"    for (int k = 0; i < {ended[0]}; i++, k++) s[k] = s[k] + {ended[1].format(j='i')};\n"
                    f"    for (int w = 8; w >= 1; w /= 2) {{\n"
                    f"        for (int k = 0; k < w; k++) s[k] = s[k] + s[k + w];\n"
                    f"    }}\n"
                    f"    return s[0];\n"
                    f"}}\n\n"
                )
            # a.accumulate(b, k): a[i] = a[i] + k * b[i], cada cuenta
            # redondeada al tipo (sin FMA). Cada elemento es independiente: el
            # compilador lo hace con SIMD y da lo mismo. Si a y b se pisan (dos
            # pedazos del mismo Vec), el orden es el del bucle, como el intérprete.
            accumulate = (
                f"static __attribute__((unused)) void scar_vec_accumulate_{name_part}({c_name} a, {c_name} b, {t} k) {{\n"
                f"    if (a.len != b.len) {{\n"
                f'        {pnc}(SCAR_TR("accumulate: the Vecs have different lengths (%d and %d)", "accumulate: los Vec tienen largos distintos (%d y %d)"), a.len, b.len);\n'
                f"    }}\n"
                f"    for (int32_t i = 0; i < a.len; i++) a.data[i] = a.data[i] + k * b.data[i];\n"
                f"}}\n\n"
            )
            return (chunk + accumulate + lanes("sum", f"{c_name} v", ("v.len", "v.data[{j}]"))
                    + lanes("dot", f"{c_name} a, {c_name} b", ("a.len", "a.data[{j}] * b.data[{j}]"), long))
        lo, hi = C_LIMITS[inner.name]

        def reduction(name, params, wide, step, before=""):
            """La suma exacta de `step` (el elemento i) en `wide`, y panic si no cabe en el tipo."""
            if wide == "int64_t":
                start, bad, low = "0", f"s < (int64_t){lo} || s > (int64_t){hi}", "s"
            else:
                start, low = "scar_i128_i64(0)", "scar_i128_low(s)"
                if inner.name in ("i64", "u64"):
                    bad = f"!scar_i128_fits_{inner.name}(s)"
                else:
                    bad = f"!scar_i128_fits_i64(s) || (int64_t){low} < {lo} || (int64_t){low} > {hi}"
            return (
                f"static __attribute__((unused)) {t} scar_vec_{name}_{name_part}({params}) {{\n"
                + before +
                f"    {wide} s = {start};\n"
                + step +
                f"    if ({bad}) {{\n"
                f'        {pnc}(SCAR_TR("{name}: the result does not fit in {inner.name}", "{name}: el resultado no cabe en {inner.name}"));\n'
                f"    }}\n"
                f"    return ({t}){low};\n"
                f"}}\n\n"
            )
        # Lo que cabe en 64 bits va en 64 (un Vec tiene menos de 2**31 elementos): la suma de todos los
        # tipos de hasta 32 bits, y los productos de los de hasta 16. Lo demás, en 128 (int128.c).
        over_v, over_a = ("    for (int32_t i = 0; i < v.len; i++) ", "    for (int32_t i = 0; i < a.len; i++) ")
        if inner.name in ("i64", "u64"):
            total = reduction("sum", f"{c_name} v", "scar_i128",
                              over_v + f"s = scar_i128_add(s, scar_i128_{inner.name}(v.data[i]));\n")
            # los productos de dos de 64 bits pueden pasar de 128 al sumarse: también es un panic
            mul = "scar_i128_add_mul" if inner.name == "i64" else "scar_i128_add_umul"
            step = (over_a + "{\n"
                    f"        if ({mul}(&s, a.data[i], b.data[i])) {{\n"
                    f'            {pnc}(SCAR_TR("dot: the sum does not fit in 128 bits", "dot: la suma no fits en 128 bits"));\n'
                    f"        }}\n"
                    f"    }}\n")
            wide = "scar_i128"
        else:
            total = reduction("sum", f"{c_name} v", "int64_t", over_v + "s += v.data[i];\n")
            if inner.name in ("i32", "u32"):
                one, ext = ("int64_t", "i64") if inner.name == "i32" else ("uint64_t", "u64")
                wide = "scar_i128"
                step = over_a + f"s = scar_i128_add(s, scar_i128_{ext}(({one})a.data[i] * b.data[i]));\n"
            else:
                wide, step = "int64_t", over_a + "s += (int64_t)a.data[i] * b.data[i];\n"
        dot = reduction("dot", f"{c_name} a, {c_name} b", wide, step, long)
        return chunk + total + dot

    def _vec_c_get_pop(self, opt_c_name, c_name, name_part, inner, inner_is_struct,
                       inner_is_vec, opt_with_owner, inner_is_map):
        """scar_vec_get (una copia, o None fuera de rango) y scar_vec_pop."""
        return (
            # get() de un Vec<Struct> no puede devolver &v.data[i]: esa dirección
            # vive dentro del buffer, y un push() posterior que lo realloque la deja
            # colgando. Devuelve una copia independiente.
            # v[i] de un Vec de números o bool: el elemento, sin Option; panic fuera de rango, con el mismo
            # mensaje que set() y que el intérprete.
            (
                f"static inline {self.c_type(inner)} scar_vec_in_{name_part}({c_name} v, int32_t index) {{\n"
                f"#ifndef SCAR_NO_INDEX_CHECK\n"
                f"    if (__builtin_expect(index < 0 || index >= v.len, 0)) {{\n"
                f'        {panic_c(self.has_tasks)}(SCAR_TR("index out of range: %d (length %d)", "índice fuera de rango: %d (longitud %d)"), index, v.len);\n'
                f"    }}\n"
                f"#endif\n"
                f"    return v.data[index];\n"
                f"}}\n"
                f"\n"
                if inner.name in SCALAR_TYPES else ""
            )
            # v[i] de un Vec de structs o de Vec: un lugar. La dirección del elemento dentro del buffer, con el mismo
            # chequeo de rango; vale mientras el Vec no crezca, y el checker solo deja
            # usarla dentro de una sentencia (v[i].campo, m[i][j], m[i].len()).
            + (
                f"static inline {inner.name if inner_is_struct else self.c_type(inner)}* "
                f"scar_vec_place_{name_part}({c_name} v, int32_t index) {{\n"
                f"#ifndef SCAR_NO_INDEX_CHECK\n"
                f"    if (__builtin_expect(index < 0 || index >= v.len, 0)) {{\n"
                f'        {panic_c(self.has_tasks)}(SCAR_TR("index out of range: %d (length %d)", "índice fuera de rango: %d (longitud %d)"), index, v.len);\n'
                f"    }}\n"
                f"#endif\n"
                f"    return &v.data[index];\n"
                f"}}\n"
                f"\n"
                if inner_is_struct or inner_is_vec or inner.name == "str" else ""
            )
            + f"static {opt_c_name} scar_vec_get_{name_part}({c_name} v, int32_t index) {{\n"
            f"    if (index < 0 || index >= v.len) {{\n"
            f"        return {opt_c_name}_None();\n"
            f"    }}\n"
            + (
                # {T}_clone y no {T}_deepcopy: la copia necesita sus propios Vec/Map,
                # además de sus str.
                f"    return {opt_c_name}_Some({inner.name}_clone({self._slot_value_c(inner.name, 'v.data[index]')}));\n"
                if inner_is_struct else
                f"    return {opt_c_name}_Some({self._clone_fn(inner)}(v.data[index]));\n"
                if inner_is_vec else
                f"    return {opt_c_name}_Some({self._clone_value_expr(inner, 'v.data[index]')});\n"
                if opt_with_owner or inner_is_map else
                f"    return {opt_c_name}_Some(v.data[index]);\n"
            )
            + f"}}\n"
            f"\n"
            # pop() saca el valor del Vec: el slot deja de ser parte de él.
            f"static inline {opt_c_name} scar_vec_pop_{name_part}({c_name}* v) {{\n"
            f"    if (__builtin_expect(v->len == 0, 0)) {{\n"
            f"        return {opt_c_name}_None();\n"
            f"    }}\n"
            + (
                # pop() mueve el struct a un bloque propio, siempre de malloc (aun con
                # tasks: `while let Some(x) = v.pop()` lo libera con {T}_free), sin copiar
                # sus campos ni liberar el slot.
                f"    v->len--;\n"
                + "".join(l + "\n" for l in self._slot_take_lines(
                    inner.name, "__scar_moved", "v->data[v->len]", "    "))
                # los structs anidados conservan su propio bloque (malloc o arena), y
                # {T}_free decide por el encabezado
                + f"    return {opt_c_name}_Some(__scar_moved);\n"
                if inner_is_struct else
                f"    return {opt_c_name}_Some(v->data[--v->len]);\n"
            )
            + f"}}\n"
            f"\n"
        )

    def _vec_c_len_rest(self, name_part, c_name, inner, inner_is_struct, inner_is_chan,
                         inner_vec_part, inner_is_vec, opt_with_owner, inner_is_map):
        """scar_vec_len, set, remove, insert y free (con lo que haya que soltar
        de cada elemento)."""
        return (
            f"static int32_t scar_vec_len_{name_part}({c_name} v) {{\n"
            f"    return v.len;\n"
            f"}}\n"
            f"\n"
            # free: el buffer de un Vec es siempre del reciclador (nunca de la arena). Antes
            # de liberarlo se suelta cada elemento con dueño: un str con scar_free, un
            # struct embebido con {T}_free_fields (sin tasks) o {T}_free_heap_fields
            # (con tasks). scar_vbuf_release(NULL) no hace nada (un Vec sin push).
            + (
                f"static void scar_vec_free_{name_part}({c_name} v) {{\n"
                f"    if (v.cap == 0) return;\n"
                f"    for (int32_t i = 0; i < v.len; i++) {{\n"
                f"        scar_free((char*)v.data[i]);\n"
                f"    }}\n"
                f"    scar_vbuf_release(v.data);\n"
                f"}}"
                if inner.name == "str" else
                f"static void scar_vec_free_{name_part}({c_name} v) {{\n"
                # cap == 0: un Vec sin buffer (nada que soltar) o un pedazo guardado
                # adentro de un struct o de otro Vec (2.5c): mira un buffer que no
                # es suyo, y sus elementos tampoco
                f"    if (v.cap == 0) return;\n"
                + (
                    f"    for (int32_t i = 0; i < v.len; i++) {{\n"
                    f"        {inner.name}_{'free_heap_fields' if self.has_tasks else 'free_fields'}(&v.data[i]);\n"
                    f"    }}\n"
                    if inner_is_struct else
                    # Chan<U>: el Vec sumó una referencia al guardarlo, así que la resta al
                    # liberarse (un Chan nunca está en una arena).
                    f"    for (int32_t i = 0; i < v.len; i++) {{\n"
                    f"        scar_chan_decref_"
                    f"{self._mangled_name(inner.args[0] if inner.args else T_I32)}(v.data[i]);\n"
                    f"    }}\n"
                    if inner_is_chan else
                    f"    for (int32_t i = 0; i < v.len; i++) {{\n"
                    f"        scar_vec_free_{inner_vec_part}(v.data[i]);\n"
                    f"    }}\n"
                    if inner_is_vec else
                    f"    for (int32_t i = 0; i < v.len; i++) {{\n"
                    + "".join(l + "\n" for l in self._free_owner_lines(inner, "v.data[i]", "        "))
                    + f"    }}\n"
                    if opt_with_owner or inner_is_map else ""
                )
                + f"    scar_vbuf_release(v.data);\n"
                f"}}"
            )
        )

    def _map_c_new_find(self, c_name, suffix, impl_name, entry_name, key_c, hash_fn,
                        key_eq):
        """scar_map_new y scar_map_find (búsqueda lineal con sondeo)."""
        return (
            f"static {c_name} scar_map_new_{suffix}(void) {{\n"
            f"    {c_name} m = malloc(sizeof({impl_name}));\n"
            f"    m->cap = 8;\n"
            f"    m->entries = calloc((size_t)m->cap, sizeof({entry_name}));\n"
            f"    m->count = 0;\n"
            f"    m->tombstones = 0;\n"
            f"    m->next_up = 0;\n"
            f"    return m;\n"
            f"}}\n"
            f"\n"
            f"// Looks up 'key'. If for_insert, returns the slot to use for inserting\n"
            f"// (the existing slot if the key is already there, or the first available\n"
            f"// hole/tombstone). Otherwise, returns -1 when the key is not present --\n"
            f"// tombstones are skipped without counting as 'found'.\n"
            f"static int32_t scar_map_find_{suffix}({c_name} m, {key_c} key, bool for_insert) {{\n"
            f"    uint64_t h = {hash_fn}(key);\n"
            f"    int32_t idx = (int32_t)(h % (uint64_t)m->cap);\n"
            f"    int32_t first_tombstone = -1;\n"
            f"    for (int32_t i = 0; i < m->cap; i++) {{\n"
            f"        int32_t slot = (idx + i) % m->cap;\n"
            f"        uint8_t st = m->entries[slot].state;\n"
            f"        if (st == 0) {{\n"
            f"            if (!for_insert) return -1;\n"
            f"            return first_tombstone >= 0 ? first_tombstone : slot;\n"
            f"        }}\n"
            f"        if (st == 2) {{\n"
            f"            if (for_insert && first_tombstone < 0) first_tombstone = slot;\n"
            f"            continue;\n"
            f"        }}\n"
            f"        if {key_eq} {{\n"
            f"            return slot;\n"
            f"        }}\n"
            f"    }}\n"
            f"    return (for_insert && first_tombstone >= 0) ? first_tombstone : -1;\n"
            f"}}\n"
            f"\n"
        )

    def _map_c_grow_set(self, suffix, c_name, entry_name, hash_fn, key_c, val_c,
                        free_old_value, free_redundant_key):
        """scar_map_grow y scar_map_set (que suelta el valor viejo de la clave)."""
        return (
            f"static void scar_map_grow_{suffix}({c_name} m) {{\n"
            f"    int32_t old_cap = m->cap;\n"
            f"    {entry_name} *old_entries = m->entries;\n"
            f"    int32_t new_cap = old_cap * 2;\n"
            f"    {entry_name} *new_entries = calloc((size_t)new_cap, sizeof({entry_name}));\n"
            f"    for (int32_t i = 0; i < old_cap; i++) {{\n"
            f"        if (old_entries[i].state != 1) continue;\n"
            f"        uint64_t h = {hash_fn}(old_entries[i].key);\n"
            f"        int32_t idx = (int32_t)(h % (uint64_t)new_cap);\n"
            f"        for (int32_t j = 0; j < new_cap; j++) {{\n"
            f"            int32_t slot = (idx + j) % new_cap;\n"
            f"            if (new_entries[slot].state == 0) {{\n"
            f"                new_entries[slot] = old_entries[i];\n"
            f"                break;\n"
            f"            }}\n"
            f"        }}\n"
            f"    }}\n"
            f"    free(old_entries);\n"
            f"    m->entries = new_entries;\n"
            f"    m->cap = new_cap;\n"
            f"    m->tombstones = 0;  // the new array is born without tombstones\n"
            f"}}\n"
            f"\n"
            f"static void scar_map_set_{suffix}({c_name} m, {key_c} key, {val_c} value) {{\n"
            f"    // load factor (taken + tombstones) >= 0.75 -> grow BEFORE\n"
            f"    // looking for the slot, so the probe below never runs on\n"
            f"    // an almost full table.\n"
            f"    if ((m->count + m->tombstones) * 4 >= m->cap * 3) {{\n"
            f"        scar_map_grow_{suffix}(m);\n"
            f"    }}\n"
            f"    int32_t idx = scar_map_find_{suffix}(m, key, true);\n"
            f"    if (m->entries[idx].state == 1) {{\n"
            f"        // the key already existed: frees the old value if needed (see\n"
            f"        // free_old_value in _map_c_type) and overwrites -- .len() does not\n"
            f"        // change (same behavior as ScarMap.set() in the\n"
            f"        // interpreter).\n"
            f"{free_old_value}"
            f"{free_redundant_key}"
            f"        m->entries[idx].value = value;\n"
            f"        return;\n"
            f"    }}\n"
            f"    if (m->entries[idx].state == 2) m->tombstones--;\n"
            f"    m->entries[idx].key = key;\n"
            f"    m->entries[idx].value = value;\n"
            f"    m->entries[idx].state = 1;\n"
            f"    m->entries[idx].order = m->next_up++;\n"
            f"    m->count++;\n"
            f"}}\n"
            f"\n"
        )

    def _map_c_get_remove(self, opt_c_name, c_name, suffix, key_c, val_ty, val_is_vec,
                          val_is_map, val_opt_owner, key_ty):
        """scar_map_get (una copia) y scar_map_remove (entrega el valor)."""
        return (
            f"static {opt_c_name} scar_map_get_{suffix}({c_name} m, {key_c} key) {{\n"
            f"    int32_t idx = scar_map_find_{suffix}(m, key, false);\n"
            f"    if (idx < 0) return {opt_c_name}_None();\n"
            # get() devuelve una copia, como Vec.get()
            + (f"    return {opt_c_name}_Some({val_ty.name}_clone(m->entries[idx].value));\n"
               if self._is_compound(val_ty.name) else
               f"    return {opt_c_name}_Some({self._clone_fn(val_ty)}(m->entries[idx].value));\n"
               if val_is_vec or val_is_map else
               f"    return {opt_c_name}_Some({self._clone_value_expr(val_ty, 'm->entries[idx].value')});\n"
               if val_opt_owner else
               f"    return {opt_c_name}_Some(m->entries[idx].value);\n")
            + f"}}\n"
            f"\n"
            f"static {opt_c_name} scar_map_remove_{suffix}({c_name} m, {key_c} key) {{\n"
            f"    int32_t idx = scar_map_find_{suffix}(m, key, false);\n"
            f"    if (idx < 0) return {opt_c_name}_None();\n"
            f"    {opt_c_name} result = {opt_c_name}_Some(m->entries[idx].value);\n"
            # La clave de la entrada que se borra no se devuelve a nadie: se libera
            # acá (free solo mira las entradas ocupadas).
            + (
                "    scar_free((char*)m->entries[idx].key);\n"
                if key_ty.name == "str" else ""
            ) +
            f"    m->entries[idx].state = 2;\n"
            f"    m->count--;\n"
            f"    m->tombstones++;\n"
            f"    return result;\n"
            f"}}\n"
            f"\n"
        )

    def _map_c_len_rest(self, suffix, c_name, val_ty, val_is_struct, val_is_chan,
                         val_vec_part, val_is_vec, val_is_map, val_opt_owner, key_ty):
        """scar_map_len, has, keys y free (con lo que haya que soltar de cada
        clave y valor)."""
        return (
            f"static int32_t scar_map_len_{suffix}({c_name} m) {{\n"
            f"    return m->count;\n"
            f"}}\n"
            f"\n"
            # free: la tabla es siempre malloc. Antes de liberarla se suelta cada
            # entrada ocupada (state == 1; una tumba ya soltó lo suyo): el valor con
            # dueño y la clave str.
            + (lambda free_lines: (
                f"static void scar_map_free_{suffix}({c_name} m) {{\n"
                # NULL es el estado vacío de un campo Map ya extraído
                # (_try_neutralize_extracted_field), como {0} para un Vec
                f"    if (m == NULL) return;\n"
                f"    for (int32_t i = 0; i < m->cap; i++) {{\n"
                f"        if (m->entries[i].state == 1) {{\n"
                + "".join(free_lines) +
                f"        }}\n"
                f"    }}\n"
                f"    free(m->entries);\n"
                f"    free(m);\n"
                f"}}"
                if free_lines else
                f"static void scar_map_free_{suffix}({c_name} m) {{\n"
                f"    if (m == NULL) return;\n"
                f"    free(m->entries);\n"
                f"    free(m);\n"
                f"}}"
            ))(
                (
                    [f"            {val_ty.name}_free(m->entries[i].value);\n"]
                    if val_is_struct else []
                ) + (
                    ["            scar_free((char*)m->entries[i].value);\n"]
                    if val_ty.name == "str" else []
                ) + (
                    # Chan<V>: decref de los que quedan adentro
                    [
                        f"            scar_chan_decref_"
                        f"{self._mangled_name(val_ty.args[0] if val_ty.args else T_I32)}"
                        f"(m->entries[i].value);\n"
                    ]
                    if val_is_chan else []
                ) + (
                    [f"            scar_vec_free_{val_vec_part}(m->entries[i].value);\n"]
                    if val_is_vec else []
                ) + (
                    [l + "\n" for l in self._free_owner_lines(val_ty, "m->entries[i].value", "            ")]
                    if val_is_map or val_opt_owner else []
                ) + (
                    ["            scar_free((char*)m->entries[i].key);\n"]
                    if key_ty.name == "str" else []
                )
            )
        )

    def _vec_index_check(self, fast=False):
        """El chequeo de índice de set() y replace(): fuera de rango es un panic,
        con el mismo mensaje que el intérprete. Con rapido=True no está en
        `scar build --fast` (SCAR_FAST), como el de v[i] al leer."""
        check = (
            f"    if (__builtin_expect(index < 0 || index >= v->len, 0)) {{\n"
            f'        {panic_c(self.has_tasks)}(SCAR_TR("index out of range: %d (length %d)", "índice fuera de rango: %d (longitud %d)"), index, v->len);\n'
            f"    }}\n"
        )
        if fast:
            return "#ifndef SCAR_NO_INDEX_CHECK\n" + check + "#endif\n"
        return check
