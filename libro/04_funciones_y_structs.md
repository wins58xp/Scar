# 4. Funciones y structs

## 4.1 Funciones

Una función tiene un nombre, parámetros con su tipo y, si devuelve algo, el
tipo de lo que devuelve después de `->`:

```scar
fn area_rectangulo(width: f64, height: f64) -> f64 {
    return width * height
}

fn greet(name: str) {
    print("Hola,", name)
}

fn main() {
    print(area_rectangulo(3.0, 4.5))
    greet("Ana")
}
```

```
13.5
Hola, Ana
```

El valor se devuelve siempre con `return`. Una función puede estar escrita
antes o después de donde se usa: el orden en el archivo no importa.

**Todos los caminos tienen que terminar en `return`.** Si hay una forma de
llegar al final sin devolver nada, el compilador lo dice:

```scar-error
fn sign(n: i32) -> str {
    if n > 0 {
        return "positivo"
    } else if n < 0 {
        return "negativo"
    }
}
```

Le falta el caso `n == 0`. Cuentan como salida un `return`, un `if`/`else`
cuyas ramas salen todas, un `while true` sin `break` y un `panic(...)`
(capítulo 5).

Una función se puede llamar a sí misma:

```scar
fn factorial(n: i64) -> i64 {
    if n <= 1 {
        return 1
    }
    return n * factorial(n - 1)
}

fn main() {
    print(factorial(20))
}
```

```
2432902008176640000
```

## 4.2 `struct`: juntar datos

Un `struct` agrupa varios valores con nombre en un tipo nuevo. Los campos van
uno por línea, sin coma:

```scar
struct Point {
    x: f64
    y: f64
}

fn distance(a: Point, b: Point) -> f64 {
    let dx = a.x - b.x
    let dy = a.y - b.y
    return sqrt(dx * dx + dy * dy)
}

fn main() {
    let origin = Point { x: 0.0, y: 0.0 }
    let p = Point { x: 3.0, y: 4.0 }
    print("distancia:", distance(origin, p))
    print("p está en", p.x, p.y)
}
```

```
distancia: 5.0
p está en 3.0 4.0
```

Al crear un struct van todos los campos, en cualquier orden. Un campo puede
ser de cualquier tipo, también otro struct:

```scar
struct Point {
    x: f64
    y: f64
}

struct Rectangulo {
    corner: Point
    width: f64
    height: f64
}

fn main() {
    let r = Rectangulo { corner: Point { x: 1.0, y: 2.0 }, width: 10.0, height: 5.0 }
    print("esquina:", r.corner.x, r.corner.y, "área:", r.width * r.height)
}
```

```
esquina: 1.0 2.0 área: 50.0
```

## 4.3 Cambiar un campo

Los campos se cambian con `=`. No hace falta `mut`: `mut` dice si el nombre
puede pasar a ser **otro** struct, no si se puede cambiar lo de adentro.

```scar
struct Counter {
    name: str
    count: i32
}

fn main() {
    let c = Counter { name: "visitas", count: 0 }
    c.count = c.count + 1
    c.count = c.count + 1
    print(c.name, c.count)
}
```

```
visitas 2
```

## 4.4 Pasar un struct a una función

Una función que recibe un struct lo recibe **prestado**: trabaja sobre el
mismo struct que tiene quien la llama, sin copiarlo. Lo que cambie adentro, se
ve afuera:

```scar
struct Count {
    balance: i64
}

fn deposit(c: Count, amount: i64) {
    c.balance = c.balance + amount
}

fn main() {
    let mine = Count { balance: 100 }
    deposit(mine, 50)
    deposit(mine, 25)
    print("saldo:", mine.balance)
}
```

```
saldo: 175
```

Así se escriben en SCAR las operaciones sobre un tipo: funciones que reciben
el struct como primer parámetro. Cuando una función **se queda** con el
struct (por ejemplo, lo guarda en una lista), ya no es un préstamo: el
capítulo 8 explica esa diferencia, que es la base de cómo SCAR maneja la
memoria.

## 4.5 Devolver un struct

Una función puede crear un struct y devolverlo. Quien la llama pasa a ser su
dueño:

```scar
struct Point {
    x: f64
    y: f64
}

fn middle_point(a: Point, b: Point) -> Point {
    return Point { x: (a.x + b.x) / 2.0, y: (a.y + b.y) / 2.0 }
}

fn main() {
    let m = middle_point(Point { x: 0.0, y: 0.0 }, Point { x: 4.0, y: 2.0 })
    print(m.x, m.y)
}
```

```
2.0 1.0
```

## 4.6 Métodos: `impl`

Las funciones que trabajan sobre un tipo se pueden escribir junto a él, en un
bloque `impl`. Son métodos: su primer parámetro se llama `self` y es el valor sobre
el que se llaman:

```scar
struct Count {
    name: str
    balance: i32
}

impl Count {
    fn deposit(self, n: i32) {
        self.balance = self.balance + n
    }
    fn reaches(self, n: i32) -> bool {
        return self.balance >= n
    }
}

fn main() {
    let c = Count { name: "Ana", balance: 100 }
    c.deposit(50)
    print(c.name, c.balance, c.reaches(200))
}
```

```
Ana 150 false
```

`c.deposit(50)` es la llamada `Count.deposit(c, 50)`, y `self` sigue las
reglas de cualquier parámetro (§4.4): llega prestado, el método lo puede cambiar
(quien llama ve el cambio), y si el método se lo queda (lo devuelve, o devuelve un
pedazo), el valor de quien llama queda movido. Un enum también puede tener métodos;
`Option` y `Result` traen los suyos (§5.5 y §5.6).

## 4.7 Ejercicios

1. Escribe `fn is_prime(n: i32) -> bool` y úsala para imprimir los primos
   menores que 50.
2. Define `struct Fraccion { num: i32  den: i32 }` y una función
   `sumar(a, b) -> Fraccion`.
3. Escribe `fn move_by(p: Point, dx: f64, dy: f64)` que cambie el punto que
   recibe, y comprueba que el cambio se ve afuera.
4. Escribe una función recursiva que calcule el n-ésimo número de Fibonacci.
   ¿Hasta qué `n` cabe en un `i32`? ¿Y en un `i64`?
5. Pasa `move_by` del ejercicio 3 a un método de `Point` (`impl Point`) y llámalo
   como `p.mover(1.0, 2.0)`.

El programa de este capítulo está en `tutorial/04_functions_and_structs.scar`.
