<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="logo/scar-nous-dark.svg">
    <img src="logo/scar-nous.svg" width="200" alt="El logo de SCAR Nous: la cara de un schnauzer, mitad gris y mitad negra">
  </picture>
</p>

# SCAR

[![SCAR Nous: una tarea y una región de memoria son la misma cosa. Ver el video](https://raw.githubusercontent.com/wins58xp/Scar/video/preview.webp)](https://github.com/wins58xp/Scar/blob/video/scar-nous.mp4)

**SCAR** es un lenguaje de programación donde **una tarea y una región de
memoria son la misma cosa**. Todo lo que una tarea crea es suyo, y se libera
solo cuando la tarea termina: sin recolector de basura y sin liberar nada a
mano. Las tareas corren en paralelo y no pueden pisarse, porque ninguna ve la
memoria de otra; lo que tienen que compartir, se lo mandan por canales. Si una
tarea falla, cancela a las que creó y el error sube hasta quien la espera:
nada queda corriendo suelto (concurrencia estructurada).

Las tareas son livianas: el programa reparte todas las que lances entre los
núcleos del procesador, y puedes tener millones vivas a la vez, según la memoria
de tu equipo. Y la memoria que se suelta no vuelve al sistema operativo cada vez: queda en una
lista del hilo para reusarla, con un tope, así que un programa que corre horas
no crece.

Tiene enteros con signo (`i16`, `i32`, `i64`) y sin signo (`u8`, `u32`, `u64`,
para bytes, colores y hashes; se escriben también en hexadecimal, `0xFF`), y
decimales de 64 bits (`f64`) y de 32 (`f32`): la mitad de memoria, el formato de
las GPU y de las librerías de IA, y cruza a C como `float`. Para la IA
también trae `v[i]`, `v.sum()` y `a.dot(b)` (sumas en 16 carriles con SIMD y
el mismo resultado bit a bit en las dos maneras de correr), y en `lib/autodiff`
una cinta de derivadas sobre vectores en `f32`, un nodo por capa y no por número.
Los pedazos de una lista (`w[a..b]`, sin copiar) se pasan, se guardan, se devuelven
y se recorren con `for x in v`, y el compilador revisa que la lista no cambie de
largo mientras alguien la mira.

Tiene structs y enums con cualquier dato (también genéricos y recursivos), métodos
con `impl`, constantes, arreglos de largo fijo, y `Option` y `Result` para lo que puede faltar
o fallar. Un dato se puede prestar a varias tareas a la vez, sin copiarlo (`lend`). Y usa la
tarjeta gráfica para calcular: escribes la cuenta como una `gpu fn` y corre en la tarjeta o,
si no hay, repartida entre los núcleos, con los mismos bits.

Cada programa corre de dos maneras, con la misma salida: con un intérprete
(`scar run`) o compilado a C y a un binario nativo (`scar build`).

> **Esto es un alfa (0.8.0).** El lenguaje funciona y está probado, pero
> todavía puede cambiar. Lo que trae cada versión está en [`CHANGELOG.md`](CHANGELOG.md).

## Instalar

Necesitas Linux, Python 3.12 o más nuevo, y gcc o clang.

```
git clone https://github.com/wins58xp/Scar
cd Scar
./install.sh
scar --version
```

`install.sh` revisa que esté todo, dice qué falta si algo falta, y deja el
comando `scar` disponible desde cualquier carpeta. No instala nada del sistema
ni pide contraseña. Para las interfaces gráficas y para HTTPS hacen falta SDL2 y
libcurl (en Debian o Ubuntu: `sudo apt install libsdl2-dev
libcurl4-openssl-dev`, y después `./install.sh` otra vez). Para la tarjeta
gráfica, las cabeceras de Vulkan (`sudo apt install libvulkan-dev`); sin ellas, un
programa que la usa calcula en la CPU.

## Hola, SCAR

```scar
task greet(name: str) -> str {
    return "hola, " + name
}

fn main() {
    let a = spawn greet("mundo")
    let b = spawn greet("SCAR")
    print(a.join())
    print(b.join())
}
```

```
scar run hello.scar          # con el intérprete
scar build hello.scar -o hola
./hola                      # compilado
```

```
hola, mundo
hola, SCAR
```

## Aprender

- [**El libro de SCAR**](libro/README.md): el lenguaje desde cero, en 18
  capítulos, de lo básico a las tareas, las interfaces gráficas y la IA.
- [**Ejemplos**](tutorial/): un programa completo por capítulo.
  `./tutorial/test.sh` los corre todos con el intérprete y compilados, y
  compara.
- [**La librería estándar**](libro/B_libreria_estandar.md): las librerías de
  `lib/` (texto, JSON, fechas, matemática, gráficos, red, `gui`, `autodiff`…).

- [**Un motor de juego**](games/ENGINE.md): un raycaster estilo DOOM escrito
  en SCAR, paso a paso (`games/paso1` a `step5_world.scar`).

## Quiénes lo hacen

- **wins58xp**: el lenguaje, el compilador, el runtime, la librería estándar
  y el libro.
- **[ManiacPC](https://github.com/ManiacPC)**: el motor raycaster de `games/` y la compilación en
  Windows con MinGW-w64.

## Licencia

MIT (ver [`LICENSE`](LICENSE)). El código de terceros que incluye, con sus
licencias, está en [`NOTICE.md`](NOTICE.md).

El código es libre, pero el nombre SCAR identifica al proyecto oficial: si
publicas una versión modificada, ponle otro nombre (ver [`MARCA.md`](MARCA.md)).

## El repositorio oficial

El único repositorio oficial de SCAR es
[github.com/wins58xp/Scar](https://github.com/wins58xp/Scar). Las versiones
oficiales son las que se publican ahí como *releases*.
