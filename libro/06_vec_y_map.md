# 6. `Vec` y `Map`

SCAR trae dos colecciones: `Vec<T>`, una lista que crece, y `Map<K,V>`, un
diccionario de claves a valores. Las dos se usan con métodos (`.push`, `.get`,
`.set`...), sin una sintaxis especial.

## 6.1 `Vec<T>`: una lista

`[a, b, c]` arma una lista con esos elementos. El tipo de los elementos sale
del primero:

```scar
fn main() {
    let numbers = [10, 20, 30]
    let names = ["ana", "luis"]
    print(numbers, numbers.len())
    print(names)
}
```

```
[10, 20, 30] 3
["ana", "luis"]
```

(`print` muestra lo que hay dentro de una colección, de un `Some`/`Ok`/`Err` o de
un struct tal como se escribe en SCAR: los textos entre comillas dobles, para que
`["a, b"]` y `["a", "b"]` no se confundan, con `\"`, `\\` y `\n` escapados, y los
`bool` como `true`/`false`.)

Una lista vacía se arma con `vec_new()`. Como no tiene elementos de los que
sacar el tipo, se escribe en el `let`:

```scar
fn main() {
    let mut v: Vec<i32> = vec_new()
    v.push(5)
    v.push(8)
    v.push(13)
    print(v, "tiene", v.len(), "elementos")
}
```

```
[5, 8, 13] tiene 3 elementos
```

Los métodos de un `Vec`:

| Método           | Qué hace                                                        |
|------------------|-----------------------------------------------------------------|
| `v.push(x)`      | agrega `x` al final                                             |
| `v.len()`        | cuántos elementos hay                                           |
| `v[i]`           | el elemento `i` (desde 0): un panic si no existe (ver 6.2)       |
| `v.get(i)`       | el elemento `i` (desde 0), como `Option`: `None` si no existe   |
| `v.pop()`        | saca el último, como `Option`: `None` si está vacío             |
| `v.set(i, x)`    | pone `x` en el lugar `i`                                        |
| `v.replace(i, x)`| pone `x` en el lugar `i` y devuelve el que estaba               |
| `v.sum()`       | la suma de los elementos (un `Vec` de números)                  |
| `a.dot(b)`     | la suma de `a[i] * b[i]`, el producto punto (dos `Vec` iguales) |

## 6.2 Leer un elemento: `get` da un `Option`

`v.get(i)` nunca se sale de la lista: si `i` no existe, da `None`. Por eso
devuelve un `Option`, y lo de adentro se saca con `match` (o con
`unwrap_or` para un número):

```scar
fn main() {
    let prices = [1200, 990, 4500]
    print(prices.get(1))
    print(prices.get(7))
    print(prices.get(7).unwrap_or(0))
}
```

```
Some(990)
None
0
```

Para recorrer una lista se va por los índices:

```scar
fn main() {
    let notes = [6.5, 5.0, 7.0, 4.2]
    let mut total_sum = 0.0
    for i in 0..notes.len() {
        match notes.get(i) {
            Some(n) => {
                total_sum = total_sum + n
            }
            None => {}
        }
    }
    print("promedio:", total_sum / to_f64(notes.len()))
}
```

```
promedio: 5.675
```

`get` te deja **mirar** el elemento: si cambias lo que te da, la lista no
cambia. Un número o un `bool` se copia y puedes usarlo como quieras; un texto,
un struct o una lista que sale de `get` sigue siendo de la lista, así que no
puedes entregarlo a otro dueño (mandarlo por un canal, guardarlo en otra lista,
devolverlo). Para eso, sácalo de la lista con `pop` o `replace` (en un `Map`,
con `remove`); el capítulo 8 explica por qué. Para cambiar un elemento se usa
`set` o `replace`:

```scar
fn main() {
    let v = [1, 2, 3]
    v.set(0, 100)
    let old = v.replace(2, 300)
    print(v, "antes estaba", old)
}
```

```
[100, 2, 300] antes estaba 3
```

`set` y `replace` sí exigen que el lugar exista: un índice fuera de la lista es
un panic.

### `v[i]`: el elemento, sin `Option`

Cuando el índice tiene que existir (recorrer una lista de `0` a `len()`, por
ejemplo), `v[i]` da el elemento directo, y `v[i] = x` lo cambia. Un índice que no
existe es un panic, igual que en `set`: un índice malo es un error del programa,
no un caso que haya que manejar.

```scar
fn main() {
    let mut notes = [6.5, 5.0, 7.0, 4.2]
    let mut total_sum = 0.0
    for i in 0..notes.len() {
        total_sum = total_sum + notes[i]
    }
    print("promedio:", total_sum / to_f64(notes.len()))
    notes[3] = notes[3] + 1.0
    print(notes)
}
```

```
promedio: 5.675
[6.5, 5.0, 7.0, 5.2]
```

En el binario, `v[i]` es tan rápido como en C: sin el `Option` de por medio, es un
acceso directo a la memoria. Es lo que conviene en los cálculos con muchos
números, como los del capítulo 17.

También se lee el elemento de una lista recién hecha, `[10, 20, 30][i]` o
`two()[1]`: la lista vive hasta el final del bloque y ahí se suelta.

En una lista de textos, `v[i]` se lee igual: se imprime, se compara, se pasa a una
función o se suma a otro texto. Guardarlo en una variable (`let s = names[0]`) es
una copia, como el campo `str` de un struct: cambiar la lista después no la toca.

### `v[i]` en una lista de structs o de listas: un lugar

En una lista de structs o de listas, `v[i]` no es un valor que se pueda sacar:
es un **lugar**, y se trabaja ahí mismo, sin copiar nada. Se leen y escriben sus
campos de números o `bool`, se indexan sus listas, y se llaman los métodos de
lista sobre él:

```scar
struct Neuron {
    weights: Vec<f32>
    bias: f32
}

fn main() {
    let mut network: Vec<Neuron> = vec_new()
    network.push(Neuron { weights: [0.5, -0.25], bias: 0.1 })
    network[0].bias = network[0].bias * 2.0
    network[0].weights[1] = 0.75
    network[0].weights.push(1.0)
    print(network[0].bias, network[0].weights)

    let mut m: Vec<Vec<f32>> = vec_new()
    m.push([1.0, 2.0])
    m.push([3.0, 4.0])
    m[1][0] = m[0][1] * 10.0
    print(m, m[1].len(), m[0].dot(m[1]))
}
```

```
0.2 [0.5, 0.75, 1.0]
[[1.0, 2.0], [20.0, 4.0]] 2 28.0
```

Lo que no se puede es sacar el elemento sin decirlo: `let n = network[0]`, guardarlo
en otra lista, pasarlo a una función que se queda con él, o sacar un campo con
dueño (`let s = network[0].name`) son errores. Para eso está `get`, que da una
copia, y `replace`, que lo saca de verdad. Es la misma regla del capítulo 8: nada
cambia de dueño ni se copia sin que se escriba. A una función que solo lo
**presta** (lo lee o le cambia campos, sin guardarlo ni devolverlo) sí se le pasa:
`activate(network[0], x)`. También un campo struct del elemento:
`draw(network[0].pose)`, si `draw` solo lo lee.

### Recorrer una lista: `for x in v`

`for x in v` da una vuelta por cada elemento, en orden. `x` es `v[i]`, con las
mismas reglas: en una lista de números o `bool` es una copia del elemento,
tomada al empezar la vuelta; en una lista de structs o de listas es el elemento
mismo, un lugar, y lo que se le cambia queda en la lista.

```scar
struct Neuron {
    weights: Vec<f32>
    bias: f32
}

fn activate(n: Neuron, x: Vec<f32>) -> f32 {
    return n.weights.dot(x) + n.bias
}

fn main() {
    let notes = [6.5, 5.0, 7.0, 4.2]
    let mut total_sum = 0.0
    for note in notes {
        total_sum = total_sum + note
    }
    print("promedio:", total_sum / to_f64(notes.len()))

    let network: Vec<Neuron> = [Neuron { weights: [0.5, -0.25], bias: 0.1 },
                             Neuron { weights: [1.0, 1.0], bias: 0.0 }]
    let x: Vec<f32> = [2.0, 4.0]
    for n in network {
        n.bias = n.bias + 0.5
        print(activate(n, x))
    }
    print(network[0].bias, network[1].bias)
}
```

```
promedio: 5.675
0.6
6.5
0.6 0.5
```

Se recorre lo mismo que se puede indexar: una variable, un campo
(`for w in layer.weights`), una fila (`for x in m[i]`), un pedazo
(`for x in v[2..5]`) o lo que devuelve una función (`for x in leer()`). `break` y
`continue` funcionan como en cualquier bucle.

**Mientras dura el bucle, la lista no cambia de largo.** Agregarle o sacarle
elementos mientras se la recorre es el error clásico de casi todos los lenguajes
(saltarse un elemento, o leer memoria que ya se soltó); en SCAR es un error del
compilador:

```scar-error
fn main() {
    let mut v = [1, 2, 3]
    for x in v {
        if x == 2 {
            v.push(4)
        }
    }
}
```

```
ERROR DE TIPO: 'v' no puede cambiar de largo mientras se recorre con 'for x in v' (línea 3): acá se le hace .push(). Hazlo después del for, o recorre los índices ('for i in 0..v.len()') (línea 5)
```

Sus elementos sí se pueden cambiar (`v[0] = 9`, `n.bias = ...`), y después del
bucle la lista vuelve a ser libre. `x` no se reasigna (`x = 3` es un error): para
escribir los números de una lista, se recorren los índices,
`for i in 0..v.len() { v[i] = ... }`. Por ahora `for x in v` no recorre una lista
de textos (se recorren sus índices, con `get`) ni una lista de una función
genérica (capítulo 13).

### Listas de enums

Un elemento de una lista de enums (capítulo 5) también es un lugar: `match v[i]`
y el `match x` de un `for` miran el elemento ahí mismo, y lo que ligan sus
brazos son vistas de adentro del elemento, sin copiar. Se pueden leer, imprimir
o prestar a una función.

```scar
enum Job {
    Done(str)
    Pending(str, i32)
    Group(Vec<Job>)
}

fn tally(t: Job) -> i32 {
    match t {
        Group(ts) => {
            let mut k = 0
            for x in ts {
                k = k + tally(x)
            }
            return k
        }
        _ => { return 1 }
    }
}

fn main() {
    let mut casa: Vec<Job> = vec_new()
    casa.push(Done("barrer"))
    casa.push(Pending("pintar", 3))
    let mut list: Vec<Job> = vec_new()
    list.push(Pending("comprar pan", 1))
    list.push(Group(casa))
    for t in list {
        match t {
            Pending(that, priority) => { print(that, "prioridad", priority) }
            Group(ts) => { print("grupo de", tally(t), "tareas") }
            Done(_) => { }
        }
    }
}
```

```
comprar pan prioridad 1
grupo de 2 tareas
```

Lo que no se puede es **llevarse** un dato de un elemento (guardarlo en otra
lista o devolverlo): dejaría un hueco en el elemento, y el compilador lo dice.
Para eso se saca el elemento entero con `v.replace(i, otro)`, o se usa
`v.get(i)` para una copia.

### `sum` y `dot`

`v.sum()` suma los elementos de un `Vec` de números, y `a.dot(b)` suma
`a[i] * b[i]` (el *producto punto*, la cuenta de cada neurona de una red):

```scar
fn main() {
    let prices = [1200, 990, 4500]
    let weights: Vec<f32> = [0.5, -0.25, 0.125]
    let x: Vec<f32> = [1.0, 2.0, 4.0]
    print(prices.sum(), weights.dot(x))
}
```

```
6690 0.5
```

Con enteros, el resultado es la suma exacta, y un panic si no cabe en el tipo.
Con decimales, `sum` y `dot` no suman de a uno en orden: suman en 16 grupos a
la vez (el elemento `i` va al grupo `i % 16`) y al final juntan los grupos, siempre
de la misma manera. Así el procesador hace muchas sumas a la vez, y en el binario
un producto punto de un millón de `f32` es unas cinco veces más rápido que un loop.
Como ese orden es parte del lenguaje, el resultado es exactamente el mismo con
`scar run` y con `scar build`, en cualquier máquina. Puede diferir en el último
dígito del de un loop que suma en orden, porque al sumar decimales el orden
cambia el redondeo:

```scar
fn main() {
    let mut d: Vec<f64> = vec_new()
    for i in 0..37 {
        d.push(0.1)
    }
    let mut in_order = 0.0
    for i in 0..d.len() {
        in_order = in_order + d[i]
    }
    print(d.sum(), in_order)
}
```

```
3.7 3.700000000000002
```

`a.dot(b)` con largos distintos es un panic. Por ahora son para un `Vec` de
`i32`, `i64`, `f64` o `f32` (no de un `T` en una función genérica), y el `b` de
`dot` tiene que estar en una variable o en un campo.

### Pedazos: `v[a..b]`, y `accumulate`

`v[a..b]` es el pedazo de una lista que va de la posición `a` (incluida) a la `b`
(sin incluir), **sin copiarlo**. Por ahora sirve para sumar o multiplicar una
parte: con `.sum()`, `.dot()` y `.accumulate()`. Es justo lo que hace falta para
una matriz guardada fila por fila, donde cada fila es un pedazo:

```scar
fn main() {
    let w: Vec<f32> = [1.0, 2.0, 3.0, 0.5, 0.25, 0.125]
    let x: Vec<f32> = [2.0, 4.0, 8.0]
    for f in 0..2 {
        print("fila", f, ":", w[f * 3..f * 3 + 3].dot(x))
    }
}
```

```
fila 0 : 34.0
fila 1 : 3.0
```

`a.accumulate(b, k)` le suma a cada `a[i]` el `b[i]` multiplicado por `k`, en su
lugar (`a` cambia). Es la cuenta de un paso de entrenamiento: los pesos más la
tasa por el gradiente. Funciona sobre la lista entera o sobre un pedazo, y si es
un pedazo lo que cambia es la lista original:

```scar
fn main() {
    let weights: Vec<f32> = [1.0, 1.0, 1.0, 1.0]
    let gradient: Vec<f32> = [0.5, -0.5, 1.0, 2.0]
    weights.accumulate(gradient, -0.1)
    print(weights)
    weights[0..2].accumulate(gradient[2..4], 1.0)
    print(weights)
}
```

```
[0.95, 1.05, 0.9, 0.8]
[1.95, 3.05, 0.9, 0.8]
```

Cada elemento de `accumulate` se calcula por su cuenta, así que el binario hace
muchos a la vez y da exactamente lo mismo que `scar run`. Un pedazo fuera de la
lista (o al revés, con `a` mayor que `b`) es un panic, como `v[i]`; `accumulate`
pide los dos del mismo largo y del mismo tipo de número.

Con enteros (`i32` o `i64`) sirve para juntar cuentas, por ejemplo dos
histogramas. Cada elemento se calcula exacto, y si el resultado no cabe en el
tipo es un panic que dice en qué posición:

```scar
fn main() {
    let total: Vec<i32> = [0, 0, 0]
    let tomorrow: Vec<i32> = [3, 0, 1]
    let late: Vec<i32> = [1, 2, 0]
    total.accumulate(tomorrow, 1)
    total.accumulate(late, 1)
    print(total)
    total.accumulate(late, -1)
    print(total)
}
```

```
[4, 2, 1]
[3, 0, 1]
```

Para dejar toda una lista (o un pedazo) en un mismo valor está `v.fill(x)`, por
ejemplo para poner en cero un gradiente antes de volver a calcularlo. El largo no
cambia, y el binario lo hace de una vez, sin revisar cada elemento:

```scar
fn main() {
    let gradient: Vec<f32> = [0.5, -1.0, 2.0, 0.25]
    gradient.fill(0.0)
    print(gradient)
    gradient[1..3].fill(9.5)
    print(gradient)
}
```

```
[0.0, 0.0, 0.0, 0.0]
[0.0, 9.5, 9.5, 0.0]
```

`fill` es para listas de números o de `bool`. El valor tiene que ser una lectura
simple (un número, una variable, una cuenta): si hay que llamar a una función para
calcularlo, se guarda antes en una variable.

Para una red NNUE (la de los motores de ajedrez) hay dos más. `a.copy_from(b)` deja
en cada `a[i]` el `b[i]`, los dos del mismo largo (si son dos pedazos de la misma
lista que se pisan, da lo mismo que copiar `b` aparte primero). Y
`a.dot_crelu(w, tope)` suma `clamp(a[i], 0, tope) * w[i]`: cada elemento de `a`
se lleva primero al rango de 0 a `tope`. Es para listas de `i16` (da un `i32`) o
de `i32` (da un `i64`), y la suma es exacta: si no cabe, o si `tope` es negativo,
es un panic.

Con eso, el acumulador de un bando arranca copiando el sesgo, cada jugada le resta
la columna de pesos de lo que sale y le suma la de lo que entra, y la salida es un
`dot_crelu`. Los pedazos dicen desde dónde y cuántos: el rango se revisa una vez,
al tomar el pedazo, y no en cada elemento:

```scar
fn main() {
    let bias: Vec<i16> = [10, -20, 30, 0]
    # una columna de 4 pesos por cada entrada
    let w: Vec<i16> = [5, 5, 5, 5, 100, -100, 200, 7, -3, 2, 1, 0]
    let output: Vec<i16> = [2, -1, 1, 3]
    let acc: Vec<i16> = [0, 0, 0, 0]
    acc.copy_from(bias)
    acc.accumulate(w[4..8], 1)
    print(acc, acc.dot_crelu(output, 127))
    # la jugada: sale la entrada 1, entra la 2
    acc.accumulate(w[4..8], -1)
    acc.accumulate(w[8..12], 1)
    print(acc, acc.dot_crelu(output, 127))
}
```

```
[110, -120, 230, 7] 368
[7, -18, 31, 0] 45
```

Con `i16`, `accumulate` sigue siendo un panic si un elemento no cabe, como
`acc[i] = acc[i] + w[i]`. En el binario, `accumulate` de `i16` e `i32` y
`dot_crelu` de `i16` son bucles sin saltos por elemento: con `scar build` (que
compila con `-march=native`) salen con las instrucciones vectoriales del
procesador (AVX2 en uno de x86 de los últimos años), y en `scar run` son un bucle
normal que da lo mismo.

Hay tres más para cuando importa cada nanosegundo:

- `d.accumulate_from(o, w1, s1, w2, s2, w3, s3)` deja en cada `d[i]` el
  `o[i] + s1 * w1[i] + s2 * w2[i] + s3 * w3[i]`: lo mismo que `d.copy_from(o)` y tres
  `accumulate`, pero recorriendo la memoria una sola vez. Una jugada que mueve una
  pieza resta una columna y suma otra; si además come, resta una tercera (con
  `s3 = 0`, esa fila no cuenta, pero igual tiene que ser un pedazo del mismo
  largo). La cuenta es exacta y solo el resultado tiene que caber.
  Las tres filas pueden ser de `i8` en un acumulador de `i16` (pesos de 8 bits,
  la mitad de memoria), igual que el otro Vec de `accumulate`.
- `a.dot_crelu2(wa, b, wb, tope)` es `a.dot_crelu(wa, tope) +
  b.dot_crelu(wb, tope)` de una vez (la salida con los dos bandos).
- `w[a..b].prefetch()` le pide al procesador que vaya trayendo esas filas a la
  caché mientras el programa sigue; no lee ni cambia nada, y en `scar run` no
  hace nada.

```scar
fn main() {
    let before: Vec<i16> = [10, 20, 30, 40]
    let w: Vec<i16> = [1, 1, 1, 1, 5, 5, 5, 5, 100, 0, 0, 100]
    let d: Vec<i16> = [0, 0, 0, 0]
    w[4..8].prefetch()
    d.accumulate_from(before, w[0..4], -1, w[4..8], 1, w[8..12], -1)
    print(d, d.dot_crelu2(w[4..8], before, w[0..4], 30))
}
```

```
[-86, 24, 34, -56] 360
```

Un pedazo también se le puede pasar a una función. Adentro es una lista como
cualquiera, y lo que la función escribe queda en la lista original:

```scar
fn relu(f: Vec<f32>) {
    for i in 0..f.len() {
        if f[i] < 0.0 {
            f[i] = 0.0
        }
    }
}

fn total(v: Vec<i32>) -> i32 {
    if v.len() <= 2 {
        return v.sum()
    }
    let m = v.len() / 2
    return total(v[0..m]) + total(v[m..v.len()])
}

fn main() {
    let w: Vec<f32> = [1.0, -2.0, 3.0, -4.0, 5.0, -6.0]
    relu(w[3..6])
    print(w)
    print(total([1, 2, 3, 4, 5, 6, 7]))
}
```

```
[1.0, -2.0, 3.0, 0.0, 5.0, 0.0]
28
```

La condición: la función no le puede cambiar el largo (nada de `push` ni `pop`
sobre ese parámetro, ni pasárselo a otra función que lo haga), porque un pedazo
es una ventana a la lista de otro, no una lista propia. Si lo intentas, el
compilador te dice dónde está el `push`. Por lo mismo, en una llamada no puedes
pasar un pedazo de `w` y también `w` a un parámetro donde la función podría
agrandarla.

Y un pedazo se puede guardar en una variable, con `let`. Sigue siendo una
ventana: lo que le escribes queda en la lista original.

```scar
fn main() {
    let w: Vec<f32> = [1.0, -2.0, 3.0, -4.0, 5.0, -6.0]
    for f in 0..2 {
        let row = w[f * 3..f * 3 + 3]
        if row[1] < 0.0 {
            row[1] = 0.0
        }
        print("fila", f, ":", row, "suma", row.sum())
    }
    w.push(7.0)
    print(w)
}
```

```
fila 0 : [1.0, 0.0, 3.0] suma 4.0
fila 1 : [-4.0, 5.0, -6.0] suma -5.0
[1.0, 0.0, 3.0, -4.0, 5.0, -6.0, 7.0]
```

Con un pedazo guardado puedes hacer lo mismo que con una lista que no cambia de
largo: `row[i]`, `row[i] = x`, `len`, `get`, `sum`, `dot`, `accumulate`,
imprimirlo, tomarle otro pedazo (`row[0..2]`) y pasarlo a una función que no le
cambia el largo. Hay dos reglas, y el compilador las revisa:

- **El pedazo no es una lista propia.** No crece ni se achica (nada de `push` ni
  `pop`), no se guarda en otra lista ni en un struct, y no se manda a una tarea.
- **Mientras usas el pedazo, la lista no cambia de largo.** Desde el `let`
  hasta la última línea que nombra al pedazo, a la lista original no le puedes
  hacer `push` ni `pop`, ni moverla, ni pasarla a una función que lo haga.
  Después de esa última línea, sí: en el ejemplo, `w.push(7.0)` vale porque
  `row` ya no se usa.

```scar-error
fn main() {
    let v = [1, 2, 3]
    let p = v[0..2]
    v.push(4)
    print(p)
}
```

El error dice qué pedazo sigue en uso y en qué línea se tomó. Si necesitas el
pedazo después de agrandar la lista, tómalo de nuevo (`let p = v[0..2]` otra
vez, después del `push`).

Un pedazo declarado con `let mut` puede pasar a mirar **otro** pedazo: de la
misma lista, de otra, o de sí mismo. Es lo que hace una búsqueda binaria, que
achica su pedazo a la mitad en cada vuelta sin copiar nada:

```scar
fn contains(v: Vec<i32>, x: i32) -> bool {
    let mut p = v[0..v.len()]
    while p.len() > 1 {
        let m = p.len() / 2
        if p[m] > x {
            p = p[0..m]
        } else {
            p = p[m..p.len()]
        }
    }
    return p.len() == 1 and p[0] == x
}

fn main() {
    let order = [1, 3, 5, 7, 9, 11, 13]
    print(contains(order, 7), contains(order, 8))
}
```

```
true false
```

A un pedazo solo se le asigna otro pedazo (`p = w[a..b]`, `p = q`), nunca una
lista propia, porque nadie la soltaría. Y mientras lo usas, **ninguna** de las
listas que miró o puede mirar cambia de largo: el compilador las cuida todas,
desde el `let` hasta la última línea que nombra al pedazo. Las listas que
un pedazo mira tienen que estar declaradas antes que él.

Una función puede **devolver un pedazo de lo que recibe**. No hay nada que
anotar: el compilador mira la función y sabe de qué parámetro es el pedazo, y
en quien la llama el resultado es un pedazo de la lista que se le pasó, con las
mismas reglas.

```scar
fn no_edges(v: Vec<f64>) -> Vec<f64> {
    return v[1..v.len() - 1]
}

fn main() {
    let data = [9.0, 1.0, 2.0, 3.0, 9.0]
    let center = no_edges(data)
    center[0] = 5.0
    print(center, center.sum())
    print(data)
    data.push(4.0)
}
```

```
[5.0, 2.0, 3.0] 10.0
[9.0, 5.0, 2.0, 3.0, 9.0]
```

`center` mira adentro de `data`: lo que se le escribe queda en `data`, y
`data.push(4.0)` vale recién después de la última línea que usa `center`. Tres
cosas que el compilador pide:

- Una función devuelve **siempre pedazos o siempre una lista propia**, no a veces
  una cosa y a veces la otra: quien recibe el resultado tiene que saber si le toca
  soltarlo.
- El pedazo es de algo que llegó por un **parámetro**. Un pedazo de una lista
  creada adentro de la función no sirve: esa lista deja de existir al volver.
- El resultado se guarda (`let p = f(v)`), se le asigna a un pedazo `let mut`, se
  recorre (`for x in f(v)`), se devuelve, o se usa directo (`print(f(v))`,
  `f(v).sum()`, `g(f(v))`). Directo vale donde se evalúa una sola vez y antes
  que cualquier otra llamada de la sentencia; a la derecha de un `and`/`or` o en
  la condición de un `while`, primero el `let`.

Un pedazo también se puede **guardar adentro de un struct o de una lista**. Es
la forma de tener una red entera con sus capas mirando un solo `Vec` de pesos,
sin copiar ninguno: lo que una capa escribe queda en ese `Vec`.

```scar
struct Layer {
    w: Vec<f64>
    bias: f64
}

fn activate(c: Layer, x: Vec<f64>) -> f64 {
    return c.w.dot(x) + c.bias
}

fn lower(c: Layer, step: f64) {
    for i in 0..c.w.len() {
        c.w[i] = c.w[i] - step
    }
}

fn main() {
    let weights = [0.5, 1.0, 2.0, 4.0, 3.0, 3.0]
    let network: Vec<Layer> = vec_new()
    for k in 0..3 {
        network.push(Layer { w: weights[k * 2..k * 2 + 2], bias: 0.0 })
    }
    for layer in network {
        lower(layer, 0.5)
        print(activate(layer, [1.0, 1.0]))
    }
    print(weights)
}
```

```
0.5
5.0
5.0
[0.0, 0.5, 1.5, 3.5, 2.5, 2.5]
```

La variable que guarda un pedazo (`network`, y cada capa adentro) sigue las reglas
del pedazo. Mientras se usa, la lista mirada no cambia de largo:

```scar-error
struct Layer {
    w: Vec<f64>
    bias: f64
}

fn main() {
    let weights = [0.5, 1.0, 2.0, 4.0]
    let layer = Layer { w: weights[0..2], bias: 0.0 }
    weights.push(9.0)
    print(layer.w)
}
```

```
ERROR DE TIPO: 'weights' no puede cambiar de largo mientras se usa 'layer', que guarda un pedazo de él (línea 8): acá se le hace .push(). Usa 'layer' solo antes de esta línea (línea 9)
```

Y lo que guarda un pedazo **vive en la función que lo arma**:

- Se presta a funciones que leen o que escriben sus números (`activate`,
  `lower`), también a las que lo recorren con `for`. No a una que podría
  agrandar algo de adentro o quedarse con él.
- No se manda a una tarea ni por un canal, y no se guarda en algo que llegó por
  un parámetro: el pedazo podría seguir ahí cuando la lista que mira ya no
  exista.
- Se guarda con un literal (`Layer { w: v[a..b] }`), con `list.push(...)` o
  asignando el campo (`c.w = v[a..b]`), y la lista mirada tiene que estar
  declarada antes que quien guarda el pedazo.
- Una copia con `get` es propia: ya no mira la lista original.

Sí se puede **devolver**, si los pedazos que guarda son de algo que llegó por un
parámetro. Así se escribe una función que arma una capa, o la red entera, sobre
la lista de pesos de quien la llama; el compilador deduce qué guarda lo devuelto,
y quien lo recibe sigue las mismas reglas que si lo hubiera armado ahí:

```scar
struct Layer {
    w: Vec<f64>
    bias: f64
}

fn layer(weights: Vec<f64>, start_at: i32, n: i32) -> Layer {
    return Layer { w: weights[start_at..start_at + n], bias: 0.0 }
}

fn build(weights: Vec<f64>, by_layer: i32) -> Vec<Layer> {
    let network: Vec<Layer> = vec_new()
    let mut start_at = 0
    while start_at + by_layer <= weights.len() {
        network.push(layer(weights, start_at, by_layer))
        start_at = start_at + by_layer
    }
    return network
}

fn main() {
    let weights = [0.5, 1.0, 2.0, 4.0, 3.0, 3.0]
    let network = build(weights, 2)
    for c in network {
        c.w[0] = 0.0
    }
    print(network.len(), weights)
    print(layer(weights, 4, 2).w.sum())
}
```

```
3 [0.0, 1.0, 0.0, 4.0, 0.0, 3.0]
3.0
```

Se devuelve entero (`return c`, `return Layer { ... }`), no una parte (`return
c.w` sacaría el pedazo como si fuera una lista propia), y no un pedazo de una
lista creada adentro de la función.

Un pedazo también puede ser de una lista de structs, de textos o de listas. Es
la misma ventana: `capas[1..3]` son esas capas de la lista original, no copias.

```scar
struct Layer {
    weights: Vec<f64>
    usages: i32
}

fn mark(cs: Vec<Layer>) {
    for i in 0..cs.len() {
        cs[i].usages = cs[i].usages + 1
    }
}

fn main() {
    let network: Vec<Layer> = []
    for i in 0..4 {
        network.push(Layer { weights: [1.0, 2.0], usages: 0 })
    }
    mark(network[1..3])
    let last_ones = network[2..4]
    last_ones[0].weights.push(3.0)
    last_ones.set(1, Layer { weights: [], usages: 9 })
    for i in 0..network.len() {
        print(network[i].usages, network[i].weights)
    }
}
```

```
0 [1.0, 2.0]
1 [1.0, 2.0]
1 [1.0, 2.0, 3.0]
9 []
```

Con una lista de listas, `m[1..3]` son dos filas de la matriz, y a cada fila le
puedes tomar a su vez un pedazo (`rows[0][0..2]`). Acá hay una regla más, que
sale de las dos de arriba: un pedazo guardado es **otro nombre** de un trozo de
la lista. Si `rows` es `m[1..3]`, entonces `rows[0]` es la fila `m[1]`, y el
compilador lo sabe. Mientras usas un pedazo de esa fila, la fila no cambia de
largo ni se cambia por otra, la nombres como la nombres:

```scar-error
fn main() {
    let m: Vec<Vec<f64>> = [[1.0, 2.0], [3.0]]
    let rows = m[0..2]
    let chunk = m[0][0..1]
    rows[0].push(9.0)
    print(chunk)
}
```

Un pedazo puede ser de listas de números, `bool`, textos, structs comunes u
otras listas de esas cosas.

### Matrices: `accumulate_product`

Una matriz de `m` filas y `n` columnas cabe en un `Vec` de `m * n` números,
fila por fila: el número de la fila `i` y la columna `j` está en `v[i * n + j]`.
Así guarda sus pesos una red (capítulo 17). La cuenta que más se repite al
entrenarla es el producto de dos matrices, y para eso está
`c.accumulate_product(a, b, m, k, n)`: le suma a `c` (de `m x n`) el producto de
`a` (de `m x k`) por `b` (de `k x n`). Para el producto solo, se llena `c` de
ceros antes:

```scar
fn main() {
    let a: Vec<f32> = [1.0, 2.0, 3.0,
                       4.0, 5.0, 6.0]
    let b: Vec<f32> = [0.5, -1.0,
                       0.25, 2.0,
                       1.0, 0.0]
    let mut c: Vec<f32> = [0.0, 0.0, 0.0, 0.0]
    c.accumulate_product(a, b, 2, 3, 2)
    print(c)
    c.accumulate_product(a, b, 2, 3, 2)
    print(c)
}
```

```
[4.0, 3.0, 9.25, 6.0]
[8.0, 6.0, 18.5, 12.0]
```

Es para listas de `f32` o de `f64`, y las tres pueden ser pedazos (los pesos de
varias capas en una misma lista). Cada número de `c` suma sus `k` productos en
orden, redondeando cada producto y cada suma, así que da exactamente lo mismo que
el bucle con `accumulate` de cada fila, en `scar run` y en el binario. El binario no
lo hace fila por fila: deja un mosaico de 4 filas y 16 columnas de `c` en los
registros del procesador mientras recorre `k`, con sus instrucciones vectoriales.
Con matrices de 1024 x 1024 en `f32` es unas cuatro veces más rápido que el bucle
con `accumulate`.

Si los largos no calzan con `m`, `k` y `n`, es un panic. También lo es que `c` se
pise con `a` o con `b` (dos pedazos de la misma lista que comparten números):
como el binario lee y escribe `c` por mosaicos, el resultado dependería del orden.

## 6.3 Vaciar una lista con `while let`

`v.pop()` saca el último elemento y lo devuelve en un `Some`; cuando la lista
queda vacía, da `None`. Con `while let` eso es un loop que termina solo:

```scar
fn main() {
    let mut stack = ["primero", "segundo", "tercero"]
    while let Some(x) = stack.pop() {
        print("saco", x)
    }
    print("quedan", stack.len())
}
```

```
saco tercero
saco segundo
saco primero
quedan 0
```

## 6.4 Listas de structs

Un `Vec` puede guardar cualquier tipo, también structs:

```scar
struct Job {
    title: str
    done: bool
}

fn main() {
    let list: Vec<Job> = vec_new()
    list.push(Job { title: "comprar pan", done: true })
    list.push(Job { title: "llamar al banco", done: false })
    for t in list {
        let marks = if t.done { "[x]" } else { "[ ]" }
        print(marks, t.title)
    }
}
```

```
[x] comprar pan
[ ] llamar al banco
```

Meter un struct en una lista con `push` lo **mueve** adentro: la variable de
antes deja de servir, porque ahora el dueño es la lista. El capítulo 8 explica
por qué.

## 6.5 `Map<K,V>`: un diccionario

Un `Map` guarda pares clave → valor. Se crea con `map_new()`, con los tipos
escritos en el `let`:

```scar
fn main() {
    let mut stock: Map<str, i32> = map_new()
    stock.set("manzana", 10)
    stock.set("banana", 5)
    stock.set("pera", 8)
    print(stock, stock.len())
    print(stock.get("banana"), stock.get("kiwi"))
}
```

```
{"manzana": 10, "banana": 5, "pera": 8} 3
Some(5) None
```

| Método         | Qué hace                                                       |
|----------------|----------------------------------------------------------------|
| `m.set(k, v)`  | guarda `v` en la clave `k` (si ya estaba, la reemplaza)        |
| `m.get(k)`     | el valor de `k`, como `Option`                                 |
| `m.remove(k)`  | saca `k` y devuelve su valor, como `Option`                    |
| `m.len()`      | cuántas claves hay                                             |

Las claves pueden ser `i32`, `i64`, `f64`, `f32`, `str` o `bool`. Un `Map` recuerda el
orden en que se agregaron las claves, y `print` lo muestra en ese orden.

```scar
fn main() {
    let mut votes: Map<str, i32> = map_new()
    let ballots = ["sí", "no", "sí", "sí", "no"]
    for i in 0..ballots.len() {
        match ballots.get(i) {
            Some(p) => {
                votes.set(p, votes.get(p).unwrap_or(0) + 1)
            }
            None => {}
        }
    }
    print(votes)
    print("quitado:", votes.remove("no"), "quedan", votes.len())
}
```

```
{"sí": 3, "no": 2}
quitado: Some(2) quedan 1
```

Para recorrer todas las claves de un `Map`, ordenar listas y otras
colecciones (pila, cola, conjunto), está la librería `collections` (capítulo
10).

## 6.6 `Array<T, N>`: un largo que no cambia

Una caja tiene seis lados, un color cuatro partes, un tablero 64 casillas. Cuando el largo se sabe al
escribir el programa, un `Array` lo dice en su tipo:

```scar
const SQUARES = 9

struct Point {
    x: f32
    y: f32
}

struct Box {
    sides: Array<f32, 6>
    name: str
}

fn total_sum(v: Array<i32, SQUARES>) -> i32 {
    let mut total = 0
    for x in v { total = total + x }
    return total
}

fn main() {
    let c = Box { sides: [0.0, 0.0, 0.0, 1.0, 1.0, 2.5], name: "mesa" }
    print(c.sides[5], c.sides.len())

    let board: Array<i32, SQUARES> = array_new()    # todo en cero
    board[4] = 7
    board[8] = board[4] * 2
    print(board, total_sum(board))

    let tips: Array<Point, 2> = [Point { x: 0.0, y: 1.0 }, Point { x: 2.0, y: 3.0 }]
    tips[1].x = 9.0
    for p in tips { print(p.x + p.y) }
}
```

```
2.5 6
[0, 0, 0, 0, 7, 0, 0, 0, 14] 21
1.0
12.0
```

- Se arma con `[a, b, c]`, con todos sus elementos, o con `array_new()`, que lo deja en cero. El tipo
  se escribe siempre: `[1, 2, 3]` sin nada al lado sigue siendo un `Vec`.
- Tiene `v[i]`, `v[i] = x`, `v.len()` y `for x in v`. No tiene `push` ni `pop`: su largo es parte del
  tipo, y una función que recibe un `Array<f32, 6>` no acepta uno de cinco.
- No pide memoria aparte: vive entero en la variable, en el campo o en el elemento donde está. Armar
  uno en cada vuelta de un loop no cuesta casi nada; con un `Vec` se pide y se suelta una lista por
  vuelta.
- Se mueve y se presta como un struct (capítulo 4).
- Guarda números, `bool` o structs con solo números y `bool`. Para textos, listas u otra cosa, un `Vec`.
- Ocupa como máximo 16 KB (4096 `i32`), porque vive en la pila. Si es más grande, el error lo dice, y
  lo que corresponde es un `Vec`.

Una tabla que no cambia nunca va afuera de las funciones, como cualquier constante (§2.9):

```scar
const JUMPS: Array<i32, 4> = [-1, 1, -8, 8]

fn main() {
    for s in JUMPS { print(20 + s) }
    let mut copy_ = JUMPS      # una copia
    copy_[0] = 0
    print(copy_, JUMPS)
}
```

```
19
21
12
28
[0, 1, -8, 8] [-1, 1, -8, 8]
```

Leerla (`JUMPS[i]`, `JUMPS.len()`, `for`) no arma nada. Guardarla en una variable o pasarla a una
función da una copia, así que la tabla vale siempre lo mismo. Sus elementos son números o `bool`.

Un índice que se conoce al escribirlo se revisa antes de correr:

```scar-error
fn main() {
    let v: Array<i32, 3> = [1, 2, 3]
    print(v[3])
}
```

Uno que se calcula al correr y cae afuera es un `panic`, como en un `Vec`.

## 6.7 Ejercicios

1. Escribe `fn largest(v: Vec<i32>) -> Option<i32>` que dé `None` para una
   lista vacía.
2. Invierte una lista usando `pop` y `push` sobre otra.
3. Cuenta cuántas veces aparece cada letra en `["a", "b", "a", "c", "a"]`
   con un `Map<str, i32>`.
4. Haz una lista de compras con structs `Item { name: str  precio: i64 }` e
   imprime el total.

El programa de este capítulo está en `tutorial/06_vec_and_map.scar`.
