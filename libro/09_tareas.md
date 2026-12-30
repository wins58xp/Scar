# 9. Tareas y regiones

Este es el capítulo que le da nombre a SCAR. Hasta acá todo corría en un solo
hilo, una línea después de otra. Ahora vas a lanzar **tareas** que corren al
mismo tiempo, en los núcleos de tu procesador, y vas a ver por qué en SCAR no
pueden pisarse entre ellas.

> **Una tarea y una región de memoria son la misma cosa.** Todo lo que una
> tarea crea es suyo, y cuando la tarea termina, se libera.

## 9.1 `task`, `spawn` y `join`

Una tarea se declara como una función, con `task` en vez de `fn`. `spawn` la
lanza y devuelve enseguida un *handle*; `.join()` espera a que termine y da lo
que devolvió:

```scar
task count_primes(start_at: i32, until: i32) -> i32 {
    let mut n = 0
    for x in start_at..until {
        let mut prime = x > 1
        let mut d = 2
        while d * d <= x and prime {
            if x % d == 0 {
                prime = false
            }
            d = d + 1
        }
        if prime {
            n = n + 1
        }
    }
    return n
}

fn main() {
    let a = spawn count_primes(0, 50000)
    let b = spawn count_primes(50000, 100000)
    print("primos menores que 100000:", a.join() + b.join())
}
```

```
primos menores que 100000: 9592
```

Las dos mitades se cuentan en paralelo, cada una en un núcleo. Mientras
tanto `main` sigue: recién `.join()` la hace esperar.

Una tarea es liviana: no es un hilo del sistema. El programa compilado tiene
un hilo por núcleo y reparte entre ellos todas las tareas que lances, así que
puedes tener cien mil vivas a la vez sin problema. Cuando una espera (un
`join`, un canal, un `sleep`), le deja su lugar a otra.

Una `task` también se llama directo, sin `spawn`: entonces corre acá, como una
fn, y con las reglas de una fn (lo que solo mira lo recibe prestado y acepta un
pedazo). Así la misma cuenta sirve para un trabajo chico, hecho en el momento,
y para uno grande, repartido en tareas:

```scar
task total(v: Vec<i32>, k: i32) -> i32 {
    let mut s = 0
    for x in v {
        s = s + x * k
    }
    return s
}

fn main() {
    let v = [1, 2, 3, 4]
    let t = spawn total([1, 2, 3, 4], 3)
    print(total(v, 3), t.join(), total(v[1..3], 10), v.len())
}
```

```
30 30 50 4
```

Una task con `accepts` recibe canales por su handle (§9.7); llamada directo no
tiene handle, así que eso es un error que lo dice.

## 9.2 Cada tarea es dueña de su región

Todo lo que una tarea crea vive en su región, y la región es de esa tarea
sola. Cuando termina (porque devolvió, por un error, o porque la cancelaron),
lo que quede se libera. Lo que devuelve con `return` pasa a quien hizo
`join()`, así que el resultado sobrevive a la tarea que lo creó.

Lo que le pasas a `spawn` **se mueve** a la tarea, igual que con `let b = a`
(capítulo 8). Es la regla que impide que dos tareas toquen el mismo dato al
mismo tiempo:

```scar-error
struct Counter {
    value: i32
}

task add_up_much(c: Counter) -> i32 {
    for i in 0..1000 {
        c.value = c.value + 1
    }
    return c.value
}

fn main() {
    let c = Counter { value: 0 }
    let t = spawn add_up_much(c)
    c.value = 5
    print(t.join())
}
```

Si `spawn` prestara `c` como una función normal, `main` y la tarea cambiarían
el mismo contador a la vez, cada una en su núcleo: una *condición de carrera*, el
error más difícil de encontrar en programas concurrentes. En SCAR no compila.
La forma correcta es que cada tarea tenga lo suyo y devuelva el resultado:

```scar
struct Counter {
    value: i32
}

task add_up_much(c: Counter, times: i32) -> i32 {
    for i in 0..times {
        c.value = c.value + 1
    }
    return c.value
}

fn main() {
    let t1 = spawn add_up_much(Counter { value: 0 }, 1000)
    let t2 = spawn add_up_much(Counter { value: 0 }, 2000)
    print("total:", t1.join() + t2.join())
}
```

```
total: 3000
```

## 9.3 Canales: hablar mientras se corre

`join` sirve para el resultado final. Para que dos tareas se pasen datos
**mientras** corren está `Chan<T>`, un canal: `send` mete un valor, `recv` lo
saca.

```scar
task produce(ch: Chan<i32>) -> i32 {
    for i in 1..6 {
        ch.send(i * i)
    }
    ch.close()
    return 0
}

task consume(ch: Chan<i32>) -> i32 {
    let mut total = 0
    while let Some(v) = ch.recv() {
        total = total + v
    }
    return total
}

fn main() {
    let ch: Chan<i32> = chan_new()
    let p = spawn produce(ch)
    let c = spawn consume(ch)
    p.join()
    print("suma de los cuadrados del 1 al 5:", c.join())
}
```

```
suma de los cuadrados del 1 al 5: 55
```

- `ch.send(x)` manda `x`. El valor **se mueve** por el canal: deja de ser de
  quien lo mandó y pasa a ser de quien lo recibe. Por eso un canal es seguro
  y compartir un struct no.
- `ch.recv()` espera hasta que llegue algo y da `Some(value)`, o `None` cuando
  el canal está cerrado y vacío. De ahí el `while let`.
- `ch.close()` avisa que no va a llegar nada más.
- `ch.try_recv()` no espera: da `Some(v)` si hay algo en ese momento y `None`
  si no. Sirve para un loop que no puede quedarse parado, como una ventana que
  se redibuja.

Un mismo canal se puede pasar a varias tareas (un canal no se mueve: es el
caño, no el agua). `chan_new(10)` crea un canal con capacidad: si tiene 10
valores sin leer, `send` espera a que alguien lea. Así quien produce rápido no
llena la memoria.

## 9.4 Nadie sobrevive a quien lo creó

En SCAR, una tarea no puede quedar corriendo huérfana. Si quien la lanzó
termina antes que ella (normalmente o por un error), la tarea se **cancela**, y
con ella sus propias hijas, en cascada. Es lo que se llama *concurrencia
estructurada*: las tareas forman un árbol, y ninguna rama vive más que su
tronco.

```scar
task work_forever(n: i32) -> i32 {
    while true {
        sleep(0.01)
    }
    return n
}

fn main() {
    let t = spawn work_forever(1)
    sleep(0.05)
    print("main termina; la tarea se cancela sola")
}
```

```
main termina; la tarea se cancela sola
```

El programa termina: la tarea que corría para siempre se canceló cuando
`main` terminó.

## 9.5 Cuando algo falla adentro de una tarea

Un panic en una tarea **sube** por `join` hasta quien la espera, y cancela a
sus hermanas por el camino. Cada nivel deja una línea en la salida de
errores:

```scar-panic
task child(n: i32) -> i32 {
    if n > 1 {
        panic("n demasiado grande")
    }
    return n
}

fn main() {
    print("antes")
    let t = spawn child(5)
    print(t.join())
}
```

```
antes
[PANIC] la tarea 'child' murió: n demasiado grande
  en child (programa.scar:3)
[PANIC] main murió porque su hija 'child' panickeó: n demasiado grande
  en child (programa.scar:3)
```

Para un error esperable, la tarea devuelve un `Result` y quien hace `join`
decide qué hacer (capítulo 5).

## 9.6 Deadlocks

Un *deadlock* es cuando todas las tareas esperan algo que nadie va a hacer:
un `recv` de un canal vacío que nadie va a llenar, un `join` en círculo. SCAR
lleva la cuenta de las tareas vivas y de las que están esperando. Si **todas**
esperan y nada avanza, ninguna va a poder seguir, y en vez de colgarse el
programa termina con un panic que lo explica:

```scar-panic
fn main() {
    let ch: Chan<i32> = chan_new()
    print("espero algo que nunca llega...")
    let v = ch.recv()
    print(v)
}
```

```
espero algo que nunca llega...
[PANIC] main murió: deadlock: todas las tareas están esperando un canal o un join() y ninguna puede seguir (un send() a un canal lleno o un recv() de uno vacío que nadie va a llenar; ¿falta un ch.close() o una tarea que lea?)
  en main (programa.scar:4)
```

Una tarea que duerme (`sleep`), lee de la red o hace cuentas no cuenta como
esperando, así que esto no da falsas alarmas.

En el binario el deadlock se nota en el acto. El intérprete espera unos
segundos sin que nada avance antes de darlo.

## 9.7 Guardar un handle para después

Un handle de una tarea que da un `T` tiene tipo `Task<T>`. Se puede guardar en
un `Option`, en un struct o en un `Vec`, para lanzar la tarea cuando haga falta
y esperarla al final:

```scar
task squared(n: i32) -> i32 {
    return n * n
}

fn main() {
    let tasks: Vec<Task<i32>> = vec_new()
    for i in 1..5 {
        tasks.push(spawn squared(i))
    }
    let mut total_sum = 0
    while let Some(t) = tasks.pop() {
        total_sum = total_sum + t.join()
    }
    print("1 + 4 + 9 + 16 =", total_sum)
}
```

```
1 + 4 + 9 + 16 = 30
```

Una lista de `Task<i32>` acepta tareas de distintas clases, mientras todas den un
`i32`. Si quieres decir cuál es la tarea, va su nombre: `Task<i32, squared>`. Así
`inject_chan` (capítulo 17) revisa al compilar que esa tarea acepte el canal; sobre
un `Task<i32>` sin nombre lo revisa al correr, y si la tarea no lo acepta da `Err`.

Lo que un handle no puede es **salir de la región que lanzó la tarea**: una
tarea no devuelve un handle ni lo manda por un canal, porque esa región va a
esperar o cancelar a sus hijas cuando termine.

## 9.8 Una tabla compartida

Las tareas no comparten memoria: se pasan valores por canales. Hay una sola
excepción, hecha a propósito: la **`Shared`**, un arreglo de `u64` de largo
fijo que ven todas las tareas que lo tienen. Sirve para lo que un canal no
resuelve bien: muchas tareas que trabajan en lo mismo y se ayudan escribiendo
en una tabla común. Por ejemplo, la tabla de transposición de un motor de
ajedrez que busca en paralelo.

```scar
task helper(t: Shared, start_at: i32) -> i32 {
    t.set(start_at, 42)        # la ve también quien la creó
    return start_at
}

fn main() {
    let t = shared_new(1 << 20)      # un millón de u64, en cero
    let h = spawn helper(t.clone(), 7)  # la MISMA tabla, no una copia
    print(h.join(), t.get(7))             # 7 42
}
```

- `shared_new(n)` la crea con `n` números en cero.
- `t.get(i)` y `t.set(i, x)` leen y escriben el número `i`. Fuera de rango
  es un panic, como `v[i]`. Con `scar build --fast` no se revisa.
- `t.prefetch(i)` le pide al procesador que vaya trayendo el número `i` a la
  caché, sin leerlo ni cambiarlo: un motor de ajedrez lo pide al hacer la
  jugada, y cuando lo lee en el nodo siguiente ya está cerca. No cambia lo que
  hace el programa, solo puede hacerlo un poco más rápido (en `scar run` no
  hace nada). Fuera de rango es un panic, como `t.get(i)`.
- `t.len()` da `n`.
- `t.clone()` da otra referencia a la **misma** tabla. Pasar `t` sin más a
  `spawn`, o guardarla en un campo de struct, también la comparte: una
  `Shared` nunca se copia ni se mueve, como un canal. La tabla se libera
  cuando la suelta la última tarea que la tenía.

Cada lectura y cada escritura de un número es atómica: nunca se lee un número
a medias. Pero entre dos números no hay orden. Si una entrada son dos números
que van juntos, otra tarea puede estar escribiendo justo entre uno y otro, y
quedar mezclados. La forma de siempre es guardar `[clave ^ dato, dato]` y, al
leer, aceptar la entrada solo si `e0 ^ e1` da la clave que se buscaba: una
mezclada no pasa y se descarta sola. El ejemplo `381_shared_several_regions`
lo hace con siete tareas a la vez.

Para ese caso hay dos más, que leen y escriben los dos números de una vez (el
índice `i` tiene que ser par, con `i + 1` dentro de la tabla):

- `t.set_pair(i, a, b)` deja `a` en `i` y `b` en `i + 1`.
- `t.find_pair(i, a)` lee los dos juntos: si en `i` está `a`, da `Some` con el
  de `i + 1`; si no, `None`.

Quien lee con `find_pair` ve los dos de antes o los dos nuevos, nunca uno de
cada escritura: la clave se guarda tal cual, sin la cuenta `clave ^ dato`. (Si
alguien escribe esos lugares de a uno con `set`, eso sigue pudiendo mezclarse.)
En el binario, en un procesador x86 con AVX, cada par es una sola instrucción
de 16 bytes; si no, un candado muy corto.

```scar
fn main() {
    let t = shared_new(8)
    t.set_pair(2, 77, 1234)
    print(t.find_pair(2, 77), t.find_pair(2, 78), t.get(3))
}
```

```
Some(1234) None 1234
```

El ejemplo `388_shared_pairs` lo hace con siete tareas a la vez.

### Cada tarea en su núcleo

`pin_core(k)` le pide al sistema que la tarea que la llama corra siempre en
el núcleo `k` del procesador (el `k`-ésimo de los que el programa puede usar; si
`k` es más grande, da la vuelta). Para una búsqueda en paralelo, donde cada tarea
trabaja mucho rato con sus datos, evita que salte de un núcleo a otro y pierda lo
que tenía en la caché. Es un pedido: no cambia lo que el programa calcula, en
`scar run` no hace nada, y si dos tareas piden el mismo lugar la segunda sigue
suelta. Main puede llamarla también.

```scar
task helper(k: i32) -> i32 {
    pin_core(k)
    return k * 10
}

fn main() {
    pin_core(0)
    let a = spawn helper(1)
    let b = spawn helper(2)
    print(a.join() + b.join())
}
```

```
30
```

`pin_core(k)` usa el número que le dan. Si corren varios programas a la vez
(un torneo con varios motores, cada uno en su proceso), todos pedirían los
mismos núcleos y se amontonarían. Para eso está `pin_free_core()`: elige un
núcleo que ninguna otra tarea ni otro programa tenga tomado, y dice cuál (de 0
en adelante), o -1 si no queda ninguno. Cuando la tarea termina, su núcleo queda
libre para otra; si el programa se cierra (o se cae), el sistema los suelta
todos. En `scar run` da siempre -1.

```scar
task region() -> i32 {
    let q = pin_free_core()
    # ... buscar ...
    return q
}
```

Una `Shared` va en una variable, un parámetro, un campo de struct, un `Option`,
un `Result` o lo que devuelve una fn. Todavía no puede ir adentro de un `Vec`, un
`Map` o un canal (un struct que la tiene en un campo, sí). Y una `task` no
la devuelve: quien la lanzó ya la tiene.

## 9.9 Prestar a varias tareas: `lend`

`spawn` mueve lo que recibe, así que dos tareas no pueden recibir el mismo `Vec`. Pero si las dos solo lo
van a **leer**, no hay ningún peligro en que lo miren a la vez. Eso es `lend` (prestar):

```scar
task total_sum(v: Vec<u32>, start_at: i32, until: i32) -> i64 {
    let mut s: i64 = 0
    for i in start_at..until { s = s + to_i64(v[i]) }
    return s
}

fn main() {
    let v: Vec<u32> = vec_new()
    for i in 0..1000 { v.push(to_u32(i)) }
    lend v {
        let t1 = spawn total_sum(v, 0, 500)
        let t2 = spawn total_sum(v, 500, 1000)
        print(t1.join() + t2.join())
    }
    v.push(7)
    print(v.len())
}
```

```
499500
1001
```

Nada se copia: las dos tareas leen el `v` de `main`. Las reglas:

- **Adentro del bloque, `v` es de solo lectura para todos**, también para quien lo presta. Si la tarea, o
  una fn a la que se lo pasa, lo cambia o se lo guarda, no compila, y el error dice cuál y en qué línea.
- **El bloque termina cuando terminan sus tareas**, les hagas `join` o no. También si sales antes con `return`,
  `break`, `continue` o `?`. Recién ahí `v` vuelve a ser tuyo para cambiarlo.
- Si una de sus tareas falla, falla también quien las lanzó, aunque no le haya hecho `join`.
- Las tareas no salen del bloque: su `Task` no se guarda afuera ni se devuelve.
- Se prestan `Vec`, `Map`, structs y enums, uno o varios (`lend capas, paleta { ... }`), y también se puede pasar una
  parte de lo prestado: `spawn dibujar(capas[i])`, o `spawn dibujar(c)` en un `for c in capas`.

```scar-error
task add(v: Vec<i32>) {
    v.push(1)
}

fn main() {
    let v: Vec<i32> = vec_new()
    lend v {
        spawn add(v)
    }
}
```

```
'v' está prestada: adentro de 'lend' solo se lee, y aquí el programa le pasa 'v' a agregar(), que lo
cambia o se lo queda: agregar() le hace .push() a 'v' (línea 2)
```

`lend` cuesta casi nada (lanzar y esperar dos tareas toma unos microsegundos), así que se puede usar en
cada cuadro de un programa.

### Prestar para escribir: `lend mut`

Si las tareas tienen que **escribir**, cada una tiene que hacerlo en una parte distinta. Con `mut`, un `Vec` se presta de a
pedazos:

```scar
struct Layer {
    width: i32
    height: i32
    px: Vec<u32>
}

task paint(px: Vec<u32>, color: u32) {
    px.fill(color)
}

fn main() {
    let c = Layer { width: 3, height: 4, px: vec_new() }
    for i in 0..c.width * c.height { c.px.push(to_u32(0)) }
    lend mut c.px {
        let half = c.width * 2
        spawn paint(c.px[0..half], to_u32(7))
        spawn paint(c.px[half..c.px.len()], to_u32(9))
    }
    print(c.px)
}
```

```
[7, 7, 7, 7, 7, 7, 9, 9, 9, 9, 9, 9]
```

Nada se copia: las dos tareas escriben en el `c.px` de `main`. Para la tarea, su pedazo es un `Vec` común que empieza en 0. Las
reglas:

- **Los pedazos de un bloque no se cruzan.** Se revisa al lanzar cada tarea; si dos se cruzan, es un `panic` que dice cuáles
  (`[0..6] and [4..12] overlap`). Los vacíos no se cruzan con nada.
- **Adentro del bloque nadie más toca ese `Vec`**, tampoco quien lo presta: solo le puede pedir `len()`. El resto de `c` se lee,
  y se presta, campo por campo (`c.width`), pero no `c` entero, porque lleva a `c.px` adentro.
- La tarea no le cambia el largo a su pedazo (`push`, `pop`) ni se lo queda. Sí puede volver a repartirlo, con su propio `lend mut`.
- Se presta así un `Vec` de números o `bool`. Varios a la vez, y junto a otros que solo se leen:
  `lend t, mut c.px, mut c.mascara { ... }`.

¿Y si cada tarea tiene que cambiar algunos de los `Vec` que hay adentro de otro (las filas de una tabla, las baldosas de un
dibujo)? Eso no necesita `lend`: mover un `Vec` no copia sus datos, así que se los saca, se los das a la tarea, y ella los
devuelve.

```scar
task add_up(rows: Vec<Vec<i32>>, k: i32) -> Vec<Vec<i32>> {
    for f in rows { for i in 0..f.len() { f[i] = f[i] + k } }
    return rows
}

fn main() {
    let table: Vec<Vec<i32>> = [[1, 2], [3, 4], [5, 6]]
    let theirs: Vec<Vec<i32>> = vec_new()
    theirs.push(table.replace(0, vec_new()))
    theirs.push(table.replace(2, vec_new()))
    let t = spawn add_up(theirs, 10)
    let come_back = t.join()
    table.set(0, come_back.replace(0, vec_new()))
    table.set(2, come_back.replace(1, vec_new()))
    print(table)
}
```

```
[[11, 12], [3, 4], [15, 16]]
```

## 9.10 Ejercicios

1. Reparte la suma de 1 a 10.000.000 entre 4 tareas y compara el tiempo con
   una sola (`now()` es un reloj en segundos: la resta de dos llamadas es el
   tiempo que pasó).
2. Escribe un productor que mande los 20 primeros pares por un canal y un
   consumidor que los sume.
3. Arma un *pool*: 3 tareas que leen números de un mismo canal y devuelven
   cuántos procesó cada una.
4. Escribe un programa con un deadlock a propósito: dos tareas que esperan
   cada una el canal de la otra.

El programa de este capítulo está en `tutorial/09_tasks.scar`.
