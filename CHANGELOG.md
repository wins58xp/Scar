# Cambios

## Sin publicar

## 0.8.0

Lo nuevo sobre la 0.7.1: varias tareas escriben en el mismo `Vec` sin copiar (`lend mut`), un `panic` dice dónde pasó y
desde dónde se llamó, una `task` y una `gpu fn` se llaman como cualquier fn, y un `if` entrega cualquier cosa. Sigue
como alfa: hay cambios que obligan a tocar programas (están marcados en negrita).

### Lenguaje

- **`lend mut`: varias tareas escriben a la vez en el mismo `Vec`, cada una en su pedazo, sin copiar.**
  `lend t, mut c.px { spawn franja(t, c.px[a..b]) ... }`. SCAR revisa, al lanzar cada tarea, que los pedazos no se crucen: si se
  cruzan es un `panic` que dice cuáles. Mientras dura el bloque nadie más lee ni cambia ese `Vec`, y el resto de `c` se sigue
  leyendo. Para un `Vec` de números o `bool`. Libro §9.9.
- A una tarea se le puede prestar también un pedazo para leer: `lend v { spawn suma(v[0..500]) }`.
- **Una `task` se llama directo, sin `spawn`** (`total(v, 3)`): corre acá, como una fn, con sus reglas (lo que solo mira lo
  recibe prestado y acepta un pedazo). Antes el intérprete la corría y el binario no compilaba. Libro §9.1.
- **Una `gpu fn` de puros números se llama desde una fn común** (`shade(x, blend)`), con los mismos bits que en un `launch`. Las
  que tocan un `GpuVec` siguen siendo solo de `launch`. Libro §17.6.
- **Un `if` o un `match` entrega cualquier cosa**, también una `Gpu`, un `GpuVec`, un `File`, una `Task`, un `Chan` o un
  `Result` de ellos: `let g = if en_cpu { gpu_open_cpu()? } else { gpu_open()? }`. Se abre una sola. Libro §17.6.
- **`x.copy()`** da una copia de un struct que por dentro solo tiene números, `bool`, `Array` de eso o structs así, y de un
  `Array` (`g.caja.copy()`, `v[i].copy()`). Con un `Vec` o un `str` adentro, el error dice qué campo lo impide. Un `copy`
  propio en un `impl` vale antes. Libro §8.1.
- **`cpu_count()`**: los núcleos que el programa puede usar, con o sin tareas. **Es un nombre nuevo del lenguaje**: una fn que
  se llame así hay que renombrarla. Apéndice A.
- **Ponerle nombre a un campo o a un elemento para leerlo no se lo lleva** (`let o = a.pose`, `let e = v[i]` de un `Vec` de
  structs): si el nombre solo se lee y el lugar no cambia mientras se usa, es un préstamo. Libro §8.1.
- Un `if` que da una variable o un campo, pasado directo a una fn que solo lo lee (`usar(if c { a } else { b })`), lo presta
  en vez de moverlo. Un campo de un elemento de un `Vec` se presta igual: `f(v[i].p)`.
- Se lee el elemento de un `Vec` recién hecho (`[10, 20, 30][i]`, `two()[1]`, libro §6.2) y `v[i]` de un `Vec<str>`.
- Un `if` que da un valor va en el rango de un `for`.
- `ver(l, todo(l.d))` compila cuando `ver` toma un pedazo de `l` y `todo` solo mira lo que recibe y da algo nuevo.
- **Un número escrito toma `f32` por el lugar donde va también cuando es una cuenta** de números escritos
  (`let x: f32 = 0.0416667 / 24.0`), un `if` que da uno o un elemento de un arreglo junto a un `f32` (`[0.0, x]` es un
  `Vec<f32>`). Una cuenta entre dos enteros (`1 / 2`) no se pasa a `f32`: vale 0. `[b, 200]` con `b: u8` es un `Vec<u8>`.
- **Mover algo de afuera en un `if` adentro de un loop es un error al compilar.** Antes era un `panic` al correr, en la
  vuelta que lo movía otra vez. El error dice cómo se arregla: `break` después de moverlo, un `Option` para sacarlo una sola
  vez, o darle otro valor en la misma rama. **Un programa que hacía esto hay que tocarlo** (para cambiar un elemento de un
  `Vec`, `buf.replace(i, m)` lo hace en su lugar).
- Algo movido que recibe un valor en todas las ramas de un `if` vuelve a tener valor después.

### Errores y herramientas

- **Un `panic` dice dónde pasó y desde dónde se llamó.** Debajo del mensaje, `en f (archivo.scar:12)` y una línea
  `llamada desde g (archivo.scar:30)` por cada fn de afuera, igual en `scar run` y en el binario, también en una tarea y en
  una `gpu fn` que corre en la tarjeta. Las llamadas iguales seguidas (una recursión) van en una línea. En un render pesado medido, el
  binario no hace más trabajo que antes. Con `--fast` no está.
- **`scar build --wrap`**: optimizado y sin revisar los desbordes de enteros (dan la vuelta), pero un índice fuera de rango
  sigue siendo un `panic` que dice archivo y línea. `--fast` sigue sacando las dos revisiones.
- **Aviso de variable que nunca se usa** en `scar check` y `scar build` (no en `scar run`). Si es a propósito, el nombre
  empieza con `_`.
- Usar algo movido es un solo error por movida (antes uno por cada uso), y el mensaje ya no habla de tareas cuando no las hay.
- Una palabra del lenguaje usada como nombre (`let from = 3`) dice eso y propone otro nombre; los errores de sintaxis dicen
  las piezas como se leen (`')'`, `el nombre 'x'`).
- **Una división por cero en una `gpu fn` daba 0 en el binario** en vez del `panic`. Arreglado.

### Nombres en inglés y la ventana

- **Las funciones de C de la ventana, la red y los procesos tienen nombre en inglés** (`scar_sdl_abrir` es `scar_sdl_open`,
  `scar_proc_esperar` es `scar_proc_wait`, `scar_sdl_sonar` es `scar_sdl_play`). Un programa que usa `lib/` no cambia. **Uno que
  las declara con `extern` hay que tocarlo**: cada una es la misma palabra en inglés. `SCAR_SDL_GUION` es `SCAR_SDL_SCRIPT`.
- **Tres librerías usan otras palabras**: `json.kind` da `"string"`, `"number"`, `"array"`... (antes `"texto"`, `"numero"`,
  `"arreglo"`...); `signal.butter` recibe `"lowpass"`, `"highpass"`, `"bandpass"` o `"bandstop"`; `colors.simulate`,
  `"achromatopsia"`. **Un programa que las compara o las pasa hay que tocarlo.**
- **El guion de `SCAR_SDL_SCRIPT` usa verbos en inglés**: `click`, `press`, `release`, `move`, `key`, `type`, `wheel`, `size`,
  `down`, `up`, `look` y `close`. **Un guion viejo hay que tocarlo**; una acción que no existe ahora se avisa.
- **Nuevo en la ventana:** los tres botones del ratón (`scar_sdl_button_down`, `_clicked`, `_released`), el cursor encerrado en
  la ventana (`scar_sdl_confine`), la resolución y los hercios del monitor (`scar_sdl_mode`, `scar_sdl_set_screen`,
  `scar_sdl_set_vsync`) y agrandar un dibujo sin escalones desparejos (`scar_sdl_pixels_smooth`).
- **`instalar.sh` ahora es `install.sh`**, `tests/correr.sh` es `tests/run.sh` y `tutorial/probar.sh` es `tutorial/test.sh`.

## 0.7.1

Arreglos sobre la 0.7.0. El primero es de memoria: conviene actualizar.

- **Una tarea que devolvía un pedazo de lo que recibió** (`return v[0..2]`), o un struct que guarda uno, dejaba a quien le
  hacía `join` leyendo memoria ya soltada, en el binario. Ahora no compila, y el error dice qué hacer: devolver un `Vec` nuevo con
  esos elementos. **Un programa que hacía esto hay que tocarlo.**
- `lend c` adentro de `for c in capas` terminaba en un error interno del compilador.
- Una fn que presta su parámetro (`lend v { ... }`) no aceptaba un pedazo (`f(v[1..3])`), y una que lo imprime con `print(v)` se
  quedaba con lo que le pasaban.

## 0.7.0

Lo nuevo sobre la 0.6.0: escribir tu propia cuenta para la tarjeta gráfica (`gpu fn`), prestar un dato a varias
tareas sin copiarlo (`lend`), constantes y arreglos de largo fijo.

### Cambios que piden tocar programas viejos

- **Nombres nuevos del lenguaje:** `const` y `lend` son palabras reservadas, y `Array`, `array_new` y `gpu_open_cpu`, nombres del
  lenguaje. Una variable, función o struct que se llame así hay que renombrarla.
- **La `Gpu` da errores en vez de `panic`.** Quedarse sin memoria o que
  falle la tarjeta no es un error del programa: `zeros`, `upload`, `download`, `upload_into`,
  `download_into` y `wait` dan un `Result`, como un `File` (`let x: GpuVec<f32> = g.zeros(n)?`).
  Si falla la tarjeta, el programa cierra esa `Gpu`, abre otra (que calcula en la CPU, con los
  mismos bits) y sigue. Libro §17.6.
- **Las funciones matemáticas conservan el `f32`.** `sqrt`, `floor`, `exp`, `ln`, `sin`, `cos`, `tan`, `atan`,
  `log10` y `pow` de un `f32` dan un `f32` (antes, un `f64`), como `abs`, `min` y `max`: `to_f32(sqrt(x))`
  pasa a ser `sqrt(x)`, y las dos formas valen. **Cambia el tipo** de `let y = sqrt(x)` con `x: f32`; para
  la cuenta en `f64`, `sqrt(to_f64(x))`. Las seis primeras dan el `f32` más cercano al valor exacto en
  todos los `f32` que hay, sin depender de la libm, y corren en una `gpu fn`. `pow` también.
- **`==` y `!=` entre structs, `Vec`, `Option` y otros compuestos es un error al compilar.** Antes
  pasaba: `scar run` decía `false` aunque fueran iguales y `scar build` no compilaba el C. Ahora el
  error dice cómo comparar (los campos, los elementos o con `match`). Un `T` genérico se compara si
  es `Numeric`. Libro §2.

### El lenguaje

- **Constantes: `const LADO = 8`.** Un valor con nombre, fuera de las funciones, que se calcula al
  compilar: números, textos, `bool` y cuentas entre ellos y otras constantes. Se usan sin
  paréntesis, también desde otro módulo (`piezas.ALFIL`). `const` pasa a ser palabra reservada:
  una variable que se llame así hay que renombrarla. Libro §2.9.
- **Arreglos de largo fijo: `Array<f32, 6>`.** El largo es parte del tipo (un número o una constante) y
  el arreglo vive entero en su lugar, sin pedir memoria: `let v: Array<i32, 64> = array_new()` (todo en
  cero) o `[a, b, c]`. Tiene `v[i]`, `v[i] = x`, `v.len()` y `for x in v`; puede ir en un campo, un
  `Vec`, un `Option` o un canal, y se mueve y se presta como un struct. Guarda números, `bool` o
  structs de solo números y `bool`, hasta 16 KB. Un índice conocido fuera de rango no compila.
  `Array` y `array_new` pasan a ser nombres del lenguaje. Libro §6.6.
- **Tablas constantes: `const VECINOS: Array<i32, 4> = [-1, 1, -8, 8]`.** De números o `bool`, con los
  elementos calculados al compilar. `V[i]`, `V.len()` y `for x in V` leen la tabla directamente, sin
  armar nada; guardarla o pasarla a una función da una copia, así que nadie la puede cambiar. También
  desde otro módulo (`piezas.SALTOS`). Libro §6.6.
- **`lend v { ... }`: prestar un valor a varias tareas a la vez, sin copiarlo.** Adentro del bloque es de solo
  lectura para todos, y el bloque espera a sus tareas antes de seguir, también si algo falla. Cambiarlo o
  guardarlo, aunque sea en una fn de otro módulo, no compila. `lend` pasa a ser palabra reservada: una
  variable que se llame así hay que renombrarla. Libro §9.9.
- **`?` se pega a la llamada, antes que `+ - * /` y que las comparaciones:** `1 + f()?` ya no necesita
  paréntesis, y `f()?.campo` y `f()?.metodo()` compilan. Todo lo que compilaba sigue igual. Libro §5.7.
- Un `Shared` y un `GpuVec` pueden ir en un `Option` y en un `Result`.
- Pasarle un parámetro `Vec` a `g.upload(v)`, `g.download_into(x, v)`, `f.write_f32(v)` o
  `f.write_bytes(v)` ya no cuenta como quedárselo: quien llamó lo sigue usando.

### La tarjeta gráfica

- **`gpu fn`: tu propia cuenta en la tarjeta.** `gpu fn f(i: i32, v: GpuVec<f32>, ...)` corre una vez
  por cada `i` con `g.launch(f, n, ...)`. Adentro, enteros, `f32`, `bool`, structs y `Array` de esos,
  `if`, `for`, `while`, otras `gpu fn`, y `v[x]` para leer y escribir un `GpuVec`. Si el resultado
  pudiera depender del orden (lo que una `i` escribe lo lee o escribe otra), es un `panic` que dice la
  `gpu fn`, la línea y la `i`, igual que un índice fuera de rango o un desborde. Los mismos bits en el
  intérprete, en el binario y en la tarjeta, también en la división, que Vulkan no promete exacta. `gpu` y `launch` siguen
  sirviendo como nombres. Libro §17.6.
- **Un `launch` sin tarjeta se reparte entre los núcleos**, con los mismos bits y los mismos errores que en
  orden, y revisar los choques cuesta por lo que se toca y no por el largo de los `GpuVec` (nada, donde el
  compilador ve que no puede haberlos: cada i su posición, o su fila entera).
  `SCAR_GPU_THREADS` dice cuántos hilos. Con `--fast`, que no los revisa, un choque da un resultado que
  cambia de una corrida a otra, como en la tarjeta. Libro §17.6.
- **`gpu_open_cpu()`:** la misma `Gpu`, que calcula en la CPU aunque haya tarjeta, para seguir cuando a la tarjeta
  no le alcanza la memoria. Es un nombre del lenguaje: una fn propia que se llame así hay que renombrarla. Libro §17.6.
- **`g.close()`: una dueña a la vez.** Antes `gpu_open()` servía una sola vez por proceso.
- `SCAR_GPU_FAIL=n` y `SCAR_GPU_FAIL=memory:n` hacen fallar la n-ésima operación de la `Gpu`,
  para probar qué hace un programa cuando eso pasa.

### Errores corregidos

- **Arreglado: un elemento seguido de un `if` como argumento** (`f(d.capas[i], if c { 1 } else { 2 })`) le llegaba
  a la fn como una copia en el binario: lo que ella cambiaba se perdía, y en el intérprete no.
- **`floor(-0.0)` da `-0.0` también en el intérprete** (daba `0.0`; el binario ya lo hacía).

### Memoria (binario)

- **Lanzar tareas en un bucle ya no hace crecer la memoria.** Lo que ocupa una tarea se devuelve al hacer
  `join`, y el de una lanzada sin guardar su manija (`spawn avisar(c)`), cuando termina; antes, recién al terminar
  quien la lanzó. Una tarea con manija a la que nadie le hace `join` sigue esperando a que termine quien la lanzó.
- **Lo que devuelve `h.join()` usado directamente ya no pierde memoria** (`len(h.join())`, `h.join().len()`).
- Un `Chan`, un `Shared` y un `GpuVec` siguen una sola regla: cada variable, campo o dato cuenta
  su propia referencia. Antes el intercambio de dos (`let t = s.a`,
  `s.a = s.b`, `s.b = t`) leía memoria ya soltada, un `Chan` que devolvía una fn no se soltaba
  nunca, y una tarea cancelada no soltaba el `Shared` o el `GpuVec` que había recibido.

### Herramientas

- Un archivo que no existe, una carpeta en vez de un archivo o una carpeta de salida
  que no está (`scar build a.scar -o sale/a`) dan un error de una línea, con la ruta
  completa donde se buscó, en vez de un traceback de Python. Si falta el `.scar` del
  nombre, lo dice. Vale para `run`, `check`, `build` y `fmt`.
- Si un valor está adentro de un `Result` o un `Option`, el error de tipo dice cómo sacarlo.
- `scar check` y `scar build` tardan mucho menos en programas con muchos `if` que dan un valor
  (un archivo del ajedrez pasó de 101 a 11 segundos). El C que se genera es el mismo.
- **El C generado se compila con tcc** (el compilador de adentro de Stigma OS). Ya no pide `__int128`
  ni ensamblador que tcc no sabe, y trae sus propias revisiones de desborde para cada entero. Los
  resultados y los `panic` son los mismos. Con gcc, `sum` de enteros de hasta 32 bits usa 64 bits y ya
  no 128.

## 0.6.0

Lo nuevo sobre la 0.5.2: SCAR en inglés, enums completos, métodos, valores por
valor en el binario y el primer tramo de la tarjeta gráfica.

### Cambios que piden tocar programas viejos

- **Los nombres del lenguaje y de la librería, en inglés.** Lo que escribe quien
  programa (funciones incorporadas, métodos, tipos, las librerías de `lib/` y sus
  funciones) va en inglés, como en casi todos los lenguajes; los libros y la
  documentación siguen en español. `a_texto` es `to_str`, `v.suma()` es `v.sum()`,
  `lib/texto` es `lib/text`, `Compartida` es `Shared`, `--rapido` es `--fast`. Un
  nombre anterior ya no compila, y el error dice el nuevo: "'a_texto' es el nombre
  anterior, en español, que se quitó en SCAR 0.6.0: usa 'to_str'".
- **Los mensajes salen en inglés**, y en español con `scar --lang es` o
  `SCAR_LANG=es`. Vale para el compilador, el intérprete y los binarios (el binario
  lee el idioma al correr, así que el intérprete y el nativo imprimen igual).

### Nuevo

- **Enums con cualquier dato.** Una variante puede llevar structs, `Vec`, `Map`,
  `str` u otros enums; los enums pueden ser genéricos (`enum Arbol<T>`) y
  recursivos (una lista o un árbol de sí mismos, sin techo de profundidad: se
  sueltan sin recursión). `for x in v` y `match v[i]` sobre un `Vec` de enums.
  `Option` y `Result` son enums como cualquier otro: `Some`, `None`, `Ok` y `Err`
  dejan de ser palabras reservadas. Libro, capítulo 5 y §13.5.
- **Structs recursivos** y structs declarados en cualquier orden.
- **Métodos: `impl Tipo { fn m(self, ...) ... }`.** `x.m(a)` es la llamada
  `Tipo.m(x, a)`, con las reglas de cualquier parámetro (prestado, y movido si el
  método se lo queda). `Option` y `Result` traen `is_some`, `is_none`, `is_ok`,
  `is_err`, `err` y `unwrap_or`, escritos en SCAR.
- **`match` e `if` dan valor en cualquier lugar de una expresión**, también en la
  condición de otro `if` o de un `while`.
- **`eprint(...)`**: como `print`, a la salida de errores (para avisos que no
  ensucian la salida cuando va a un archivo).
- **`exp` y `ln` propios de SCAR, con redondeo correcto**: dan el `f64` más
  cercano al valor exacto, y los mismos bits en el intérprete, el binario y la
  tarjeta gráfica (antes venían de la libm, que no siempre da el más cercano).
- **La tarjeta gráfica (primer tramo).** `gpu_open() -> Result<Gpu>` abre la
  tarjeta (una por proceso). `GpuVec<f32>`, `GpuVec<u32>` y `GpuVec<i32>` son
  números en su memoria: `g.upload(v)`, `g.zeros(n)`, `g.upload_into(x, v)`,
  `g.download(x)` y `g.download_into(x, v)`. `g.accumulate_product(c, a, b, m, k, n)`
  y `g.accumulate_product_strided(c, a, b, pasos)` hacen productos de matrices,
  muchos en un solo envío y con matrices traspuestas o en pedazos, sin copiar. Las
  cuentas se juntan y se mandan cuando hace falta un número en la CPU. El intérprete,
  el binario sin tarjeta y el binario con tarjeta dan los mismos bits; el binario usa
  la tarjeta solo si promete conservar los subnormales, el signo del cero y el
  redondeo al más cercano (si no, calcula en la CPU; `SCAR_GPU=cpu` lo fuerza).
  Usa Vulkan, que se carga al correr; para compilar con la tarjeta hacen falta las
  cabeceras de Vulkan (sin ellas, el binario calcula en la CPU). Medido en una RX
  5700 XT: los productos de un paso de entrenamiento de una red transformer, 99
  envíos y 138 GFLOP en 135 ms (1 TFLOPS), iguales bit a bit a la CPU. Libro §17.6. Las
  funciones propias que corren en la tarjeta vienen en la próxima versión.
- **Copiar y pegar en los campos de texto de `gui`**: `Ctrl+C`, `Ctrl+X` y `Ctrl+V`.

### Más rápido

- **Structs y enums por valor en el binario.** Un struct o un enum que no es
  recursivo va entero en su variable, sin un bloque aparte en el heap. Medido con un
  struct de dos `f64` que se pasa y se devuelve 20 millones de veces: 6,8 veces más
  rápido que antes, lo mismo que el C escrito a mano. Un enum cuesta lo mismo que un
  `Option`.

### Arreglos

- Una función que devuelve el contenido de su parámetro `Option` o `Result` (como
  `unwrap_or` de un `Result<Vec<T>>`) recibe el valor movido en el binario, como ya
  decía el compilador: antes lo recibía prestado y quien llamaba soltaba la lista
  que la función había devuelto (uso de memoria liberada).
- Lo mismo vale para todo `Option` o `Result` que lleva algo que soltar (un texto, un
  struct, el mensaje de un `Err`): si la función se lo queda, es suyo. Devolver tal
  cual un `Result<str>` recibido podía usar memoria liberada.
- `w = f(w)` con `w` un `Option` o un `Result`: lo que volvía de la función no se
  soltaba (en un bucle, una pérdida por vuelta).
- `let mut a = b` con `b` un struct, y después reasignar `a`: quien llamaba a la
  función no soltaba lo que devolvía.
- Al reasignar un campo (`v.q = otra(v)`), el valor viejo no se soltaba si la
  expresión nombraba al dueño.
- El `Result` de una `extern fn` devuelto por una función de SCAR, y un `Option`
  nuevo de `pop`/`remove`/`recv` prestado a una función, no se soltaban.
- `print` de una tarea dentro de un `Option` o un `Vec` salía con el nombre de otra.
- Un canal vacío (de un struct que se movió) no se soltaba.
- `unwrap_or` sobre un `Option` de un struct usaba memoria liberada.

## 0.5.2

Lo nuevo sobre la 0.5.1: el producto de matrices, los decimales en binario y una
librería de matrices para redes.

### Nuevo

- **Producto de matrices: `c.acumular_producto(a, b, m, k, n)`.** Le suma a `c`
  (de `m x n`) el producto de `a` (de `m x k`) por `b` (de `k x n`), las tres
  fila por fila en un `Vec<f32>` o `Vec<f64>`, o en pedazos de uno. Cada número
  suma sus `k` productos en orden, redondeando cada producto y cada suma, así que
  da exactamente lo mismo que el bucle de filas con `acumular`, en `scar run` y en
  el binario. En el binario va por mosaicos de 4 x 16 en registros, sobre una
  franja de `b` copiada seguida que queda en la caché L2, con los vectores de
  GCC/clang (AVX con `-march=native`). Medido con 1024 x 1024 en `f32`, en una
  máquina virtual de 2 núcleos sobre el Ryzen 5 5600X: 61 GFLOPS con una tarea
  (el bucle con `acumular`: 28) y 117 con dos. Largos que no calzan, o `c`
  pisándose con `a` o con `b`, son un panic. Ejemplos `392_` a `392c_`, libro §6.2.
- **Decimales en binario.** `bits_f32(x) -> u32` y `f32_de_bits(u) -> f32` (y
  `bits_f64` / `f64_de_bits` con `u64`): los bits de un decimal tal cual, y de
  vuelta, exactos también con `-0.0`, `inf` y los `nan` de señal (el intérprete
  los arma a mano, porque un `float` de Python los volvería silenciosos).
  `f.write_f32(v)` y `f.read_f32(n)`: un `Vec<f32>` entero en un archivo, 4 bytes
  por número en little endian, copiado de a bloques; `read_f32` da un `Err` si el
  archivo termina a mitad de un número. Para guardar los pesos de una red.
  Ejemplos `390_` y `391_`, libro §11.1 y apéndice A.
- **`lib/tensor`**: matrices de `f32` para redes: `producto`, `transponer`,
  `softmax_filas`, `rmsnorm_filas`, `tanh_f32`, `sigmoide_f32`, `exp_f32`,
  `exp_todo`, `suma_f64`, `maximo` y `posicion_maximo`. `tanh` no es una función
  incorporada (ese nombre ya lo usan `lib/neuronalgames`, `lib/autodiff` y el
  ejemplo 99), así que va acá, calculada en f64 a partir de `exp`. Pruebas en
  `pruebas/lib_tensor.scar`, ejemplo `393_`.

## 0.5.1

Solo un arreglo, sobre la 0.5.0. No trae nada nuevo del lenguaje.

### Arreglos

- **Con tareas livianas, el deadlock se confirma antes de declararlo.** El
  planificador declaraba el deadlock con una sola mirada: todos los trabajadores
  dormidos, las colas vacías y una tarea esperando un canal. Con más hilos que
  núcleos, el sistema puede suspender a un trabajador en medio de un traspaso, y
  esa foto podía mostrar un instante que no era un deadlock: un programa
  correcto, con tareas que conversan con `main` en cada paso, moría con
  "deadlock" muy de vez en cuando (una vez cada varios cientos de corridas, con
  dos programas a la vez en una máquina de 2 núcleos). Ahora se confirma, como
  con `SCAR_TAREAS=hilos`: la primera mirada que ve todo detenido anota la hora
  y cuántas tareas habían corrido, y el deadlock se declara solo si una segunda
  mirada, al menos 20 ms después, ve lo mismo sin que haya corrido ninguna
  tarea. Un deadlock de verdad se sigue informando, unos 50 ms más tarde que
  antes.

## 0.5.0

### Nuevo

- **`Compartida`: una tabla de números que comparten varias tareas.**
  `compartida_nueva(n)` crea `n` números `u64` en cero; `t.leer(i)`,
  `t.poner(i, x)`, `t.largo()` y `t.clonar()`. Pasarla a `spawn` o guardarla en
  un campo de struct no la copia: todas las tareas ven la misma memoria, y se
  libera cuando la suelta la última. Cada lectura y escritura es atómica (de 64
  bits, sin orden entre números distintos), así que sirve para una tabla de
  transposición compartida como la de Lazy SMP en un motor de ajedrez: se guarda
  `[clave ^ dato, dato]` y una entrada mezclada se descarta sola al leer. Es el
  único tipo compartido a propósito y solo guarda números. Fuera de rango es un
  panic (sin revisar con `--rapido`). Todavía no puede ir adentro de un `Vec`,
  `Map`, `Option` o canal, y una `task` no la devuelve (libro, §9.8).
- **Cuentas de una red NNUE con SIMD.** `a.copiar(b)` (cada `a[i]` queda en
  `b[i]`, los dos del mismo largo) y `a.punto_crelu(w, tope)` (la suma exacta de
  `clamp(a[i], 0, tope) * w[i]`; `Vec<i16>` da `i32` y `Vec<i32>` da `i64`;
  panic si `tope` es negativo o si el resultado no cabe). Con los pedazos
  `acc[d..d + n]`, el rango se revisa una vez al entrar. En el binario,
  `acumular` de `i16`, `u8` e `i32` va de una pasada sin saltos por elemento
  (antes revisaba cada uno adentro del bucle) y `punto_crelu` de `i16` suma por
  bloques que caben en 32 bits: con `-march=native` salen con AVX2
  (`vpaddw`, `vpmaddwd`). Medido con un acumulador de 1024 `i16`, restar y sumar
  una columna y la salida: unas 10 veces más rápido que el mismo cálculo con
  `acc[i] = acc[i] + w[i]`. Un desborde de `acumular` sigue siendo un panic en
  el mismo elemento que en `scar run` (con `--rapido`, da la vuelta). Ejemplos
  `384_` a `384d_`, libro §6.
- **AVX2 de a 16 elementos también con gcc.** `acumular` (con `k = 1` y
  `k = -1`) y `punto_crelu` de `i16` van con intrínsecos AVX2 cuando el
  procesador los tiene, sea clang o gcc el que compila, y con el bucle de C de
  siempre si no: dan exactamente lo mismo (cuentas enteras exactas). Y si no hay
  clang, `scar build` usa `gcc -O3 -march=native` (antes `cc -O2`, sin AVX2):
  restar y sumar una columna de 1024 `i16` y la salida, 2 millones de veces,
  pasó de 4,6 s a 0,34 s sin clang.
- **`t.poner_par(i, a, b)` y `t.buscar_par(i, a)` de una `Compartida`:** los dos
  números de un par (`i` par) se escriben y se leen de una vez (`buscar_par` da
  `Some(t[i + 1])` si `t[i]` es `a`): una tabla de transposición sin la cuenta
  `clave ^ dato` ni entradas mezcladas. En x86 con AVX, una instrucción de 16
  bytes; si no (o con TSan), un candado corto. La tabla queda alineada a 16.
  Ejemplos `388_` y `388b_`, libro §9.8.
- **`fijar_nucleo(k)`:** la tarea que la llama corre siempre en el núcleo `k`.
  Con tareas livianas queda en un trabajador propio, como main en el 0 (nadie
  se la roba), y ese hilo, fijo en el núcleo; con `SCAR_TAREAS=hilos`, su hilo.
  Los hilos que se crean después no heredan el núcleo de quien los crea. Es un
  pedido: en `scar run` no hace nada. Ejemplo `389_`, libro §9.8.
- **`fijar_nucleo_libre()`:** como `fijar_nucleo`, pero elige un núcleo que
  ninguna otra tarea ni otro proceso tenga (un archivo de bloqueo con `flock`
  por núcleo, `/tmp/scar-nucleo-<n>.lock`, que el sistema suelta cuando el
  proceso termina, aunque sea por un kill) y dice cuál, o -1. Para un banco con
  varios motores, cada uno en su proceso: con `fijar_nucleo(k)` todos pedían los
  mismos. Cuando una tarea fijada termina, su núcleo queda libre y el hilo de su
  trabajador deja de estar fijo (también con `fijar_nucleo`). Una tarea se fija
  en cualquier trabajador libre, no solo en el `1 + k % (n - 1)`.
  Probado con varios procesos a la vez.
- **Arreglado:** un método sobre una `Compartida` recién hecha
  (`compartida_nueva(4).leer(0)`) la dejaba sin soltar.
- **El tipo `i8`** (-128 a 127), con las reglas de `i16`: desbordar es un panic,
  pasa solo a `i16`, `i32`, `i64`, `f32` y `f64`, y `to_i8(x)` al revés. Para
  pesos de 8 bits de una red NNUE: un `Vec<i16>` puede `acumular` un `Vec<i8>`
  (cada peso se ensancha al leerlo) y las filas de `acumular_desde` pueden ser
  `Vec<i8>`; con AVX2 van de a 16. `acumular` sobre un `Vec<i8>` también.
  `test_con_signo.py` prueba los 256 valores; ejemplos `387_` y `387b_`, libro
  §2.4.
- **La jugada de una red NNUE de una pasada.** `d.acumular_desde(o, w1, s1, w2,
  s2, w3, s3)`: `d[i] = o[i] + s1 * w1[i] + s2 * w2[i] + s3 * w3[i]` (lo de
  `copiar` y tres `acumular`, recorriendo la memoria una vez; exacta, y solo el
  resultado tiene que caber). Con AVX2, `i16` y cada `s` en -1, 0 o 1, va de a 16;
  sin `--rapido`, antes revisa de a 8 en 32 bits que todo quepa. Medido en esta
  máquina con `--rapido` (512 `i16`, tres filas): de 1,6 a 2 veces más rápido que
  `copiar` y tres `acumular`. `a.punto_crelu2(wa, b, wb, tope)`: las dos salidas de
  una vez. `v.precargar()` (o de un pedazo): pide a la caché cada línea de 64
  bytes. Ejemplos `386_` a `386c_`; `test_nnue_simd.py` los prueba al azar, con y
  sin AVX2, con `--rapido` y con panics; libro §6.
- **`acumular` de `i16`, `u8` e `i32`, metido en el que llama.** Después de
  786fde5 el motor de ajedrez con `--rapido` quedó más lento (de 2,22 a 2,04 M
  nodos por segundo en un Ryzen 5 5600X): con la versión AVX2, la función
  creció y el compilador dejó de meterla en el que llama, y con un acumulador de
  32 la llamada costaba más que el bucle. Ahora el camino de siempre va
  `always_inline` (con el `k` escrito en la llamada queda solo el bucle de ese
  `k`, y con `--rapido` sin la cuenta del desborde) y lo raro (Vec que se pisan,
  un desborde) en una función fría aparte. Medido con callgrind (compilado para
  Zen 3), las instrucciones de la búsqueda del motor bajaron un 25 % respecto
  de antes de 786fde5.
- **`t.precargar(i)` de una `Compartida`:** le pide al procesador que traiga la
  entrada `i` a la caché (el prefetch de la tabla de transposición de un motor
  de ajedrez); no lee ni cambia nada, en `scar run` no hace nada, y fuera de
  rango es un panic como `t.leer(i)`. Ejemplos `385_` y `385b_`, libro §9.8.
- **`--rapido` saca los chequeos que quedaban en los bucles:** `v[i] = x` de un
  `Vec` de números (el índice), `-x` de `i32`, y `+`, `-`, `*` y `-x` de `i64`
  (dan la vuelta, como los de `i32`). La división por cero sigue siendo un
  panic. Libro §12.4.

## 0.4.1

Solo arreglos, sobre la 0.4.0. Los encontró un programa de ajedrez escrito entero
en SCAR (con ventana, un motor que piensa en tareas y uno externo por socket). No
trae nada nuevo del lenguaje.

### Arreglos

- **`main` ya no cambia de hilo con tareas livianas.** Después de esperar un
  canal, un join o un sleep, `main` podía seguir en otro hilo; SDL (y OpenGL)
  exigen el hilo que creó la ventana, y con GPU la ventana dejaba de dibujarse.
  Ahora `main` corre siempre en el hilo del proceso: ya no hace falta
  `SCAR_TAREAS=hilos` para un programa con ventana y tareas. Una tarea que
  espera en C (una extern fn, un socket, un archivo) ya no puede dejar a `main`
  sin su hilo.
- **Un `str` prestado que se pasa a `spawn`** (`fn empezar(ruta: str) { spawn
  t(ruta) }`) ya no se libera mientras la tarea lo usa: la tarea recibe su
  propia copia. Antes era un use-after-free en el binario.
- **Sacar un campo del dato de un `match`** (`match v.get(i) { Some(s) =>
  f(P { e: s.e }) }`) ya no libera ese campo dos veces: sale de `s` sin copiar.
  Después de eso, el `Option` del `match` queda movido (si es una variable
  `match o`, usar `o` otra vez es un error de compilación, como al mover `s`
  entera); antes el intérprete veía el mismo `Vec` en los dos lados.
- Con `SCAR_TAREAS=hilos`, un programa con tareas ya no pierde 768 bytes al
  terminar.
- **Un `Result` que se descarta se libera.** `dame(i)` suelto, con `dame` que
  devuelve `Result<str>`, perdía el texto de adentro en el binario (un bloque por
  llamada). Lo mismo con `Result<Vec<T>>`, `Result` de un struct y los métodos
  que dan un `Result` nuevo (`f.read_all()`, `s.read()`). Ahora se libera igual
  que si se hubiera guardado en un `let` sin usarlo.

## 0.4.0

Los números de todos los tamaños, los pedazos que se guardan, se devuelven y se
recorren, y tareas más livianas: 100.000 vivas a la vez sin tocar la configuración
del sistema. Todo programa que corría en 0.3.0 sigue corriendo e imprimiendo lo
mismo; lo único que deja de compilar es usar como valor algo que no devuelve nada
(abajo, en Arreglos), que antes daba un binario que no compilaba. La variable para el tamaño de las
pilas ahora es `SCAR_PILA_KB` (antes `SCAR_PILA_TAREA_KB`).

### Números

- **Nuevo: `u8`**, un entero de 0 a 255 para bytes crudos (archivos binarios, red,
  píxeles). Un `Vec<u8>` ocupa un byte por elemento. Un número escrito toma el tipo
  `u8` donde se espera uno (`let b: u8 = 200`, `b + 55`) y tiene que caber; un `u8`
  pasa solo a `i32`, `i64`, `f32` y `f64`, y al revés se pide con `to_u8(x)`.
  Pasarse de 255 o bajar de 0 es un panic, igual en los dos backends; para dar la
  vuelta están `suma_ciclica`, `resta_ciclica` y `mult_ciclica`. Cruza a C como
  `uint8_t`, también un `Vec<u8>` como `uint8_t*` + largo.
- **Nuevo: `u32`**, un entero de 0 a 4.294.967.295 para colores ARGB, hashes, CRC
  y números al azar, en los dos backends y por la FFI (`uint32_t`). Las reglas de
  `u8`: un número escrito toma el tipo, desbordar es un panic, las cíclicas dan la
  vuelta y hay `to_u32(x)`. Un `u8` pasa solo a `u32`, y un `u32` a `i64` y `f64`,
  pero no a `i32` ni a `f32`, donde puede no caber.
- **Nuevo: `u64`**, un entero de 0 a 18.446.744.073.709.551.615 para hashes de
  64 bits, identificadores, tamaños de archivo y generadores como splitmix64, en
  los dos backends y por la FFI (`uint64_t`, también por el worker aislado y en
  una `export fn`). Las reglas de `u8` y `u32`: desbordar es un panic, las
  cíclicas dan la vuelta y hay `to_u64(x)`. Un `u8` y un `u32` pasan solos a
  `u64`; un `u64` no pasa solo a nada (ni a `i64` ni a `f64`), y con un `i32` o un
  `i64` en la misma cuenta es un error que propone convertir uno al otro.
- **Nuevo: `i16`**, un entero de -32.768 a 32.767 para muestras de audio (un WAV
  de 16 bits) y datos de sensores, en los dos backends y por la FFI (`int16_t`,
  también por el worker aislado y en una `export fn`). Las reglas de `i32` en un
  rango más chico: desbordar es un panic, también negar el mínimo, dividirlo por
  -1 o pedir su `abs`; `>>` conserva el signo y hay `to_i16(x)`. Un `u8` pasa solo
  a `i16`, e `i16` pasa solo a `i32`, `i64`, `f32` y `f64`. `Vec<i16>` tiene
  `suma`, `punto`, `acumular` y pedazos. El editor lo colorea como tipo.
- **Nuevo: números en hexadecimal**, `0xFF` y `0xEDB88320`, con cifras 0-9 y
  a-f. Valen lo mismo que el decimal y siguen sus reglas: el tipo sale de dónde
  van, y si no caben es un error. El editor los colorea como números.
- **Un número escrito que no cabe en un `i64` es `u64`** (como uno que no cabe en
  un `i32` es `i64`), y se puede escribir hasta 18446744073709551615 o
  0xFFFFFFFFFFFFFFFF. `let x: i64 = 9223372036854775808` dice que el tipo sería
  `u64`.
- **Las cíclicas aceptan un `u8` con un `u32`** (da `u32`, como una suma).
- **`a.punto(b)` de dos `Vec<u64>`** revisa que la suma quepa en 128 bits, como
  en `i64` (el producto de dos `u64` no cabe en un `__int128` con signo).
- **Nuevo: `f32` cruza a C.** Un `f32` va y vuelve en una `extern fn` como
  `float`, un `Vec<f32>` como `float*` + largo, y también en los campos de un
  struct por valor, en los callbacks y en una `export fn`; con la librería en el
  proceso y en el worker aislado.
- **El editor colorea `u8`, `u32` y `f32` como tipos.**
- **El editor colorea `u64` como tipo.**

### Pedazos y recorrer

- **Nuevo: `for x in v`.** `x` es `v[i]`: un valor si la lista es de números o
  `bool`, y un lugar si es de structs o de listas (`x.campo = 1.0` cambia la
  lista). Mientras dura el bucle, `v` no cambia de largo; el compilador dice qué
  `push` lo impide y dónde. Un elemento struct (`red[i]`, `x`) se presta a una fn
  que no se lo queda.
- **Un pedazo se reasigna:** `let mut p = v[a..b]` y después `p = w[c..d]`. El
  compilador sigue a cuáles listas puede estar mirando.
- **Una fn devuelve un pedazo de un parámetro** (`fn mitad(w: Vec<f32>) ->
  Vec<f32> { return w[0..w.len() / 2] }`): el compilador deduce de cuál, y
  `let p = mitad(w)` es un pedazo de `w`, sin copiar.
- **Un pedazo se guarda adentro de un struct o de un `Vec`**
  (`Capa { w: params[a..b] }`): esa variable sigue las reglas del pedazo. Una fn
  puede devolver algo que guarda pedazos de sus parámetros (una capa, la red
  entera), y lo que devuelve una fn de pedazos se usa directo (`print(mitad(w))`).

### Tipos y tareas

- **Nuevo: `Task<T>` es cualquier tarea que da `T`.** Una lista `Vec<Task<i32>>`
  guarda tareas de distintas clases, y el handle de `spawn` (`Task<i32, a>`) pasa
  solo a `Task<i32>`. `inject_chan` sobre un handle sin nombre revisa al correr si
  la tarea acepta ese canal, y si no, da `Err` (el mismo texto que el intérprete);
  con el nombre, se sigue revisando al compilar. Todo programa que compilaba sigue
  compilando.
- **Arreglo: un struct genérico armado con `vec_new()`, `map_new()`, `None` o `[]`**
  adentro de una fn genérica (`Caja { x: x, items: vec_new() }`) ya no da "T
  inconsistente": esos campos toman su tipo de los demás campos o del tipo anotado
  (`let s: Solo<f32> = Solo { items: vec_new() }`). Y `[]` adentro de una fn
  genérica compila a binario.

### Tareas livianas y memoria

- **Mejora: cada tarea ya no ocupa dos zonas de memoria del sistema.** Las pilas se
  piden de a muchas juntas y sin página de guarda, así que 100.000 tareas vivas
  caben sin subir `vm.max_map_count` (con 2.000 tareas, de unas 4.000 zonas a 65).
  En su lugar, cada función revisa al entrar cuánta pila le queda; en las mediciones
  no se nota. Una recursión sin fin da el mismo panic de siempre, ahora también en
  una librería (`scar build --lib`), donde vuelve como error en vez de tirar al
  programa que la cargó.
- **Cambio: la pila de cada tarea es como la de `main`**, 8 MB (o `ulimit -s` si es
  más), en vez de 1 MB: aguanta recursiones más hondas. Es memoria reservada, no
  usada. La variable para cambiarla es `SCAR_PILA_KB` (antes `SCAR_PILA_TAREA_KB`,
  solo para las tareas) y vale para todas.
- **Mejora: una `extern fn` corre en una pila de C aparte**, así que una librería
  de C que usa mucha pila no se come la de una tarea.

### Archivos y red

- **Nuevo: `.read_u8(n)` en `File` y `Socket`**, que lee bytes directo en un
  `Vec<u8>`; `.read_bytes(n)` sigue igual, con su `Vec<i32>`. `.write_bytes(v)`
  acepta también un `Vec<u8>`.
- **Nuevo: `tcp_listen(0)` y `listener.puerto()`.** Con 0 el sistema elige un
  puerto libre y `.puerto()` dice cuál (-1 si el Listener ya se cerró). Los
  programas de prueba que abrían un servidor y un cliente usaban números fijos,
  y en la CI otra conexión podía tener justo ese número como su puerto de
  salida; ahora usan el 0.
- **Arreglo: un puerto fuera de 0..65535** en `tcp_listen` o `tcp_connect` es un
  `Err` en los dos backends. Antes el intérprete se caía con un error de Python
  y el binario daba la vuelta (70000 escuchaba en 4464).

### Intérprete y herramientas

- **El intérprete es un tercio más rápido** (129,8 s → 87,6 s de CPU en diez
  programas pesados), sin cambiar ninguna salida: resuelve una sola vez por nodo
  lo que antes revisaba en cada evaluación.
- **Las pruebas de GUI ya no se conectan al escritorio.** `SDL_Init` se
  conectaba a D-Bus (los buses de sesión y del sistema) aunque no hubiera
  pantalla; ahora la CI y los scripts de prueba corren sin buses.
- **La tabla de `native/runtime/LEEME.md` se revisa en la CI** (`test_runtime_c`):
  las líneas y las marcas de cada archivo. Estaban desviadas en 53 filas y
  faltaban 5 archivos.

### Arreglos

- **Arreglo: usar como valor algo que no devuelve nada** (`print(v.push(1.0))`,
  `let x = saluda()` con una fn sin `->`, `return saluda()`) ya no pasa el chequeo:
  el compilador dice que eso va solo, en su propia línea. Antes el intérprete
  imprimía `None` y el binario no compilaba.
- **Arreglo: una lista ligada con `Some(f)`** (un `Option` de un `Vec`) era en el
  binario una copia de la cabecera de la lista: si después un `push` la agrandaba,
  se soltaba memoria ya suelta. Ahora `f` es esa misma lista.
- **Arreglo: un número escrito que no entra en un `i32`** (`let a: i32 =
  3000000000`) decía que el valor era `i64` y sugería `to_i32(...)`, que con ese
  número es un panic; ahora dice que no entra y cuál es el rango.
- **El runtime de los sin signo revisa el desborde con `__builtin_add_overflow`**
  y los demás (con `u64` no hay un tipo de C más ancho donde hacer la cuenta).
  `to_i32`, `to_i64`, `to_u8` y `to_u32` de un `u64` lo revisan sin pasar por
  `int64_t`, y los mensajes de panic de los sin signo se imprimen sin signo.
  Para `u8` y `u32` el resultado y los mensajes son los mismos de antes.
- **Arreglo:** el temporal de un argumento de una cíclica o de una conversión
  tomaba el tipo de la firma fija del builtin (lo encontró el fuzzer con `u32`).
- **Los mensajes que nombran tipos** (`suma`, `acumular`, `llenar`, `export fn`,
  conversiones) salen de las familias; varios ya no nombraban `u8`.
- **Arreglo: los mensajes que nombran tipos** (los de los bits y el de un `Vec` que
  cruza a C) salen ahora de las familias de tipos, así que no se quedan viejos.

## 0.3.0

El lenguaje para IA: `f32`, `v[i]`, sumas y productos punto con SIMD, pedazos de
listas sin copiar, y una cinta de derivadas sobre vectores con la que miles de
regiones aprenden a la vez. Todo programa que corría en 0.2.1 sigue corriendo e
imprimiendo lo mismo, con una excepción en `lib/autodiff` (`v_constante`, abajo).

### Números y listas

- **Nuevo: `f32`**, un decimal de 32 bits. Ocupa la mitad que un `f64` y es el
  formato de las GPU y de las librerías de IA. Va en variables, campos de
  struct, datos de un enum, `Vec`, `Map`, `Option`, `Result`, canales, tareas y
  `fn` genéricas con `Numeric`. Un número escrito toma el tipo que se espera
  (`let x: f32 = 0.5`, `x * 2.0`); un `f32` pasa solo a `f64`, y al revés se
  pide con `to_f32(x)`. Cada cuenta se redondea a 32 bits igual en el
  intérprete y en el binario, y `print` muestra las cifras de un `f32` (`0.1`).
  Todavía no cruza a C en una `extern fn`.
- **Nuevo: `v[i]` y `v[i] = x`** sobre un `Vec` de números o `bool`. Leer da el
  elemento sin `Option`, escribir es como `v.set(i, x)`, y un índice que no existe
  es un panic. En el binario es tan rápido como C: un producto punto de un millón
  de `f32` baja de unos 3,1 s con `v.get(i)` a 2,1 s.
- **Nuevo: `v[i]` en un `Vec` de structs o de listas**, como lugar: se leen y
  escriben sus campos de números (`red[i].sesgo = x`), se indexan sus listas
  (`m[i][j]`, matrices como `Vec<Vec<f32>>`) y se llaman los métodos de lista
  (`m[i].len()`, `m[i].push(x)`), sin copiar nada. Sacar el elemento sigue siendo
  con `get` o `replace`.
- **Nuevo: `v.suma()` y `a.punto(b)`** para un `Vec` de `i32`, `i64`, `f64` o `f32`.
  Los decimales se suman en 16 grupos a la vez con un orden que es parte del
  lenguaje, así que el resultado es el mismo bit a bit en el intérprete y en el
  binario, en cualquier máquina; y el binario usa las instrucciones SIMD del
  procesador: un producto punto de un millón de `f32` es unas cinco veces más
  rápido que el mismo loop. Los enteros dan la suma exacta (panic si no cabe).
- **Nuevo: `a.acumular(b, k)`** le suma a cada `a[i]` el `b[i]` por `k`, en su
  lugar. Vale para decimales y para `i32` e `i64` (por ejemplo, para juntar
  histogramas); con enteros cada elemento es exacto, y si no cabe es un panic que
  dice en qué posición.
- **Nuevo: `v.llenar(x)`** deja cada elemento de un `Vec` de números o `bool` en `x`,
  en su lugar, sin cambiar el largo; también sobre un pedazo (`v[a..b].llenar(0.0)`)
  o un lugar (`m[i].llenar(1)`). El binario lo hace de una vez. El valor tiene que
  ser una lectura simple (sin llamadas).

### Pedazos

- **Nuevo: `w[a..b]`, el pedazo de una lista sin copiarlo.** Se lee y se escribe
  como una lista (`p[i]`, `p[i] = x`, `len`, `suma`, `punto`, `acumular`, `llenar`,
  otro pedazo) y lo que se le escribe queda en la lista original:
  `w[f * n..f * n + n].punto(x)` es una fila de una matriz.
- **Un pedazo se pasa a una función** que no le cambia el largo: `relu(w[3..6])`
  cambia esa parte de `w` en su lugar, y una función recursiva se puede pasar sus
  dos mitades. Si la función hace `push` sobre ese parámetro (o se lo pasa a otra
  que lo hace), el compilador lo rechaza y dice dónde.
- **Un pedazo se guarda en una variable**, `let fila = w[a..b]`. Mientras se usa, la
  lista no puede cambiar de largo (el compilador dice qué pedazo lo impide y dónde
  se tomó); después de la última línea que lo nombra, vuelve a ser libre.
- **Pedazos de una lista de structs, de textos o de listas**, `red[a..b]`,
  `m[1..3]`: esas capas o esas filas, no copias. Por el pedazo se lee y se escribe
  (`p[i].campo`, `p[i].pesos.push(x)`, `p.set(i, otra)`), y el compilador lo sigue:
  mientras se usa un pedazo de una fila, esa fila no cambia de largo ni se cambia
  por otra, se la nombre como `m[0]` o como `p[0]`.

### Préstamos

- **Cambio: un `Vec` o un `Map` pasado a una fn se presta**, como un struct: quien
  llama lo sigue teniendo después y ve lo que la fn le cambió (`agrega(v, 10)`).
  Solo se mueve si la fn se queda con él (lo devuelve, lo guarda en otro lado, lo
  manda a una task...), y el error dice por qué. Las task y las fn genéricas siguen
  recibiéndolo movido. Todo programa que compilaba sigue compilando e imprimiendo
  lo mismo. También se puede pasar `m[i]` o `p.lista` a una fn que lo presta.
- **Cambio: una función guardada en una variable también presta** los `Vec` y los
  `Map`, como si la llamaras directo. Por eso no se puede guardar como valor una
  función que se queda con lo que recibe; el error dice cuál parámetro y por qué.
- **Arreglos: cuatro formas de leer memoria ya soltada en el binario** con dos
  argumentos que eran el mismo `Vec`: `g(v, v)` cuando `g` toma un pedazo de un
  parámetro y agranda el otro; `f(m[0][0..2], m)` cuando `f` cambia una fila de
  `m`; `f(m[0], m)` cuando `f` agranda `m`; y `f(m, m)` cuando `f` toma un pedazo de
  una fila del primero y agranda una fila del segundo. Ahora el compilador las
  rechaza y dice por qué (el intérprete no las notaba). Y `f(c.pesos, c.sesgos)`
  ya no se rechaza por error: son dos listas distintas.
- **Arreglo: un argumento que es un campo de otro**, con una fn que reemplaza ese
  campo, podía dar otra salida en el binario (o leer memoria ya soltada si se
  reemplazaba el struct entero). Ahora se rechaza.
- **Arreglos del binario:** no compilaban un pedazo de un `Vec<bool>`,
  `m.push(vec_new())` en un `Vec` de `Vec` (o de `Map`), ni un campo prestado junto
  con un pedazo suyo en la misma llamada (`f(c.pesos, c.pesos[0..2])`).

### IA nativa (`lib/autodiff`)

- **Nuevo: la cinta de vectores**, en `f32` (`cinta_v` y las funciones `v_`): cada
  valor es un `Vec<f32>` entero o una matriz, y cada operación (suma, producto,
  matriz por vector, tanh, sigmoide, relu, error cuadrático...) es un solo nodo.
  Entrenar una red es de 5 a más de 20 veces más rápido que con la cinta de números
  en `f64`, con hasta 6 veces menos memoria.
- **Los pesos de una red viven en la cinta**: `v_parametro` los declara una sola
  vez, `v_reiniciar` bota lo calculado entre un paso y otro sin tocarlos, y
  `v_aprender` los actualiza en su lugar. Da exactamente lo mismo que volver a
  cargarlos en cada paso (eso sigue funcionando), sin copiarlos.
- **La cinta no arma el gradiente de una matriz que se usa una sola vez**: lo
  calcula fila por fila con las mismas cuentas, y **reusa sus vectores de un paso a
  otro**. Da exactamente lo mismo, con menos memoria y menos recorridos.
- **Cambia:** `v_constante` ya no lleva derivada (`v_gradiente` de una constante da
  una lista vacía); para la derivada respecto de una entrada se usa `v_variable`.
- **Un cerebro de miles de regiones** (capítulo 18 del libro): cada región es una
  tarea con su red y su cinta, alimentada por canales con tope. En un Ryzen de 12
  hilos, con 1.000 regiones de 256 x 256, cada muestra cuesta unos 8 µs y cada
  región 0,40 MB; con tareas livianas, 100.000 regiones chicas vivas pesan 1,3 GB.

### Memoria

- **Más rápido:** un struct que se suelta deja su bloque en una lista del hilo y
  el próximo struct del mismo tamaño lo reusa, sin pedirle memoria al sistema
  (los textos ya lo hacían). La lista tiene un tope y lo que sobra vuelve al
  sistema, así que la memoria de un programa que corre mucho no sube. Cada
  struct se sigue soltando en el mismo momento: no hay recolector de basura.
- **Más rápido y más parejo con tareas:** los buffers de los `Vec` también salen
  de esas listas, en vez de ir a `malloc`/`realloc`/`free` del sistema. En un
  programa con dos regiones que aprenden eran unos 23 millones de llamadas al
  sistema por corrida, y la pelea entre hilos dentro de `malloc` lo hacía tardar
  el doble o el triple en algunas corridas; ahora son unas 11.000 y tarda siempre
  lo mismo.
- **Más rápido cuando una tarea arma datos y otra los suelta:** lo que una lista
  del hilo no puede guardar pasa en lotes a un depósito común, y otro hilo lo
  toma de ahí en vez de pedirle memoria al sistema. Con un productor y un
  consumidor en hilos distintos eran 8 millones de llamadas al sistema por
  corrida; ahora son unas 1.900, y la memoria sigue acotada.

## 0.2.1

Solo arreglos; el lenguaje no cambia: todo programa que corría en 0.2.0 corre
igual.

- **Arreglo: un falso deadlock con tareas livianas.** Con dos trabajadores, un
  programa que se pasa valores paso a paso entre tareas podía terminar en
  "deadlock" sin estarlo (cerca de 1 de cada 8 corridas): el detector no veía una
  tarea que otro trabajador acababa de tomar para correrla.
- **Arreglo: con `SCAR_TAREAS=hilos`, miles de tareas esperando ya no ahogan al
  sistema.** Cada una se despertaba cada 250 ms para mirar si había un deadlock:
  4.000 tareas esperando gastaban cerca de medio segundo de procesador por cada
  segundo sin hacer nada, y con 10.000 un programa que ahora termina en unos 3 s
  tardaba de 7 s a más de un minuto (medido en una máquina de 2 núcleos). Ahora
  vigila una sola y las demás duermen hasta que pasa algo; un deadlock con miles
  de tareas se sigue informando en cerca de un segundo.

## 0.2.0

Tareas livianas. El lenguaje no cambia: los programas se escriben igual. Lo
único que puede notarse es el formato de `print` (ver el último punto).

- **Tareas livianas:** muchas tareas en pocos hilos, uno por núcleo, como en
  Go o Erlang. Cada `spawn` deja de ser un hilo del sistema. Los programas se
  escriben igual, y cancelación, panics, deadlocks, `sleep`, archivos, red y
  las `extern fn` se comportan igual; una tarea pegada en C no frena a las
  demás, y un deadlock se detecta al instante. Medido en un Ryzen de 12
  hilos contra un hilo por tarea: pasar un mensaje por una cadena de tareas
  30 a 37 veces más rápido, crear tareas 20 veces, 8 veces menos memoria
  por tarea viva (9,8 kB contra 78,9), 100.000 tareas a la vez con 86 MB en
  vez de 7,3 GB, y los canales con buffer 3 a 4 veces más rápidos; una ida
  y vuelta entre dos tareas queda igual.
  `SCAR_TAREAS=hilos` vuelve a un hilo por tarea.
- **Arreglo:** cuando el sistema no da más hilos (o, con tareas livianas, no
  hay memoria para la pila), `spawn` es un panic con la causa en vez de un
  falso "probable deadlock" a los 8 s.
- **Nuevo:** `scar build` en Windows con MinGW-w64 (sale un `.exe`, con los
  `.dll` de las librerías de SCAR al lado). `python construir_nativas.py`
  compila las librerías nativas en Windows y en Linux. En Linux nada cambia.
  En Windows cada tarea sigue siendo un hilo. Aporte de [ManiacPC](https://github.com/ManiacPC).
- **Nuevo:** un motor raycaster estilo DOOM escrito en SCAR, en `juegos/`
  (`paso1` a `paso5_mundo.scar`, explicado en `juegos/ENGINE.md`): paredes con
  textura, antorchas, cielo con ciclo de día y noche, WASD y ratón. Aporte de
  [ManiacPC](https://github.com/ManiacPC).

- **Arreglo:** una fn que devuelve el dato de un `match` sobre un `Result`
  (`Ok(r) => { return r }`) perdía memoria en el binario cuando se la llamaba con
  valores recién armados (`hmac_sha256(t("k"), t("m"))` en `lib/codigos`).
- **Arreglo:** `print(Ok(q)?)` perdía `q` en el binario, y `let r = Ok(q)?` daba
  un error de "se movió" que no correspondía.
- **Arreglo:** una `extern fn` con el nombre de una función de la libc y otra
  firma (`extern "C" fn strlen(s: str) -> i64`) no compilaba a binario.
- **Cambio de salida:** `print` muestra lo que va dentro de una lista, un mapa,
  un `Some`/`Ok`/`Err` o un struct tal como se escribe en SCAR: `[true, false]` en
  vez de `[True, False]`, y los textos siempre entre comillas dobles
  (`Some("hola")`, `{"a": 1}`, `P(nombre="Ana")`) en vez de las simples de Python.
  Un programa que compara su salida con texto guardado puede necesitar ajustarse.

## 0.1.1

Arreglos y velocidad; el lenguaje no cambia: todo programa que corría en 0.1.0
corre igual.

- **Arreglo:** `scar check` aceptaba tipos que no existen (`Vec<NoExiste>`,
  `Option<Optoin<i32>>`): el intérprete los corría y `scar build` recién fallaba
  al generar C. Ahora es un error de tipo, que sugiere el nombre parecido
  (`¿quisiste decir 'Option'?`).
- **Rendimiento: canales mucho más rápidos.** Una tarea que espera un mensaje
  (o lugar en un canal lleno) prueba unos microsegundos si llega antes de
  dormirse, porque dormir y despertar un hilo cuesta mucho más; mientras
  espera mira un aviso del canal, sin tomar su candado, para no estorbar al
  que manda. Un canal de números, textos o listas además reusa los nodos de
  su cola en vez de pedir memoria por cada mensaje. Medido en un procesador
  de 12 núcleos, contra 0.1.0 y en la misma sesión:

  | prueba | 0.1.0 | 0.1.1 |
  |---|---|---|
  | ida y vuelta entre dos tareas | 8.1 µs | 0.26 µs (31 veces más rápido) |
  | flujo por un canal acotado | 6.8 M msj/s | 11.6 M msj/s (+71 %) |
  | flujo por un canal sin límite | 7.0 M msj/s | 8.9 M msj/s (+28 %) |
  | varias tareas mandando a una | 0.60 M msj/s | 0.86 M msj/s (+43 %) |
  | un grupo de trabajadores | 0.57 M msj/s | 0.74 M msj/s (+29 %) |
  | anillo de tareas | 4.8 µs por salto | igual |
  | mensajes con texto (structs) | 2.69 M msj/s | 2.61 M msj/s (−3 %) |

  El −3 % es el precio de esperar despierto: cuando el que manda es el lento,
  las dos tareas están en núcleos distintos y nadie espera respuesta, el
  receptor se lleva cada mensaje apenas llega en vez de juntar varios. En el
  mismo núcleo esa prueba sale 70 % más rápida. El giro se adapta solo en cada
  canal, no gira si hay más tareas que núcleos, y se ajusta o apaga con la
  variable de entorno `SCAR_GIRO` (máximo en microsegundos; `0` lo apaga y
  vuelve casi a la conducta de 0.1.0).
- **Pruebas:** `./pruebas/correr.sh` también revisa 44 programas que rompen
  una regla del lenguaje (mover dos veces, compartir memoria entre tareas,
  tipos que no existen...): `scar check` tiene que rechazarlos, con el mensaje
  correcto.

## 0.1.0 — alfa

Primera versión pública.

- El lenguaje: tipos `i32`, `i64`, `f64`, `bool`, `str`; `struct`, `enum` y
  `match`; `Option`, `Result` y el operador `?`; `Vec`, `Map` y literales
  `[a, b, c]`; `if` como expresión, `while`, `for`, `break`, `continue`;
  genéricos (`struct<T>`, `fn<T>`) y funciones como valor; módulos con `use`.
- Tareas y regiones: `task`, `spawn`, `join`, canales `Chan<T>`, cancelación y
  panics en cascada, detección de deadlocks; una tarea es dueña de su memoria y
  la libera al terminar, sin recolector de basura.
- Dos maneras de correr, con la misma salida: `scar run` (intérprete) y
  `scar build` (compila a C y a un binario nativo).
- Interoperar con C (`extern`) y exportar una librería que se llama desde C o
  Python (`scar build --lib`).
- Herramientas: `scar fmt`, `scar check` y un servidor LSP para editores.
- La librería estándar (`lib/`): 35 librerías, entre ellas texto, colecciones,
  JSON, CSV, fechas, matemática y álgebra, señales, gráficos, interfaces
  gráficas (`gui`, con SDL2), web y HTTPS, derivadas automáticas (`autodiff`) y
  redes neuronales.
- El libro de SCAR (`libro/`), con 17 capítulos y un programa por capítulo en
  `ejemplos/`.

Qué incluye y qué no, en detalle: `SCAR_0.1.0.md`.
