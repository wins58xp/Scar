# 13. Genéricos y funciones como valor

## 13.1 Structs genéricos

Un struct puede tener un **parámetro de tipo**, `T`, que se decide al crearlo:

```scar
struct Box<T> {
    value: T
}

struct Pair<T> {
    a: T
    b: T
}

fn main() {
    let number = Box { value: 42 }
    let text = Box { value: "hola" }
    let pair = Pair { a: 1.5, b: 2.5 }
    print(number.value, text.value, pair.a + pair.b)
}
```

```
42 hola 4.0
```

No se escribe `Box<i32>`: SCAR deduce `T` de los valores. `number` es una
`Box<i32>` y `text` una `Box<str>`, y no se mezclan. En `Pair<T>`, los dos
campos comparten `T`, así que `Pair { a: 1, b: "no" }` es un error.

`T` puede ir dentro de otro tipo, como `Vec<T>`:

```scar
struct Stack<T> {
    items: Vec<T>
}

fn main() {
    let p = Stack { items: [10, 20] }
    p.items.push(30)
    print(p.items, p.items.len())
}
```

```
[10, 20, 30] 3
```

## 13.2 Funciones genéricas

Una función también puede tener parámetros de tipo. `T` se deduce de los
argumentos de cada llamada:

```scar
fn last_o<T>(v: Vec<T>, si_no: T) -> T {
    match v.pop() {
        Some(x) => {
            return x
        }
        None => {
            return si_no
        }
    }
}

fn main() {
    print(last_o([1, 2, 3], 0))
    print(last_o(["a", "b"], "nada"))
    let empty: Vec<f64> = vec_new()
    print(last_o(empty, 9.5))
}
```

```
3
b
9.5
```

Al compilar, cada combinación de tipos con que se llama la función genera su
propia versión en C (una para `i32`, otra para `str`...), así que un genérico
no cuesta nada en velocidad.

Sin más información, adentro de la función `T` es **opaco**: se puede recibir,
guardar y devolver, pero no sumar ni comparar con `<`, porque no se sabe qué
es.

## 13.3 `T: Numeric`

Para hacer cuentas con un `T`, se le pone el *bound* `Numeric`: entonces `T`
solo puede ser `i32`, `i64`, `f64` o `f32`, y valen `+ - * /` y `< > <= >=`:

```scar
fn total_sum<T: Numeric>(v: Vec<T>, zero: T) -> T {
    let mut total = zero
    for i in 0..v.len() {
        total = total + v.get(i).unwrap_or(zero)
    }
    return total
}

fn greatest<T: Numeric>(a: T, b: T) -> T {
    if a > b {
        return a
    }
    return b
}

fn main() {
    print(total_sum([1, 2, 3], 0), total_sum([0.5, 0.25], 0.0))
    print(greatest(3, 8), greatest(2.5, -1.0))
}
```

```
6 0.75
8 2.5
```

Llamar `total_sum(["a"], "")` es un error: `str` no es `Numeric`.

## 13.4 Funciones como valor

Una función se puede guardar en una variable, pasar a otra función o poner en
un campo, como cualquier valor. Su tipo se escribe `fn(parámetros) -> retorno`,
y el nombre de una función sin paréntesis es su valor:

```scar
fn double(x: i32) -> i32 {
    return x * 2
}

fn squared(x: i32) -> i32 {
    return x * x
}

fn apply_to_all(v: Vec<i32>, f: fn(i32) -> i32) -> Vec<i32> {
    let r: Vec<i32> = vec_new()
    for i in 0..v.len() {
        r.push(f(v.get(i).unwrap_or(0)))
    }
    return r
}

fn main() {
    print(apply_to_all([1, 2, 3], double))
    print(apply_to_all([1, 2, 3], squared))
    let f = squared
    print(f(9))
}
```

```
[2, 4, 6]
[1, 4, 9]
81
```

Así se escriben las funciones que ordenan por un criterio, los botones de una
interfaz (capítulo 15) o los pasos de un algoritmo que se elige al correr.

Dos reglas:

- **Sin captura.** Solo valen funciones declaradas con `fn` en el nivel del
  archivo: no hay *closures*, así que una función no se lleva variables del
  lugar donde se escribió. Lo que necesite, lo recibe por parámetro.
- **Un contrato fijo.** Quien llama a una función guardada no sabe cuál es,
  así que el tipo `fn(...)` fija las reglas para todas: un struct que recibe se
  presta, y lo que devuelve es nuevo. Una función que no cumple eso (por
  ejemplo, una que devuelve el mismo struct que recibe) no se puede usar como
  valor, y el compilador lo dice.

## 13.5 Enums genéricos

Un enum también puede tener parámetros de tipo. Con eso se escribe una vez una
estructura que sirve para cualquier dato, como un árbol:

```scar
enum Tree<T> {
    Leaf(T)
    Branch(Tree<T>, Tree<T>)
}

fn leaves<T>(a: Tree<T>) -> i32 {
    match a {
        Leaf(_) => { return 1 }
        Branch(i, d) => { return leaves(i) + leaves(d) }
    }
}

fn main() {
    let nums = Branch(Leaf(1), Branch(Leaf(2), Leaf(3)))
    let words = Branch(Leaf("sí"), Leaf("no"))
    print(nums, leaves(nums))
    print(words, leaves(words))
}
```

```
Branch(Leaf(1), Branch(Leaf(2), Leaf(3))) 3
Branch(Leaf("sí"), Leaf("no")) 2
```

El `T` de cada valor sale de sus datos: `Leaf(1)` es un `Tree<i32>` y
`Leaf("sí")` un `Tree<str>`. Una variante que no lleva ningún `T`, como `Nothing`
acá abajo, toma el tipo del lugar donde va: el `return` de una función que
devuelve `Perhaps<str>`, un `let` con el tipo escrito o el argumento de una
función.

```scar
enum Perhaps<T> {
    Something(T)
    Nothing
}

fn find(v: Vec<str>, letter: str) -> Perhaps<str> {
    for i in 0..v.len() {
        match v.get(i) {
            Some(p) => {
                if p.starts_with(letter) {
                    return Something(p)
                }
            }
            None => { }
        }
    }
    return Nothing
}

fn main() {
    let mut v: Vec<str> = vec_new()
    v.push("mar")
    v.push("sol")
    print(find(v, "s"), find(v, "x"))
    let empty: Perhaps<i32> = Nothing
    print(empty)
}
```

```
Something("sol") Nothing
Nothing
```

Si no hay de dónde sacarlo (`let x = Nothing`, sin tipo), el compilador pide que lo
escribas. Un struct genérico también puede ser recursivo (`struct Nodo<T> { v:
T  hijos: Vec<Nodo<T>> }`), y un struct y un enum genéricos se pueden nombrar
entre sí. En el binario, cada combinación que el programa usa (`Tree<i32>`,
`Tree<str>`) se genera aparte, como con los structs genéricos.

## 13.6 Lo que todavía no se puede

- Bounds distintos de `Numeric`.

## 13.7 Ejercicios

1. Escribe `fn maximo<T: Numeric>(v: Vec<T>, si_vacio: T) -> T`.
2. Escribe `fn filter(v: Vec<i32>, f: fn(i32) -> bool) -> Vec<i32>` y úsala
   para quedarte con los pares.
3. Define `struct Rango<T: Numeric> { desde: T  hasta: T }` y una función que
   diga si un valor está adentro.
4. Usa `collections.sort_by` (capítulo 10) para ordenar una lista de
   structs por uno de sus campos.
5. Escribe `enum Resultado<T> { Bien(T)  Mal(str) }` y una función
   `fn o_bien<T>(r: Resultado<T>, si_mal: T) -> T`.

El programa de este capítulo está en `tutorial/13_generics.scar`.
