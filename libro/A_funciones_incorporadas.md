# Apéndice A. Funciones incorporadas

Estas son las funciones que el lenguaje trae sin declarar nada: 46, las mismas
en el intérprete y en el binario. Los métodos (de `Vec`, `Map`, `str`, `Chan`,
`File`…) no están acá: se describen en el capítulo de cada tipo.

**Los nombres están reservados.** Ninguno de estos 46 nombres puede usarse para
algo que se pueda llamar: una `fn`, una `task`, una `extern fn`, o un parámetro o
variable de tipo `fn`. El compilador lo rechaza:

```scar-error
fn len(x: i32) -> i32 {
    return x
}

fn main() {
    print(len(3))
}
```

```
ERROR DE TIPO: 'len' es una función builtin: una fn no puede llamarse así (elige otro nombre) (línea 1)
```

Una variable común con uno de estos nombres sí está permitida (`let len = 3`),
porque no se puede llamar: `len` es la variable y `len(...)` es la función.

Fuera de estos nombres, cualquiera sirve, también uno que en C ya es otra cosa:
una variable `printf`, un struct `FILE` con un campo `int`. El compilador nunca
escribe tus nombres tal cual en el C que genera, así que no chocan con nada de C.

`print(...)` no está en la lista porque no es una función: es una palabra del
lenguaje, que acepta cualquier cantidad de valores de cualquier tipo.

`eprint(...)` es lo mismo, con los mismos argumentos y el mismo formato, pero
escribe en la salida de errores (stderr). Sirve para avisos, como el avance de una
corrida larga, que no ensucian la salida normal cuando esta va a un archivo:
con `scar run informe.scar > informe.txt`, lo de `print` queda en el archivo y lo
de `eprint` se ve en la terminal. Antes de escribir vacía la salida normal, así que
con `> todo.txt 2>&1` las líneas quedan en el orden en que se imprimieron; y cada
llamada escribe su línea entera de una vez, así que dos tareas no mezclan sus
líneas (lo mismo vale para `print`). Un ejemplo:

```scar
fn main() {
    let total = 3
    for i in 0..total {
        eprint("aviso: vuelta", i + 1, "de", total)   # a la terminal
        print("resultado", i * 10)                    # al archivo, con > informe.txt
    }
}
```

## A.1 Números

| Función | Qué hace |
|---|---|
| **las diez que siguen** | de un `f32` dan un `f32`; de cualquier otro número, un `f64`. En `f32`, `sqrt`, `floor`, `exp`, `ln`, `sin`, `cos` y `pow` dan el más cercano al valor exacto y corren en una `gpu fn` |
| `sqrt(x) -> f64` | raíz cuadrada; de un negativo da `nan` |
| `sin`, `cos`, `tan`, `atan` `(x) -> f64` | trigonometría, en radianes |
| `exp(x) -> f64` | e elevado a x; si no entra, `inf`. Con redondeo correcto (el `f64` más cercano al valor exacto) y sin depender del sistema: da los mismos bits en `scar run`, en el binario y en la GPU, en Linux o en Windows |
| `ln(x) -> f64` | logaritmo natural; `ln(0.0)` es `-inf`, de un negativo `nan`. Con redondeo correcto, como `exp` |
| `log10(x) -> f64` | logaritmo en base 10 (mismas reglas que `ln`) |
| `pow(x, y) -> f64` | x elevado a y |
| `floor(x) -> f64` | redondea hacia abajo: `floor(-2.5)` es `-3.0` |
| `abs(x) -> el tipo de x` | valor absoluto; de un entero es exacto, y el del entero más chico (que no tiene positivo) es un panic |
| `min(a, b)`, `max(a, b)` | el menor / mayor; el tipo sigue la regla de una suma (`i32` con `i64` da `i64`); con NaN devuelven el primero |
| `to_i32(x) -> i32` | de un `f64` o un `f32`, trunca hacia cero (`3.99` → 3, `-3.99` → -3); de un `i64`, un `u32` o un `u64`, lo deja igual si cabe; de un `u8` o un `i16`, siempre cabe; `nan` o un valor que no entra en `i32` es un panic |
| `to_i64(x) -> i64` | de un `i32`, un `i16`, un `u8` o un `u32`, siempre cabe; de un `u64`, lo deja igual si cabe; de un `f64` o un `f32`, trunca hacia cero; `nan` o un valor que no entra es un panic |
| `to_f64(n) -> f64` | convierte un `i32`, un `i64`, un `i16`, un `u8`, un `u32`, un `u64` o un `f32` a `f64` (un `i64` o un `u64` de más de 2^53 puede perder precisión) |
| `to_f32(x) -> f32` | redondea un `f64` al `f32` más cercano (lo que no cabe es `inf`), o convierte un entero |
| `to_u8(x) -> u8` | de un entero, lo deja igual si está entre 0 y 255; de un `f64` o un `f32`, trunca hacia cero (`99.9` → 99); lo que no cabe, o `nan`, es un panic |
| `to_u32(x) -> u32` | lo mismo que `to_u8`, de 0 a 4.294.967.295 |
| `to_u64(x) -> u64` | lo mismo que `to_u8`, de 0 a 18.446.744.073.709.551.615 |
| `to_i16(x) -> i16` | lo mismo que `to_u8`, de -32.768 a 32.767 |
| `to_i8(x) -> i8` | lo mismo que `to_u8`, de -128 a 127 |
| `bits_f32(x: f32) -> u32`, `f32_from_bits(u: u32) -> f32` | los 32 bits de un `f32` tal cual (IEEE 754), como `u32`, y de vuelta: `bits_f32(1.0)` es `0x3F800000`. El viaje de ida y vuelta conserva los bits exactos, también con `-0.0`, `inf` y cada `nan` (§11.1) |
| `bits_f64(x: f64) -> u64`, `f64_from_bits(u: u64) -> f64` | lo mismo con los 64 bits de un `f64` |
| `wrapping_add(a, b)`, `wrapping_sub(a, b)`, `wrapping_mul(a, b)` | la cuenta de dos enteros sin signo (`u8`, `u32` o `u64`; con dos de distinto tipo, el más ancho: un `u8` con un `u32` da `u32`) dando la vuelta en vez del panic de desborde: en `u8`, `wrapping_add(200, 100)` es 44 y `wrapping_sub(3, 5)` es 254 |
| `rand() -> f64` | número al azar en [0, 1), el mismo generador en los dos backends |
| `seed(n: i32)` | fija la semilla de `rand()` de la tarea actual (las tareas que cree después derivan la suya de esta) |

Todas siguen las reglas de `f64` (IEEE 754): un resultado fuera de rango es
`inf` o `nan`, no un error. Los operadores están en §2.3 y las conversiones en
§2.4.

## A.2 Texto

| Función | Qué hace |
|---|---|
| `len(s: str) -> i32` | cantidad de caracteres (no de bytes): `len("ñandú")` es 5 |
| `to_str(x) -> str` | un `i32`, `i64`, `u8`, `u32`, `f64`, `f32`, `bool` o `str` como texto, igual que lo imprime `print`: `to_str(2.5)` es `"2.5"` |
| `chr(n: i32) -> str` | el carácter de código Unicode `n`: `chr(8364)` es `"€"` (§7.3) |
| `ord(s: str) -> i32` | el código del primer carácter: `ord("€")` es 8364 |
| `int(s: str) -> Result<i32>` | texto a entero: `Ok(42)`, o `Err(...)` si no es un número; acepta espacios al principio y al final y un signo; fuera de `i32` es `Err` |
| `int64(s: str) -> Result<i64>` | lo mismo, con el rango de `i64` |

## A.3 El programa y el tiempo

| Función | Qué hace |
|---|---|
| `arg(i: i32) -> Option<str>` | el argumento número `i` del programa, desde 0 (§1.6) |
| `pin_core(k: i32)` | la tarea que la llama corre siempre en el núcleo `k` del procesador (capítulo 9); en `scar run` no hace nada |
| `pin_free_core() -> i32` | como `pin_core`, en un núcleo que ninguna otra tarea ni otro programa tenga; da cuál, o -1 si no queda ninguno (en `scar run`, -1) |
| `cpu_count() -> i32` | los núcleos que el programa puede usar (los mismos que reparte entre las tareas); al menos 1 |
| `now() -> f64` | segundos de un reloj monotónico: sirve para restar dos lecturas y medir una duración, no como fecha |
| `sleep(s: f64)` | espera `s` segundos (admite fracciones); si la tarea se cancela, se despierta |
| `panic(m: str)` | termina la tarea con el mensaje `m`, en cascada hasta `main` (código de salida 1); cuenta como salida para "todos los caminos terminan en `return`" (§5.8) |

## A.4 Colecciones y canales

| Función | Qué hace |
|---|---|
| `vec_new() -> Vec<T>`, `vec_new(cap)` | un `Vec` vacío; `cap` reserva lugar de antemano (capítulo 6) |
| `map_new() -> Map<K,V>` | un `Map` vacío (§6.5) |
| `chan_new() -> Chan<T>`, `chan_new(cap)` | un canal; con `cap > 0`, `send()` espera si está lleno (§9.3) |
| `inject_chan(t, c) -> Result<()>` | entrega un canal a una `task` que ya está corriendo (§17.4) |
| `accept_chan() -> Option<Chan<T>>` | dentro de esa `task`, recoge el canal sin esperar (§17.4) |
| `shared_new(n) -> Shared` | `n` números `u64` en cero que ven todas las tareas que la tienen: `t.get(i)`, `t.set(i, x)`, `t.len()`, `t.clone()` (§9.8) |
| `gpu_open() -> Result<Gpu>` | la tarjeta gráfica para calcular (una dueña a la vez; sin tarjeta, la CPU con los mismos bits): `g.zeros(n)?`, `g.upload(v)?`, `g.download(x)?`, `g.accumulate_product(...)`, `g.close()` (§17.6) |
| `gpu_open_cpu() -> Result<Gpu>` | la misma `Gpu`, que calcula en la CPU aunque haya tarjeta (§17.6) |

Estas cinco no tienen argumentos de los que se pueda deducir `T`: el tipo sale
de lo que espera el lugar donde se usan: la anotación del `let`
(`let v: Vec<str> = vec_new()`), el campo de struct al que se asignan o el
parámetro que las recibe. Si nada lo dice, `T` es `i32`. Un `Vec` con valores
conocidos se arma más corto con un literal: `[1, 2, 3]` (§6.1).

## A.5 Entrada y salida

| Función | Qué hace |
|---|---|
| `file_open(ruta: str, modo: str) -> Result<File>` | abre un archivo (§11.1) |
| `tcp_connect(host: str, puerto: i32) -> Result<Socket>` | conexión TCP (§11.3) |
| `tcp_listen(puerto: i32) -> Result<Listener>` | escucha en un puerto TCP; con 0, en uno libre que elige el sistema, y `listener.port()` dice cuál (§11.3) |
| `pipe_new() -> Pipe` | un pipe del sistema operativo, con un extremo para escribir y otro para leer |
| `read_pipe(fd: i32) -> Result<str>` | lee de un pipe, con su propio límite de tiempo (§11.4); un descriptor que el programa no tiene es un panic |
