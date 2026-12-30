# 5. Enums, `Option`, `Result` y errores

## 5.1 `enum`: un valor que es una de varias cosas

Un `enum` es un tipo cuyo valor es **una de varias variantes**. Cada variante
puede traer sus propios datos:

```scar
enum Shape {
    Circle(f64)
    Rect(f64, f64)
    Nothing
}

fn main() {
    let a = Circle(2.0)
    let b = Rect(3.0, 4.0)
    let c = Nothing
    print(a, b, c)
}
```

```
Circle(2.0) Rect(3.0, 4.0) Nothing
```

Una variante se crea con su nombre: como una llamada si trae datos, sin
paréntesis si no. Las variantes empiezan con mayúscula y se escriben sin el
nombre del enum delante, así que no se pueden repetir entre enums.

## 5.2 `match`: mirar qué variante es

`match` elige un brazo según la variante y le pone nombre a sus datos:

```scar
enum Shape {
    Circle(f64)
    Rect(f64, f64)
    Nothing
}

fn area(f: Shape) -> f64 {
    match f {
        Circle(r) => {
            return 3.14159 * r * r
        }
        Rect(width, height) => {
            return width * height
        }
        Nothing => {
            return 0.0
        }
    }
}

fn main() {
    print(area(Circle(1.0)), area(Rect(3.0, 4.0)), area(Nothing))
}
```

```
3.14159 12.0 0.0
```

Las reglas:

- **Tiene que cubrir todos los casos**, o terminar con `_ => ...`, el brazo
  para los que no se nombraron. Si falta uno, el compilador dice cuál. Así,
  cuando agregas una variante, el compilador te muestra cada `match` que hay
  que revisar.
- Un dato que no usas se escribe `_`: `Rect(width, _)`.
- Un brazo puede ser un bloque `{ ... }` o una sola expresión:
  `Nothing => print("nada")`.

```scar-error
enum Semaforo {
    Network
    Amarillo
    Green
}

fn main() {
    let s = Green
    match s {
        Network => print("para")
        Green => print("sigue")
    }
}
```

A ese `match` le falta `Amarillo`.

Un `match` también puede **dar un valor**: con `return match`, `x = match` o
`let x: T = match` (el `let` necesita el tipo escrito). Cada brazo es entonces
una expresión:

```scar
enum Shape {
    Circle(f64)
    Rect(f64, f64)
    Nothing
}

fn name(f: Shape) -> str {
    return match f {
        Circle(_) => "círculo"
        Rect(_, _) => "rectángulo"
        Nothing => "nada"
    }
}

fn main() {
    let r = Rect(3.0, 4.0)
    let width: f64 = match r {
        Rect(w, _) => w
        _ => 0.0
    }
    print(name(r), "de ancho", width)
}
```

```
rectángulo de ancho 3.0
```

## 5.3 Variantes con datos compuestos

Los datos de una variante no tienen que ser números o texto: pueden ser un
struct, un `Vec`, un `Map`, un `Option`, un `Result` u otro enum.

```scar
struct Point {
    x: i32
    y: i32
}

enum Figure {
    Line(Point, Point)
    Camino(Vec<Point>)
    Label(str, Option<Point>)
}

fn describe(f: Figure) -> str {
    return match f {
        Line(a, b) => "línea de " + to_str(a.x) + " a " + to_str(b.x)
        Camino(ps) => "camino de " + to_str(ps.len()) + " puntos"
        Label(t, _) => "etiqueta " + t
    }
}

fn main() {
    let mut ps: Vec<Point> = vec_new()
    ps.push(Point { x: 0, y: 0 })
    ps.push(Point { x: 5, y: 2 })
    let c = Camino(ps)
    let l = Line(Point { x: 1, y: 1 }, Point { x: 4, y: 3 })
    let e = Label("origen", Some(Point { x: 0, y: 0 }))
    print(describe(c))
    print(describe(l))
    print(e)
}
```

```
camino de 2 puntos
línea de 1 a 4
Label("origen", Some(Point(x=0, y=0)))
```

Un enum es **dueño** de sus datos, como un struct de sus campos (capítulo 8):

- Construirlo **se lleva** lo que recibe. Después de `let c = Camino(ps)`, el
  `Vec` es de `c` y `ps` ya no se puede usar.
- En un brazo de `match`, lo que se nombra (`Line(a, b)`) es una **vista** de
  adentro del valor: mirarlo no copia nada.
- Si el brazo **se lleva** un dato (lo guarda en una lista, lo devuelve, se lo
  pasa a una función que se queda con él), el valor del `match` queda movido:
  ya no se puede volver a usar entero.

```scar
struct Point {
    x: i32
    y: i32
}

enum Figure {
    Line(Point, Point)
    Nothing
}

fn main() {
    let f = Line(Point { x: 1, y: 1 }, Point { x: 4, y: 3 })
    let mut saved_ones: Vec<Point> = vec_new()
    match f {
        Line(a, b) => {
            print("mide", b.x - a.x)
            saved_ones.push(b)
        }
        Nothing => { }
    }
    print(saved_ones)
}
```

```
mide 3
[Point(x=4, y=3)]
```

## 5.4 Enums recursivos

Una variante puede llevar otro valor del mismo enum. Así se escriben las
estructuras que se arman con piezas del mismo tipo: una expresión que tiene
otras expresiones adentro, una lista enlazada, un árbol.

```scar
enum Expr {
    Num(i32)
    Sum(Expr, Expr)
    Times(Expr, Expr)
}

fn eval(e: Expr) -> i32 {
    match e {
        Num(n) => { return n }
        Sum(a, b) => { return eval(a) + eval(b) }
        Times(a, b) => { return eval(a) * eval(b) }
    }
}

fn main() {
    let e = Sum(Num(2), Times(Num(3), Num(4)))
    print(e)
    print("vale", eval(e))
}
```

```
Sum(Num(2), Times(Num(3), Num(4)))
vale 14
```

También vale que un enum y un struct se nombren entre sí, directo o adentro
de un `Vec` o un `Option`:

```scar
struct Folder {
    name: str
    children: Vec<Input>
}

enum Input {
    FileEntry(str, i32)
    Dir(Folder)
}

fn size(e: Input) -> i32 {
    match e {
        FileEntry(_, bytes) => { return bytes }
        Dir(c) => {
            let mut t = 0
            for i in 0..c.children.len() {
                match c.children.get(i) {
                    Some(h) => { t = t + size(h) }
                    None => { }
                }
            }
            return t
        }
    }
}

fn main() {
    let mut photos: Vec<Input> = vec_new()
    photos.push(FileEntry("playa.jpg", 300))
    photos.push(FileEntry("cerro.jpg", 250))
    let mut root: Vec<Input> = vec_new()
    root.push(Dir(Folder { name: "fotos", children: photos }))
    root.push(FileEntry("notas.txt", 12))
    let all = Dir(Folder { name: "casa", children: root })
    print(size(all), "bytes")
}
```

```
562 bytes
```

Hace falta **al menos una variante que corte la cadena**, como `Num(i32)` en
`Expr`, o un `Vec` o un `Option`, que pueden estar vacíos. Un enum donde
todas las variantes piden otro del mismo enum no se podría armar nunca, y el
compilador lo dice:

```scar-error
enum Loop {
    Other(Loop)
}

fn main() {
    print(1)
}
```

Un valor recursivo puede ser **tan profundo como quieras**. Soltarlo,
copiarlo e imprimirlo no usan recursión, así que una lista de millones de
nodos no agota la pila. Para recorrerla tampoco hace falta recursión: un
`while` que baja un nivel por vuelta reasignando el valor del `match`.
Cuando el brazo termina con `current = rest`, `rest` no se copia: se saca
de adentro del nodo viejo, y el nodo viejo se suelta.

```scar
enum List {
    End
    Node(i32, List)
}

fn main() {
    let mut l = End
    for i in 0..100000 {
        l = Node(i % 10, l)
    }
    let mut total_sum = 0
    let mut length = 0
    let mut current = l
    let mut follow = true
    while follow {
        match current {
            Node(v, rest) => {
                total_sum = total_sum + v
                length = length + 1
                current = rest
            }
            End => { follow = false }
        }
    }
    print(length, "nodos, suman", total_sum)
}
```

```
100000 nodos, suman 450000
```

Con un millón de nodos, el binario compilado lo hace en una décima de segundo.

## 5.5 `Option<T>`: puede que haya, puede que no

Muchas veces un valor puede no estar: el primer argumento del programa, el
elemento 10 de una lista que tiene 3, una clave en un diccionario. SCAR no
tiene `null`; para eso está `Option<T>`, que es `Some(valor)` o `None`:

```scar
fn find_pair(start_at: i32, until: i32) -> Option<i32> {
    for n in start_at..until {
        if n % 2 == 0 {
            return Some(n)
        }
    }
    return None
}

fn main() {
    match find_pair(5, 9) {
        Some(n) => print("el primer par es", n)
        None => print("no hay pares")
    }
    match find_pair(7, 8) {
        Some(n) => print("el primer par es", n)
        None => print("no hay pares")
    }
}
```

```
el primer par es 6
no hay pares
```

Para mirarlo sin `match` hay métodos: `o.is_some()`, `o.is_none()`, y
`o.unwrap_or(valor)`, que da lo de adentro o `valor` si no hay nada (solo
para números y `bool`):

```scar
fn main() {
    let a: Option<i32> = Some(4)
    let b: Option<i32> = None
    print(a.is_some(), b.is_none(), a.unwrap_or(0), b.unwrap_or(0))
}
```

```
true true 4 0
```

Un tercer camino es `while let`, que repite mientras haya un `Some`. Lo vas
a usar mucho con listas y canales (capítulos 6 y 9):

```scar
fn main() {
    let mut count: Option<i32> = Some(3)
    while let Some(n) = count {
        print("quedan", n)
        count = if n > 1 { Some(n - 1) } else { None }
    }
}
```

```
quedan 3
quedan 2
quedan 1
```

## 5.6 `Result<T>`: funciona o dice por qué no

SCAR no tiene excepciones. Una función que puede fallar devuelve `Result<T>`:
`Ok(valor)` si salió bien, `Err(mensaje)` si no.

```scar
fn divide(a: i32, b: i32) -> Result<i32> {
    if b == 0 {
        return Err("división por cero")
    }
    return Ok(a / b)
}

fn main() {
    match divide(9, 3) {
        Ok(v) => print("resultado:", v)
        Err(e) => print("error:", e)
    }
    match divide(7, 0) {
        Ok(v) => print("resultado:", v)
        Err(e) => print("error:", e)
    }
}
```

```
resultado: 3
error: división por cero
```

Igual que `Option`, se puede mirar sin `match`: `r.is_ok()`, `r.is_err()`,
`r.err()` (el mensaje, o `""` si es `Ok`) y `r.unwrap_or(valor)`.

## 5.7 El operador `?`

Revisar cada `Result` con un `match` se vuelve largo cuando una función llama a
varias que pueden fallar. El operador `?` hace la cuenta por ti: si lo de la
izquierda es `Ok(v)`, da `v` y sigue; si es `Err`, la función **devuelve ese
mismo error** en ese punto.

```scar
fn read_port(text: str) -> Result<i32> {
    let n = int(text)?
    if n < 1 or n > 65535 {
        return Err("puerto fuera de rango")
    }
    return Ok(n)
}

fn probe(text: str) {
    match read_port(text) {
        Ok(p) => print(text, "-> puerto", p)
        Err(e) => print(text, "-> error:", e)
    }
}

fn main() {
    probe("8080")
    probe("ochenta")
    probe("99999")
}
```

```
8080 -> puerto 8080
ochenta -> error: no se pudo convertir 'ochenta' a entero
99999 -> error: puerto fuera de rango
```

`?` se pega a la llamada que tiene a la izquierda, antes que cualquier cuenta: `1 + int(a)? * 2` no necesita
paréntesis, y a lo que da se le puede seguir pidiendo algo (`leer(ruta)?.len()`).

`int(text)` convierte un texto a número y devuelve `Result<i32>`. `?` solo
se puede usar en una función que también devuelve `Result`, porque el error
tiene que tener adónde ir. `main` puede devolver `Result<i32>`: un `Err` ahí
termina el programa con código 1 y escribe el mensaje.

```scar
fn main() -> Result<i32> {
    let n = int("42")?
    print("el doble es", n * 2)
    return Ok(0)
}
```

```
el doble es 84
```

No hay un `unwrap()` que convierta un error en un cierre del programa sin
avisar: si tienes un `Result`, lo manejas con `match` o lo propagas con `?`, y
eso queda escrito en el código.

## 5.8 `panic`: lo que no debería pasar nunca

`Result` es para los errores que se esperan: un archivo que no existe, un dato
mal escrito. Para lo que tu programa da por **imposible** está `panic(mensaje)`:
detiene el programa y dice dónde.

```scar-panic
fn month(n: i32) -> str {
    if n == 1 {
        return "enero"
    }
    if n == 2 {
        return "febrero"
    }
    panic("mes inválido: " + to_str(n))
}

fn main() {
    print(month(2))
    print(month(13))
}
```

```
febrero
[PANIC] main murió: mes inválido: 13
  en month (programa.scar:8)
  llamada desde main (programa.scar:13)
```

La línea del `[PANIC]` va a la salida de errores, no a la normal, y es igual
con `scar run` y con el binario.

Lo mismo pasa con los errores que SCAR detecta al correr: dividir un entero
por cero, pasarse del rango de un número, pedir una posición que no existe en
una lista. El programa termina con código 1. En el capítulo 9 vas a ver qué
pasa cuando el panic ocurre en una tarea que corre en paralelo.

## 5.9 Ejercicios

1. Define `enum Moneda { Peso(i64)  Dolar(f64) }` y una función que pase
   cualquiera de las dos a pesos.
2. Escribe `fn root(x: f64) -> Result<f64>` que dé un error con un número
   negativo, y úsala con `?` desde otra función.
3. Escribe `fn first_multiple(n: i32, factor: i32) -> Option<i32>` que busque el
   primer múltiplo de `factor` mayor que `n` y menor que 1000.
4. Agrega una variante a un enum que ya tengas y mira qué `match` te marca el
   compilador.
5. Agrega a `Expr` una variante `Neg(Expr)` y una `Max(Vec<Expr>)`, y
   complétalas en `eval`.
6. Escribe una función que cuente los nodos de una `List` de la sección 5.4
   sin recursión, con un `while`.

El programa de este capítulo está en `tutorial/05_enums_and_errors.scar`.
