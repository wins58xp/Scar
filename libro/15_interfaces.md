# 15. Interfaces gráficas con `gui`

La librería `gui` abre una ventana con botones, campos de texto, listas y
gráficos. Tú dices **qué** hay en la ventana; ella lo acomoda, lo dibuja y te
cuenta qué hizo la persona. No hay coordenadas ni callbacks.

Necesita SDL2. Si no lo tienes, instálalo y vuelve a correr `./instalar.sh`
(capítulo 1):

```
sudo apt install libsdl2-dev
./instalar.sh
```

## 15.1 Un primer programa

```scar-check
use "gui"

fn main() {
    let ui = gui.window("Contador", 360, 200)
    let mut n = 0
    while gui.is_open(ui) {
        gui.heading(ui, "Contador")
        gui.label(ui, "Vas en " + to_str(n))
        if gui.button(ui, "Sumar uno") {
            n = n + 1
        }
    }
}
```

- `gui.window(título, ancho, alto)` abre la ventana y devuelve `ui`, el estado
  de la interfaz, que se le pasa a cada pieza.
- `while gui.is_open(ui)` es el loop de la interfaz: **cada vuelta es un
  cuadro**. Muestra el cuadro anterior, lee lo que pasó (clics, teclas) y
  empieza uno nuevo. Cuando la persona cierra la ventana, da `false`.
- Cada pieza va debajo de la anterior.
- `gui.button` contesta en el momento, con un `bool`: `true` en el cuadro en que
  se le hizo clic. Por eso el contador vive en una variable normal del
  programa.

## 15.2 Las piezas

| Pieza | Qué hace |
|---|---|
| `gui.heading(ui, s)`, `gui.subheading(ui, s)` | texto grande o mediano |
| `gui.label(ui, s)`, `gui.label_dim(ui, s)` | texto normal, o chico y gris |
| `gui.paragraph(ui, s)` | un texto largo, partido en líneas para que quepa |
| `gui.badge(ui, s, color)` | un texto sobre un rectángulo de color |
| `gui.button(ui, s) -> bool` | `true` en el cuadro del clic |
| `gui.checkbox(ui, s, marcada) -> bool` | una casilla; devuelve si queda marcada |
| `gui.text_field(ui, etiqueta, valor) -> str` | un campo de texto |
| `gui.slider(ui, etiqueta, valor, min, max) -> f64` | una perilla que se arrastra |
| `gui.radio(ui, "Rojo\|Verde\|Azul", elegida) -> i32` | una de varias |
| `gui.tabs(ui, "Uno\|Dos", elegida) -> i32` | una barra de pestañas |
| `gui.list_box(ui, lista, elegida, filas) -> i32` | una lista larga con rueda y barra |
| `gui.table(ui, tabla) -> i32` | filas y columnas alineadas |
| `gui.bar_chart(ui, serie, alto)`, `gui.line_chart(ui, serie, alto)` | gráficos |
| `gui.progress_bar(ui, fraccion)` | una barra de `0.0` a `1.0` |
| `gui.separator(ui)`, `gui.space(ui, px)` | una línea, un hueco |
| `gui.area(ui, alto)` | un rectángulo para dibujar a mano (15.6) |

Las piezas que cambian un valor siguen la misma forma: **reciben el valor
actual y devuelven el nuevo**, y el programa lo guarda. El valor es del
programa, así que se puede cambiar desde otro lado (un botón "Reiniciar") y la
pieza lo muestra en el cuadro siguiente:

```scar-check
use "gui"

fn main() {
    let ui = gui.window("Datos", 420, 320)
    let mut nombre = ""
    let mut avisar = false
    let mut volumen = 0.5
    while gui.is_open(ui) {
        nombre = gui.text_field(ui, "Nombre", nombre)
        avisar = gui.checkbox(ui, "Avisarme por correo", avisar)
        volumen = gui.slider(ui, "Volumen", volumen, 0.0, 1.0)
        if gui.button(ui, "Reiniciar") {
            nombre = ""
            volumen = 0.5
        }
        gui.label_dim(ui, "Hola, " + nombre)
    }
}
```

## 15.3 Lado a lado: filas y columnas

Lo que va entre `gui.row` y `gui.end_row` se pone de izquierda a derecha.
Para grupos de piezas lado a lado (una lista a la izquierda, el detalle a la
derecha) están las columnas:

```scar-check
use "gui"

fn main() {
    let ui = gui.window("Lado a lado", 640, 360)
    let ciudades = gui.list_new()
    gui.list_add(ciudades, "Arica")
    gui.list_add(ciudades, "Santiago")
    gui.list_add(ciudades, "Punta Arenas")
    let mut elegida = -1
    while gui.is_open(ui) {
        gui.row(ui)
        if gui.button(ui, "Guardar") {
            print("guardado")
        }
        if gui.button(ui, "Salir") {
            gui.close(ui)
        }
        gui.end_row(ui)

        gui.column(ui, 220)               # 220 píxeles de ancho
        elegida = gui.list_box(ui, ciudades, elegida, 8)
        gui.column(ui, 0)                 # lo que queda a la derecha
        gui.subheading(ui, "Detalle")
        gui.label(ui, "Fila elegida: " + to_str(elegida))
        gui.end_columns(ui)
    }
}
```

## 15.4 Pestañas

`gui.tabs` dibuja la barra y devuelve cuál está elegida; lo que se muestra
debajo lo decide el programa con ese número:

```scar-check
use "gui"

fn main() {
    let ui = gui.window("Pestañas", 480, 300)
    let mut pestana = 0
    while gui.is_open(ui) {
        pestana = gui.tabs(ui, "Resumen|Ajustes", pestana)
        if pestana == 0 {
            gui.label(ui, "Todo en orden.")
            if gui.button(ui, "Ir a Ajustes") {
                pestana = 1
            }
        } else {
            gui.label(ui, "Acá van los ajustes.")
        }
    }
}
```

## 15.5 Colores y gráficos

`gui.dark_theme(ui)` cambia al tema oscuro y `gui.light_theme(ui)` vuelve al claro. Los
colores del tema son campos de `ui`: `ui.c_text`, `ui.c_dim`, `ui.c_accent`,
y para avisos `ui.c_ok` (verde), `ui.c_warn` (ámbar) y `ui.c_bad` (rojo).
Usándolos, un programa se ve bien con los dos temas.

Un gráfico dibuja una `gui.Series`, una lista de números. La serie es un
struct, así que pasarla a `gui.bar_chart` es un préstamo (capítulo 8): el programa
la sigue teniendo y le puede agregar valores en cada cuadro:

```scar-check
use "gui"

fn main() {
    let ui = gui.window("Ventas", 520, 360)
    gui.dark_theme(ui)
    let ventas = gui.series()
    gui.series_add(ventas, 120.0)
    gui.series_add(ventas, 95.5)
    gui.series_add(ventas, 143.0)
    while gui.is_open(ui) {
        gui.badge(ui, "EN ALZA", ui.c_ok)
        gui.bar_chart(ui, ventas, 120)
        gui.line_chart(ui, ventas, 120)
        if gui.button(ui, "Agregar un día") {
            gui.series_add(ventas, 100.0 + rand() * 60.0)
        }
    }
}
```

## 15.6 Dibujar a mano

`gui.area` reserva un rectángulo y devuelve dónde quedó (`z.x`, `z.y`,
`z.width`, `z.height`). Adentro se dibuja con `gui.fill` (un rectángulo lleno),
`gui.line` (una línea) y `gui.draw_text` (un texto):

```scar-check
use "gui"

fn main() {
    let ui = gui.window("Onda", 600, 260)
    while gui.is_open(ui) {
        let z = gui.area(ui, 160)
        let medio = z.y + z.height / 2
        gui.line(ui, z.x, medio, z.x + z.width, medio, ui.c_dim)
        for c in 0..z.width {
            let v = to_i32(sin(to_f64(c) / 12.0) * 50.0)
            gui.fill(ui, z.x + c, medio - max(v, 0), 1, abs(v) + 1, ui.c_accent)
        }
        gui.draw_text(ui, z.x + 8, z.y + 6, "seno", 13, ui.c_dim)
    }
}
```

`gui.clicked_in(ui, x, y, ancho, alto)` dice si hubo un clic en un rectángulo, y
`gui.wheel(ui)` cuánto se movió la rueda del ratón: con eso una pieza hecha a
mano responde al ratón.

## 15.7 El teclado

`gui.key(ui, codigo)` dice si se pulsó una tecla en este cuadro:
`if gui.key(ui, 44) { pausa = not pausa }` (Espacio). Los códigos son los de
SDL: Espacio 44, Enter 40, Esc 41, Tab 43, flechas 79 a 82, A a Z del 4 al 29.
Mientras un campo de texto tiene el foco, las teclas son para el campo.

## 15.8 Probar una interfaz sin nadie que la use

Una interfaz también se puede probar sin pantalla, con tres variables de
entorno:

- `SDL_VIDEODRIVER=dummy`: la ventana existe, pero no se muestra.
- `SCAR_SDL_MAX_FRAMES=N`: después de N cuadros, `gui.is_open` da `false`.
- `SCAR_SDL_GUION=archivo`: lo que "hace" la persona, cuadro por cuadro.

```
# cuadro acción
1 clic 50 100
5 escribe  Pérez
6 tecla 40
10 rueda -2
```

El programa imprime lo que pasó, y se compara con lo esperado (y entre el
intérprete y el binario, que dan lo mismo). `SCAR_SDL_CAPTURE=a.bmp` guarda el
último cuadro como imagen, para mirarlo.

## 15.9 Más allá

Sobre `gui` hay más librerías (apéndice B): `screen` muestra en la ventana un
lienzo dibujado en memoria (con `canvas`, `image` o `engine3d`), `speaker` hace
sonar audio, `dashboard` arma tableros de control con indicadores, y `editor` es
un editor de texto completo.

## 15.10 Ejercicios

1. Haz una calculadora con dos campos, cuatro botones (`+ - × ÷`) y el
   resultado.
2. Una lista de tareas: un campo para escribir, un botón "Agregar" y una lista;
   al elegir una fila, un botón "Borrar".
3. Un reloj que muestre los segundos desde que se abrió la ventana, con
   `now()`.
4. Dibuja en un lienzo un gráfico de la función `x²` entre -10 y 10.

El programa de este capítulo está en `tutorial/15_interfaces.scar`.
