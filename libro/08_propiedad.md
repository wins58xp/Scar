# 8. Propiedad: quién es dueño de cada valor

SCAR no tiene recolector de basura, y tampoco te pide liberar memoria a mano.
Lo logra con una regla: **cada valor tiene un solo dueño.** Cuando el dueño
deja de existir (termina la función o el bloque donde vive), el valor se
libera. El compilador sigue a cada dueño y sabe, en cada línea, quién es.

Este capítulo explica esa regla. Es la base del capítulo 9, donde la misma
idea hace que varias tareas puedan correr en paralelo sin pisarse.

## 8.1 Lo que se copia y lo que se mueve

Los números y los `bool` son chicos: se **copian** siempre. Darle un número a
otra variable deja dos números independientes.

Un struct, un `Vec`, un `Map` o un texto armado al correr (con `+`, con
`to_str`, leído de un archivo) pueden ser grandes y tienen un dueño. Darlo a
otra variable lo **mueve**: el dueño pasa a ser la variable nueva, y la vieja
deja de servir.

```scar-error
struct Point {
    x: i32
    y: i32
}

fn main() {
    let a = Point { x: 1, y: 2 }
    let b = a
    print(a.x)
}
```

```
ERROR DE TIPO: uso de 'a' después de haber sido movida: lo que la recibió es ahora su dueño, y 'a' ya no se puede usar. Se movió en la línea 8 (línea 9)
```

¿Por qué no copiarlo y listo? Porque si `a` y `b` fueran el mismo objeto, al
mover uno (por ejemplo, meterlo en una lista, o mandarlo a otra tarea) el otro
quedaría apuntando a algo que ya no es suyo. Con un solo dueño eso no puede
pasar, y el compilador sabe exactamente cuándo liberar cada cosa.

Los textos escritos en el programa (`"hola"`) son una excepción cómoda: viven
mientras corre el programa, así que se pueden usar las veces que quieras.

Cuando sí quieres dos, lo dices: `a.copy()` da un struct nuevo, igual a `a`, y
los dos siguen sirviendo. Vale para un struct que por dentro solo tiene números,
`bool`, `Array` de eso u otros structs así (también para un campo, `g.caja.copy()`,
o un elemento, `v[i].copy()`):

```scar
struct Point {
    x: i32
    y: i32
}

fn main() {
    let a = Point { x: 1, y: 2 }
    let mut b = a.copy()
    b.x = 10
    print(a.x, b.x)
}
```

```
1 10
```

Con un `Vec` o un texto adentro no hay copia automática (eso tiene dueño): el
error dice qué campo lo impide, y la copia se escribe a mano o con un método
`copy` propio en un `impl`, que vale antes que este.

Ponerle nombre a un campo o a un elemento para leerlo no se lo lleva: después de
`let pose = player.pose` (o `let e = list[i]`), si `pose` solo se lee y el lugar
no cambia mientras se usa, es un préstamo, como un parámetro que la función solo
lee. Si el lugar cambia mientras tanto, `let` mueve como siempre.

## 8.2 Los structs se prestan

Pasar un struct a una función **no** lo mueve: la función lo recibe prestado
mientras dura la llamada, y después sigue siendo tuyo. Lo que la función
cambie adentro, se ve afuera (lo viste en el capítulo 4):

```scar
struct Count {
    balance: i64
}

fn charge_comision(c: Count) {
    c.balance = c.balance - 500
}

fn main() {
    let c = Count { balance: 10000 }
    charge_comision(c)
    charge_comision(c)
    print(c.balance)
}
```

```
9000
```

La excepción es una función que **se queda** con lo que recibe: lo guarda en
una lista, lo mete en otro struct, lo manda a otra tarea o lo devuelve (8.4).
Entonces ya no es un préstamo, y el compilador lo trata como un movimiento en
quien la llama. El error dice por qué:

```scar-error
struct Request {
    number: i32
}

fn enqueue(queue: Vec<Request>, p: Request) {
    queue.push(p)
}

fn main() {
    let queue: Vec<Request> = vec_new()
    let p = Request { number: 1 }
    enqueue(queue, p)
    print(p.number)
}
```

```
... Se movió en la línea 12: encolar() se queda con su parámetro 'p' porque guarda 'p' con .push() (línea 6) (línea 13)
```

## 8.3 Un `Vec` o un `Map` también se presta

Con las colecciones es igual: un `Vec` o un `Map` que le pasas a una función se
presta. La función puede leerlo, agrandarlo o cambiar sus elementos, y lo que
haga se ve afuera:

```scar
fn add(v: Vec<i32>, x: i32) {
    v.push(x)
}

fn tally(m: Map<str, i32>, word: str) {
    match m.get(word) {
        Some(n) => m.set(word, n + 1),
        None => m.set(word, 1),
    }
}

fn main() {
    let numbers: Vec<i32> = vec_new()
    add(numbers, 1)
    add(numbers, 2)
    print(numbers)
    let times: Map<str, i32> = map_new()
    tally(times, "hola")
    tally(times, "hola")
    print(times.get("hola"))
}
```

```
[1, 2]
Some(2)
```

También se presta un campo (`add(inv.items, 3)`), un elemento de una lista
de listas (`add(filas[0], 3)`) o una lista recién armada
(`add([1, 2], 3)`, que se libera al terminar la línea).

Lo que no se puede es pasar, en una misma llamada, una parte prestada y lo que la
contiene, si la función podría cambiarle el lugar a esa parte por el otro lado:

- una fila y su tabla (`f(filas[0], filas)`), si la función puede agrandar o
  cambiar la tabla: la fila vive dentro de ella, y al crecer la tabla se muda;
- un campo y su struct (`f(c.weights, c)`), si la función puede **reasignar** ese
  campo (`c.weights = ...`), directo o a través de otra función: lo que recibió como
  campo sería el valor de antes, que ya no está.

```scar-error
struct Layer {
    weights: Vec<f64>
}

fn redo(c: Layer, p: Vec<f64>) -> f64 {
    c.weights = [0.0, 0.0]
    return p.sum()
}

fn main() {
    let c = Layer { weights: [1.0, 2.0] }
    print(redo(c, c.weights))
}
```

```
... no se puede pasar 'c.weights' y, en la misma llamada, lo que lo contiene a rehacer(): rehacer() puede reasignar 'c.weights' por el otro argumento, y lo que recibió como 'c.weights' quedaría mirando el objeto de antes. Hazlo en dos pasos (línea 12)
```

Todo lo demás sí se puede: que la función solo lea, que cambie números, que
agrande el campo (`c.weights.push(x)` cambia lo de adentro, y eso se ve igual por
los dos lados), o pasar dos partes distintas del mismo dato (`f(c.weights, c.sesgos)`,
`f(filas[0], filas[1])`).

Y la excepción es la misma que con los structs: si la función **se queda** con
la colección (la devuelve, la guarda en otra lista o en un struct, la manda a
otra tarea), la recibe movida, y quien la llama ya no la tiene:

```scar-error
fn save(all: Vec<Vec<i32>>, v: Vec<i32>) {
    all.push(v)
}

fn main() {
    let all: Vec<Vec<i32>> = vec_new()
    let w = [1, 2, 3]
    save(all, w)
    print(w)
}
```

```
... Se movió en la línea 8: guardar() se queda con su parámetro 'v' porque se lo pasa a .push(), que se queda con él (línea 2) (línea 9)
```

Dos casos reciben siempre la colección movida: una `task` (corre en otro hilo)
y una función genérica (`fn largo<T>(v: Vec<T>)`). Una función que guardas en
una variable (`let f = suma`) presta, como si la llamaras directo; por eso no
puedes guardar una que se queda con lo que recibe: el compilador te dice cuál
parámetro y por qué.

## 8.4 Devolver entrega

Una función que crea un valor y lo devuelve le entrega la propiedad a quien
la llamó:

```scar
fn list_of(n: i32) -> Vec<i32> {
    let v: Vec<i32> = vec_new()
    for i in 0..n {
        v.push(i * i)
    }
    return v
}

fn main() {
    let squared = list_of(5)
    print(squared)
}
```

```
[0, 1, 4, 9, 16]
```

`v` nació adentro de `list_of`, pero no se libera al terminar la función: se
entregó con `return`, y su dueño ahora es `squared`.

Lo mismo pasa si lo que devuelve es uno de sus parámetros: devolverlo es
quedárselo y entregarlo. Una función que a veces devuelve su parámetro y a
veces uno nuevo es dueña de lo que recibe: en el camino que devuelve el nuevo,
suelta el que recibió. Quien la llama le entrega su valor y recibe siempre uno
propio:

```scar
struct Model {
    w: f64
    steps: i32
}

fn train(m: Model, x: f64) -> Model {
    if x == 0.0 {
        return m
    }
    return Model { w: m.w + x, steps: m.steps + 1 }
}

fn main() {
    let mut m = Model { w: 0.0, steps: 0 }
    for i in 0..3 {
        m = train(m, 0.5 * i)
    }
    print(m.w, m.steps)
}
```

```
1.5 2
```

Después de `train(m, ...)`, el `m` de antes ya no es tuyo: si lo vuelves a
usar sin reasignarlo, el error dice que `entrenar() se queda con su parámetro
'm' porque devuelve 'm'`. Así nunca hay dos nombres para el mismo valor, y el
compilador sabe sin correr el programa quién suelta cada cosa.

## 8.5 Las colecciones son dueñas de lo que guardan

`push` mueve el valor adentro de la lista, y `get` solo te lo deja mirar
(capítulo 6): lo que da sigue siendo de la lista, que es su única dueña, y por
eso no se puede mandar por un canal, guardar en otra colección ni devolver. Para
quedarte con un elemento, sácalo: `pop` toma el último, `replace` lo cambia por
otro y te lo devuelve (en un `Map`, `remove`). Desde ahí es tuyo:

```scar
struct Station {
    name: str
    readings: i32
}

fn main() {
    let stations: Vec<Station> = vec_new()
    stations.push(Station { name: "norte", readings: 0 })

    let e = stations.replace(0, Station { name: "", readings: 0 })
    e.readings = e.readings + 10
    stations.set(0, e)

    match stations.get(0) {
        Some(x) => print(x.name, x.readings)
        None => {}
    }
}
```

```
norte 10
```

## 8.6 Mover adentro de un loop

Un loop corre su cuerpo muchas veces. Si adentro mueves algo que se declaró
afuera, la segunda vuelta lo usaría ya movido. El compilador lo ve:

```scar-error
struct Datum {
    n: i32
}

fn main() {
    let list: Vec<Datum> = vec_new()
    let d = Datum { n: 1 }
    for i in 0..3 {
        list.push(d)
    }
}
```

```
ERROR DE TIPO: 'd' se mueve acá, adentro del loop de la línea 8, pero es de afuera: la vuelta siguiente lo volvería a usar ya movido. Se arregla moviéndolo una sola vez fuera del loop, guardando una copia, o dándole otro valor antes de usarlo en cada vuelta (línea 9)
```

Lo normal es crear el valor adentro, uno nuevo en cada vuelta:

```scar
struct Datum {
    n: i32
}

fn main() {
    let list: Vec<Datum> = vec_new()
    for i in 0..3 {
        let d = Datum { n: i * 10 }
        list.push(d)
    }
    print(list.len())
}
```

```
3
```

También vale darle otro valor antes de volver a usarlo, o moverlo y salir del
loop en el mismo camino (`list.push(d)` y `break`).

Adentro de un `if` es igual, aunque el `if` no se cumpla en todas las vueltas:
en cuántas se cumple depende de los datos, y dos de esas vueltas lo moverían dos
veces. El compilador lo dice al compilar:

```scar-error
struct Datum {
    n: i32
}

fn main() {
    let list: Vec<Datum> = vec_new()
    let d = Datum { n: 1 }
    for i in 0..3 {
        if i > 0 {
            list.push(d)
        }
    }
}
```

Si tiene que moverse una sola vez, la forma natural es guardarlo en un `Option` y
sacarlo con un `match` la primera vez:

```scar
struct Datum {
    n: i32
}

fn main() {
    let list: Vec<Datum> = vec_new()
    let mut held: Option<Datum> = Some(Datum { n: 1 })
    for i in 0..3 {
        if i > 0 {
            match held {
                Some(d) => { list.push(d) }
                None => {}
            }
            held = None
        }
    }
    print(list.len())
}
```

```
1
```

Un `if` que da una variable y va directo a una función que solo lo lee no mueve
nada: `total = total + weight(if i > 1 { gold } else { plain })` presta `gold` o
`plain` en cada vuelta, como `weight(gold)`.

## 8.7 Cuándo se libera

No hay que hacer nada: el compilador libera cada valor cuando su dueño
termina.

- Una variable se libera al final del bloque donde se declaró (la función, el
  cuerpo de un `if`, una vuelta de un loop), salvo que se haya movido o
  devuelto.
- Lo que está dentro de una colección o de un struct se libera con ella.
- Un valor que reemplazas (`x = otro`) libera el que había.

Liberar no siempre significa devolverle la memoria al sistema operativo: en el
binario, lo que se libera queda en una lista del hilo y el próximo valor del
mismo tamaño lo reusa, que es mucho más rápido que pedir memoria nueva. La
lista tiene un tope, así que un programa que corre mucho no crece. Para ti no
cambia nada: cada valor se libera en el mismo momento de siempre.

Esto vale igual en el intérprete y en el binario. En el binario se puede
comprobar con las herramientas de C que detectan pérdidas de memoria
(AddressSanitizer): mientras se desarrolla SCAR, cada programa de prueba se
compila con ellas y tiene que dar cero pérdidas.

## 8.8 Ejercicios

1. Escribe un programa que mueva un struct a otra variable y lee el error.
   Después arréglalo usando solo la variable nueva.
2. Escribe una función que reciba un `Vec<i32>`, le agregue un elemento y lo
   devuelva. Después haz lo mismo con el `Vec` dentro de un struct prestado.
3. Escribe `fn copy_of(p: Point) -> Point` que arme un struct nuevo con los
   mismos campos. ¿Cuándo te sirve?
4. En el ejemplo de 8.6, agrega `break` después del `push` en el loop con `d`
   de afuera. ¿Lo acepta el compilador? ¿Por qué?

El programa de este capítulo está en `tutorial/08_ownership.scar`.
