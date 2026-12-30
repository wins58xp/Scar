# Apéndice C. Mensajes de error comunes

SCAR revisa el programa entero antes de correrlo. Si encuentra un error, dice
en qué línea está, la muestra con una flecha y no ejecuta nada. Este apéndice
junta los mensajes que más vas a ver, qué los causa y cómo se arreglan. Los
mensajes aparecen igual con `scar check`, `scar run` y `scar build`.

## C.1 Antes de correr

### `variable no declarada: 'total'`

```scar-error
fn main() {
    print(total)
}
```

El nombre no existe en ese lugar: no tiene un `let` antes, está mal escrito, o
se declaró dentro de otro bloque (`{ }`) que ya se cerró. Cada variable vive
desde su `let` hasta el `}` del bloque donde nació (§2.1).

### `no se puede asignar a 'n': 'n' no es mut`

```scar-error
fn main() {
    let n = 1
    n = 2
}
```

```
ERROR DE TIPO: no se puede asignar a 'n': 'n' no es mut: declárala con 'let mut n = ...' (línea 3)
```

Una variable que cambia se declara con `let mut` (§2.1).

### `se anotó i32 pero el valor es de tipo f64`

```scar-error
fn main() {
    let x: i32 = 2.5
}
```

```
ERROR DE TIPO: 'x': se anotó i32 pero el valor es de tipo f64 (convierte con to_i32(...), que trunca hacia cero) (línea 2)
```

SCAR no convierte solo entre números cuando se puede perder algo: un `f64` no
pasa a `i32` sin que lo digas. El mensaje sugiere la conversión que hace falta
(§2.4).

### `la condición de 'if' debe ser bool`

```scar-error
fn main() {
    let x = 5
    if x {
        print("sí")
    }
}
```

Un número no es verdadero ni falso: escribe la comparación que quieres
(`if x != 0`).

### `'double' espera 1 argumento(s), se dieron 2`

```scar-error
fn double(x: i32) -> i32 {
    return x * 2
}

fn main() {
    print(double(1, 2))
}
```

La llamada no coincide con la firma de la función.

### `puede llegar al final sin 'return'`

```scar-error
fn sign(n: i32) -> str {
    if n > 0 {
        return "positivo"
    }
}

fn main() {
    print(sign(3))
}
```

```
ERROR DE TIPO: 'sign' declara que devuelve str pero puede llegar al final sin 'return' (falta un 'return' al final, o un 'else' que también retorne) (línea 1)
```

Una función que devuelve algo tiene que devolverlo en **todos** los caminos.
Agrega el `return` que falta, o un `else`. Si ese camino es imposible, di por
qué con `panic(...)` (§5.8).

### `'greets()' no devuelve nada: no se puede usar como valor`

```scar-error
fn greets(name: str) {
    print("hola,", name)
}

fn main() {
    let r = greets("Ana")
}
```

```
ERROR DE TIPO: 'greets()' no devuelve nada: no se puede usar como valor (va solo, en su propia línea) (línea 6)
```

Una función sin `->` no devuelve nada, y lo mismo los métodos que cambian algo
en su lugar (`v.push(x)`, `a.accumulate(b, k)`, `v.fill(x)`, `a.copy_from(b)`). Se llaman solos,
en su propia línea: `greets("Ana")`. Si necesitas un valor, la función tiene que
declararlo (`fn greets(name: str) -> str`) y devolverlo con `return`.

### `el match no cubre todas las variantes`

```scar-error
enum Color {
    Network
    Green
    Blue
}

fn main() {
    let c = Color.Network
    match c {
        Network => print("rojo")
        Green => print("verde")
    }
}
```

```
ERROR DE TIPO: el match no cubre todas las variantes de 'Color': falta Blue (agrega un brazo para cada una, o '_') (línea 9)
```

Un `match` tiene que decir qué hacer con cada variante: agrega el brazo que
falta, o `_ => ...` para "todas las demás" (§5.2).

### `'?' usado dentro de 'read', que no devuelve Result`

```scar-error
fn read() -> i32 {
    let n = int("42")?
    return n
}

fn main() {
    print(read())
}
```

`?` devuelve el error a quien llamó, así que solo tiene sentido en una función
que devuelve `Result`. Cambia la firma a `-> Result<i32>` (y `return Ok(n)`), o
mira el `Result` con `match` ahí mismo (§5.7).

### `uso de 'p' después de haber sido movida`

```scar-error
struct Point {
    x: f64
    y: f64
}

task show(p: Point) {
    print(p.x)
}

fn main() {
    let p = Point { x: 1.0, y: 2.0 }
    let h = spawn show(p)
    print(p.y)
    h.join()
}
```

Un valor tiene un solo dueño. Al pasarlo a una tarea, guardarlo en una lista o
darlo a otra variable, se **mueve**, y el dueño anterior ya no lo puede usar.
Es la regla que impide que dos tareas toquen el mismo dato (capítulos 8 y 9).
Usa el valor antes de moverlo, o mueve una copia (un struct nuevo con los
mismos campos).

### `no puede cambiar de largo mientras se recorre con 'for x in v'`

```scar-error
fn main() {
    let mut v = [1, 2, 3]
    for x in v {
        v.push(x)
    }
}
```

Mientras un `for x in v` recorre la lista, no se le agregan ni se le sacan
elementos, ni se reasigna, ni se pasa a una función que podría hacerlo. Haz el
cambio después del `for`, o recorre los índices (`for i in 0..v.len()`), donde
el largo se vuelve a mirar en cada vuelta (§6.2).

### `es cada elemento de 'v' (Vec<...>): un lugar, no un valor`

```scar-error
struct P {
    n: i32
}

fn main() {
    let ps: Vec<P> = [P { n: 1 }]
    let another: Vec<P> = vec_new()
    for p in ps {
        another.push(p)
    }
}
```

En una lista de structs o de listas, `x` es el elemento mismo, no una copia:
se leen y escriben sus campos y se pasa a funciones que lo prestan, pero no se
guarda en otro lado. Para una copia, recorre los índices y usa `v.get(i)`; para
sacarlo de la lista, `v.replace(i, otro)` (§6.2).

### `en SCAR no se usa ';'`

```scar-error
fn main() {
    let a = 1;
}
```

```
ERROR DE SINTAXIS: en SCAR no se usa ';' (línea 2): cada sentencia va en su propia línea. Saca el ';' y, si había algo después, pásalo a la línea siguiente
```

Cada sentencia va en su propia línea, sin `;`.

### `no encontré el módulo 'nada'`

```scar-error
use "nada"

fn main() {
}
```

`use "x"` busca `x.scar` al lado de tu archivo y después en la librería
estándar (`lib/`). Revisa el nombre, y que el archivo esté en la misma carpeta
(capítulo 10). Si tu programa se llama igual que una librería (`date.scar` con
`use "date"`), se encuentra a sí mismo primero: cámbiale el nombre.

## C.2 Mientras corre

Estos errores no se pueden ver antes de correr, porque dependen de los datos.
El programa termina con un **panic**: un mensaje que empieza con `[PANIC]`, y
código de salida 1. Debajo dice dónde pasó (`en f (programa.scar:12)`) y desde
dónde se llamó, una línea por cada función de afuera (`llamada desde main
(programa.scar:30)`); las llamadas iguales seguidas, como en una recursión, van en
una línea. En una tarea, el panic cancela a sus hijas y llega a quien la espera
con `join` (§9.5).

### Desborde de un entero

```scar-panic
fn main() {
    let mut n = 2147483647
    n = n + 1
    print(n)
}
```

```
[PANIC] main murió: desbordamiento de i32: 2147483647 + 1
  en main (programa.scar:3)
```

Un `i32` va de -2147483648 a 2147483647. SCAR no deja que una cuenta dé la
vuelta en silencio: para números más grandes usa `i64` (§2.5).

### División por cero

```scar-panic
fn main() {
    let a = 10
    let b = a - 10
    print(a / b)
}
```

```
[PANIC] main murió: división por cero (10 / 0)
  en main (programa.scar:4)
```

Entre enteros, dividir por cero es un error. Con `f64` no: da `inf` o `nan`.

### Índice fuera de rango

```scar-panic
fn main() {
    let s = "hola"
    print(s[10])
}
```

```
[PANIC] main murió: índice fuera de rango: 10 (longitud 4)
  en main (programa.scar:3)
```

Revisa el largo antes con `len(s)`. Para un `Vec`, `get(i)` no falla: da un
`Option` (§6.2).

### Deadlock

```scar-panic
fn main() {
    let c: Chan<i32> = chan_new()
    let v = c.recv()
    print(v.is_some())
}
```

```
[PANIC] main murió: deadlock: todas las tareas están esperando un canal o un join() y ninguna puede seguir (un send() a un canal lleno o un recv() de uno vacío que nadie va a llenar; ¿falta un ch.close() o una tarea que lea?)
  en main (programa.scar:3)
```

Todas las tareas están esperando algo que ninguna va a hacer. SCAR lo detecta y
termina con un mensaje, en vez de quedarse colgado para siempre. Casi siempre
falta un `close()` en un canal, o una tarea que lea (§9.6).
