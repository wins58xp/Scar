# 17. IA nativa

En este capítulo vas a juntar casi todo el libro: las cuentas, los structs, las
tareas y los canales, para escribir programas que **aprenden**. No hace falta
ninguna librería externa: las derivadas las calcula `lib/autodiff`, escrita en
SCAR, y el resto es el lenguaje de siempre.

La idea que lo ordena todo es la del capítulo 9: **una tarea es una región**.
Un modelo que aprende vive dentro de una tarea, que es su única dueña. Le llegan
datos por un canal, aprende, y nadie más puede tocar sus pesos. A eso lo
llamamos una **región cognitiva**.

## 17.1 Derivadas automáticas

Aprender, en casi toda la IA de hoy, es ajustar números (los *pesos*) para que
un error baje. Para saber hacia dónde moverlos hace falta la **derivada** del
error respecto de cada peso. Escribirla a mano es tedioso y frágil: cada vez que
cambia el modelo, cambia la fórmula.

`lib/autodiff` la calcula sola. Armas la cuenta paso a paso sobre una **cinta**,
que recuerda cada operación, y `backward` la recorre al revés aplicando la regla
de la cadena:

```scar
use "autodiff"

fn main() {
    let c = autodiff.tape()
    let x = autodiff.variable(c, 3.0)
    let y = autodiff.mul(c, x, x)
    autodiff.backward(c, y)
    print(autodiff.value(c, y))
    print(autodiff.grad(c, x))
}
```

```
9.0
6.0
```

`y = x²` vale 9 en `x = 3`, y su derivada, `2x`, vale 6. Nadie escribió `2x`:
salió de la cinta.

Cada valor de la cinta es un número (`i32`) que lo identifica; las operaciones
reciben y devuelven esos números. Hay `add`, `sub`, `mul`, `div`, `neg`,
`scale` (multiplicar por un número fijo), `square`, `exponential`,
`logarithm`, `tanh`, `sigmoid` y `relu`. Una cuenta más grande se arma igual:

```scar
use "autodiff"

fn main() {
    let c = autodiff.tape()
    let x = autodiff.variable(c, 0.5)
    let w = autodiff.variable(c, 2.0)
    # f = sigmoid(w * x) + x²
    let f = autodiff.add(c, autodiff.sigmoid(c, autodiff.mul(c, w, x)), autodiff.square(c, x))
    autodiff.backward(c, f)
    print("f =", autodiff.value(c, f))
    print("df/dx =", autodiff.grad(c, x))
    print("df/dw =", autodiff.grad(c, w))
}
```

```
f = 0.9810585786300049
df/dx = 1.3932238664829637
df/dw = 0.09830596662074093
```

`backward` calcula la derivada respecto de **todos** los valores de la cinta de
una vez, y cuesta lo mismo que hacer la cuenta: por eso este método (el *modo
reverso*) es el que usan las redes neuronales, que tienen miles de pesos y una
sola salida.

## 17.2 Aprender: descenso de gradiente

Con la derivada en la mano, aprender es repetir un paso muy simple: mover cada
peso un poquito en contra de su derivada. Supongamos que los datos siguen una
recta `y = 2x + 1` y no lo sabemos. El modelo es `pred = w * x + b`, y el error
de un ejemplo es `(pred - y)²`:

```scar
use "autodiff"

fn main() {
    let mut w = 0.0
    let mut b = 0.0
    let rate = 0.05
    let mut lap = 0
    while lap < 300 {
        for i in 0..5 {
            let x = to_f64(i) - 2.0
            let y = 2.0 * x + 1.0
            let c = autodiff.tape()
            let vw = autodiff.variable(c, w)
            let vb = autodiff.variable(c, b)
            let pred = autodiff.add(c, autodiff.scale(c, vw, x), vb)
            let error = autodiff.sub(c, pred, autodiff.constant(c, y))
            autodiff.backward(c, autodiff.square(c, error))
            w = w - rate * autodiff.grad(c, vw)
            b = b - rate * autodiff.grad(c, vb)
        }
        lap = lap + 1
    }
    print("w =", floor(w * 1000.0 + 0.5) / 1000.0, "b =", floor(b * 1000.0 + 0.5) / 1000.0)
}
```

```
w = 2.0 b = 1.0
```

Cada ejemplo arma su propia cinta, que se libera sola al terminar la vuelta del
`for`, como cualquier otro valor (capítulo 8). Si prefieres reusar una sola
cinta, `autodiff.clear(c)` la vacía.

La **tasa de aprendizaje** decide cuánto se mueve cada peso por paso. Muy chica
y aprende lento; muy grande y salta de un lado a otro sin llegar nunca. Vas a
jugar con ella en los ejercicios.

Lo importante: si mañana el modelo es otro (una curva, una red), el paso de
aprendizaje no cambia. Cambia la cuenta que armas sobre la cinta, y la derivada
sale sola.

## 17.3 Una región cognitiva

Hasta acá el modelo era un par de variables de `main`. En un programa real
llegan datos todo el tiempo, de varios lados, y el modelo tiene que seguir
aprendiendo mientras el resto del programa hace otras cosas. En SCAR eso es una
tarea:

```scar
use "autodiff"

struct Sample {
    x: f64
    y: f64
}

struct Model {
    w: f64
    b: f64
}

fn learn(m: Model, x: f64, y: f64, rate: f64) -> Model {
    let c = autodiff.tape()
    let w = autodiff.variable(c, m.w)
    let b = autodiff.variable(c, m.b)
    let pred = autodiff.add(c, autodiff.scale(c, w, x), b)
    let error = autodiff.sub(c, pred, autodiff.constant(c, y))
    autodiff.backward(c, autodiff.square(c, error))
    return Model { w: m.w - rate * autodiff.grad(c, w), b: m.b - rate * autodiff.grad(c, b) }
}

task region(samples: Chan<Sample>) -> Model {
    let mut m = Model { w: 0.0, b: 0.0 }
    while let Some(s) = samples.recv() {
        m = learn(m, s.x, s.y, 0.05)
    }
    return m
}

fn main() {
    let data: Chan<Sample> = chan_new()
    let h = spawn region(data)
    for i in 0..1000 {
        let x = to_f64(i % 9) - 4.0
        data.send(Sample { x: x, y: 2.0 * x + 1.0 })
    }
    data.close()
    let m = h.join()
    print("y =", floor(m.w * 100.0 + 0.5) / 100.0, "x +", floor(m.b * 100.0 + 0.5) / 100.0)
}
```

```
y = 2.0 x + 1.0
```

Fíjate en lo que **no** hay: ningún candado, ninguna variable compartida. El
modelo vive en la región de `region`; `main` solo le manda muestras por el canal
y, cuando cierra el canal, recibe el modelo terminado con `join`. Si quisieras
tocar `m` desde `main` mientras la región aprende, el compilador no te deja: no
hay forma de nombrarlo desde afuera.

Esto escala sin cambiar nada: diez regiones, cada una con su canal y su modelo,
aprenden a la vez en los núcleos de tu procesador, y no pueden pisarse porque
ninguna ve la memoria de otra.

### Pesos en `f32`

Un modelo grande son muchos números, y `f32` (capítulo 2) los guarda en la mitad
de memoria que `f64`, con unas 7 cifras. Es el formato de las GPU y de casi todas
las librerías de IA. Una región se escribe igual:

```scar
task average(input: Chan<f32>, rate: f32) -> f32 {
    let mut w: f32 = 0.0
    while let Some(x) = input.recv() {
        w = w + rate * (x - w)
    }
    return w
}

fn main() {
    let channel: Chan<f32> = chan_new(8)
    let h = spawn average(channel, 0.5)
    let mut i = 0
    while i < 20 {
        channel.send(to_f32(i) * 0.1)
        i = i + 1
    }
    channel.close()
    print("w =", h.join())
}
```

```
w = 1.8000002
```

### Una red entera en la cinta de vectores

La cinta de §17.1 tiene un nodo por cada número: una capa de 256 entradas y 256
neuronas son más de 130.000 nodos por ejemplo. `lib/autodiff` tiene también una
**cinta de vectores** en `f32` (`tape_v` y las funciones `v_`): cada valor es un
`Vec<f32>` entero, o una matriz guardada fila por fila, y cada operación es un
solo nodo. La capa `tanh(W·x + b)` son tres:

```scar
use "autodiff"

fn main() {
    let c = autodiff.tape_v()
    let w = autodiff.v_param(c, 1, 2, [0.0, 0.0])
    let b = autodiff.v_param(c, 1, 1, [0.0])
    let xs: Vec<f32> = [1.0, 2.0, -1.0, 0.5, 3.0, -2.0]
    let ys: Vec<f32> = [1.0, 0.0, 1.0]
    let mut lap = 0
    while lap < 200 {
        let mut i = 0
        while i < 3 {
            autodiff.v_reset(c)
            let x = autodiff.v_constant(c, [xs[2 * i], xs[2 * i + 1]])
            let z = autodiff.v_sigmoid(c, autodiff.v_add(c, autodiff.v_matvec(c, w, x), b))
            let target = autodiff.v_constant(c, [ys[i]])
            let loss = autodiff.v_mse(c, z, target)
            autodiff.v_backward(c, loss)
            autodiff.v_learn(c, 0.5)
            i = i + 1
        }
        lap = lap + 1
    }
    print("pesos:", autodiff.v_value_at(c, w, 0) > 0.0, autodiff.v_value_at(c, w, 1) > 0.0)
}
```

```
pesos: true true
```

Los pesos son **parámetros** de la cinta: `v_param` los declara una sola
vez (de `filas` x `columnas`, guardados fila por fila; un vector es una fila) y
la cinta se queda con ellos. En cada ejemplo, `v_reset` bota lo calculado
en el ejemplo anterior y deja los parámetros; `v_constant` agrega un vector
fijo (una entrada, un objetivo), que no lleva derivada; y `v_learn` le resta
a cada parámetro su gradiente por la tasa, en su lugar. Nada se copia de un
ejemplo al siguiente. (También se puede volver a cargar los pesos en cada
ejemplo con `v_clear`, `v_matrix` y `v_step`, que devuelve los pesos nuevos:
da exactamente lo mismo, pero copia los pesos dos veces por ejemplo, y con una
red grande eso cuesta más que la cuenta misma.) Entrenando la
misma red con las dos cintas, en un Ryzen de 12 hilos la de
vectores es unas 5 veces más rápida con una red chica y más de 20 veces con una
de 64 neuronas o más, y con 512 entradas y 512 neuronas usa 7 MB en vez de 46 MB. Por dentro, cada fila de `W·x` es un
`dot` sobre un pedazo de la matriz, y la vuelta hacia atrás usa `accumulate`
(§6.2). El capítulo 18 lo junta con §17.3: muchas regiones, cada una con su red y
su cinta de vectores, aprendiendo a la vez.

### La memoria de una región

Una región que aprende crea y suelta muchísimos valores chicos: muestras,
textos, los `Vec` de cada paso. En el binario, lo que una región suelta no
vuelve al sistema operativo: queda en una lista de su hilo, y el próximo valor
del mismo tamaño reusa ese lugar, sin pedirle memoria a nadie. La lista tiene un
tope, así que la memoria no sube aunque el programa corra horas. Y cuando una
región arma muestras y otra las suelta (el caso de un canal), lo que sobra pasa
en lotes de un hilo a otro.

Nada de esto se escribe ni se ve: el programa es el mismo, y cada valor se
sigue soltando en el momento exacto en que su dueño lo suelta (capítulo 8). No
hay recolector de basura. Medido con dos regiones que aprenden y se pasan
muestras por canales: 36.000 pasos en medio segundo, con unos 2,4 MB de
memoria, y lo mismo de una corrida a otra.

## 17.4 Darle un canal a una región que ya corre

A veces hay que cambiar algo de una región **mientras corre**: darle una fuente
de datos nueva, o un ajuste. Pasarlo al lanzarla no sirve, porque todavía no
existía. Para eso están `accepts`, `inject_chan` y `accept_chan`.

La tarea declara en su firma qué canales acepta recibir en caliente:

```scar-nocheck
task region(samples: Chan<Sample>) accepts Chan<f64> -> Model {
```

Desde afuera, `inject_chan(handle, channel)` le entrega un canal a la tarea que
corre detrás de ese handle. Devuelve un `Result`: falla si la tarea ya terminó o
si ya tiene un canal de ese tipo sin recoger.

Adentro, la tarea pregunta cuando le conviene con `accept_chan()`, que no
espera: da `Some(channel)` si alguien le inyectó uno, o `None`. Va siempre en un
`let` con el tipo escrito, porque de ahí sale qué canal se pide:

```scar-nocheck
let mut fresh: Option<Chan<f64>> = accept_chan()
while let Some(channel) = fresh {
    fresh = None
    while let Some(t) = channel.recv() {
        rate = t
    }
}
```

El programa de este capítulo, `tutorial/17_native_ai.scar`, lo junta todo: dos
regiones aprenden rectas distintas en paralelo, y a una de ellas `main` le
inyecta un canal con una tasa de aprendizaje nueva mientras ya está aprendiendo:

```
A: terminó con la tasa nueva, 0.05
A aprendió y = 2.0 x + 1.0
B aprendió y = -1.0 x + 3.0
```

Las dos aprenden su recta sin saber nada una de la otra. El cambio de tasa le
llega a A en algún momento de su entrenamiento (cuándo exactamente depende de
cómo el sistema reparte los núcleos), y A lo toma en la vuelta siguiente, sin
pararse.

## 17.5 Redes neuronales con `neuronalgames`

Para modelos más grandes que una recta, `lib/neuronalgames` trae redes
neuronales de capas densas listas para usar, con la retropropagación ya escrita.
Está pensada para el bucle de un juego: bots y criaturas que aprenden de
ejemplos o por evolución. El clásico es el **XOR**, que una recta no puede
aprender y una red con una capa oculta sí:

```scar
use "neuronalgames"

fn main() {
    let r = neuronalgames.net(2, 7)
    neuronalgames.layer(r, 4, neuronalgames.tanh())
    neuronalgames.layer(r, 1, neuronalgames.sigmoid())
    let d = neuronalgames.dataset(2, 1)
    neuronalgames.example(d, [0.0, 0.0], [0.0])
    neuronalgames.example(d, [0.0, 1.0], [1.0])
    neuronalgames.example(d, [1.0, 0.0], [1.0])
    neuronalgames.example(d, [1.0, 1.0], [0.0])
    neuronalgames.train(r, d, 3000, 0.5)
    for a in 0..2 {
        for b in 0..2 {
            neuronalgames.set_input(r, 0, to_f64(a))
            neuronalgames.set_input(r, 1, to_f64(b))
            neuronalgames.forward(r)
            print(a, "xor", b, "≈", floor(neuronalgames.output(r, 0) + 0.5))
        }
    }
}
```

```
0 xor 0 ≈ 0.0
0 xor 1 ≈ 1.0
1 xor 0 ≈ 1.0
1 xor 1 ≈ 0.0
```

`net(2, 7)` es una red de 2 entradas con semilla 7: la misma semilla da siempre
los mismos pesos iniciales, así que el programa da lo mismo en cada corrida, y
en el intérprete igual que en el binario. El apéndice B tiene el resto de la
librería: neuroevolución, guardar y leer una red, el error sobre un conjunto de
datos.

¿Cuándo usar cuál? `neuronalgames` cuando el modelo es una red de capas y
quieres resultados ya. `autodiff` cuando el modelo es tuyo: una fórmula física
con parámetros, una pérdida rara, algo que no es una red. Y cualquiera de los
dos vive cómodo dentro de una región cognitiva.

Para un modelo grande (millones de pesos, como un transformer) conviene trabajar
con matrices enteras: `c.accumulate_product(a, b, m, k, n)` (§6.2) hace el
producto de dos matrices de `f32` por mosaicos, con las instrucciones vectoriales
del procesador, y `lib/tensor` trae lo demás (transpuesta, softmax por filas,
rmsnorm, tanh y sigmoide en `f32`, y una suma en `f64`). Los pesos se guardan y
se leen con `f.write_f32(v)` y `f.read_f32(n)` (§11.1), bit a bit.

## 17.6 La GPU: `Gpu` y `GpuVec`

Entrenar una red grande en la CPU tarda horas; casi todo el tiempo se va en productos de
matrices, que la tarjeta gráfica hace muchas veces más rápido. `gpu_open()` da la tarjeta:

```scar
fn product(g: Gpu) -> Result<Vec<f32>> {
    let a = g.upload([1.0, 2.0, 3.0, 4.0])?    # 2x2, fila por fila
    let b = g.upload([5.0, 6.0, 7.0, 8.0])?
    let c: GpuVec<f32> = g.zeros(4)?
    g.accumulate_product(c, a, b, 2, 2, 2)     # c += a·b
    return g.download(c)
}

fn main() {
    match gpu_open() {
        Ok(g) => {
            print(product(g))                 # Ok([19.0, 22.0, 43.0, 50.0])
            g.close()
        }
        Err(e) => { print(e) }
    }
}
```

- `Gpu` es la tarjeta, con **una dueña a la vez**. Funciona como un `File`: se cierra con
  `g.close()` (no se cierra sola), un segundo `gpu_open()` da `Err` mientras esté abierta, y
  usarla cerrada da `Err`. Como un `Socket`, se mueve: se la puede dar a una tarea (la tarea
  dueña) y quien la dio ya no la usa.
- `GpuVec<f32>` son números `f32` en la memoria de la tarjeta (también hay `GpuVec<u32>` y
  `GpuVec<i32>`). La CPU no los indexa: se crean con `g.upload(v)?` o con `g.zeros(n)?`
  (escribiendo el tipo: `let x: GpuVec<f32> = g.zeros(n)?`), se cambian con
  `g.upload_into(x, v)?` y se leen con `g.download(x)?`, que da un `Vec`, o con
  `g.download_into(x, v)?`, que llena un `Vec` que ya existe (del mismo largo). Como un `Shared`
  (§9.8), copiar uno no copia los números: es otra referencia a los mismos, y la memoria se
  suelta con la última. Puede ir en un campo de struct (los pesos de una capa), en un `Option` y
  en un `Result`. Cambiar dos de lugar no copia nada: `let t = q.a`, `q.a = q.b`, `q.b = t`.
- Las cuentas no se esperan: se mandan juntas a la tarjeta cuando hace falta un número en la
  CPU (`download`, `upload_into` o `g.wait()?`). El programa se lee como si cada línea terminara
  en su lugar.
- `g.accumulate_product_strided(c, a, b, pasos)` hace muchos productos en un solo envío, con
  cada matriz en su lugar por pasos: 20 números (`nz1, m, k, n, nz2` y, para a, b y c, el
  desplazamiento y los pasos de lote, fila y columna). Una matriz traspuesta o las cabezas de la
  atención son solo otros pasos, sin copiar nada. Si dos elementos de c caen en el mismo lugar,
  o algo se pasa del final de su `GpuVec`, es un `panic` con el detalle.

**Los mismos bits en todos lados.** Cada elemento de c suma sus productos en orden, redondeando
cada producto y cada suma a `f32`, en el intérprete, en el binario sin tarjeta y en la tarjeta:
la salida es la misma, bit a bit. El binario usa la tarjeta solo si promete conservar los
subnormales, el signo del cero y el redondeo al más cercano; si no (o sin tarjeta), calcula en
la CPU. `SCAR_GPU=cpu` fuerza la CPU y `SCAR_GPU=nombre` elige una tarjeta por su nombre.
`g.device_name()` dice cuál quedó y `g.on_gpu()` si es una tarjeta.

El programa también puede elegir la CPU: `gpu_open_cpu()` da la misma `Gpu`, pero que calcula ahí aunque haya
tarjeta. Sirve cuando a la tarjeta no le alcanza la memoria: `zeros` da un `Err`, la tarjeta sigue sana y
`gpu_open()` la volvería a dar. Se cierra esa `Gpu`, se abre la de la CPU y se sigue, con los mismos números:

```scar
fn count(g: Gpu, n: i32) -> Result<f32> {
    let v: GpuVec<f32> = g.zeros(n)?
    return Ok(g.download(v)?.sum())
}

fn best_effort(n: i32) -> Result<f32> {
    let g = gpu_open()?
    let r = count(g, n)
    g.close()
    if r.is_ok() { return r }
    let c = gpu_open_cpu()?
    let r2 = count(c, n)
    c.close()
    return r2
}

fn main() -> Result<i32> {
    print(best_effort(1000)?)
    return Ok(0)
}
```

```
0.0
```

Y para elegir al abrir, un `if` que da la `Gpu` (o un `match`, también con `GpuVec`, `File`, `Task` o `Chan`): se abre
una sola, la de la rama que corre, y si su `?` falla no queda nada abierto:

```scar
fn main() -> Result<i32> {
    let on_cpu = true
    let g = if on_cpu { gpu_open_cpu()? } else { gpu_open()? }
    print(g.on_gpu())
    g.close()
    return Ok(0)
}
```

```
false
```

### Tu propia cuenta en la tarjeta: `gpu fn`

Lo que no es un producto de matrices se escribe como una `gpu fn`: una función que corre una vez
por cada `i`, todas a la vez en la tarjeta. `g.launch(f, n, ...)` la corre para `i = 0..n-1`:

```scar
gpu fn smooth(i: i32, outgoing: GpuVec<f32>, enters: GpuVec<f32>, weight: f32) {
    let n = enters.len()
    let left_side = if i == 0 { enters[i] } else { enters[i - 1] }
    let right_side = if i == n - 1 { enters[i] } else { enters[i + 1] }
    outgoing[i] = enters[i] * weight + (left_side + right_side) * 0.5 * (1.0 - weight)
}

fn main() -> Result<i32> {
    let g = gpu_open()?
    let enters: GpuVec<f32> = g.upload([0.0, 4.0, 0.0, 8.0])?
    let outgoing: GpuVec<f32> = g.zeros(4)?
    g.launch(smooth, 4, outgoing, enters, 0.5)
    print(g.download(outgoing)?)     # [1.0, 2.0, 3.0, 6.0]
    g.close()
    return Ok(0)
}
```

- El primer parámetro es la vuelta, `i: i32`. Los demás son `i32`, `u32`, `f32`, `bool`, structs y
  `Array` de esos (cada `i` recibe su copia) y `GpuVec`, que adentro sí se leen y se escriben
  con `v[x]`. Lo que se lanza no devuelve nada: deja su resultado en un `GpuVec`.
- Adentro es SCAR de siempre: `let`, `if`, `for`, `while`, `return`, las cuentas de enteros (que
  dan un `panic` si se pasan, como afuera) y de `f32`, cada una redondeada; `min`, `max`, `abs`,
  `sqrt`, `floor`, `exp`, `ln`, `sin`, `cos`, `pow`, las conversiones `to_f32`/`to_i32`/`to_u32`, `bits_f32`/`f32_from_bits` y `wrapping_add`/
  `wrapping_mul` de `u32`. Puede llamar a otras `gpu fn` (que devuelvan un valor), pero no a sí
  misma: la tarjeta no tiene pila. No hay textos, `print`, `Vec`, `f64` ni tareas; el compilador
  dice cuál.
- **Que el orden no cambie nada.** En la tarjeta las `i` van a la vez, así que en un `GpuVec` que
  la `gpu fn` escribe, lo que escribe una `i` no lo puede leer ni escribir otra. Leer lo que nadie
  escribe (como `enters` arriba) está bien. Si pasa, es un `panic` que dice dónde y con qué `i`:
  `choque: i = 0 escribe la posición 0 de un GpuVec e i = 1 también la escribe: ... (gpu fn f,
  línea 2, i = 1)`. Un índice fuera de rango o un desborde dicen lo mismo al final. Para algo
  que necesita leer al vecino que cambia, se separa en turnos: un `launch` escribe las celdas
  pares y el siguiente las impares.
- Da los mismos bits en el intérprete, en el binario sin tarjeta y en la tarjeta. En la tarjeta
  `launch` no espera: un índice fuera de rango o un desborde se ven, con el mismo mensaje, en la
  próxima llamada que mueva datos, espere o cierre. Los choques los buscan el intérprete y la CPU:
  prueba tu programa con `SCAR_GPU=cpu` antes de confiar en la tarjeta.
- Sin tarjeta, un `launch` se reparte entre los núcleos de la CPU, con los mismos bits y los mismos errores:
  no hace falta otra copia del código para ese caso. `SCAR_GPU_THREADS=n` dice cuántos hilos (1: uno
  solo). Si la `gpu fn` toca sus listas solo en `v[i]` (o `v[4*i + 1]` y parecidos), el compilador ve que
  no puede haber choques y no gasta en buscarlos.
- Un decimal en una cuenta con enteros es un `f64`, que la tarjeta no tiene: `to_f32(i) * 0.1` en vez de
  `i * 0.1`.
- `scar build --fast` no revisa los choques ni los índices, como con un `Vec`: solo para un programa ya
  probado. Con un choque, el resultado cambia de una corrida a otra, también en la CPU.
- Una `gpu fn` que recibe y devuelve solo números, `bool` o structs de eso también se llama desde una fn
  común, como cualquier fn: `let c = shade(x, blend)`. Corre en la CPU con el mismo código que un `launch` sin
  tarjeta, así que da los mismos bits que en la tarjeta, y la cuenta queda escrita una sola vez. Una que toca un
  `GpuVec` sigue siendo solo de `launch`: afuera nadie revisa los choques ni espera a la tarjeta.

**Cuando la tarjeta falla.** Una tarjeta puede quedarse sin memoria o dejar de responder, y eso
no es un error del programa: lo que mueve datos o espera da un `Result`, como un `File`.

- **No hay memoria** para un `GpuVec` nuevo: `zeros` o `upload` da `Err`, y la `Gpu` sigue
  sirviendo.
- **Falló la tarjeta**: todo da `Err` hasta cerrarla. Si falla en medio de un producto, que no da
  un `Result`, lo dice la próxima llamada que mueva datos o espere. Lo que había en sus `GpuVec` se
  perdió; después de `g.close()`, `gpu_open()` da la CPU por el resto del programa, con los mismos
  bits. Un entrenamiento que guarda sus pesos en un `Vec` cada tanto los vuelve a subir y sigue
  desde ahí.

Los errores del programa siguen siendo un `panic`: un largo que no calza, una posición que se pasa,
un `GpuVec` de una `Gpu` que se cerró. Para probar qué hace un programa cuando la tarjeta falla,
`SCAR_GPU_FAIL=3` hace fallar la tercera operación que mueve datos o espera, y
`SCAR_GPU_FAIL=memory:3` deja sin memoria al tercer `GpuVec`: igual con tarjeta y sin ella.

## 17.7 Ejercicios

1. En el programa de §17.2 prueba con `rate = 0.001` y con `rate = 0.5`. ¿Qué
   pasa con `w` y `b` en cada caso? ¿Por qué?
2. Cambia el modelo de §17.2 por una parábola, `pred = a * x² + b`, y los datos
   por `y = 3x² - 2`. Solo tienes que cambiar la cuenta sobre la cinta.
3. En §17.3, lanza tres regiones que aprendan rectas distintas y manda cada
   muestra a la que corresponda. Compara el tiempo con una sola región que
   aprenda las tres seguidas.
4. Intenta leer `m.w` desde `main` mientras la región de §17.3 corre. ¿Qué dice
   el compilador?
5. En `tutorial/17_native_ai.scar`, inyecta un segundo `Chan<f64>` a la región A
   sin que haya recogido el primero. ¿Qué devuelve `inject_chan`?
6. Con `neuronalgames`, cambia la capa oculta de §17.5 a 2 neuronas y después a
   1. ¿Desde cuántas aprende el XOR?
7. En la `gpu fn smooth` de §17.6, haz que escriba en `enters` en vez de en `outgoing`. ¿Qué dice el
   programa, y por qué el resultado dependería del orden en la tarjeta?
