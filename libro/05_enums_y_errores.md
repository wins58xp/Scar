# 5. Enums, `Option`, `Result` y errores

## 5.1 `enum`: un valor que es una de varias cosas

Un `enum` es un tipo cuyo valor es **una de varias variantes**. Cada variante
puede traer sus propios datos:

```scar
enum Forma {
    Circulo(f64)
    Rect(f64, f64)
    Nada
}

fn main() {
    let a = Circulo(2.0)
    let b = Rect(3.0, 4.0)
    let c = Nada
    print(a, b, c)
}
```

```
Circulo(2.0) Rect(3.0, 4.0) Nada
```

Una variante se crea con su nombre: como una llamada si trae datos, sin
paréntesis si no. Las variantes empiezan con mayúscula y se escriben sin el
nombre del enum delante, así que no se pueden repetir entre enums.

## 5.2 `match`: mirar qué variante es

`match` elige un brazo según la variante y le pone nombre a sus datos:

```scar
enum Forma {
    Circulo(f64)
    Rect(f64, f64)
    Nada
}

fn area(f: Forma) -> f64 {
    match f {
        Circulo(r) => {
            return 3.14159 * r * r
        }
        Rect(ancho, alto) => {
            return ancho * alto
        }
        Nada => {
            return 0.0
        }
    }
}

fn main() {
    print(area(Circulo(1.0)), area(Rect(3.0, 4.0)), area(Nada))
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
- Un dato que no usas se escribe `_`: `Rect(ancho, _)`.
- Un brazo puede ser un bloque `{ ... }` o una sola expresión:
  `Nada => print("nada")`.

```scar-error
enum Semaforo {
    Rojo
    Amarillo
    Verde
}

fn main() {
    let s = Verde
    match s {
        Rojo => print("para")
        Verde => print("sigue")
    }
}
```

A ese `match` le falta `Amarillo`.

Un `match` también puede **dar un valor**: con `return match`, `x = match` o
`let x: T = match` (el `let` necesita el tipo escrito). Cada brazo es entonces
una expresión:

```scar
enum Forma {
    Circulo(f64)
    Rect(f64, f64)
    Nada
}

fn nombre(f: Forma) -> str {
    return match f {
        Circulo(_) => "círculo"
        Rect(_, _) => "rectángulo"
        Nada => "nada"
    }
}

fn main() {
    let r = Rect(3.0, 4.0)
    let ancho: f64 = match r {
        Rect(w, _) => w
        _ => 0.0
    }
    print(nombre(r), "de ancho", ancho)
}
```

```
rectángulo de ancho 3.0
```

## 5.3 Variantes con datos compuestos

Los datos de una variante no tienen que ser números o texto: pueden ser un
struct, un `Vec`, un `Map`, un `Option`, un `Result` u otro enum.

```scar
struct Punto {
    x: i32
    y: i32
}

enum Figura {
    Linea(Punto, Punto)
    Camino(Vec<Punto>)
    Etiqueta(str, Option<Punto>)
}

fn describir(f: Figura) -> str {
    return match f {
        Linea(a, b) => "línea de " + to_str(a.x) + " a " + to_str(b.x)
        Camino(ps) => "camino de " + to_str(ps.len()) + " puntos"
        Etiqueta(t, _) => "etiqueta " + t
    }
}

fn main() {
    let mut ps: Vec<Punto> = vec_new()
    ps.push(Punto { x: 0, y: 0 })
    ps.push(Punto { x: 5, y: 2 })
    let c = Camino(ps)
    let l = Linea(Punto { x: 1, y: 1 }, Punto { x: 4, y: 3 })
    let e = Etiqueta("origen", Some(Punto { x: 0, y: 0 }))
    print(describir(c))
    print(describir(l))
    print(e)
}
```

```
camino de 2 puntos
línea de 1 a 4
Etiqueta("origen", Some(Punto(x=0, y=0)))
```

Un enum es **dueño** de sus datos, como un struct de sus campos (capítulo 8):

- Construirlo **se lleva** lo que recibe. Después de `let c = Camino(ps)`, el
  `Vec` es de `c` y `ps` ya no se puede usar.
- En un brazo de `match`, lo que se nombra (`Linea(a, b)`) es una **vista** de
  adentro del valor: mirarlo no copia nada.
- Si el brazo **se lleva** un dato (lo guarda en una lista, lo devuelve, se lo
  pasa a una función que se queda con él), el valor del `match` queda movido:
  ya no se puede volver a usar entero.

```scar
struct Punto {
    x: i32
    y: i32
}

enum Figura {
    Linea(Punto, Punto)
    Nada
}

fn main() {
    let f = Linea(Punto { x: 1, y: 1 }, Punto { x: 4, y: 3 })
    let mut guardados: Vec<Punto> = vec_new()
    match f {
        Linea(a, b) => {
            print("mide", b.x - a.x)
            guardados.push(b)
        }
        Nada => { }
    }
    print(guardados)
}
```

```
mide 3
[Punto(x=4, y=3)]
```

## 5.4 Enums recursivos

Una variante puede llevar otro valor del mismo enum. Así se escriben las
estructuras que se arman con piezas del mismo tipo: una expresión que tiene
otras expresiones adentro, una lista enlazada, un árbol.

```scar
enum Expr {
    Num(i32)
    Suma(Expr, Expr)
    Por(Expr, Expr)
}

fn eval(e: Expr) -> i32 {
    match e {
        Num(n) => { return n }
        Suma(a, b) => { return eval(a) + eval(b) }
        Por(a, b) => { return eval(a) * eval(b) }
    }
}

fn main() {
    let e = Suma(Num(2), Por(Num(3), Num(4)))
    print(e)
    print("vale", eval(e))
}
```

```
Suma(Num(2), Por(Num(3), Num(4)))
vale 14
```

También vale que un enum y un struct se nombren entre sí, directo o adentro
de un `Vec` o un `Option`:

```scar
struct Carpeta {
    nombre: str
    hijos: Vec<Entrada>
}

enum Entrada {
    Archivo(str, i32)
    Dir(Carpeta)
}

fn tamano(e: Entrada) -> i32 {
    match e {
        Archivo(_, bytes) => { return bytes }
        Dir(c) => {
            let mut t = 0
            for i in 0..c.hijos.len() {
                match c.hijos.get(i) {
                    Some(h) => { t = t + tamano(h) }
                    None => { }
                }
            }
            return t
        }
    }
}

fn main() {
    let mut fotos: Vec<Entrada> = vec_new()
    fotos.push(Archivo("playa.jpg", 300))
    fotos.push(Archivo("cerro.jpg", 250))
    let mut raiz: Vec<Entrada> = vec_new()
    raiz.push(Dir(Carpeta { nombre: "fotos", hijos: fotos }))
    raiz.push(Archivo("notas.txt", 12))
    let todo = Dir(Carpeta { nombre: "casa", hijos: raiz })
    print(tamano(todo), "bytes")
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
enum Bucle {
    Otro(Bucle)
}

fn main() {
    print(1)
}
```

Un valor recursivo puede ser **tan profundo como quieras**. Soltarlo,
copiarlo e imprimirlo no usan recursión, así que una lista de millones de
nodos no agota la pila. Para recorrerla tampoco hace falta recursión: un
`while` que baja un nivel por vuelta reasignando el valor del `match`.
Cuando el brazo termina con `actual = resto`, `resto` no se copia: se saca
de adentro del nodo viejo, y el nodo viejo se suelta.

```scar
enum Lista {
    Fin
    Nodo(i32, Lista)
}

fn main() {
    let mut l = Fin
    for i in 0..100000 {
        l = Nodo(i % 10, l)
    }
    let mut suma = 0
    let mut largo = 0
    let mut actual = l
    let mut seguir = true
    while seguir {
        match actual {
            Nodo(v, resto) => {
                suma = suma + v
                largo = largo + 1
                actual = resto
            }
            Fin => { seguir = false }
        }
    }
    print(largo, "nodos, suman", suma)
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
fn buscar_par(desde: i32, hasta: i32) -> Option<i32> {
    for n in desde..hasta {
        if n % 2 == 0 {
            return Some(n)
        }
    }
    return None
}

fn main() {
    match buscar_par(5, 9) {
        Some(n) => print("el primer par es", n)
        None => print("no hay pares")
    }
    match buscar_par(7, 8) {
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
    let mut cuenta: Option<i32> = Some(3)
    while let Some(n) = cuenta {
        print("quedan", n)
        cuenta = if n > 1 { Some(n - 1) } else { None }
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
fn dividir(a: i32, b: i32) -> Result<i32> {
    if b == 0 {
        return Err("división por cero")
    }
    return Ok(a / b)
}

fn main() {
    match dividir(9, 3) {
        Ok(v) => print("resultado:", v)
        Err(e) => print("error:", e)
    }
    match dividir(7, 0) {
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
fn leer_puerto(texto: str) -> Result<i32> {
    let n = int(texto)?
    if n < 1 or n > 65535 {
        return Err("puerto fuera de rango")
    }
    return Ok(n)
}

fn probar(texto: str) {
    match leer_puerto(texto) {
        Ok(p) => print(texto, "-> puerto", p)
        Err(e) => print(texto, "-> error:", e)
    }
}

fn main() {
    probar("8080")
    probar("ochenta")
    probar("99999")
}
```

```
8080 -> puerto 8080
ochenta -> error: no se pudo convertir 'ochenta' a entero
99999 -> error: puerto fuera de rango
```

`?` se pega a la llamada que tiene a la izquierda, antes que cualquier cuenta: `1 + int(a)? * 2` no necesita
paréntesis, y a lo que da se le puede seguir pidiendo algo (`leer(ruta)?.len()`).

`int(texto)` convierte un texto a número y devuelve `Result<i32>`. `?` solo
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
fn mes(n: i32) -> str {
    if n == 1 {
        return "enero"
    }
    if n == 2 {
        return "febrero"
    }
    panic("mes inválido: " + to_str(n))
}

fn main() {
    print(mes(2))
    print(mes(13))
}
```

```
febrero
[PANIC] main murió: mes inválido: 13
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
2. Escribe `fn raiz(x: f64) -> Result<f64>` que dé un error con un número
   negativo, y úsala con `?` desde otra función.
3. Escribe `fn primer_multiplo(n: i32, de: i32) -> Option<i32>` que busque el
   primer múltiplo de `de` mayor que `n` y menor que 1000.
4. Agrega una variante a un enum que ya tengas y mira qué `match` te marca el
   compilador.
5. Agrega a `Expr` una variante `Neg(Expr)` y una `Max(Vec<Expr>)`, y
   complétalas en `eval`.
6. Escribe una función que cuente los nodos de una `Lista` de la sección 5.4
   sin recursión, con un `while`.

El programa de este capítulo está en `tutorial/05_enums_and_errors.scar`.
