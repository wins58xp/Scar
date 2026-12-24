# Apéndice B. La librería estándar

Las librerías de `lib/` vienen con SCAR y se traen con `use` (capítulo 10):
`use "text"` y después `text.split(...)`. Están escritas en SCAR, así que
corren igual en el intérprete y en el binario.

Esta lista sale del código: cada función pública de cada librería, con su firma
real y el comentario que tiene encima en el `.scar`. El comentario del principio
de cada archivo de `lib/` cuenta además cómo usarla, con ejemplos.

36 librerías, 1143 funciones públicas: [`algebra`](#algebra) (24), [`animation`](#animation) (27), [`ansi`](#ansi) (27), [`audio`](#audio) (21), [`autodiff`](#autodiff) (47), [`buffer`](#buffer) (45), [`canvas`](#canvas) (37), [`collections`](#collections) (56), [`colors`](#colors) (58), [`config`](#config) (23), [`csv`](#csv) (20), [`dashboard`](#dashboard) (24), [`date`](#date) (29), [`editor`](#editor) (22), [`encoding`](#encoding) (34), [`engine3d`](#engine3d) (17), [`game`](#game) (51), [`graph`](#graph) (29), [`gui`](#gui) (97), [`https`](#https) (10), [`image`](#image) (11), [`json`](#json) (69), [`math`](#math) (78), [`neuronalgames`](#neuronalgames) (34), [`physics`](#physics) (20), [`plot`](#plot) (30), [`regex`](#regex) (31), [`screen`](#screen) (2), [`signal`](#signal) (33), [`speaker`](#speaker) (5), [`stats`](#stats) (41), [`tensor`](#tensor) (11), [`testing`](#testing) (12), [`text`](#text) (31), [`web`](#web) (28), [`zlib`](#zlib) (9).

## `algebra`

matrices de cualquier tamaño y álgebra lineal (use "algebra").

Tipos: `algebra.Matrix`, `algebra.Eigen`.

- `algebra.matrix(filas: i32, columnas: i32) -> Matrix`
- `algebra.identity(n: i32) -> Matrix`
- `algebra.rows(m: Matrix) -> i32`
- `algebra.cols(m: Matrix) -> i32`
- `algebra.get(m: Matrix, i: i32, j: i32) -> f64` — get(m, i, j) -> f64: el número de la fila i y la columna j (desde 0).
- `algebra.set(m: Matrix, i: i32, j: i32, x: f64)`
- `algebra.copy(m: Matrix) -> Matrix`
- `algebra.from_str(s: str) -> Result<Matrix>` — from_str(s) -> Result<Matrix>: "1 2 3; 4 5 6" es una matriz de 2 x 3 (los números se separan con espacios o comas, las filas con ';' o con saltos de línea). Todas las filas tienen que tener la misma cantidad de números.
- `algebra.format_matrix(m: Matrix, n: i32) -> str` — format_matrix(m, decimales) -> str: "1.00 2.00; 3.00 4.00".
- `algebra.to_fixed(x: f64, n: i32) -> str` — to_fixed(x, n) -> str: x con n decimales redondeados ("3.14"), para mostrar un número suelto.
- `algebra.add(a: Matrix, b: Matrix) -> Matrix`
- `algebra.sub(a: Matrix, b: Matrix) -> Matrix`
- `algebra.scale(a: Matrix, k: f64) -> Matrix`
- `algebra.mul(a: Matrix, b: Matrix) -> Matrix` — mul(a, b): a * b (a de m x n, b de n x p).
- `algebra.transpose(a: Matrix) -> Matrix`
- `algebra.trace(a: Matrix) -> f64`
- `algebra.norm(a: Matrix) -> f64` — norma de Frobenius: raíz de la suma de los cuadrados (para un vector, su largo)
- `algebra.allclose(a: Matrix, b: Matrix, tol: f64) -> bool` — allclose(a, b, tol) -> bool: misma forma y cada número a menos de tol del otro.
- `algebra.det(a: Matrix) -> f64` — det(a) -> f64 (0 si la matriz es singular según el umbral). Panic si no es cuadrada.
- `algebra.solve(a: Matrix, b: Matrix) -> Result<Matrix>` — solve(a, b) -> Result<Matrix>: el x con a * x = b (a cuadrada de n x n, b de n x k). Err si a es singular.
- `algebra.inv(a: Matrix) -> Result<Matrix>` — inv(a) -> Result<Matrix>. Err si a es singular.
- `algebra.rank(a: Matrix) -> i32` — rank(a) -> i32: cuántas filas (o columnas) independientes tiene.
- `algebra.lstsq(a: Matrix, b: Matrix) -> Result<Matrix>` — lstsq(a, b) -> Result<Matrix>: el x (n x k) que minimiza |a x - b| con a de m x n, m >= n. Err si hay menos ecuaciones que incógnitas o si las columnas de a no son independientes.
- `algebra.eig(a: Matrix) -> Result<Eigen>` — eig(a) -> Result<Eigen>: los valores propios de menor a mayor (una columna de n) y los vectores propios como columnas de una matriz de n x n, cada uno de largo 1 y con su número de mayor valor absoluto positivo (así el resultado no depende de un signo arbitrario). Err si a no es simétrica.

## `animation`

valores que cambian con suavidad en el tiempo (use "animation").

Tipos: `animation.Tween`.

- `animation.linear() -> i32`
- `animation.ease_in_quad() -> i32`
- `animation.ease_out_quad() -> i32`
- `animation.ease_in_out_quad() -> i32`
- `animation.ease_in_cubic() -> i32`
- `animation.ease_out_cubic() -> i32`
- `animation.ease_in_out_cubic() -> i32`
- `animation.ease_in_quart() -> i32`
- `animation.ease_out_quart() -> i32`
- `animation.ease_in_out_quart() -> i32`
- `animation.smoothstep() -> i32`
- `animation.smootherstep() -> i32`
- `animation.ease_out_bounce() -> i32`
- `animation.ease_in_bounce() -> i32`
- `animation.ease_in_back() -> i32`
- `animation.ease_out_back() -> i32`
- `animation.ease_in_out_back() -> i32`
- `animation.ease(t0: f64, curva: i32) -> f64` — ease(t, curva) -> f64: la curva evaluada en t (t se recorta a [0, 1]).
- `animation.interpolate(a: f64, b: f64, t: f64, curva: i32) -> f64` — interpolate(a, b, t, curva) -> f64: de a (t = 0) a b (t = 1) por la curva.
- `animation.tween(desde: f64, hasta: f64, duracion: i32, curva: i32) -> Tween`
- `animation.repeat(tw: Tween, si: bool)` — repeat(tw, si): al llegar al final empieza de nuevo.
- `animation.ping_pong(tw: Tween, si: bool)` — ping_pong(tw, si): al llegar al final vuelve hacia atrás, y así sigue.
- `animation.reset(tw: Tween)`
- `animation.advance(tw: Tween, dt: i32)` — advance(tw, dt_ms): pasó ese tiempo. Un dt negativo se toma como 0.
- `animation.progress(tw: Tween) -> f64` — progress(tw) -> f64: cuánto del recorrido va, de 0 a 1 (ya con la ida y vuelta, sin la curva).
- `animation.value(tw: Tween) -> f64` — value(tw) -> f64: el valor de ahora.
- `animation.finished(tw: Tween) -> bool` — finished(tw) -> bool: llegó al final (los que repiten no terminan nunca).

## `ansi`

color y estilos en la terminal con secuencias ANSI (use "ansi").

- `ansi.esc() -> str` — El carácter de escape (27).
- `ansi.reset() -> str` — Vuelve todo a lo normal.
- `ansi.fg(c: i32) -> str` — El color del texto en 24 bits (rojo, verde y azul).
- `ansi.bg(c: i32) -> str` — El color de fondo en 24 bits.
- `ansi.fg_256(i: i32) -> str` — El color del texto de la paleta de 256 (0 a 255).
- `ansi.bg_256(i: i32) -> str`
- `ansi.fg_16(i: i32) -> str` — El color del texto de la paleta de 16 (0 a 7 normales, 8 a 15 brillantes).
- `ansi.bg_16(i: i32) -> str`
- `ansi.rgb_from_16(i: i32) -> i32` — Un color de la paleta de 16 de xterm (los valores por omisión; cada terminal puede cambiarlos).
- `ansi.rgb_from_256(i: i32) -> i32` — El color de la paleta de 256 (16 a 231: el cubo de 6 x 6 x 6; 232 a 255: grises; 0 a 15: los de `rgb_from_16`).
- `ansi.to_256(c: i32) -> i32` — El número (16 a 255) de la paleta de 256 que más se parece al color: el mejor entre el cubo y la rampa de grises, por distancia en RGB (a igual distancia, el cubo).
- `ansi.to_16(c: i32) -> i32` — El número (0 a 15) de la paleta de 16 que más se parece al color (a igual distancia, el de número más bajo).
- `ansi.paint(s: str, c: i32) -> str` — El texto con ese color (24 bits); al terminar se vuelve al color de antes.
- `ansi.paint_bg(s: str, c: i32) -> str` — El texto con ese color de fondo.
- `ansi.paint_256(s: str, c: i32) -> str` — Lo mismo con la paleta de 256, para terminales que no entienden los 24 bits.
- `ansi.paint_16(s: str, c: i32) -> str` — Lo mismo con la paleta de 16.
- `ansi.bold(s: str) -> str`
- `ansi.dim(s: str) -> str`
- `ansi.italic(s: str) -> str`
- `ansi.underline(s: str) -> str`
- `ansi.reverse(s: str) -> str` — Intercambia el color del texto y el del fondo.
- `ansi.strike(s: str) -> str`
- `ansi.gradient_text(s: str, a: i32, b: i32) -> str` — El texto con cada carácter de un color, de `a` (el primero) a `b` (el último), mezclados en Oklab. Los espacios no llevan colores.
- `ansi.bar(fraccion: f64, ancho: i32, a: i32, b: i32) -> str` — Una barra de progreso de `ancho` casillas llena hasta `fraccion` (0 a 1), con el color pasando de `a` a `b` a lo largo de todo el ancho; lo que falta es una trama gris.
- `ansi.strip(s: str) -> str` — El texto sin las secuencias de escape de color y estilo (ESC [ parámetros letra, como define ECMA-48). Una secuencia que no termina bien se deja como está.
- `ansi.visible_len(s: str) -> i32` — Cuántos caracteres se ven (sin contar las secuencias de escape).
- `ansi.pad_right(s: str, ancho: i32) -> str` — Rellena con espacios a la derecha hasta `ancho` caracteres visibles (para alinear columnas de texto con color).

## `audio`

generar, mezclar y guardar sonido (use "audio").

Tipos: `audio.Sound`, `audio.Bytes`.

- `audio.silence(canales: i32, tasa: i32, duracion: f64) -> Sound` — Silencio: `duracion` segundos con `canales` canales.
- `audio.frames(s: Sound) -> i32` — Cuántas muestras tiene cada canal.
- `audio.duration(s: Sound) -> f64`
- `audio.sample(s: Sound, i: i32, c: i32) -> f64` — La muestra i del canal c.
- `audio.set_sample(s: Sound, i: i32, c: i32, v: f64)`
- `audio.sine(f: f64, a: f64, dur: f64, tasa: i32) -> Sound` — Una onda de frecuencia f (Hz), amplitud a (0 a 1) y `dur` segundos, mono.
- `audio.square(f: f64, a: f64, dur: f64, tasa: i32) -> Sound`
- `audio.sawtooth(f: f64, a: f64, dur: f64, tasa: i32) -> Sound`
- `audio.triangle(f: f64, a: f64, dur: f64, tasa: i32) -> Sound`
- `audio.noise(a: f64, dur: f64, tasa: i32, semilla: i32) -> Sound` — Ruido blanco de amplitud a; la misma semilla da el mismo ruido.
- `audio.envelope(t: f64, dur: f64, ataque: f64, decaimiento: f64, sostenido: f64, liberacion: f64) -> f64` — La envolvente ADSR en el momento t de un sonido de `dur` segundos: sube de 0 a 1 en `ataque`, baja a `sostenido` en `decaimiento`, se queda ahí y baja a 0 en los últimos `liberacion` segundos (si el sonido es más corto que todo eso, la liberación arranca desde donde esté).
- `audio.adsr(s: Sound, ataque: f64, decaimiento: f64, sostenido: f64, liberacion: f64)` — Le aplica la envolvente ADSR a s (en el lugar, a todos los canales).
- `audio.gain(s: Sound, k: f64)` — Multiplica todo por k (en el lugar).
- `audio.mix(a: Sound, b: Sound) -> Sound` — La suma de a y b, recortada a [-1, 1]; dura lo que el más largo. Tienen que tener los mismos canales y la misma tasa.
- `audio.concat(a: Sound, b: Sound) -> Sound` — a y después b.
- `audio.stereo(izq: Sound, der: Sound) -> Sound` — Un sonido estéreo con izq en el canal izquierdo y der en el derecho (dos sonidos mono de la misma tasa; dura lo que el más largo).
- `audio.to_pcm16(x: f64) -> i32` — Una muestra como entero de 16 bits.
- `audio.to_wav(s: Sound) -> Vec<i32>` — Los bytes de un WAV PCM de 16 bits con el sonido s.
- `audio.save_wav(s: Sound, ruta: str) -> Result<i32>` — Guarda s como WAV; devuelve cuántos bytes escribió.
- `audio.from_wav(bytes: Vec<i32>) -> Result<Sound>` — El sonido de los bytes de un WAV PCM de 16 bits (mono o estéreo; los chunks que no son fmt ni data se saltan). Como toda fn que recibe un Vec, se queda con él.
- `audio.load_wav(ruta: str) -> Result<Sound>` — Lee un WAV PCM de 16 bits.

## `autodiff`

derivadas automáticas (use "autodiff").

Tipos: `autodiff.Tape`, `autodiff.TapeV`.

- `autodiff.tape() -> Tape` — Una cinta vacía.
- `autodiff.clear(c: Tape)` — Vacía la cinta (para el paso siguiente de un entrenamiento).
- `autodiff.size(c: Tape) -> i32` — Cuántos valores tiene la cinta.
- `autodiff.value(c: Tape, i: i32) -> f64` — El valor de `i`.
- `autodiff.grad(c: Tape, i: i32) -> f64` — La derivada del último resultado pasado a `derivar` respecto de `i`.
- `autodiff.variable(c: Tape, v: f64) -> i32` — Un número del que se quiere la derivada (un peso, una entrada).
- `autodiff.constant(c: Tape, v: f64) -> i32` — Un número fijo. Es lo mismo que una variable: su derivada se calcula igual, solo que nadie la mira.
- `autodiff.add(c: Tape, a: i32, b: i32) -> i32`
- `autodiff.sub(c: Tape, a: i32, b: i32) -> i32`
- `autodiff.mul(c: Tape, a: i32, b: i32) -> i32`
- `autodiff.div(c: Tape, a: i32, b: i32) -> i32` — a / b (b = 0 da infinito o NaN, como en f64).
- `autodiff.neg(c: Tape, a: i32) -> i32`
- `autodiff.scale(c: Tape, a: i32, k: f64) -> i32` — a * k, con k un número fijo.
- `autodiff.square(c: Tape, a: i32) -> i32`
- `autodiff.exponential(c: Tape, a: i32) -> i32`
- `autodiff.logarithm(c: Tape, a: i32) -> i32` — Logaritmo natural (a tiene que ser positivo).
- `autodiff.tanh(c: Tape, a: i32) -> i32`
- `autodiff.sigmoid(c: Tape, a: i32) -> i32`
- `autodiff.relu(c: Tape, a: i32) -> i32`
- `autodiff.backward(c: Tape, salida: i32)` — Calcula la derivada de `salida` respecto de cada valor de la cinta. Los gradientes de una llamada anterior se borran antes.
- `autodiff.tape_v() -> TapeV` — Una cinta de vectores vacía.
- `autodiff.v_clear(c: TapeV)` — Vacía la cinta, parámetros incluidos.
- `autodiff.v_reset(c: TapeV)` — Bota todo lo calculado y conserva los parámetros (v_parametro) con sus gradientes: para el paso siguiente de un entrenamiento.
- `autodiff.v_size(c: TapeV) -> i32` — Cuántos valores (vectores) tiene la cinta.
- `autodiff.v_variable(c: TapeV, v: Vec<f32>) -> i32` — Un vector del que se quiere la derivada (pesos, una entrada). Se copia.
- `autodiff.v_matrix(c: TapeV, filas: i32, columnas: i32, v: Vec<f32>) -> i32` — Una matriz de `filas` x `columnas`, guardada fila por fila en `v`.
- `autodiff.v_constant(c: TapeV, v: Vec<f32>) -> i32` — Un vector fijo (una entrada, un objetivo). Se copia. No lleva gradiente: la vuelta hacia atrás no calcula nada hacia él, y v_gradiente da un vector vacío. Para la derivada respecto de una entrada, v_variable.
- `autodiff.v_param(c: TapeV, filas: i32, columnas: i32, pesos: Vec<f32>) -> i32` — Un parámetro: pesos que se aprenden y que quedan en la cinta entre un paso y otro (v_reiniciar no los saca). La cinta se queda con `pesos` (no se copia), de `filas` x `columnas` guardados fila por fila (un vector: 1 x largo). Los parámetros van antes de cualquier otro valor. Devuelve su número, que no cambia entre pasos.
- `autodiff.v_value(c: TapeV, i: i32) -> Vec<f32>` — El valor de `i` (una copia).
- `autodiff.v_grad(c: TapeV, i: i32) -> Vec<f32>` — La derivada del último resultado pasado a v_derivar respecto de `i` (una copia).
- `autodiff.v_value_at(c: TapeV, i: i32, k: i32) -> f32` — El número `k` del valor `i` (sin copiar el vector).
- `autodiff.v_grad_at(c: TapeV, i: i32, k: i32) -> f32` — El número `k` de la derivada de `i`.
- `autodiff.v_copy(v: Vec<f32>) -> Vec<f32>` — Una copia de `v` (un Vec<f32> nuevo con los mismos números).
- `autodiff.v_add(c: TapeV, a: i32, b: i32) -> i32` — a + b, número a número.
- `autodiff.v_sub(c: TapeV, a: i32, b: i32) -> i32` — a - b, número a número.
- `autodiff.v_mul(c: TapeV, a: i32, b: i32) -> i32` — a * b, número a número.
- `autodiff.v_scale(c: TapeV, a: i32, k: f32) -> i32` — a * k, con k un número fijo.
- `autodiff.v_matvec(c: TapeV, w: i32, x: i32) -> i32` — W · x: W una matriz de f x n (v_matriz), x un vector de largo n. Da un vector de largo f.
- `autodiff.v_tanh(c: TapeV, a: i32) -> i32` — tanh de cada número.
- `autodiff.v_sigmoid(c: TapeV, a: i32) -> i32` — sigmoide de cada número.
- `autodiff.v_relu(c: TapeV, a: i32) -> i32` — relu de cada número (los negativos pasan a 0).
- `autodiff.v_sum(c: TapeV, a: i32) -> i32` — La suma de todos los números de `a` (un vector de largo 1).
- `autodiff.v_dot(c: TapeV, a: i32, b: i32) -> i32` — El producto punto de a y b (un vector de largo 1).
- `autodiff.v_mse(c: TapeV, a: i32, b: i32) -> i32` — El error cuadrático medio entre a (lo calculado) y b (lo esperado): la media de (a - b)², un vector de largo 1.
- `autodiff.v_backward(c: TapeV, salida: i32)` — Calcula la derivada de `salida` (un vector de largo 1) respecto de cada valor de la cinta. Los gradientes de una llamada anterior se borran antes.
- `autodiff.v_step(c: TapeV, i: i32, tasa: f32) -> Vec<f32>` — Resta a los pesos de `i` su gradiente por `tasa` (un paso de descenso por el gradiente) y devuelve los pesos nuevos, para volver a cargarlos en la cinta del paso siguiente.
- `autodiff.v_learn(c: TapeV, tasa: f32)` — Un paso de descenso por el gradiente sobre todos los parámetros (v_parametro), en su lugar: w = w - tasa·dw. La misma cuenta que v_paso, sin copiar.

## `buffer`

lib/buffer.scar -- el texto de un editor: líneas, cursor, selección, deshacer y colores para SCAR.

Tipos: `buffer.Buffer`, `buffer.Bytes`, `buffer.Pair`, `buffer.History`.

- `buffer.line_count(b: Buffer) -> i32`
- `buffer.line(b: Buffer, i: i32) -> str` — buffer.line(b, i) -> str: la línea i ("" si no existe).
- `buffer.content(b: Buffer) -> str` — buffer.content(b) -> str: todo el texto, con \n entre líneas.
- `buffer.new(t: str) -> Buffer` — buffer.new(texto) -> Buffer
- `buffer.set_text(b: Buffer, t: str)` — buffer.set_text(b, texto): cambia todo el texto (sin poder deshacer), cursor al principio.
- `buffer.mark_saved(b: Buffer)` — buffer.mark_saved(b): el texto de ahora es el del archivo.
- `buffer.has_sel(b: Buffer) -> bool` — buffer.has_sel(b) -> bool: hay texto seleccionado.
- `buffer.sel_row1(b: Buffer) -> i32` — El principio (f1, c1) y el fin (f2, c2) de la selección; sin selección, los dos son el cursor.
- `buffer.sel_col1(b: Buffer) -> i32`
- `buffer.sel_row2(b: Buffer) -> i32`
- `buffer.sel_col2(b: Buffer) -> i32`
- `buffer.sel_text(b: Buffer) -> str` — buffer.sel_text(b) -> str: lo seleccionado ("" si no hay).
- `buffer.move_to(b: Buffer, f: i32, c: i32, extender: bool)` — buffer.move_to(b, fila, col, extender): lleva el cursor a esa posición (ajustada al texto).
- `buffer.left(b: Buffer, extender: bool, palabra: bool)`
- `buffer.right(b: Buffer, extender: bool, palabra: bool)`
- `buffer.up(b: Buffer, extender: bool)`
- `buffer.down(b: Buffer, extender: bool)`
- `buffer.page(b: Buffer, delta: i32, extender: bool)` — buffer.page(b, delta, extender): sube o baja `delta` líneas (RePág / AvPág).
- `buffer.home(b: Buffer, extender: bool, doc: bool)` — Inicio: al primer carácter que no es espacio; otra vez, al principio de la línea. Con `doc`, al principio del texto.
- `buffer.end(b: Buffer, extender: bool, doc: bool)` — Fin: al final de la línea; con `doc`, al final del texto.
- `buffer.select_all(b: Buffer)`
- `buffer.select_word(b: Buffer)` — buffer.select_word(b): selecciona la palabra (o el signo) donde está el cursor.
- `buffer.insert(b: Buffer, s: str)` — buffer.insert(b, s): escribe s en el cursor (reemplaza la selección).
- `buffer.type_text(b: Buffer, s: str)` — buffer.type_text(b, s): lo que escribe la persona con el teclado. Igual que insertar, salvo que una } escrita en una línea que solo tiene espacios antes se corre 4 lugares a la izquierda.
- `buffer.paste(b: Buffer, s: str)` — buffer.paste(b, s): como insertar, para un texto que viene del portapapeles (varias líneas, tabuladores, \r\n); es un solo paso para deshacer.
- `buffer.delete_sel(b: Buffer)` — buffer.delete_sel(b): borra lo seleccionado.
- `buffer.enter(b: Buffer)` — buffer.enter(b): salto de línea con la sangría de la línea; después de una { suma 4 espacios, y entre { y } deja la } en su propia línea.
- `buffer.tab(b: Buffer, atras: bool)` — buffer.tab(b, atras): Tab pone espacios hasta la próxima columna múltiplo de 4; con varias líneas seleccionadas las sangra; con atras (Mayús + Tab) quita la sangría.
- `buffer.backspace(b: Buffer, palabra: bool)` — buffer.backspace(b, palabra): Retroceso (con Ctrl, borra la palabra de atrás).
- `buffer.delete_forward(b: Buffer, palabra: bool)` — buffer.delete_forward(b, palabra): Supr (con Ctrl, borra la palabra que sigue).
- `buffer.undo(b: Buffer) -> bool` — buffer.undo(b) -> bool: deshace el último paso (false si no hay nada que deshacer).
- `buffer.redo(b: Buffer) -> bool` — buffer.redo(b) -> bool: vuelve a hacer lo último que se deshizo.
- `buffer.find(b: Buffer, aguja: str, adelante: bool, sensible: bool) -> bool` — buffer.find(b, aguja, adelante, sensible) -> bool: selecciona la próxima aparición de `aguja` (después de la selección, o antes si adelante es false), dando la vuelta al texto. false si no hay ninguna. `sensible`: distingue mayúsculas de minúsculas.
- `buffer.replace_all(b: Buffer, aguja: str, nuevo: str) -> i32` — buffer.replace_all(b, aguja, nuevo) -> i32: cambia todas las apariciones (distinguiendo mayúsculas) y dice cuántas eran. Es un solo paso para deshacer.
- `buffer.wrap(b: Buffer, cols: i32)` — buffer.wrap(b, cols): parte las líneas de más de `cols` caracteres en varias, y cada continuación empieza con "… " (para mostrar una salida larga sin que se corte). Borra el historial de deshacer y deja el cursor al principio: es para textos que solo se miran.
- `buffer.goto_line(b: Buffer, n: i32)` — buffer.goto_line(b, n): el cursor al principio de la línea n (se cuenta desde 1).
- `buffer.char_classes(s: str) -> Vec<i32>` — buffer.char_classes(linea) -> Vec<i32>: la clase de cada carácter (0 común, 1 palabra clave, 2 tipo, 3 texto entre comillas, 4 número, 5 comentario, 6 nombre de función).
- `buffer.set_bytes(b: Buffer, bytes: Vec<i32>)` — buffer.set_bytes(b, bytes): lo mismo que set_text(b, texto) con el contenido de un archivo (los bytes que da json.file_bytes).
- `buffer.auto_pairs(b: Buffer, si: bool)` — buffer.auto_pairs(b, si): con true, escribir ( [ { o " pone también el que cierra y deja el cursor en el medio (si lo que sigue es un espacio, el final de la línea o algo que cierra; las comillas, además, si lo de antes no es parte de una palabra ni otra comilla); escribir el que cierra justo delante de uno igual solo lo saltea; y Retroceso entre un par vacío borra los dos. Apagado de entrada.
- `buffer.toggle_comment(b: Buffer)` — buffer.toggle_comment(b): pone o saca "# " en las líneas de la selección (o en la del cursor). Si todas las que no están en blanco ya empiezan con #, se los saca (con el espacio que siga); si no, pone "# " en la sangría más chica. Las líneas en blanco no se tocan. Es un solo paso para deshacer.
- `buffer.duplicate(b: Buffer)` — buffer.duplicate(b): copia las líneas de la selección (o la del cursor) justo debajo, y lleva el cursor (y la selección) a la copia. Es un solo paso para deshacer.
- `buffer.matching_pair(b: Buffer) -> Pair` — buffer.matching_pair(b) -> Pair: la pareja de la llave que está en el cursor o, si no hay, justo antes. Las que están dentro de textos y comentarios no cuentan.
- `buffer.empty_history() -> History`
- `buffer.history(b: Buffer) -> History` — buffer.history(b) -> History: una copia de lo que hay para deshacer y rehacer. (Las listas se copian elemento por elemento acá mismo: pasar un campo a otra función lo entregaría.)
- `buffer.set_history(b: Buffer, h: History)` — buffer.set_history(b, h): cambia lo que hay para deshacer y rehacer por una copia de h (que tiene que ser del mismo texto que tiene b: se usa después de buffer.set_text con ese texto).

## `canvas`

un lienzo de píxeles para dibujar (use "canvas").

Tipos: `canvas.Canvas`, `canvas.Marks`.

- `canvas.color(r: i32, g: i32, b: i32) -> i32` — Un color opaco con rojo, verde y azul de 0 a 255.
- `canvas.color_alpha(r: i32, g: i32, b: i32, a: i32) -> i32` — Un color con alfa (0 transparente, 255 opaco).
- `canvas.channel_r(c: i32) -> i32`
- `canvas.channel_g(c: i32) -> i32`
- `canvas.channel_b(c: i32) -> i32`
- `canvas.channel_a(c: i32) -> i32`
- `canvas.black() -> i32`
- `canvas.white() -> i32`
- `canvas.red() -> i32`
- `canvas.green() -> i32`
- `canvas.blue() -> i32`
- `canvas.yellow() -> i32`
- `canvas.gray(v: i32) -> i32`
- `canvas.transparent() -> i32`
- `canvas.blend(fondo: i32, c: i32) -> i32` — c pintado encima de fondo ("over" con alfa sin premultiplicar, redondeado): con c opaco da c, con c transparente da fondo.
- `canvas.new(ancho: i32, alto: i32, fondo: i32) -> Canvas` — Un lienzo de ancho x alto, pintado entero de fondo.
- `canvas.width(l: Canvas) -> i32`
- `canvas.height(l: Canvas) -> i32`
- `canvas.clear(l: Canvas, c: i32)` — Todo el lienzo de un color (sin mezclar).
- `canvas.in_bounds(l: Canvas, x: i32, y: i32) -> bool`
- `canvas.get(l: Canvas, x: i32, y: i32) -> i32` — El color del píxel (x, y); 0 (transparente) fuera del lienzo.
- `canvas.set(l: Canvas, x: i32, y: i32, c: i32)` — Pone c en (x, y) tal cual, sin mezclar.
- `canvas.paint(l: Canvas, x: i32, y: i32, c: i32)` — Pinta c encima de lo que hay en (x, y), mezclando por alfa.
- `canvas.checksum(l: Canvas) -> i64` — Una suma de control del lienzo entero (para comparar dos dibujos sin mirar cada píxel): h = h·31 + píxel (como entero sin signo), módulo 2^31 - 1.
- `canvas.line(l: Canvas, x0: i32, y0: i32, x1: i32, y1: i32, c: i32)` — La línea de (x0, y0) a (x1, y1), con los dos extremos (Bresenham).
- `canvas.rect(l: Canvas, x: i32, y: i32, w: i32, h: i32, c: i32)` — El borde de un rectángulo de w x h con la esquina de arriba a la izquierda en (x, y).
- `canvas.fill_rect(l: Canvas, x: i32, y: i32, w: i32, h: i32, c: i32)` — Un rectángulo lleno de w x h con la esquina de arriba a la izquierda en (x, y).
- `canvas.circle(l: Canvas, cx: i32, cy: i32, r: i32, c: i32)` — El borde de un círculo de radio r con centro en (cx, cy) (punto medio).
- `canvas.fill_circle(l: Canvas, cx: i32, cy: i32, r: i32, c: i32)` — Un círculo lleno: los píxeles (x, y) con (x-cx)² + (y-cy)² <= r².
- `canvas.polygon(l: Canvas, xs: Vec<i32>, ys: Vec<i32>, c: i32)` — El borde del polígono de vértices (xs[i], ys[i]), cerrado. Como toda fn que recibe un Vec, se queda con las listas.
- `canvas.fill_polygon(l: Canvas, xs: Vec<i32>, ys: Vec<i32>, c: i32)` — Un polígono lleno: los píxeles cuyo centro está adentro (regla par-impar).
- `canvas.triangle(l: Canvas, x0: i32, y0: i32, x1: i32, y1: i32, x2: i32, y2: i32, c: i32)`
- `canvas.fill_triangle(l: Canvas, x0: i32, y0: i32, x1: i32, y1: i32, x2: i32, y2: i32, c: i32)`
- `canvas.blit(destino: Canvas, origen: Canvas, x: i32, y: i32)` — Pinta todo el lienzo origen encima de destino, con su esquina en (x, y).
- `canvas.draw_text_scaled(l: Canvas, x: i32, y: i32, s: str, c: i32, escala: i32)` — Escribe s con la fuente de 8x8 (cada carácter ocupa 8 x 8 píxeles por escala) desde (x, y), la esquina de arriba a la izquierda. Solo pinta los puntos de cada letra: el fondo queda. "\n" sigue en la línea de abajo.
- `canvas.draw_text(l: Canvas, x: i32, y: i32, s: str, c: i32)`
- `canvas.text_width(s: str, escala: i32) -> i32` — Cuánto mide s escrito con texto_escala: el ancho de la línea más larga.

## `collections`

pila, cola, mapa y conjunto con orden de inserción, y ordenar (use "collections").

Tipos: `collections.Stack`, `collections.Queue`, `collections.Dict`, `collections.IntDict`, `collections.Set`, `collections.IntSet`, `collections.Span`, `collections.Indices`.

- `collections.stack<T>(ejemplo: T) -> Stack<T>` — Una pila vacía. El argumento no se guarda: solo dice de qué tipo es.
- `collections.push<T>(p: Stack<T>, x: T)`
- `collections.pop<T>(p: Stack<T>) -> Option<T>`
- `collections.peek<T>(p: Stack<T>) -> Option<T>` — El de arriba, sin sacarlo (None si está vacía).
- `collections.stack_len<T>(p: Stack<T>) -> i32`
- `collections.stack_empty<T>(p: Stack<T>) -> bool`
- `collections.queue<T>(ejemplo: T) -> Queue<T>`
- `collections.enqueue<T>(c: Queue<T>, x: T)`
- `collections.dequeue<T>(c: Queue<T>) -> Option<T>`
- `collections.front<T>(c: Queue<T>) -> Option<T>` — El primero, sin sacarlo (None si está vacía).
- `collections.queue_len<T>(c: Queue<T>) -> i32`
- `collections.queue_empty<T>(c: Queue<T>) -> bool`
- `collections.compare(a: str, b: str) -> i32` — -1, 0 o 1: a antes, igual o después que b (por códigos de carácter, como Python: "Z" < "a" < "ñ"; un prefijo va antes).
- `collections.str_less(a: str, b: str) -> bool`
- `collections.dict<V>(ejemplo: V) -> Dict<V>`
- `collections.set<V>(m: Dict<V>, k: str, v: V)`
- `collections.get<V>(m: Dict<V>, k: str) -> Option<V>`
- `collections.contains<V>(m: Dict<V>, k: str) -> bool`
- `collections.remove<V>(m: Dict<V>, k: str) -> bool`
- `collections.add_to<V: Numeric>(m: Dict<V>, k: str, d: V)` — Suma d al valor de k (si no estaba, lo pone en d): para contar.
- `collections.size<V>(m: Dict<V>) -> i32`
- `collections.key<V>(m: Dict<V>, i: i32) -> str` — La clave número i, en orden de inserción (0 <= i < size(m)).
- `collections.value<V>(m: Dict<V>, i: i32) -> Option<V>`
- `collections.keys<V>(m: Dict<V>) -> Vec<str>` — Las claves en orden de inserción (una copia).
- `collections.int_dict<V>(ejemplo: V) -> IntDict<V>`
- `collections.set_int<V>(m: IntDict<V>, k: i32, v: V)`
- `collections.get_int<V>(m: IntDict<V>, k: i32) -> Option<V>`
- `collections.contains_int<V>(m: IntDict<V>, k: i32) -> bool`
- `collections.remove_int<V>(m: IntDict<V>, k: i32) -> bool`
- `collections.add_to_int<V: Numeric>(m: IntDict<V>, k: i32, d: V)`
- `collections.size_int<V>(m: IntDict<V>) -> i32`
- `collections.key_int<V>(m: IntDict<V>, i: i32) -> i32`
- `collections.value_int<V>(m: IntDict<V>, i: i32) -> Option<V>`
- `collections.keys_int<V>(m: IntDict<V>) -> Vec<i32>`
- `collections.new_set() -> Set`
- `collections.insert(c: Set, x: str)`
- `collections.has(c: Set, x: str) -> bool`
- `collections.discard(c: Set, x: str) -> bool`
- `collections.cardinality(c: Set) -> i32`
- `collections.item(c: Set, i: i32) -> str` — El elemento número i, en orden de inserción.
- `collections.union(a: Set, b: Set) -> Set`
- `collections.intersection(a: Set, b: Set) -> Set`
- `collections.difference(a: Set, b: Set) -> Set`
- `collections.new_int_set() -> IntSet`
- `collections.insert_int(c: IntSet, x: i32)`
- `collections.has_int(c: IntSet, x: i32) -> bool`
- `collections.discard_int(c: IntSet, x: i32) -> bool`
- `collections.cardinality_int(c: IntSet) -> i32`
- `collections.item_int(c: IntSet, i: i32) -> i32`
- `collections.union_int(a: IntSet, b: IntSet) -> IntSet`
- `collections.intersection_int(a: IntSet, b: IntSet) -> IntSet`
- `collections.difference_int(a: IntSet, b: IntSet) -> IntSet`
- `collections.sort<T: Numeric>(v: Vec<T>) -> Vec<T>` — Ordena de menor a mayor (quicksort, no estable).
- `collections.sort_desc<T: Numeric>(v: Vec<T>) -> Vec<T>` — Igual, de mayor a menor.
- `collections.sort_strs(v: Vec<str>) -> Vec<str>` — Ordena textos por código de carácter (quicksort, no estable).
- `collections.sort_by<T>(v: Vec<T>, menor: fn(T, T) -> bool) -> Vec<T>` — Ordena con menor(a, b) ("a va antes que b"), estable: los que empatan quedan en el orden en que estaban. Mergesort de abajo hacia arriba sobre los índices; después cada elemento se mueve a su lugar siguiendo los ciclos de la permutación, sin copiar ninguno.

## `colors`

colores, espacios de color, paletas y mapas de color (use "colors").

Tipos: `colors.Hsv`, `colors.Hsl`, `colors.Lab`, `colors.Oklab`, `colors.List`, `colors.Palette`, `colors.Colormap`.

- `colors.rgb(r: i32, g: i32, b: i32) -> i32` — Un color opaco con rojo, verde y azul de 0 a 255 (lo que pase de ahí se recorta).
- `colors.rgba(r: i32, g: i32, b: i32, a: i32) -> i32` — Un color con alfa (0 transparente, 255 opaco).
- `colors.red(c: i32) -> i32`
- `colors.green(c: i32) -> i32`
- `colors.blue(c: i32) -> i32`
- `colors.alpha(c: i32) -> i32`
- `colors.to_gui(c: i32) -> i32` — El color sin alfa, para gui (0xRRGGBB).
- `colors.from_gui(c: i32) -> i32` — Un color opaco a partir de un 0xRRGGBB.
- `colors.to_hex(c: i32) -> str` — "#rrggbb" en minúsculas.
- `colors.to_hex_alpha(c: i32) -> str` — "#rrggbbaa" (CSS), con el alfa al final.
- `colors.from_hex(s: str) -> Result<i32>` — Lee "#rgb", "#rgba", "#rrggbb" o "#rrggbbaa" (el # es opcional; mayúsculas o minúsculas).
- `colors.to_hsv(c: i32) -> Hsv` — Tono (0 a 360), saturación y valor (0 a 1), como colorsys.rgb_to_hsv.
- `colors.from_hsv(h: f64, s: f64, v: f64) -> i32` — De tono (en grados, cualquier valor: da la vuelta), saturación y valor (0 a 1) a colores.
- `colors.from_hsv_alpha(h: f64, s: f64, v: f64, a: i32) -> i32`
- `colors.to_hsl(c: i32) -> Hsl` — Tono (0 a 360), saturación y luz (0 a 1), como colorsys.rgb_to_hls.
- `colors.from_hsl(h: f64, s: f64, l: f64) -> i32`
- `colors.from_hsl_alpha(h: f64, s: f64, l: f64, a: i32) -> i32`
- `colors.to_lab(c: i32) -> Lab` — L (0 a 100), a y b, como skimage.colores.rgb2lab.
- `colors.from_lab(l: f64, a: f64, b: f64) -> i32` — Lo contrario (lo que no cabe en sRGB se recorta), como skimage.colores.lab2rgb.
- `colors.from_lab_alpha(l: f64, a: f64, b: f64, alfa: i32) -> i32`
- `colors.to_oklab(c: i32) -> Oklab` — L (0 a 1), a y b (Björn Ottosson, 2020): una distancia entre colores casi pareja y degradados sin los grises sucios de mezclar en sRGB.
- `colors.from_oklab(l: f64, a: f64, b: f64) -> i32`
- `colors.from_oklab_alpha(l: f64, a: f64, b: f64, alfa: i32) -> i32`
- `colors.mix(a: i32, b: i32, t: f64) -> i32` — Mezcla `a` con `b`: t = 0 da a, t = 1 da b (en sRGB, canal por canal, alfa incluido).
- `colors.mix_oklab(a: i32, b: i32, t: f64) -> i32` — Lo mismo en Oklab: el degradado pasa por colores parejos en luz y sin oscurecerse a mitad de camino.
- `colors.lighten(c: i32, t: f64) -> i32` — Mezcla con blanco: t de 0 (igual) a 1 (blanco).
- `colors.darken(c: i32, t: f64) -> i32` — Mezcla con negro: t de 0 (igual) a 1 (negro).
- `colors.saturate(c: i32, factor: f64) -> i32` — Multiplica la saturación (en HSL) por `factor` (0 apaga, 2 duplica, con tope en 1).
- `colors.rotate_hue(c: i32, grados: f64) -> i32` — Gira el tono esos grados (en HSL).
- `colors.complement(c: i32) -> i32`
- `colors.invert(c: i32) -> i32` — El negativo: 255 menos cada canal (el alfa queda).
- `colors.luminance(c: i32) -> f64` — La luminancia relativa de WCAG 2: 0 (negro) a 1 (blanco).
- `colors.grayscale(c: i32) -> i32` — El gris con la misma luminancia (opaco no: conserva el alfa).
- `colors.contrast_ratio(a: i32, b: i32) -> f64` — La relación de contraste de WCAG entre dos colores: de 1 (iguales) a 21 (negro sobre blanco). 4.5 es el mínimo para texto normal (AA) y 7, para AAA.
- `colors.text_on(fondo: i32) -> i32` — Negro o blanco, el que se lee mejor sobre ese fondo.
- `colors.pi() -> f64`
- `colors.delta_e(a: i32, b: i32) -> f64` — La diferencia CIEDE2000 (ΔE) entre dos colores: 0 son iguales, 1 casi no se nota, más de 5 se distinguen a simple vista (skimage.colores.deltaE_ciede2000).
- `colors.simulate(c: i32, tipo: str, severidad: f64) -> Result<i32>` — Cómo ve el color alguien con esa deficiencia (modelo de Machado, Oliveira y Fernandes 2009, sobre sRGB lineal). `tipo`: "protanopia" (sin rojo), "deuteranopia" (sin verde), "tritanopia" (sin azul) o "acromatopsia" (solo luz). `severidad` de 0 (ve normal) a 1 (ausencia total); los valores de en medio mezclan las matrices en línea recta. Err si el tipo no existe.
- `colors.list() -> List`
- `colors.list_push(l: List, c: i32)`
- `colors.list_len(l: List) -> i32`
- `colors.list_get(l: List, i: i32) -> i32`
- `colors.gradient(l: List, t: f64, oklab: bool) -> i32` — El color en la posición t (0 a 1) de un degradado con esos colores repartidos parejo. Con `oklab` mezcla en Oklab (mejor para el ojo); si no, en sRGB. Con la lista vacía, negro.
- `colors.palette_n(n: i32, i: i32) -> i32` — El color i de n colores bien repartidos en el círculo de tonos de Oklab, con la misma luz y el mismo croma: n colores distintos para n series de datos. n y los índices arrancan en 0 y dan la vuelta (i % n).
- `colors.named(nombre: str) -> Result<i32>` — Un color de la tabla de nombres de CSS (148), sin importar mayúsculas. Err si no existe.
- `colors.name_count() -> i32`
- `colors.name_at(i: i32) -> str` — El nombre número i (de 0 a 147, en orden alfabético).
- `colors.color_at(i: i32) -> i32`
- `colors.nearest_name(c: i32) -> str` — El nombre de CSS del color más parecido (la menor diferencia CIEDE2000).
- `colors.palette(nombre: str) -> Result<Palette>` — Una paleta de colores distintos por nombre: "tab10", "tab20", "set1", "set2", "set3", "dark2", "paired", "accent", "pastel1", "pastel2" u "okabe_ito". Err si no existe.
- `colors.palette_len(p: Palette) -> i32`
- `colors.palette_color(p: Palette, i: i32) -> i32` — El color i de la paleta (da la vuelta cuando i pasa del largo).
- `colors.palette_count() -> i32`
- `colors.palette_name(i: i32) -> str`
- `colors.colormap(nombre: str) -> Result<Colormap>` — Un mapa de color continuo de 256 pasos por nombre: "viridis", "magma", "inferno", "plasma", "cividis", "turbo", "coolwarm", "rdbu", "spectral", "ylgnbu", "greys" o "hot". Err si no existe.
- `colors.colormap_at(m: Colormap, t: f64) -> i32` — El color del mapa en t (de 0 a 1; fuera de ese rango se recorta), con el mismo paso que matplotlib: el casillero int(t * 256).
- `colors.colormap_count() -> i32`
- `colors.colormap_name(i: i32) -> str`

## `config`

archivos de configuración (use "config"). Escrita entera en SCAR; probada contra configparser y tomllib de Python.

Tipos: `config.Out`, `config.Ls`, `config.T`, `config.Key`.

- `config.int_or(s: str, defecto: i64) -> i64` — Un entero como lo lee int() de Python (espacios, signo, guiones bajos entre cifras). Si no es un entero o no cabe en un i64, `defecto`.
- `config.float_or(s: str, defecto: f64) -> f64` — Un número con decimales (text.parse_f64); si no lo es, `defecto`.
- `config.bool_or(s: str, defecto: bool) -> bool` — Un booleano como getboolean de configparser: 1 yes true on / 0 no false off (sin importar mayúsculas, y sin quitar espacios: un valor de varias líneas no es un booleano). Si no es ninguno, `defecto`.
- `config.save(ruta: str, s: str) -> Result<i32>` — Guarda un texto en un archivo. Devuelve cuántos bytes escribió.
- `config.parse_ini(contenido: str) -> Result<json.Doc>` — Lee un INI como RawConfigParser().read_string. Árbol: la raíz es un objeto con una sección por clave (cada una un objeto de texto).
- `config.read_ini_file(ruta: str) -> Result<json.Doc>`
- `config.ini_has(d: json.Doc, seccion: str, clave: str) -> bool` — ¿Está la clave en la sección (o en [DEFAULT])?
- `config.ini_str(d: json.Doc, seccion: str, clave: str, defecto: str) -> str` — El valor de la clave, o `defecto` si no está.
- `config.ini_int(d: json.Doc, seccion: str, clave: str, defecto: i64) -> i64`
- `config.ini_float(d: json.Doc, seccion: str, clave: str, defecto: f64) -> f64`
- `config.ini_bool(d: json.Doc, seccion: str, clave: str, defecto: bool) -> bool`
- `config.ini_sections(d: json.Doc) -> Vec<str>` — Los nombres de las secciones, sin DEFAULT, en el orden del archivo.
- `config.ini_keys(d: json.Doc, seccion: str) -> Vec<str>` — Las claves de la sección (las suyas primero y después las de [DEFAULT] que no repite, como items() de configparser, pero con las de DEFAULT al final).
- `config.write_ini(d: json.Doc) -> Result<str>` — Escribe el árbol como RawConfigParser.write: primero [DEFAULT] (si no está vacía), después las secciones, "clave = valor", los saltos de línea (\n, \r\n o \r) de un valor se escriben como salto y tab.
- `config.parse_lines(contenido: str) -> json.Doc` — Lee el texto: cada línea es una clave y el resto de la línea; las líneas en blanco y las que empiezan con # no cuentan. La raíz es un objeto con un arreglo de textos por clave (una clave puede repetirse: "estacion").
- `config.read_lines_file(ruta: str) -> Result<json.Doc>`
- `config.last(d: json.Doc, clave: str, defecto: str) -> str` — El resto de la última línea con esa clave (la que manda cuando se repite), o `defecto`.
- `config.all(d: json.Doc, clave: str) -> Vec<str>` — El resto de todas las líneas con esa clave, en orden.
- `config.field(s: str, i: i32) -> str` — La palabra número `i` (desde 0) de un texto separado por espacios ("" si no hay).
- `config.write_lines(d: json.Doc) -> Result<str>`
- `config.parse_toml(contenido: str) -> Result<json.Doc>` — Lee un TOML como tomllib.loads (sin fechas ni horas). Árbol: la raíz es un objeto.
- `config.read_toml_file(ruta: str) -> Result<json.Doc>`
- `config.write_toml(d: json.Doc) -> Result<str>` — Escribe el árbol como TOML: primero los valores sueltos de cada tabla, después sus subtablas ([a.b]) y los arreglos de tablas ([[a]]); los demás arreglos y las tablas dentro de arreglos, en una línea. Lo que escribe lo lee leer_toml (y tomllib) igual.

## `csv`

CSV completo (use "csv"): leer y escribir con comillas, separador configurable, encabezados y columnas por nombre. Probada contra el módulo csv de Python.

Tipos: `csv.Table`.

- `csv.new() -> Table`
- `csv.add_cell(t: Table, valor: str)`
- `csv.end_row(t: Table)` — Termina la fila con las celdas agregadas desde la anterior (puede quedar sin celdas).
- `csv.add_row(t: Table, valores: Vec<str>)` — Una fila entera de una vez.
- `csv.rows(t: Table) -> i32`
- `csv.columns(t: Table, fila: i32) -> i32` — Cuántas celdas tiene la fila (0 si no existe).
- `csv.cell(t: Table, fila: i32, columna: i32) -> str` — La celda (fila, columna), o "" si no existe.
- `csv.has(t: Table, fila: i32, columna: i32) -> bool`
- `csv.index_of(t: Table, nombre: str) -> i32` — La columna cuyo encabezado (fila 0) se llama así; -1 si no hay.
- `csv.get(t: Table, fila: i32, nombre: str) -> str` — La celda de la fila de datos número `fila` (0 es la primera después del encabezado) en la columna de ese nombre; "" si no existe.
- `csv.get_number(t: Table, fila: i32, nombre: str, defecto: f64) -> f64`
- `csv.number(t: Table, fila: i32, columna: i32, defecto: f64) -> f64` — La celda como número ("3.25", "-1e3", ".5", con espacios alrededor); `defecto` si no es un número.
- `csv.parse_bytes(b: Vec<i32>, separador: str) -> Result<Table>` — Lee los bytes UTF-8 de un CSV. `separador` es un solo carácter ("," ";" "\t" "|").
- `csv.to_bytes(s: str) -> Vec<i32>` — Los bytes UTF-8 de un str.
- `csv.parse(s: str, separador: str) -> Result<Table>`
- `csv.file_bytes(ruta: str) -> Result<Vec<i32>>`
- `csv.read_file(ruta: str, separador: str) -> Result<Table>`
- `csv.write_with(t: Table, separador: str, terminador: str) -> str` — La tabla como texto, con `terminador` al final de cada fila.
- `csv.write(t: Table, separador: str) -> str` — Como csv.writer: filas terminadas en \r\n.
- `csv.save(t: Table, ruta: str, separador: str) -> Result<i32>`

## `dashboard`

piezas de tablero de control (dashboard) sobre lib/gui (use "dashboard"). Tarjetas de indicador (con variación y color), medidor de media luna, barra de nivel con avisos, semáforo, mini gráfico de líneas, botones grandes e interruptor. Se usan igual que las piezas de gui: una por cuadro, sin coordenadas, y en una gui.row quedan lado a lado (dashboard.cell_width dice cuánto mide cada una si se quieren n por fila).

- `dashboard.blue() -> i32` — colores sueltos para las tarjetas (gui.color(r, g, b)); -1 = el acento del tema
- `dashboard.green() -> i32`
- `dashboard.amber() -> i32`
- `dashboard.red() -> i32`
- `dashboard.violet() -> i32`
- `dashboard.gray() -> i32`
- `dashboard.fraction(v: f64, lo: f64, hi: f64) -> f64` — Dónde cae v entre lo y hi, de 0.0 a 1.0.
- `dashboard.status(v: f64, aviso: f64, critico: f64) -> i32` — -1 sin avisos, 0 bien, 1 aviso (ámbar), 2 crítico (rojo).
- `dashboard.status_color(ui: gui.Ui, e: i32) -> i32` — El color de un estado: -1 el acento, 0 bien, 1 aviso, 2 mal, 3 apagado.
- `dashboard.compact(v: f64) -> str` — Un número corto para una tarjeta: 950 -> "950", 1234 -> "1.2k", 3400000 -> "3.4M", 2.0 -> "2", 3.14159 -> "3.1" (k, M y G desde mil, un millón y mil millones).
- `dashboard.cell_width(ui: gui.Ui, columnas: i32) -> i32` — El ancho de cada pieza si caben `columnas` en una fila (con el espacio entre ellas). Se pide UNA vez, antes de la primera pieza de la fila: después de cada pieza queda menos lugar libre.
- `dashboard.arc_x(cx: i32, r: f64, f: f64) -> i32` — El punto (x, y) del arco del medidor a la fracción f (0 = la izquierda, 1 = la derecha), a distancia r del centro (cx, cy); la media luna es la de arriba.
- `dashboard.arc_y(cy: i32, r: f64, f: f64) -> i32`
- `dashboard.mix(a: i32, b: i32, t: i32) -> i32` — a mezclado con b: t centésimos de b
- `dashboard.text_on(c: i32) -> i32` — El texto que se lee sobre un fondo c.
- `dashboard.card(ui: gui.Ui, ancho: i32, titulo: str, valor: str, unidad: str, nota: str, color: i32)` — gui-dashboard.card(ui, ancho, titulo, valor, unidad, nota, color): un indicador. `valor` y `unidad` van como texto (dashboard.compact(x) ayuda); `nota` (puede ser "") va abajo, en gris; `color` pone una franja a la izquierda (-1: sin franja). ancho 0: todo lo que queda.
- `dashboard.card_delta(ui: gui.Ui, ancho: i32, titulo: str, valor: str, unidad: str, delta: f64, decimales: i32, sube_es_bueno: bool, nota: str)` — dashboard.card_delta: como tarjeta, y abajo cuánto cambió (`delta`, con `decimales` cifras) con una flecha: verde si el cambio es bueno (sube_es_bueno decide cuál lo es), rojo si es malo, gris si no cambió; `nota` sigue al cambio ("vs ayer").
- `dashboard.gauge(ui: gui.Ui, ancho: i32, titulo: str, valor: f64, lo: f64, hi: f64, aviso: f64, critico: f64, unidad: str)` — dashboard.gauge(ui, ancho, titulo, valor, lo, hi, aviso, critico, unidad): una media luna que se llena de lo a hi, del color del estado, con el valor en el medio y marcas en los avisos.
- `dashboard.level(ui: gui.Ui, ancho: i32, titulo: str, valor: f64, lo: f64, hi: f64, aviso: f64, critico: f64, unidad: str)` — dashboard.level(ui, ancho, titulo, valor, lo, hi, aviso, critico, unidad): una barra horizontal que se llena y cambia de color en los avisos (que se marcan con una raya).
- `dashboard.traffic_light(ui: gui.Ui, texto: str, e: i32)` — dashboard.traffic_light(ui, texto, e): un círculo de color y el texto. e: 0 bien, 1 aviso, 2 mal, 3 apagado (gris); -1 el acento.
- `dashboard.sparkline(ui: gui.Ui, ancho: i32, alto: i32, s: gui.Series, color: i32)` — dashboard.sparkline(ui, ancho, alto, serie, color): los valores de una gui.Series como una línea sin ejes, en un panel; el último punto va marcado (-1: el color de acento).
- `dashboard.big_button(ui: gui.Ui, ancho: i32, alto: i32, titulo: str, detalle: str, color: i32) -> bool` — dashboard.big_button(ui, ancho, alto, titulo, detalle, color) -> bool: un botón-tarjeta de color (-1: el acento) con un título y una línea de detalle (puede ser ""); true en el cuadro del clic.
- `dashboard.toggle(ui: gui.Ui, texto: str, encendido: bool) -> bool` — dashboard.toggle(ui, texto, encendido) -> bool: un interruptor con su texto; devuelve cómo queda (cambia con un clic en el interruptor o en el texto).
- `dashboard.header(ui: gui.Ui, titulo: str, subtitulo: str)` — dashboard.header(ui, titulo, subtitulo): el título de la página, una línea gris debajo y un separador.

## `date`

fechas, horas, zonas y formato (use "date").

Tipos: `date.Date`, `date.Zone`.

- `date.new(anio: i32, mes: i32, dia: i32, hora: i32, minuto: i32, segundo: i32) -> Date`
- `date.is_leap_year(anio: i32) -> bool`
- `date.days_in_month(anio: i32, mes: i32) -> i32`
- `date.days_from_civil(anio: i32, mes: i32, dia: i32) -> i64` — Días desde el 1970-01-01 del año, mes y día dados (days_from_civil).
- `date.civil_from_days(z0: i64) -> Date` — La fecha (a las 00:00) de un número de días desde 1970 (civil_from_days).
- `date.weekday(f: Date) -> i32` — 0 domingo, 1 lunes ... 6 sábado.
- `date.day_of_year(f: Date) -> i32` — 1 para el 1 de enero.
- `date.from_seconds(s: i64) -> Date` — La fecha en UTC de un instante.
- `date.to_seconds(f: Date) -> i64` — El instante de una fecha leída en UTC.
- `date.add_seconds(f: Date, n: i64) -> Date` — La misma fecha corrida n segundos, días, horas o minutos (en el reloj, sin zona: una fecha local más un día es la misma hora del día siguiente).
- `date.add_days(f: Date, n: i32) -> Date`
- `date.add_months(f: Date, n: i32) -> Date` — n meses después (o antes, si es negativo); si el día no existe en ese mes (31 de enero más un mes), queda el último del mes.
- `date.diff_seconds(a: Date, b: Date) -> i64` — b - a en segundos y en días enteros (hacia abajo).
- `date.diff_days(a: Date, b: Date) -> i64`
- `date.utc() -> Zone`
- `date.fixed(minutos: i32) -> Zone` — Un desfase fijo en minutos (-180 es UTC−3).
- `date.chile() -> Zone`
- `date.magallanes() -> Zone`
- `date.easter_island() -> Zone`
- `date.chile_dst(s: i64) -> bool` — Si en el instante s es verano en Chile.
- `date.offset(z: Zone, s: i64) -> i32` — Los minutos que la zona le suma a UTC en el instante s.
- `date.local(s: i64, z: Zone) -> Date` — La fecha que muestra un reloj en la zona z en el instante s.
- `date.instant(f: Date, z: Zone) -> i64` — El instante de una fecha local de la zona z. Si esa hora pasa dos veces (cuando termina el verano) es la primera; si no existe (cuando empieza) se usa el desfase de antes del cambio: como zoneinfo de Python con fold=0.
- `date.iso(s: i64) -> str` — "2026-10-26T19:30:00Z": el instante en UTC, en ISO 8601.
- `date.iso_local(s: i64, z: Zone) -> str` — "2026-10-26T16:30:00-03:00": el instante en la zona z, con su desfase.
- `date.parse_iso(t0: str) -> Result<i64>` — El instante de un texto ISO 8601: "2026-10-26", "2026-10-26T16:30", "2026-10-26 16:30:05", con fracción de segundo (se descarta), y con "Z", "+HH:MM", "-HH:MM" o "-HHMM" al final; sin zona, se toma como UTC.
- `date.day_name(d: i32) -> str`
- `date.month_name(m: i32) -> str`
- `date.format(f: Date, plantilla: str) -> str` — La fecha con una plantilla, como strftime: %Y año, %m mes, %d día, %H hora, %M minuto, %S segundo (con dos cifras), %j día del año (tres), %A el día de la semana y %B el mes en español ("lunes", "octubre"), %a y %b sus tres primeras letras ("lun", "oct"), %% un %. Lo demás va tal cual.

## `editor`

lib/editor.scar -- un editor de texto de varias líneas para lib/gui, pensado para código.

Tipos: `editor.Editor`.

- `editor.new(t: str) -> Editor` — editor.new(texto) -> Editor
- `editor.focus(e: Editor)` — editor.focus(e): el próximo cuadro, las teclas van a este editor.
- `editor.mark_line(e: Editor, n: i32)` — editor.mark_line(e, n): pinta la línea n (desde 1) como línea con un error; 0 la quita.
- `editor.clear_errors(e: Editor)` — editor.clear_errors(e) y editor.add_error(e, n): las líneas con un error (n desde 1) llevan un punto rojo en el margen y una línea ondulada debajo. Para marcar lo que dice el compilador.
- `editor.add_error(e: Editor, n: i32)`
- `editor.auto_pairs(e: Editor, si: bool)` — editor.auto_pairs(e, si): cerrar solo paréntesis, corchetes, llaves y comillas (ver buffer.auto_pairs).
- `editor.toggle_comment(e: Editor)` — editor.toggle_comment(e) y editor.duplicate(e): lo mismo que Ctrl+/ y Ctrl+D (buffer.toggle_comment, buffer.duplicate).
- `editor.duplicate(e: Editor)`
- `editor.goto_line(e: Editor, n: i32)` — editor.goto_line(e, n): lleva el cursor a la línea n (desde 1) y la muestra en el medio.
- `editor.show_cursor(e: Editor)` — editor.show_cursor(e): la próxima vez que se dibuje, la vista incluye el cursor.
- `editor.read_only(e: Editor, si: bool)` — editor.read_only(e, si): con true, el editor solo deja mirar, seleccionar y copiar.
- `editor.line_numbers(e: Editor, si: bool)` — editor.line_numbers(e, si): mostrar (o no) los números de línea.
- `editor.highlight(e: Editor, si: bool)` — editor.highlight(e, si): pintar (o no) el texto con los colores de SCAR.
- `editor.modifiers() -> i32` — editor.modifiers() -> i32: las teclas modificadoras apretadas ahora, sumadas: 1 Mayús, 2 Ctrl, 4 Alt (para atajos como Ctrl+S).
- `editor.select_all(e: Editor)` — editor.select_all(e), editor.copy(e), editor.cut(e), editor.paste(e), editor.undo(e), editor.redo(e): lo mismo que hacen Ctrl+A, C, X, V, Z e Y adentro del editor, para llamarlas desde un menú o un botón. Cortar, pegar, deshacer y rehacer no hacen nada si el editor es de solo lectura.
- `editor.copy(e: Editor)`
- `editor.cut(e: Editor)`
- `editor.paste(e: Editor)`
- `editor.undo(e: Editor)`
- `editor.redo(e: Editor)`
- `editor.font_size(e: Editor, tam: i32)` — editor.font_size(e, tam): el tamaño de la letra (13, 16 o 20).
- `editor.draw(ui: gui.Ui, e: Editor, ancho: i32, alto: i32) -> bool` — editor.draw(ui, e, ancho, alto) -> bool: dibuja el editor y atiende el teclado y el ratón. ancho 0: todo el que queda. Devuelve true si el texto cambió en este cuadro.

## `encoding`

codificar y firmar datos (use "encoding").

Tipos: `encoding.Bytes`, `encoding.State`.

- `encoding.bytes(v: Vec<i32>) -> Bytes`
- `encoding.empty() -> Bytes`
- `encoding.size(d: Bytes) -> i32`
- `encoding.byte(d: Bytes, i: i32) -> i32`
- `encoding.push(d: Bytes, b: i32)`
- `encoding.copy(d: Bytes) -> Bytes`
- `encoding.concat(a: Bytes, b: Bytes) -> Bytes` — `a` seguido de `b`, como un Bytes nuevo.
- `encoding.equal(a: Bytes, b: Bytes) -> bool`
- `encoding.encode(s: str) -> Bytes` — Los bytes UTF-8 de un texto.
- `encoding.decode(d: Bytes) -> Result<str>` — El texto que escriben esos bytes en UTF-8. Err si no es UTF-8 válido (con la misma regla estricta de Python: sin sustitutos ni formas largas de más).
- `encoding.read_file(ruta: str) -> Result<Bytes>` — Los bytes de un archivo.
- `encoding.random(n: i32) -> Result<Bytes>` — `n` bytes al azar del sistema operativo (/dev/urandom).
- `encoding.hex(d: Bytes) -> str` — Los bytes como texto hexadecimal en minúsculas, dos cifras por byte.
- `encoding.from_hex(s: str) -> Result<Bytes>` — Lo contrario: acepta mayúsculas y minúsculas, y falla con un largo impar o un carácter que no es una cifra.
- `encoding.base64(d: Bytes) -> str` — Base64 (RFC 4648) con el alfabeto de + y / y el relleno con =.
- `encoding.base64_url(d: Bytes, relleno: bool) -> str` — Base64 seguro para URL y nombres de archivo: usa - y _ en vez de + y /. Con `relleno` falso se omiten los = del final.
- `encoding.from_base64(s: str) -> Result<Bytes>` — Decodifica base64 normal. Falla con caracteres de otro alfabeto, espacios, relleno mal puesto o bits sobrantes (es estricto, como b64decode con validate=True).
- `encoding.from_base64_url(s: str) -> Result<Bytes>` — Decodifica el base64 de URL; el relleno con = es opcional.
- `encoding.sha256(d: Bytes) -> Bytes` — El SHA-256 de los bytes: 32 bytes.
- `encoding.sha1(d: Bytes) -> Bytes` — El SHA-1 de los bytes: 20 bytes. Ya no es seguro contra ataques: solo para comprobar archivos o firmas que lo piden.
- `encoding.md5(d: Bytes) -> Bytes` — El MD5 de los bytes: 16 bytes. Roto desde hace años: solo para comprobar archivos que lo publican, nunca para firmar.
- `encoding.sha256_hex(d: Bytes) -> str`
- `encoding.sha1_hex(d: Bytes) -> str`
- `encoding.md5_hex(d: Bytes) -> str`
- `encoding.digest(algoritmo: str, d: Bytes) -> Result<Bytes>` — El resumen con el algoritmo por nombre: "sha256", "sha1" o "md5".
- `encoding.hmac(algoritmo: str, clave: Bytes, mensaje: Bytes) -> Result<Bytes>` — HMAC (RFC 2104) con "sha256", "sha1" o "md5": la firma de `mensaje` con `clave`.
- `encoding.hmac_sha256(clave: Bytes, mensaje: Bytes) -> Bytes`
- `encoding.hmac_hex(algoritmo: str, clave: Bytes, mensaje: Bytes) -> Result<str>` — La firma en hexadecimal (la forma en que la piden la mayoría de las APIs).
- `encoding.crc32(d: Bytes) -> i64` — CRC-32 (zlib, PNG, gzip), como número sin signo de 32 bits (zlib.crc32 de Python).
- `encoding.adler32(d: Bytes) -> i64` — Adler-32 (zlib), como número sin signo de 32 bits.
- `encoding.uuid4_from(d: Bytes) -> Result<str>` — Un UUID versión 4 hecho con esos 16 bytes (se les pone la versión y la variante de la RFC 4122): "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx". Err si no son 16 bytes.
- `encoding.uuid4() -> Result<str>` — Un UUID versión 4 al azar (con los bytes del sistema operativo).
- `encoding.url_encode(s: str, espacio_mas: bool) -> str` — Codifica un texto para ir dentro de una URL (RFC 3986): se quedan sin tocar las letras, cifras, - . _ ~ y todo lo demás pasa a %XX con los bytes UTF-8, en mayúsculas. Con `espacio_mas`, el espacio se escribe + (el formato de formularios).
- `encoding.url_decode(s: str, espacio_mas: bool) -> Result<str>` — Lo contrario. Err con un % sin dos cifras hexadecimales o si el resultado no es UTF-8. Con `espacio_mas`, un + vale espacio.

## `engine3d`

dibujar en 3D sobre un lienzo (use "engine3d").

Tipos: `engine3d.Mesh`, `engine3d.Camera`, `engine3d.Light`, `engine3d.Target`, `engine3d.Polygon`.

- `engine3d.mesh() -> Mesh`
- `engine3d.vertex(m: Mesh, x: f64, y: f64, z: f64, nx: f64, ny: f64, nz: f64) -> i32` — Agrega un vértice con su normal; devuelve su índice.
- `engine3d.triangle(m: Mesh, a: i32, b: i32, c: i32)` — Agrega el triángulo a, b, c (en sentido contrario a las agujas del reloj, mirado desde afuera).
- `engine3d.vertices(m: Mesh) -> i32`
- `engine3d.triangles(m: Mesh) -> i32`
- `engine3d.cube(lado: f64) -> Mesh` — Un cubo de lado `lado` centrado en el origen: 24 vértices (4 por cara, con la normal de la cara) y 12 triángulos.
- `engine3d.sphere(radio: f64, segmentos: i32, anillos: i32) -> Mesh` — Una esfera de radio `radio` centrada en el origen, con `segmentos` cortes alrededor y `anillos` de polo a polo; la normal de cada vértice apunta hacia afuera.
- `engine3d.compute_normals(m: Mesh)` — Recalcula la normal de cada vértice como el promedio de las normales de las caras que lo usan (pesadas por su área).
- `engine3d.from_obj(fuente: str) -> Result<Mesh>` — Una malla de un archivo .obj (el texto): vértices (v), normales (vn) y caras (f) de tres o más vértices, con índices como 3, 3/1, 3//2 o 3/1/2 (las texturas se ignoran). Si alguna cara no trae normales, se calculan (calcular_normales). Lo demás (o, g, s, usemtl...) se ignora.
- `engine3d.camera(ojo: math.Vec3, centro: math.Vec3, arriba: math.Vec3, fovy: f64, cerca: f64, lejos: f64) -> Camera` — Una cámara en `ojo` que mira a `centro` (como gluLookAt), con un campo de visión vertical `fovy` (radianes) y los planos de recorte `cerca` y `lejos`.
- `engine3d.light(dir: math.Vec3, ambiente: f64, difusa: f64) -> Light` — Una luz direccional: `dir` es hacia donde va la luz (no hace falta que sea unitaria).
- `engine3d.flat() -> i32` — Cómo se pinta: plano (una luz por cara), gouraud (luz por vértice, interpolada) o alambre (solo los bordes, con el color tal cual).
- `engine3d.gouraud() -> i32`
- `engine3d.wireframe() -> i32`
- `engine3d.new(ancho: i32, alto: i32, fondo: i32) -> Target`
- `engine3d.clear(d: Target, fondo: i32)` — Todo de un color, y el z-buffer vacío.
- `engine3d.draw(d: Target, m: Mesh, modelo: math.Mat4, cam: Camera, l: Light, c: i32, modo: i32)` — Dibuja la malla `m`, transformada por la matriz de modelo `modelo`, vista por la cámara `cam` y con la luz `l`, del color `c`, en el modo dado (flat(), gouraud() o wireframe()).

## `game`

lo que hace falta para un juego 2D (use "game").

Tipos: `game.Clock`, `game.Input`, `game.Sheet`, `game.Anim`, `game.TileMap`, `game.Body`, `game.Camera`.

- `game.clock(hz: i32) -> Clock` — Un reloj de `hz` pasos por segundo (como mucho 5 pasos seguidos por cuadro).
- `game.fixed_clock(hz: i32) -> Clock` — Un reloj determinista: pasos_ahora da siempre 1 paso por cuadro, sin mirar la hora (para probar con un guion, o para un juego que no quiere depender de la máquina).
- `game.clock_max_steps(r: Clock, pasos: i32)` — Cuántos pasos seguidos se permiten como máximo en un cuadro.
- `game.advance(r: Clock, dt_ms: i32) -> i32` — Pasa dt_ms milisegundos (los negativos cuentan 0, y más de un segundo, un segundo): devuelve cuántos pasos hay que dar ahora.
- `game.alpha(r: Clock) -> f64` — Lo que falta del paso siguiente, de 0.0 a 1.0 (para dibujar entre dos pasos).
- `game.now_ms() -> i32` — Milisegundos del reloj de la ventana (da la vuelta cada ~24 días).
- `game.steps(r: Clock, ahora_ms: i32) -> i32` — Como avanzar, con la hora de `ahora_ms` (una lectura de now_ms()). La primera vez da 0 pasos. La resta aguanta la vuelta del reloj.
- `game.steps_now(r: Clock) -> i32` — pasos con la hora de la ventana.
- `game.input(codigos: Vec<i32>) -> Input` — Mira estas teclas (scancodes de SDL: der 79, izq 80, abajo 81, arriba 82, espacio 44, Enter 40, Esc 41, A 4 ... Z 29).
- `game.next_step(e: Input)` — Pasa al paso siguiente: lo de ahora queda como "antes". Hay que llamarla una vez por paso de lógica, antes de fijar o leer.
- `game.set_key(e: Input, codigo: i32, abajo: bool)` — Dice a mano si la tecla está apretada en este paso (sin pasar a otro paso). Las que no se miran se ignoran.
- `game.poll(e: Input)` — next_step(e) y después lee de la ventana el estado de cada tecla.
- `game.held(e: Input, codigo: i32) -> bool` — Está apretada en este paso.
- `game.pressed(e: Input, codigo: i32) -> bool` — No estaba apretada en el paso anterior y ahora sí.
- `game.released(e: Input, codigo: i32) -> bool` — Estaba apretada en el paso anterior y ahora no.
- `game.axis(e: Input, menos: i32, mas: i32) -> i32` — -1 si está apretada la tecla `menos`, +1 si la de `mas`, 0 si las dos o ninguna (para el eje horizontal: axis(e, 80, 79)).
- `game.sheet(img: canvas.Canvas, cw: i32, ch: i32) -> Sheet` — La imagen cortada en cuadros de cw x ch (lo que sobra en el borde se ignora).
- `game.sheet_png(ruta: str, cw: i32, ch: i32) -> Result<Sheet>` — Lee un PNG y lo corta en cuadros de cw x ch.
- `game.frame_count(h: Sheet) -> i32` — Cuántos cuadros tiene.
- `game.draw(destino: canvas.Canvas, h: Sheet, i: i32, x: i32, y: i32)` — Pinta el cuadro i (0 es el de arriba a la izquierda) con su esquina en (x, y). Lo transparente no tapa. Un número que no existe no dibuja nada.
- `game.draw_mirrored(destino: canvas.Canvas, h: Sheet, i: i32, x: i32, y: i32)` — Lo mismo, dado vuelta de izquierda a derecha (para mirar para el otro lado).
- `game.once() -> i32`
- `game.looped() -> i32`
- `game.ping_pong() -> i32`
- `game.anim(primero: i32, cantidad: i32, ms: i32, modo: i32) -> Anim` — Los `cantidad` cuadros que empiezan en `primero`, cada uno `ms` milisegundos, con el modo once() (se queda en el último), looped() o ping_pong().
- `game.frame(a: Anim, t: i32) -> i32` — El número de cuadro de la hoja que toca a los t milisegundos de empezar (antes de empezar, el primero).
- `game.finished(a: Anim, t: i32) -> bool` — Una animación de once() ya llegó al final (las otras nunca terminan).
- `game.duration(a: Anim) -> i32` — Lo que dura una pasada entera, en milisegundos.
- `game.tilemap(cols: i32, filas: i32, tam: i32) -> TileMap` — Un mapa vacío de cols x filas baldosas cuadradas de `tam` píxeles.
- `game.tilemap_text(tam: i32, s: str) -> TileMap` — Un mapa escrito en texto, una línea por fila: '.' o ' ' es aire, '#' es la baldosa 1, '1'..'9' son esas baldosas, 'a'..'i' son adornos -1..-9 (cualquier otra cosa es aire). Las filas cortas se completan con aire.
- `game.cell(m: TileMap, c: i32, f: i32) -> i32` — Qué hay en la baldosa (c, f); afuera del mapa, `fuera`.
- `game.set_cell(m: TileMap, c: i32, f: i32, v: i32)` — Pone v en la baldosa (c, f) (afuera del mapa no hace nada).
- `game.set_outside(m: TileMap, v: i32)` — Qué vale afuera del mapa: 1 (pared, el valor de siempre) o 0 (aire: se puede caer).
- `game.solid(m: TileMap, c: i32, f: i32) -> bool` — Se choca con la baldosa (c, f).
- `game.world_width(m: TileMap) -> i32`
- `game.world_height(m: TileMap) -> i32`
- `game.draw_map(destino: canvas.Canvas, m: TileMap, h: Sheet, cam: Camera)` — Dibuja las baldosas que se ven por la cámara, en el lienzo (la esquina del mundo que mira la cámara cae en (0, 0)). Solo las visibles: un mapa grande no cuesta más.
- `game.boxes_overlap(ax: i32, ay: i32, aw: i32, ah: i32, bx: i32, by: i32, bw: i32, bh: i32) -> bool` — Las cajas (ax, ay, aw, ah) y (bx, by, bw, bh) se pisan (si solo se tocan en el borde, no).
- `game.overlaps_solid(m: TileMap, x: i32, y: i32, w: i32, h: i32) -> bool` — La caja (x, y, w, h) pisa alguna baldosa sólida.
- `game.body(x: i32, y: i32, w: i32, h: i32) -> Body` — Una caja de w x h con la esquina de arriba a la izquierda en (x, y) píxeles, quieta. La y crece hacia abajo.
- `game.move_body(m: TileMap, c: Body, dx: f64, dy: f64)` — Mueve el cuerpo (dx, dy) píxeles (con decimales: lo que no llega a un píxel entero se guarda en rx / ry para el paso siguiente; se redondea al más cercano, y los medios hacia arriba). Primero a lo ancho y después a lo alto. Si choca, el cuerpo queda pegado a la baldosa, y se pone en 0 el resto y la velocidad de ese eje. Después de mover: c.on_floor (chocó yendo hacia abajo), c.hit_ceiling (hacia arriba) y c.hit_wall (-1 chocó a la izquierda, 1 a la derecha, 0 no chocó a lo ancho). Un cuerpo que ya empieza metido en una baldosa sólida no se saca solo.
- `game.on_ground(m: TileMap, c: Body) -> bool` — Hay suelo justo debajo del cuerpo (para saltar sin esperar al choque).
- `game.camera(ancho: i32, alto: i32, mundo_w: i32, mundo_h: i32) -> Camera` — Una vista de ancho x alto píxeles sobre un mundo de mundo_w x mundo_h.
- `game.look_at(c: Camera, x: i32, y: i32)` — Pone la esquina de la cámara de golpe, sin salirse del mundo.
- `game.center_on(c: Camera, px: i32, py: i32)` — Centra la cámara en el punto (px, py) del mundo.
- `game.follow(c: Camera, px: i32, py: i32, num: i32, den: i32)` — Va hacia el punto (px, py) una parte num/den de lo que falta en cada paso (siempre al menos un píxel, y sin pasarse): una cámara que sigue con suavidad.
- `game.screen_x(c: Camera, x: i32) -> i32` — De coordenadas del mundo a coordenadas de la vista, y al revés.
- `game.screen_y(c: Camera, y: i32) -> i32`
- `game.world_x(c: Camera, x: i32) -> i32`
- `game.world_y(c: Camera, y: i32) -> i32`
- `game.visible(c: Camera, x: i32, y: i32, w: i32, h: i32) -> bool` — La caja (x, y, w, h) del mundo se ve (aunque sea un pedazo).

## `graph`

grafos con pesos y búsqueda de caminos (use "graph").

Tipos: `graph.Graph`, `graph.DisjointSets`, `graph.Heap`, `graph.Paths`, `graph.Grid`.

- `graph.graph(n: i32, dirigido: bool) -> Graph`
- `graph.add_node(g: Graph) -> i32` — Agrega un nodo y devuelve su número.
- `graph.nodes(g: Graph) -> i32`
- `graph.edges(g: Graph) -> i32`
- `graph.edge(g: Graph, a: i32, b: i32, peso: f64) -> i32` — edge(g, a, b, peso): une a con b (y b con a si el grafo no es dirigido). Devuelve el número de la arista. Si a o b no son nodos del grafo es un panic.
- `graph.edge_from(g: Graph, e: i32) -> i32`
- `graph.edge_to(g: Graph, e: i32) -> i32`
- `graph.edge_weight(g: Graph, e: i32) -> f64`
- `graph.neighbors(g: Graph, v: i32) -> Vec<i32>` — Los vecinos de v (a donde se puede ir desde v), en el orden en que se agregaron.
- `graph.bfs(g: Graph, origen: i32) -> Vec<i32>` — bfs(g, origen) -> Vec<i32>: cuántas aristas hay que cruzar como mínimo para llegar a cada nodo (-1 si no se llega).
- `graph.bfs_order(g: Graph, origen: i32) -> Vec<i32>` — bfs_order(g, origen) -> Vec<i32>: los nodos alcanzables, en el orden en que los visita una búsqueda en anchura.
- `graph.dfs_order(g: Graph, origen: i32) -> Vec<i32>` — dfs_order(g, origen) -> Vec<i32>: los nodos alcanzables en el orden en que los visita una búsqueda en profundidad (el mismo de la versión recursiva, pero sin recursión: no se queda sin pila con grafos grandes).
- `graph.components(g: Graph) -> Vec<i32>` — components(g) -> Vec<i32>: para cada nodo, el número de su grupo conectado. Los grupos se numeran desde 0 en el orden de su nodo más chico. En un grafo dirigido no se mira la dirección.
- `graph.component_count(g: Graph) -> i32` — cuántos grupos conectados hay
- `graph.topo_sort(g: Graph) -> Result<Vec<i32>>` — topo_sort(g) -> Result<Vec<i32>>: los nodos de modo que cada arista vaya de uno anterior a uno posterior (entre los que están listos sale primero el que se liberó antes, y al principio el de número menor). Error si el grafo tiene un ciclo (o si no es dirigido y tiene alguna arista).
- `graph.dijkstra(g: Graph, origen: i32) -> Paths` — dijkstra(g, origen) -> Paths. Los pesos negativos no están permitidos (es un panic).
- `graph.reaches(c: Paths, v: i32) -> bool` — reaches(c, v) -> bool: se puede llegar a v desde el origen.
- `graph.distance(c: Paths, v: i32) -> f64` — distance(c, v) -> f64: el largo del camino más corto hasta v (-1.0 si no se llega).
- `graph.path(c: Paths, v: i32) -> Vec<i32>` — path(c, v) -> Vec<i32>: los nodos del camino más corto desde el origen hasta v, los dos incluidos (vacío si no se llega).
- `graph.min_spanning_tree(g: Graph) -> Vec<i32>` — min_spanning_tree(g) -> Vec<i32>: los números de las aristas del árbol (o bosque) de expansión mínima, en el orden en que se eligieron (de menor a mayor peso). Mira las aristas sin dirección.
- `graph.total_weight(g: Graph, lista: Vec<i32>) -> f64` — total_weight(g, lista) -> f64: la suma de los pesos de esas aristas.
- `graph.grid(ancho: i32, alto: i32) -> Grid` — grid(ancho, alto) -> Grid: todas las casillas libres. La casilla (x, y) es el número y * ancho + x.
- `graph.wall(gr: Grid, x: i32, y: i32)` — wall(gr, x, y) / remove_wall(gr, x, y): fuera de la grilla no hace nada.
- `graph.remove_wall(gr: Grid, x: i32, y: i32)`
- `graph.is_free(gr: Grid, x: i32, y: i32) -> bool` — is_free(gr, x, y) -> bool: adentro y sin pared.
- `graph.cell_x(gr: Grid, c: i32) -> i32`
- `graph.cell_y(gr: Grid, c: i32) -> i32`
- `graph.a_star(gr: Grid, x0: i32, y0: i32, x1: i32, y1: i32, diagonal: bool) -> Vec<i32>` — a_star(gr, x0, y0, x1, y1, diagonal) -> Vec<i32>: las casillas del camino más corto de (x0, y0) a (x1, y1), las dos incluidas (vacío si alguna está ocupada o no hay camino). Sin diagonal se mueve en 4 direcciones; con diagonal en 8, sin pasar en diagonal entre dos casillas si una de las dos de al lado es pared.
- `graph.cost(gr: Grid, ruta: Vec<i32>) -> f64` — cost(gr, ruta) -> f64: lo que cuesta recorrer esa lista de casillas (1 por paso recto, raíz de 2 en diagonal).

## `gui`

lib/gui.scar -- la librería gráfica de SCAR.

Tipos: `gui.Ui`, `gui.Series`, `gui.List`, `gui.Wave`, `gui.Zoom`, `gui.Table`, `gui.Area`, `gui.Menu`.

- `gui.color(r: i32, g: i32, b: i32) -> i32` — gui.color(r, g, b) -> i32: un color para gui.label_color, gui.fill...
- `gui.lighten(c: i32, t: i32) -> i32` — gui.lighten(c, t) -> i32: c mezclado con blanco (t de 1 a 100) o con negro (t de -1 a -100).
- `gui.window(titulo: str, ancho: i32, alto: i32) -> Ui` — gui.window(titulo, ancho, alto): abre la ventana. Si no se puede (no hay pantalla ni SDL2), es un panic con el motivo.
- `gui.light_theme(ui: Ui)` — gui.light_theme(ui) / gui.dark_theme(ui): el tema de colores.
- `gui.dark_theme(ui: Ui)`
- `gui.accent(ui: Ui, r: i32, g: i32, b: i32)` — gui.accent(ui, r, g, b): el color de los botones y lo marcado.
- `gui.is_open(ui: Ui) -> bool` — gui.is_open(ui): muestra el cuadro anterior, lee lo que pasó (clics, teclas) y empieza uno nuevo. false cuando la persona cierra la ventana: ahí la ventana ya quedó cerrada.
- `gui.padding(ui: Ui, px: i32)` — gui.close(ui): cierra la ventana antes de que la cierre la persona. gui.padding(ui, px): el margen alrededor de la ventana (16 de entrada; 0 para que las piezas lleguen al borde, como en un IDE). Vale desde el próximo cuadro.
- `gui.confirm_close(ui: Ui, si: bool)` — gui.confirm_close(ui, si): con true, la X de la ventana no la cierra: gui.close_requested(ui) pasa a dar true y el programa decide (por ejemplo preguntar si guardar) y cierra con gui.close. Un cierre forzado (SCAR_SDL_MAX_FRAMES en las pruebas) cierra igual.
- `gui.close_requested(ui: Ui) -> bool` — gui.close_requested(ui) -> bool: la persona apretó la X (con preguntar_al_cerrar). Queda en true hasta gui.cancel_close(ui) o gui.close(ui).
- `gui.cancel_close(ui: Ui)`
- `gui.close(ui: Ui)`
- `gui.row(ui: Ui)` — gui.row(ui) ... gui.end_row(ui): lo de adentro va lado a lado.
- `gui.end_row(ui: Ui)`
- `gui.free_width(ui: Ui) -> i32` — gui.free_width(ui) -> i32: cuánto ancho queda para la próxima pieza.
- `gui.column(ui: Ui, ancho: i32)` — gui.column(ui, ancho): lo que sigue va en una columna de ese ancho (0 o menos: todo lo que queda a la derecha). Otra gui.column empieza la siguiente, a la derecha de esta y a la misma altura; gui.end_columns(ui) vuelve a usar todo el ancho, debajo de la columna más larga.
- `gui.end_columns(ui: Ui)`
- `gui.space(ui: Ui, px: i32)` — gui.space(ui, px): un hueco vertical (o horizontal, en una fila).
- `gui.separator(ui: Ui)` — gui.separator(ui): una línea de lado a lado.
- `gui.label(ui: Ui, s: str)`
- `gui.label_dim(ui: Ui, s: str)`
- `gui.heading(ui: Ui, s: str)`
- `gui.subheading(ui: Ui, s: str)` — gui.subheading(ui, s): un texto más grande que el normal, más chico que el título.
- `gui.label_color(ui: Ui, s: str, c: i32)` — gui.label_color(ui, s, color): un texto de otro color (gui.color(r, g, b), o uno del tema: ui.c_ok, ui.c_warn, ui.c_bad, ui.c_accent...).
- `gui.badge(ui: Ui, s: str, c: i32)` — gui.badge(ui, s, color): el texto sobre un rectángulo de ese color (un estado: "EN CALMA", "DISPARADO").
- `gui.paragraph(ui: Ui, s: str)` — gui.paragraph(ui, s): un texto largo, partido en líneas para que quepa en el ancho que queda (entre palabras; "\n" corta la línea).
- `gui.button(ui: Ui, s: str) -> bool` — gui.button(ui, s) -> bool: true en el cuadro en que se le hizo clic.
- `gui.checkbox(ui: Ui, s: str, marcada: bool) -> bool` — gui.checkbox(ui, s, marcada) -> bool: la casilla con su texto; devuelve si queda marcada (cambia con un clic en la casilla o en el texto).
- `gui.text_field(ui: Ui, etiqueta: str, valor: str) -> str` — gui.text_field(ui, etiqueta, valor) -> str: un campo de texto de una línea. Un clic adentro lo activa; lo que se escribe se agrega, Borrar quita la última letra, Enter o Esc lo sueltan (también un clic afuera). Ctrl+V pega el portapapeles del sistema (en una línea), Ctrl+C copia el campo y Ctrl+X lo corta (lo mismo en gui.text_field_wide). Devuelve el texto.
- `gui.text_field_wide(ui: Ui, etiqueta: str, valor: str, ancho: i32) -> str` — gui.text_field_wide(ui, etiqueta, valor, ancho) -> str: un campo de texto del ancho pedido (0: todo el que queda; la etiqueta puede ser ""). Como gui.text_field, pero si el texto no cabe se ve el final, y la tecla Enter no le saca el foco (se la deja al programa: `ui.focus == ui.id` justo después de llamarlo dice que tiene el foco, y gui.key_raw(ui, 40) que se apretó Enter).
- `gui.slider(ui: Ui, etiqueta: str, valor: f64, min_v: f64, max_v: f64) -> f64` — gui.slider(ui, etiqueta, valor, min, max) -> f64: arrastrando la perilla (o con un clic en la barra) el valor va de min a max.
- `gui.radio(ui: Ui, lista: str, elegida: i32) -> i32` — gui.radio(ui, "Rojo|Verde|Azul", elegida) -> i32: una de varias, lado a lado; devuelve la elegida (0 la primera).
- `gui.tabs(ui: Ui, lista: str, elegida: i32) -> i32` — gui.tabs(ui, "Uno|Dos|Tres", elegida) -> i32: una barra de pestañas de lado a lado; devuelve la elegida (0 la primera). Lo que se muestra debajo lo decide el programa según ese número.
- `gui.closable_tabs(ui: Ui, lista: str, elegida: i32) -> i32` — gui.closable_tabs(ui, "Uno|Dos|Tres", elegida) -> i32: lo mismo, pero cada pestaña trae una "x" a la derecha. Si se hace clic en una x, no cambia la elegida: se avisa con gui.closed_tab(ui), que da el número de la pestaña (o -1 si no se cerró ninguna en este cuadro). Quitarla de la lista es cosa del programa.
- `gui.closed_tab(ui: Ui) -> i32`
- `gui.menu_new() -> Menu`
- `gui.menu_add(m: Menu, titulo: str, opciones: str)`
- `gui.menu_of(codigo: i32) -> i32`
- `gui.item_of(codigo: i32) -> i32`
- `gui.menu_close(m: Menu)`
- `gui.menu_bar(ui: Ui, m: Menu)` — La barra: una tira del ancho de la ventana con los títulos. Va antes que las demás piezas.
- `gui.menu_dropdown(ui: Ui, m: Menu) -> i32` — La lista abierta, dibujada encima de todo (se llama al final del cuadro). Devuelve menu * 1000 + opción si se eligió una, y -1 si no.
- `gui.list_new() -> List` — gui.list_new() -> List, gui.list_add(lista, s), gui.list_clear(lista): las filas de una gui.list_box.
- `gui.list_add(l: List, s: str)`
- `gui.list_clear(l: List)`
- `gui.list_box(ui: Ui, l: List, elegida: i32, filas: i32) -> i32` — gui.list_box(ui, lista, elegida, filas) -> i32: una lista de `filas` de alto donde se elige una con un clic; devuelve la elegida (-1: ninguna). Si hay más de las que caben, se recorre con la rueda del ratón o con la barra de la derecha (un clic o arrastrándola).
- `gui.progress_bar(ui: Ui, fraccion: f64)` — gui.progress_bar(ui, fraccion): una barra llena de 0.0 a 1.0.
- `gui.decimals(x: f64, n: i32) -> str` — gui.decimals(x, n) -> str: x con n decimales, redondeado ("3.14" para pi y 2). Para mostrar un f64 sin todos sus dígitos (to_str(x) los muestra todos).
- `gui.series() -> Series` — gui.series() -> Series y gui.series_add(serie, valor): los datos de un gráfico.
- `gui.series_add(s: Series, v: f64)`
- `gui.bar_chart(ui: Ui, s: Series, alto: i32)` — gui.bar_chart(ui, serie, alto): una barra por valor (los negativos cuentan como 0).
- `gui.line_chart(ui: Ui, s: Series, alto: i32)` — gui.line_chart(ui, serie, alto): los valores unidos por líneas.
- `gui.area(ui: Ui, alto: i32) -> Area` — gui.area(ui, alto) -> Area: reserva un rectángulo de ese alto y todo el ancho que queda, con el fondo del panel. Hasta la próxima pieza, lo que se dibuja con gui.fill, gui.line y gui.draw_text queda recortado adentro. Las coordenadas son de la ventana: el rectángulo empieza en (l.x, l.y) y mide l.width x l.height.
- `gui.fill(ui: Ui, x: i32, y: i32, w: i32, h: i32, c: i32)` — gui.fill(ui, x, y, ancho, alto, color): un rectángulo lleno.
- `gui.line(ui: Ui, x1: i32, y1: i32, x2: i32, y2: i32, c: i32)` — gui.line(ui, x1, y1, x2, y2, color): una línea.
- `gui.draw_text(ui: Ui, x: i32, y: i32, s: str, tam: i32, c: i32) -> i32` — gui.draw_text(ui, x, y, s, tam, color) -> i32: un texto con la esquina de arriba a la izquierda en (x, y); tam es la altura de la letra (13, 16, 20 o 28: se usa el más cercano). Devuelve el ancho que ocupó.
- `gui.reserve(ui: Ui, w: i32, h: i32) -> Area` — gui.reserve(ui, ancho, alto) -> Area: deja un hueco de ese tamaño donde iría la próxima pieza (en una fila, a la derecha de la anterior) y no pinta nada: es para armar piezas propias, como las de lib/dashboard.
- `gui.circle(ui: Ui, x: i32, y: i32, radio: i32, c: i32)` — gui.circle(ui, x, y, radio, color): un círculo lleno con el centro en (x, y).
- `gui.frame(ui: Ui, x: i32, y: i32, w: i32, h: i32, grosor: i32, c: i32)` — gui.frame(ui, x, y, ancho, alto, grosor, color): el borde de un rectángulo.
- `gui.text_height(tam: i32) -> i32` — gui.text_height(tam) -> i32: cuánto mide de alto una línea escrita con esa letra.
- `gui.text_width(s: str, tam: i32) -> i32` — gui.text_width(s, tam) -> i32: cuánto mide s escrito con esa letra.
- `gui.hovered(ui: Ui, x: i32, y: i32, w: i32, h: i32) -> bool` — gui.hovered(ui, x, y, ancho, alto) -> bool: el ratón está sobre ese rectángulo.
- `gui.pressed_in(ui: Ui, x: i32, y: i32, w: i32, h: i32) -> bool` — gui.pressed_in(ui, x, y, ancho, alto) -> bool: en este cuadro se apretó el botón del ratón adentro de ese rectángulo (no espera a que se suelte: para piezas que arrastran o ponen un cursor, como lib/editor).
- `gui.released(ui: Ui) -> bool` — gui.released(ui) -> bool: en este cuadro se soltó el botón del ratón.
- `gui.typed(ui: Ui) -> str` — gui.typed(ui) -> str: el texto que escribió la persona en este cuadro ("" si nada).
- `gui.widget_id(ui: Ui) -> i32` — gui.widget_id(ui) -> i32: un número propio para una pieza hecha a mano (para ui.focus y ui.active).
- `gui.clip(ui: Ui, x: i32, y: i32, w: i32, h: i32)` — gui.clip(ui, x, y, ancho, alto): lo que se dibuje después queda adentro de ese rectángulo, hasta la próxima pieza.
- `gui.unclip(ui: Ui)` — gui.unclip(ui): vuelve a dibujar en toda la ventana.
- `gui.wheel(ui: Ui) -> i32` — gui.wheel(ui) -> i32: cuánto se movió la rueda del ratón en este cuadro (positivo: hacia arriba, lejos de la persona; 0: no se movió). Junto con gui.hovered, para que una pieza hecha a mano responda a la rueda.
- `gui.mouse_x(ui: Ui) -> i32` — gui.mouse_x(ui), gui.mouse_y(ui) -> i32: dónde está el ratón, en píxeles de la ventana; gui.mouse_down(ui) -> bool: el botón está apretado ahora (para piezas hechas a mano que se arrastran, como el mapa del sismógrafo).
- `gui.mouse_y(ui: Ui) -> i32`
- `gui.mouse_down(ui: Ui) -> bool`
- `gui.key(ui: Ui, codigo: i32) -> bool` — gui.key(ui, codigo) -> bool: se pulsó esa tecla en este cuadro (el código es el scancode de SDL: Espacio=44, Enter=40, Esc=41, Tab=43, flechas: der=79 izq=80 abajo=81 arriba=82, A=4 ... Z=29, 1=30 ... 0=39). Mientras un campo de texto tiene el foco, las teclas son para el campo.
- `gui.key_raw(ui: Ui, codigo: i32) -> bool` — gui.key_raw(ui, codigo) -> bool: como gui.key, pero sin importar quién tiene el foco: para una pieza que toma el teclado ella misma (lib/editor).
- `gui.clicked_in(ui: Ui, x: i32, y: i32, w: i32, h: i32) -> bool` — gui.clicked_in(ui, x, y, ancho, alto) -> bool: se hizo clic en ese rectángulo (se apretó y se soltó adentro), como un botón invisible.
- `gui.wave_new(cap: i32) -> Wave` — gui.wave_new(cap) -> Wave: una onda centrada en cero de `cap` muestras; gui.wave_level(cap, maximo) -> Wave: barras de 0 a `maximo`.
- `gui.wave_level(cap: i32, maximo: f64) -> Wave`
- `gui.wave_add(o: Wave, v: f64, marcada: bool)` — gui.wave_add(onda, valor, marcada): una muestra más.
- `gui.wave_value(o: Wave, k: i32) -> f64` — gui.wave_value(onda, k) -> f64 y gui.wave_marked(onda, k) -> bool: la muestra número k (contando desde la primera que se agregó; las visibles son de onda.n - onda.cap a onda.n - 1). Fuera de eso, 0 y false.
- `gui.wave_marked(o: Wave, k: i32) -> bool`
- `gui.wave_peak(o: Wave) -> f64` — gui.wave_peak(onda) -> f64: el mayor |valor| visible (1.0 si todo es 0): la escala de una onda centrada.
- `gui.wave(ui: Ui, o: Wave, alto: i32, izquierda: str, derecha: str)` — gui.wave(ui, onda, alto, izquierda, derecha): la dibuja de todo el ancho que queda, con un rótulo arriba a cada lado ("" para ninguno). Cada columna de píxeles muestra el mínimo y el máximo de las muestras que le tocan, así no se pierde un pico entre dos píxeles aunque haya miles de muestras.
- `gui.zoom_new() -> Zoom` — gui.zoom_new() -> Zoom: sin acercar (se ve todo).
- `gui.zoom_reset(z: Zoom)` — gui.zoom_reset(zoom): vuelve a verse todo.
- `gui.zoom_active(z: Zoom) -> bool` — gui.zoom_active(zoom) -> bool: está acercado.
- `gui.zoom_from(z: Zoom) -> f64` — gui.zoom_from(zoom) / gui.zoom_to(zoom) -> f64: lo que se ve, como fracción del total (de 0 a 1).
- `gui.zoom_to(z: Zoom) -> f64`
- `gui.zoom_start(z: Zoom, inicio: f64, fin: f64) -> f64` — gui.zoom_start(zoom, inicio, fin) / gui.zoom_end(zoom, inicio, fin) -> f64: si todo va de `inicio` a `fin` (una hora, un número de muestra), de dónde a dónde va lo que se ve. Para el gui.axis de abajo de las ondas.
- `gui.zoom_end(z: Zoom, inicio: f64, fin: f64) -> f64`
- `gui.wave_zoom(ui: Ui, o: Wave, alto: i32, izquierda: str, derecha: str, z: Zoom)` — gui.wave_zoom(ui, onda, alto, izquierda, derecha, zoom): como gui.wave, pero muestra la parte que dice `zoom`, y la rueda y el arrastre sobre ella lo cambian. Una onda centrada sin escala fija se escala con lo que se ve: al acercarse a algo chico, se ve grande.
- `gui.axis(ui: Ui, inicio: f64, fin: f64, cada: f64, rotulo: fn(f64) -> str)` — gui.axis(ui, inicio, fin, cada, rotulo): una regla de todo el ancho que queda, que va de `inicio` (a la izquierda) a `fin` (a la derecha), con una marca y su texto en cada múltiplo de `cada`. `rotulo` es la fn que convierte un valor en su texto (una hora, un número con unidades). Debajo de un gui.wave del mismo ancho, las marcas caen donde corresponde.
- `gui.axis_step(rango: f64, marcas: i32) -> f64` — gui.axis_step(rango, marcas) -> f64: un paso "redondo" (1, 2 o 5 por una potencia de 10) para que un eje que abarca `rango` tenga más o menos `marcas` marcas. Al acercarse con un gui.Zoom el rango cambia, y las marcas también.
- `gui.table_new(titulos: str) -> Table` — gui.table_new("Estación|Nivel|Estado") -> Table; gui.table_row(tabla, "ARICA|1.21 m|normal") agrega una fila; gui.table_color(tabla, columna, color) pinta esa celda de la última fila; gui.table_clear(tabla) la deja sin filas (para llenarla de nuevo cuando cambian los datos).
- `gui.table_row(t: Table, fila: str)`
- `gui.table_color(t: Table, columna: i32, c: i32)`
- `gui.table_clear(t: Table)`
- `gui.table(ui: Ui, t: Table) -> i32` — gui.table(ui, tabla) -> i32: las filas con las columnas alineadas (cada una del ancho de su texto más largo; la última se estira); devuelve la fila en que se hizo clic, o -1.

## `https`

pedidos HTTP y HTTPS con la misma interfaz que lib/web (use "https").

Tipos: `https.State`.

- `https.request_with_ca(metodo: str, url: str, o: web.Options, cuerpo: encoding.Bytes, ca: str) -> Result<web.Response>` — Un pedido con el método, la URL, las opciones, un cuerpo (bytes; vacío si no hay) y el archivo de certificados de confianza `ca` ("" = los del sistema). Err solo si no hubo respuesta: un 404 o un 500 llegan como Ok con su código.
- `https.request(metodo: str, url: str, o: web.Options, cuerpo: encoding.Bytes) -> Result<web.Response>` — Como enviar_con_ca, con los certificados de SCAR_HTTPS_CA si esa variable de entorno existe.
- `https.get_with(url: str, o: web.Options) -> Result<web.Response>`
- `https.get(url: str) -> Result<web.Response>`
- `https.post_text(url: str, tipo: str, cuerpo: str, o: web.Options) -> Result<web.Response>` — POST de un texto con el Content-Type dado.
- `https.post_json(url: str, doc: json.Doc, o: web.Options) -> Result<web.Response>` — POST de un documento de lib/json (Content-Type: application/json).
- `https.post_form(url: str, p: web.Params, o: web.Options) -> Result<web.Response>` — POST de un formulario (application/x-www-form-urlencoded).
- `https.body_text(r: web.Response) -> Result<str>` — El cuerpo como texto (Err si no es UTF-8).
- `https.json_of(r: web.Response) -> Result<json.Doc>` — El cuerpo leído como JSON.
- `https.is_success(r: web.Response) -> bool` — ¿Salió bien (código 200 a 299)?

## `image`

leer y guardar imágenes (use "image").

Tipos: `image.Bytes`.

- `image.to_bmp(l: canvas.Canvas) -> Vec<i32>` — Los bytes de un BMP de 24 bits con la imagen de l (el alfa se pierde).
- `image.to_bmp32(l: canvas.Canvas) -> Vec<i32>` — Los bytes de un BMP de 32 bits con alfa (BITMAPV4HEADER, BI_BITFIELDS).
- `image.save_bmp(l: canvas.Canvas, ruta: str) -> Result<i32>` — Guarda l como BMP de 24 bits; devuelve cuántos bytes escribió.
- `image.save_bmp32(l: canvas.Canvas, ruta: str) -> Result<i32>` — Guarda l como BMP de 32 bits con alfa; devuelve cuántos bytes escribió.
- `image.read_bytes(ruta: str) -> Result<Vec<i32>>` — Todos los bytes de un archivo.
- `image.from_bmp(bytes: Vec<i32>) -> Result<canvas.Canvas>` — La imagen de los bytes de un BMP. Como toda fn que recibe un Vec, se queda con él.
- `image.load_bmp(ruta: str) -> Result<canvas.Canvas>` — Lee un BMP de 24 o 32 bits.
- `image.to_png(l: canvas.Canvas) -> Vec<i32>` — Los bytes de un PNG con la imagen de l.
- `image.save_png(l: canvas.Canvas, ruta: str) -> Result<i32>` — Guarda l como PNG; devuelve cuántos bytes escribió.
- `image.from_png(bytes: Vec<i32>) -> Result<canvas.Canvas>` — La imagen de los bytes de un PNG. Como toda fn que recibe un Vec, se queda con él.
- `image.load_png(ruta: str) -> Result<canvas.Canvas>` — Lee un PNG (ver arriba qué tipos).

## `json`

JSON completo (use "json"): leer a un árbol, buscar por ruta, armar y escribir.

Tipos: `json.Json`, `json.Doc`, `json.Output`.

- `json.json_byte(j: Json, i: i32) -> i32`
- `json.json_current(j: Json) -> i32`
- `json.json_skip_ws(j: Json)`
- `json.json_fail(j: Json, que: str) -> bool`
- `json.json_hex(c: i32) -> i32`
- `json.json_u16(j: Json) -> i32` — 4 dígitos hex desde j.pos (-1 si no lo son).
- `json.json_string(j: Json) -> str` — Un str JSON (j.pos en la comilla de apertura). En `j.error` si está mal.
- `json.json_leaf(j: Json, ruta: str, valor: str)`
- `json.json_child(ruta: str, nombre: str) -> str`
- `json.json_is_number(t: str) -> bool`
- `json.json_read(bytes: Vec<i32>) -> Result<Json>` — Lee el JSON de `bytes` (cada uno 0..255) como una lista plana de hojas, con su ruta. Err con la posición si está mal. (Desde el árbol de parse_bytes().)
- `json.json_leaves(d: Doc, nodo: i32, ruta: str, j: Json)`
- `json.json_count(j: Json) -> i32`
- `json.json_path(j: Json, k: i32) -> str` — Ruta y valor de la hoja k ("" fuera de rango).
- `json.json_text(j: Json, k: i32) -> str`
- `json.json_find(j: Json, ruta: str) -> str` — El valor de la primera hoja con esa ruta exacta ("" si no está).
- `json.json_number(t: str) -> f64` — Un número JSON como f64 (0.0 si no es un número).
- `json.doc_i32(v: Vec<i32>, i: i32) -> i32`
- `json.doc_str(v: Vec<str>, i: i32) -> str`
- `json.doc_field(d: Doc, campo: i32, i: i32) -> i32`
- `json.doc_name(d: Doc, i: i32) -> str`
- `json.doc_value(d: Doc, i: i32) -> str`
- `json.doc_kind(d: Doc, nodo: i32) -> i32`
- `json.doc_empty() -> Doc`
- `json.doc_node(d: Doc, tipo: i32, nombre: str, valor: str) -> i32` — Un nodo nuevo, suelto (todavía no cuelga de nadie). Devuelve su número.
- `json.doc_attach(d: Doc, padre: i32, hijo: i32)` — `hijo` pasa a ser el último hijo de `padre`.
- `json.tree_value(j: Json, d: Doc, padre: i32, nombre: str, profundidad: i32) -> bool` — Un valor cualquiera en j.pos, colgado de `padre` (-1: es la raíz) con ese nombre.
- `json.parse_bytes(bytes: Vec<i32>) -> Result<Doc>` — Lee el JSON de `bytes` (cada uno 0..255) a un árbol. Err con la posición si está mal.
- `json.to_bytes(s: str) -> Vec<i32>` — Los bytes UTF-8 de un str. (s[i] recorre el texto desde el principio: para un documento grande conviene leer los bytes de un archivo o de la red.)
- `json.parse(s: str) -> Result<Doc>`
- `json.element(d: Doc, nodo: i32, i: i32) -> i32` — El elemento número `i` de un arreglo, o el hijo número `i` de un objeto (-1 si no hay).
- `json.child(d: Doc, nodo: i32, clave: str) -> i32` — El hijo de un objeto con esa clave (-1 si no hay). Si la clave se repite, el último, como el diccionario de Python.
- `json.node(d: Doc, ruta: str) -> i32` — El nodo de una ruta como "sismos.0.lugar" (-1 si no existe). "" es la raíz.
- `json.has(d: Doc, ruta: str) -> bool`
- `json.kind(d: Doc, ruta: str) -> str` — "nulo", "booleano", "numero", "texto", "arreglo" u "objeto" ("" si la ruta no existe).
- `json.get_str(d: Doc, ruta: str) -> str` — El valor de un texto, de un número (tal como vino) o de un booleano; "" si no existe, es nulo o es un arreglo o un objeto.
- `json.get_str_or(d: Doc, ruta: str, defecto: str) -> str`
- `json.get_number(d: Doc, ruta: str) -> f64` — Un número como f64 (0.0 si no existe o no es un número).
- `json.get_number_or(d: Doc, ruta: str, defecto: f64) -> f64`
- `json.get_int(d: Doc, ruta: str) -> i64` — Un número entero como i64 (0 si no existe o no es un número). Con fracción o exponente, se trunca hacia cero; más allá de ±9.2e18 queda en el extremo.
- `json.get_bool(d: Doc, ruta: str) -> bool` — true solo si es el booleano true.
- `json.length(d: Doc, ruta: str) -> i32` — Cuántos elementos tiene un arreglo o cuántas claves un objeto (0 en lo demás).
- `json.key(d: Doc, ruta: str, i: i32) -> str` — La clave número `i` de un objeto ("" si no hay).
- `json.new_object() -> Doc`
- `json.new_array() -> Doc`
- `json.set_str(d: Doc, padre: i32, clave: str, valor: str) -> i32` — poner_*: en un objeto, con su clave. Devuelven el número del nodo nuevo (-1 si `padre` no es un objeto ni un arreglo).
- `json.set_number(d: Doc, padre: i32, clave: str, valor: f64) -> i32`
- `json.set_int(d: Doc, padre: i32, clave: str, valor: i64) -> i32`
- `json.set_number_str(d: Doc, padre: i32, clave: str, valor: str) -> i32` — Un número ya escrito (por ejemplo 1.50 o 1E5); si no es un número JSON, queda como nulo.
- `json.set_bool(d: Doc, padre: i32, clave: str, valor: bool) -> i32`
- `json.set_null(d: Doc, padre: i32, clave: str) -> i32`
- `json.set_object(d: Doc, padre: i32, clave: str) -> i32`
- `json.set_array(d: Doc, padre: i32, clave: str) -> i32`
- `json.push_str(d: Doc, padre: i32, valor: str) -> i32` — agregar_*: al final de un arreglo.
- `json.push_number(d: Doc, padre: i32, valor: f64) -> i32`
- `json.push_int(d: Doc, padre: i32, valor: i64) -> i32`
- `json.push_number_str(d: Doc, padre: i32, valor: str) -> i32`
- `json.push_bool(d: Doc, padre: i32, valor: bool) -> i32`
- `json.push_null(d: Doc, padre: i32) -> i32`
- `json.push_object(d: Doc, padre: i32) -> i32`
- `json.push_array(d: Doc, padre: i32) -> i32`
- `json.quote(s: str) -> str` — Un str entre comillas, con los escapes de JSON. Con `ascii`, todo lo que no es ASCII sale como \uXXXX (los de más de 16 bits, como par sustituto).
- `json.quote_ascii(s: str) -> str`
- `json.write(d: Doc) -> str` — El documento en una línea, sin espacios: {"a":[1,2]}. Los str salen en UTF-8.
- `json.write_ascii(d: Doc) -> str` — Lo mismo con todo lo que no es ASCII como \uXXXX (json.dumps por omisión).
- `json.write_pretty(d: Doc, espacios: i32) -> str` — Con sangría de `espacios` por nivel (json.dumps(doc, indent=espacios, ensure_ascii=False)).
- `json.write_node(d: Doc, ruta: str) -> str` — Solo el nodo de esa ruta ("" si no existe).
- `json.file_bytes(ruta: str) -> Result<Vec<i32>>`
- `json.read_file(ruta: str) -> Result<Doc>` — Lee un archivo JSON a un árbol.

## `math`

vectores, matrices 4x4, cuaterniones, trigonometría y números al azar con semilla (use "math").

Tipos: `math.Vec2`, `math.Vec3`, `math.Vec4`, `math.Mat4`, `math.Minors4`, `math.Quat`, `math.Rng`.

- `math.pi() -> f64`
- `math.radians(grados: f64) -> f64`
- `math.degrees(radianes: f64) -> f64`
- `math.clamp(x: f64, lo: f64, hi: f64) -> f64` — x dentro de [lo, hi].
- `math.lerp(a: f64, b: f64, t: f64) -> f64` — a + (b - a)·t: t = 0 da a, t = 1 da b.
- `math.sign(x: f64) -> f64` — -1, 0 o 1.
- `math.atan2(y: f64, x: f64) -> f64` — El ángulo de (x, y) en (-pi, pi], como atan2 de C.
- `math.asin(x: f64) -> f64` — asin y acos en [-1, 1] (fuera de ahí, nan, como en C).
- `math.acos(x: f64) -> f64`
- `math.v2(x: f64, y: f64) -> Vec2`
- `math.v2_add(a: Vec2, b: Vec2) -> Vec2`
- `math.v2_sub(a: Vec2, b: Vec2) -> Vec2`
- `math.v2_scale(a: Vec2, k: f64) -> Vec2`
- `math.v2_dot(a: Vec2, b: Vec2) -> f64`
- `math.v2_cross(a: Vec2, b: Vec2) -> f64` — La z del producto cruz de (a, 0) y (b, 0): positiva si b está a la izquierda de a.
- `math.v2_len(a: Vec2) -> f64`
- `math.v2_normalize(a: Vec2) -> Vec2` — Largo 1; el vector cero queda cero.
- `math.v2_lerp(a: Vec2, b: Vec2, t: f64) -> Vec2`
- `math.v2_rotate(a: Vec2, ang: f64) -> Vec2` — Girado `ang` radianes en sentido antihorario.
- `math.v3(x: f64, y: f64, z: f64) -> Vec3`
- `math.v3_add(a: Vec3, b: Vec3) -> Vec3`
- `math.v3_sub(a: Vec3, b: Vec3) -> Vec3`
- `math.v3_scale(a: Vec3, k: f64) -> Vec3`
- `math.v3_neg(a: Vec3) -> Vec3`
- `math.v3_dot(a: Vec3, b: Vec3) -> f64`
- `math.v3_cross(a: Vec3, b: Vec3) -> Vec3`
- `math.v3_len(a: Vec3) -> f64`
- `math.v3_distance(a: Vec3, b: Vec3) -> f64`
- `math.v3_normalize(a: Vec3) -> Vec3` — Largo 1; el vector cero queda cero.
- `math.v3_lerp(a: Vec3, b: Vec3, t: f64) -> Vec3`
- `math.v4(x: f64, y: f64, z: f64, w: f64) -> Vec4`
- `math.v4_point(p: Vec3) -> Vec4` — (p, 1): un punto, al que le afectan las traslaciones.
- `math.v4_direction(d: Vec3) -> Vec4` — (d, 0): una dirección, a la que no le afectan las traslaciones.
- `math.v4_add(a: Vec4, b: Vec4) -> Vec4`
- `math.v4_sub(a: Vec4, b: Vec4) -> Vec4`
- `math.v4_scale(a: Vec4, k: f64) -> Vec4`
- `math.v4_dot(a: Vec4, b: Vec4) -> f64`
- `math.v4_len(a: Vec4) -> f64`
- `math.v4_to_v3(a: Vec4) -> Vec3` — (x/w, y/w, z/w): de vuelta a 3D después de una proyección.
- `math.m4_zeros() -> Mat4`
- `math.m4_identity() -> Mat4`
- `math.m4_from_rows(a: f64, b: f64, c: f64, d: f64, e: f64, f: f64, g: f64, h: f64, i: f64, j: f64, k: f64, l: f64, m: f64, n: f64, o: f64, p: f64) -> Mat4` — Una matriz escrita por filas: a b c d / e f g h / i j k l / m n o p.
- `math.m4_get(a: Mat4, fila: i32, columna: i32) -> f64`
- `math.m4_set(a: Mat4, fila: i32, columna: i32, valor: f64)` — Cambia un elemento (la única función que modifica su matriz).
- `math.m4_copy(a: Mat4) -> Mat4`
- `math.m4_mul(a: Mat4, b: Mat4) -> Mat4` — a·b.
- `math.m4_mul_v4(a: Mat4, v: Vec4) -> Vec4` — a·v.
- `math.m4_point(a: Mat4, p: Vec3) -> Vec3` — Un punto transformado (con w = 1, y dividido por la w que sale: sirve también para una proyección).
- `math.m4_direction(a: Mat4, d: Vec3) -> Vec3` — Una dirección transformada (w = 0: sin traslación).
- `math.m4_transpose(a: Mat4) -> Mat4`
- `math.m4_determinant(a: Mat4) -> f64`
- `math.m4_inverse(a: Mat4) -> Option<Mat4>` — La inversa, o None si la matriz es singular (determinante 0).
- `math.m4_translation(x: f64, y: f64, z: f64) -> Mat4`
- `math.m4_scale(x: f64, y: f64, z: f64) -> Mat4`
- `math.m4_rotation_x(ang: f64) -> Mat4`
- `math.m4_rotation_y(ang: f64) -> Mat4`
- `math.m4_rotation_z(ang: f64) -> Mat4`
- `math.m4_rotation(eje: Vec3, ang: f64) -> Mat4` — Rotación de `ang` radianes alrededor de `eje` (no hace falta que tenga largo 1), regla de la mano derecha (fórmula de Rodrigues, la de glRotate).
- `math.m4_perspective(fovy: f64, aspecto: f64, cerca: f64, lejos: f64) -> Mat4` — Proyección en perspectiva, como gluPerspective: `fovy` es el ángulo vertical del campo de visión (radianes), `aspecto` ancho/alto, y `cerca`/`lejos` las distancias (positivas) a los planos de recorte. Lleva z = -cerca a -1 y z = -lejos a 1.
- `math.m4_orthographic(izq: f64, der: f64, abajo: f64, arriba: f64, cerca: f64, lejos: f64) -> Mat4` — Proyección ortográfica, como glOrtho.
- `math.m4_look_at(ojo: Vec3, centro: Vec3, arriba: Vec3) -> Mat4` — La matriz de vista de una cámara en `ojo` que mira a `centro`, con `arriba` como la dirección de arriba, como gluLookAt: lleva `ojo` al origen y la dirección de la mirada a -z.
- `math.quat(w: f64, x: f64, y: f64, z: f64) -> Quat`
- `math.q_identity() -> Quat`
- `math.q_from_axis_angle(eje: Vec3, ang: f64) -> Quat` — La rotación de `ang` radianes alrededor de `eje` (no hace falta que tenga largo 1).
- `math.q_mul(a: Quat, b: Quat) -> Quat` — a·b (producto de Hamilton): rotar con b y después con a.
- `math.q_conjugate(a: Quat) -> Quat`
- `math.q_dot(a: Quat, b: Quat) -> f64`
- `math.q_len(a: Quat) -> f64`
- `math.q_normalize(a: Quat) -> Quat` — Largo 1; el cero queda como la identidad.
- `math.q_to_m4(q: Quat) -> Mat4` — La matriz de rotación de un cuaternión de largo 1.
- `math.q_rotate_v3(q: Quat, v: Vec3) -> Vec3` — v rotado por q (de largo 1): q·v·q*.
- `math.q_slerp(a: Quat, b: Quat, t: f64) -> Quat` — Interpolación esférica entre dos rotaciones (de largo 1), por el camino corto: t = 0 da a, t = 1 da b (o -b, que es la misma rotación).
- `math.rng(semilla: i32) -> Rng` — Un generador con esa semilla (la semilla 0 se cambia por otra fija: con estado 0, xorshift se queda en 0 para siempre).
- `math.rng_next(a: Rng) -> i32` — El siguiente número, como i32 (todos los valores salvo el 0). Es el xorshift32 de Marsaglia (13, 17, 5); el >> de SCAR es aritmético, así que el desplazamiento lógico se hace con una máscara.
- `math.rng_uniform(a: Rng) -> f64` — Uniforme en (0, 1): nunca da 0 ni 1.
- `math.rng_range(a: Rng, lo: f64, hi: f64) -> f64` — Uniforme en (lo, hi).
- `math.rng_int(a: Rng, lo: i32, hi: i32) -> i32` — Un entero en [lo, hi], los dos incluidos.
- `math.rng_normal(a: Rng, media: f64, desviacion: f64) -> f64` — Normal con esa media y desviación (Box-Muller; usa dos uniformes por número).

## `neuronalgames`

redes neuronales chicas para JUEGOS (use "neuronalgames"): bots, criaturas y enemigos que aprenden, con retropropagación o por neuroevolución.

Tipos: `neuronalgames.Net`, `neuronalgames.Dataset`, `neuronalgames.Reader`.

- `neuronalgames.linear() -> i32`
- `neuronalgames.relu() -> i32`
- `neuronalgames.sigmoid() -> i32`
- `neuronalgames.tanh() -> i32`
- `neuronalgames.net(entradas: i32, semilla: i32) -> Net` — net(entradas, semilla) -> Net: una red sin capas todavía.
- `neuronalgames.layer(r: Net, n: i32, activacion: i32)` — layer(r, n, activacion): agrega una capa de n neuronas al final, con pesos al azar.
- `neuronalgames.momentum(r: Net, m: f64)` — momentum(r, m): cuánto de la corrección anterior se repite en la siguiente (0 nada, 0,9 mucho).
- `neuronalgames.shuffle(r: Net, si: bool)` — shuffle(r, si): al entrenar, recorrer los ejemplos en otro orden al azar en cada vuelta.
- `neuronalgames.outputs(r: Net) -> i32`
- `neuronalgames.inputs(r: Net) -> i32`
- `neuronalgames.param_count(r: Net) -> i32` — cuántos números ajustables tiene (pesos más sesgos)
- `neuronalgames.weight(r: Net, k: i32) -> f64` — El peso k (en el orden en que se guardan: capa por capa, neurona por neurona, entrada por entrada) y el sesgo k, para mirarlos o cambiarlos a mano.
- `neuronalgames.set_weight(r: Net, k: i32, v: f64)`
- `neuronalgames.bias(r: Net, k: i32) -> f64`
- `neuronalgames.set_bias(r: Net, k: i32, v: f64)`
- `neuronalgames.weight_count(r: Net) -> i32`
- `neuronalgames.bias_count(r: Net) -> i32`
- `neuronalgames.set_input(r: Net, i: i32, x: f64)`
- `neuronalgames.forward(r: Net)` — forward(r): pasa las entradas cargadas por todas las capas.
- `neuronalgames.output(r: Net, i: i32) -> f64`
- `neuronalgames.best_output(r: Net) -> i32` — la salida más grande (para clasificar: qué clase eligió la red)
- `neuronalgames.dataset(n_entradas: i32, n_salidas: i32) -> Dataset`
- `neuronalgames.example(d: Dataset, xs: Vec<f64>, ys: Vec<f64>)` — example(d, entradas, deseadas): agrega un ejemplo. Si los largos no coinciden es un panic.
- `neuronalgames.example_input(d: Dataset, x: f64)` — lo mismo de a un número por vez (sin armar listas): primero las entradas, después las salidas
- `neuronalgames.example_output(d: Dataset, y: f64)`
- `neuronalgames.example_count(d: Dataset) -> i32`
- `neuronalgames.train(r: Net, d: Dataset, vueltas: i32, tasa: f64) -> f64` — train(r, d, vueltas, tasa) -> f64: recorre todos los ejemplos `vueltas` veces corrigiendo después de cada uno, y devuelve el error al final. Si la red y los datos no tienen las mismas entradas y salidas es un panic.
- `neuronalgames.error(r: Net, d: Dataset) -> f64` — error(r, d) -> f64: el promedio de (salida - deseada)^2 sobre todos los ejemplos y salidas.
- `neuronalgames.accuracy(r: Net, d: Dataset) -> f64` — accuracy(r, d) -> f64: la fracción de ejemplos en que la salida más grande es la de la deseada más grande (para clasificar en varias clases). Con una sola salida: si los dos quedan del mismo lado de 0,5.
- `neuronalgames.copy(r: Net, semilla: i32) -> Net` — copy(r, semilla) -> Net: otra red igual (mismas capas, pesos y sesgos), con su propio generador. (Las listas se copian elemento por elemento acá mismo: pasarlas a otra función las entregaría.)
- `neuronalgames.mutate(r: Net, probabilidad: f64, fuerza: f64)` — mutate(r, probabilidad, fuerza): cada peso y cada sesgo, con esa probabilidad, se corre un número al azar entre -fuerza y fuerza (usa el generador de la red).
- `neuronalgames.crossover(a: Net, b: Net, semilla: i32) -> Net` — crossover(a, b, semilla) -> Net: un hijo con las capas de a, y cada peso y sesgo tomado de a o de b (mitad y mitad al azar, con esa semilla). Si a y b no tienen las mismas capas es un panic.
- `neuronalgames.to_text(r: Net) -> str` — to_text(r) -> str: la red en texto (capas, activaciones, pesos y sesgos), para guardarla en un archivo y leerla después con desde_texto.
- `neuronalgames.from_text(s: str) -> Result<Net>` — from_text(s) -> Result<Net>: la red guardada con a_texto_red (semilla 1 para su generador).

## `physics`

cuerpos rígidos en 2D, con gravedad y choques (use "physics").

Tipos: `physics.World`, `physics.Contact`, `physics.Ray`.

- `physics.world(gx: f64, gy: f64) -> World`
- `physics.circle(m: World, x: f64, y: f64, r: f64, masa: f64) -> i32` — Un círculo de radio r con centro en (x, y); masa 0 lo deja fijo. Devuelve su número.
- `physics.box(m: World, x: f64, y: f64, ancho: f64, alto: f64, masa: f64) -> i32` — Una caja de ancho x alto con centro en (x, y); masa 0 la deja fija.
- `physics.bodies(m: World) -> i32`
- `physics.x(m: World, c: i32) -> f64`
- `physics.y(m: World, c: i32) -> f64`
- `physics.vx(m: World, c: i32) -> f64`
- `physics.vy(m: World, c: i32) -> f64`
- `physics.set_position(m: World, c: i32, x: f64, y: f64)`
- `physics.set_velocity(m: World, c: i32, vx: f64, vy: f64)`
- `physics.set_restitution(m: World, c: i32, e: f64)` — Cuánto rebota (0 a 1).
- `physics.set_friction(m: World, c: i32, mu: f64)` — Cuánto frena al rozar (0 nada).
- `physics.mass(m: World, c: i32) -> f64`
- `physics.kinetic_energy(m: World) -> f64` — La energía cinética de todos los cuerpos que se mueven.
- `physics.step(m: World, dt: f64)` — Avanza el mundo dt segundos.
- `physics.touching(m: World, i: i32, j: i32) -> bool` — Si dos cuerpos se están tocando ahora.
- `physics.impulse(m: World, c: i32, jx: f64, jy: f64)` — impulse(m, c, jx, jy): le da un empujón instantáneo al cuerpo (cambia su velocidad en j / masa). Los cuerpos fijos no se mueven.
- `physics.body_at(m: World, px: f64, py: f64) -> i32` — body_at(m, x, y) -> i32: el primer cuerpo (el de número menor) que tiene adentro ese punto, o -1.
- `physics.contacts_of(m: World, c: i32) -> Vec<i32>` — contacts_of(m, c) -> Vec<i32>: los cuerpos que están tocando a c ahora, en orden.
- `physics.raycast(m: World, ox: f64, oy: f64, dx0: f64, dy0: f64, maximo: f64) -> Ray` — raycast(m, ox, oy, dx, dy, maximo) -> Ray: tira un rayo desde (ox, oy) en la dirección (dx, dy) (no hace falta que sea unitaria; si es (0, 0) no da en nada) hasta `maximo` de distancia, y devuelve el primer cuerpo que toca (si dos están a la misma distancia, el de número menor). Si el origen está adentro de un cuerpo, da en él con t = 0 y la normal opuesta al rayo.

## `plot`

gráficos de líneas, barras, dispersión e histograma (use "plot").

Tipos: `plot.Plot`, `plot.Layout`, `plot.Data`.

- `plot.new(ancho: i32, alto: i32, titulo: str) -> Plot`
- `plot.palette(i: i32) -> i32` — Diez colores bien distintos (los de siempre en gráficos), por número.
- `plot.color_rgb(r: i32, g: i32, b: i32) -> i32` — Un color a partir de rojo, verde y azul (0 a 255).
- `plot.color_hex(s: str) -> Result<i32>` — Un color a partir de "#rrggbb" (o "#rgb"). Err si el texto no es un color.
- `plot.color_named(nombre: str) -> Result<i32>` — Un color a partir de su nombre de CSS ("tomato", "navy"...). Err si no existe.
- `plot.palette_colors(nombre: str, n: i32) -> Result<Vec<i32>>` — Los n primeros colores de una paleta de lib/colors ("tab10", "tab20", "set1", "set2", "dark2", "paired", "okabe_ito"...), dando la vuelta si n pasa de su largo. "tab10" es la misma de `palette(i)`. Err si la paleta no existe.
- `plot.colormap_colors(nombre: str, n: i32) -> Result<Vec<i32>>` — n colores repartidos parejo a lo largo de un mapa continuo de lib/colors ("viridis", "magma", "turbo", "coolwarm"...), de punta a punta (con n = 1, el del medio): sirven para teñir n líneas o barras que siguen un orden. Err si el mapa no existe.
- `plot.axes(g: Plot, etiqueta_x: str, etiqueta_y: str)`
- `plot.limits(g: Plot, xmin: f64, xmax: f64, ymin: f64, ymax: f64)` — Fija los límites de los ejes en vez de calcularlos (mínimo y máximo de cada uno).
- `plot.series(g: Plot) -> i32`
- `plot.line(g: Plot, nombre: str, xs: Vec<f64>, ys: Vec<f64>, color: i32)` — Una línea que une los puntos (xs[i], ys[i]). Un NaN en ys corta la línea.
- `plot.scatter(g: Plot, nombre: str, xs: Vec<f64>, ys: Vec<f64>, color: i32)` — Puntos sueltos (dispersión).
- `plot.categories(g: Plot, nombres: Vec<str>)` — Los nombres de las categorías del eje x de las barras.
- `plot.bars(g: Plot, nombre: str, valores: Vec<f64>, color: i32)` — Una serie de barras: valores[i] es la altura en la categoría i.
- `plot.histogram(g: Plot, nombre: str, datos: Vec<f64>, cajas: i32, color: i32)` — Un histograma de los datos en `cajas` cajas.
- `plot.ticks(minimo: f64, maximo: f64, objetivo: i32) -> Vec<f64>` — Las marcas de un eje que cubre de `minimo` a `maximo`: pasos de 1, 2 o 5 por una potencia de 10, desde la marca de abajo hasta la de arriba, con unas `objetivo` marcas. Si el rango es un solo valor, se abre a su alrededor.
- `plot.tick_labels(m: Vec<f64>) -> Vec<str>` — Las marcas escritas, todas con los mismos decimales ("0.5", "1.0", "1.5").
- `plot.bin_edges(datos: Vec<f64>, cajas: i32) -> Vec<f64>` — Los bordes de las cajas: `cajas` + 1 valores entre el mínimo y el máximo (como numpy.linspace).
- `plot.bin_counts(datos: Vec<f64>, cajas: i32) -> Vec<i32>` — Cuántos datos caen en cada caja, como numpy.histogram(datos, bins=cajas).
- `plot.layout(g: Plot) -> Layout` — Rectángulo del gráfico, rangos de los ejes y marcas, calculados de las series.
- `plot.px(d: Layout, x: f64) -> i32` — El píxel (columna) de un valor de x, y el (fila) de un valor de y.
- `plot.py(d: Layout, y: f64) -> i32`
- `plot.ticks_x(d: Layout) -> i32` — Cuántas marcas tiene cada eje y dónde está la número i.
- `plot.ticks_y(d: Layout) -> i32`
- `plot.tick_x(d: Layout, i: i32) -> f64`
- `plot.tick_y(d: Layout, i: i32) -> f64`
- `plot.tick_label_y(d: Layout, i: i32) -> str` — La etiqueta de la marca número i de y (o de x) del diseño.
- `plot.tick_label_x(d: Layout, i: i32) -> str`
- `plot.draw(g: Plot) -> canvas.Canvas` — Dibuja el gráfico entero en un lienzo nuevo del tamaño de `nuevo`.
- `plot.save_png(g: Plot, ruta: str) -> Result<i32>` — Dibuja y guarda como PNG. Devuelve los bytes escritos.

## `regex`

expresiones regulares (use "regex").

Tipos: `regex.Regex`, `regex.Match`, `regex.Subject`, `regex.Parser`, `regex.Vm`, `regex.Matches`, `regex.Template`.

- `regex.compile_with(fuente: str, banderas: str) -> Result<Regex>` — Compila un patrón. Las banderas son letras sueltas: "i" (ignorar mayúsculas), "m" (^ y $ en cada línea), "s" (el punto también toma \n), en cualquier combinación.
- `regex.compile(fuente: str) -> Result<Regex>`
- `regex.group_count(p: Regex) -> i32`
- `regex.source(p: Regex) -> str`
- `regex.group_index(p: Regex, nombre: str) -> i32` — Número del grupo con ese nombre, o -1.
- `regex.group_name(p: Regex, k: i32) -> str`
- `regex.found(m: Match) -> bool`
- `regex.start(m: Match) -> i32`
- `regex.end(m: Match) -> i32`
- `regex.group_start(m: Match, k: i32) -> i32`
- `regex.group_end(m: Match, k: i32) -> i32`
- `regex.has_group(m: Match, k: i32) -> bool`
- `regex.group(m: Match, k: i32) -> str` — El texto del grupo k (0 = todo lo que calzó). "" si no calzó o el grupo no participó.
- `regex.group_by_name(p: Regex, m: Match, nombre: str) -> str` — El grupo por su nombre ((?P<nombre>...)); "" si no existe ese nombre.
- `regex.matched(m: Match) -> str`
- `regex.search(p: Regex, s: str) -> Match` — re.search: el primer calce en cualquier parte.
- `regex.search_from(p: Regex, s: str, desde: i32) -> Match` — re.search(s, desde): empieza a mirar en el carácter `desde` (^ sigue siendo el principio real).
- `regex.match_start(p: Regex, s: str) -> Match` — re.match: tiene que calzar desde el primer carácter.
- `regex.fullmatch(p: Regex, s: str) -> Match` — re.fullmatch: tiene que calzar todo el texto.
- `regex.matches(p: Regex, s: str) -> bool`
- `regex.finditer(p: Regex, s: str) -> Vec<Match>` — Todos los calces como Match (re.finditer).
- `regex.findall(p: Regex, s: str) -> Vec<str>` — Los textos de todos los calces (grupo 0 de cada uno).
- `regex.count(p: Regex, s: str) -> i32`
- `regex.sub_n(p: Regex, s: str, plantilla: str, maximo: i32) -> Result<str>` — re.sub con una plantilla: \1, \g<1>, \g<nombre>, \0 (octal), \n \t etc. Un grupo que no participó se reemplaza por "". maximo < 0 = todos (en re.sub, count=0).
- `regex.sub(p: Regex, s: str, plantilla: str) -> Result<str>`
- `regex.sub_literal_n(p: Regex, s: str, nuevo: str, maximo: i32) -> str` — Reemplaza por un texto tal cual, sin interpretar barras. maximo < 0 = todos.
- `regex.sub_literal(p: Regex, s: str, nuevo: str) -> str`
- `regex.split_n(p: Regex, s: str, maximo: i32) -> Vec<str>` — re.split: el texto cortado en los calces; los grupos que capturan van en medio (un grupo que no participó da ""). maximo < 0 = sin tope de cortes.
- `regex.split(p: Regex, s: str) -> Vec<str>`
- `regex.escape(s: str) -> str` — re.escape: pone una barra delante de lo que en un patrón tiene significado.
- `regex.disassemble(p: Regex) -> str` — El programa compilado, una instrucción por línea (para depurar un patrón).

## `screen`

mostrar en la ventana de lib/gui un canvas.Canvas de lib/canvas (use "screen").

- `screen.show(ui: gui.Ui, l: canvas.Canvas, escala: i32)` — Muestra el lienzo como una pieza de la ventana (debajo de la anterior, o en la fila), centrado en el ancho libre, cada píxel como un cuadrado de escala x escala. Si no entra, se recorta.
- `screen.show_at(l: canvas.Canvas, x: i32, y: i32, escala: i32)` — Lo mismo en un lugar fijo de la ventana, sin acomodarlo con las piezas: la esquina de arriba a la izquierda en (x, y).

## `signal`

procesamiento de señales (use "signal"). Probada contra numpy.fft y scipy.signal.

Tipos: `signal.Complex`, `signal.Filter`, `signal.Spectrum`, `signal.C`, `signal.Zpk`.

- `signal.complex_zeros(n: i32) -> Complex`
- `signal.complex_len(c: Complex) -> i32`
- `signal.real(c: Complex, i: i32) -> f64`
- `signal.imag(c: Complex, i: i32) -> f64`
- `signal.fft(x: stats.Series) -> Complex` — La transformada de Fourier de una señal real (numpy.fft.fft): n valores complejos.
- `signal.fft_complex(c: Complex) -> Complex` — La transformada de un Complex (numpy.fft.fft de una señal compleja).
- `signal.ifft(c: Complex) -> Complex` — La inversa (numpy.fft.ifft): divide por n.
- `signal.rfft(x: stats.Series) -> Complex` — Solo las n/2 + 1 frecuencias de 0 a Nyquist de una señal real (numpy.fft.rfft).
- `signal.irfft(c: Complex, n: i32) -> stats.Series` — La inversa de rfft, a una señal real de n muestras (numpy.fft.irfft).
- `signal.magnitude(c: Complex) -> stats.Series`
- `signal.phase(c: Complex) -> stats.Series`
- `signal.fftfreq(n: i32, d: f64) -> stats.Series` — Las frecuencias de cada valor de fft, con muestras cada `d` segundos (numpy.fft.fftfreq).
- `signal.rfftfreq(n: i32, d: f64) -> stats.Series` — Las de rfft (numpy.fft.rfftfreq).
- `signal.convolve(a: stats.Series, b: stats.Series) -> stats.Series` — La convolución completa de a y b, n + m - 1 valores (numpy.convolve).
- `signal.fftconvolve(a: stats.Series, b: stats.Series) -> stats.Series` — Lo mismo por FFT: mucho más rápido con señales largas, con un error de redondeo del orden de 1e-16 por el tamaño de los datos.
- `signal.correlate(a: stats.Series, b: stats.Series) -> stats.Series` — La correlación cruzada completa (numpy.correlate(a, b, "full")).
- `signal.window(nombre: str, n: i32, simetrica: bool) -> stats.Series` — Una ventana de n puntos: "hann", "hamming", "blackman", "bartlett", "boxcar" o "kaiser" (con beta 8.6; para otro beta, `kaiser`). `simetrica` true: de 0 a 0 en los extremos, para diseñar filtros (get_window con fftbins=False); false: periódica, para análisis espectral (la de scipy por omisión).
- `signal.kaiser(n: i32, beta: f64, simetrica: bool) -> stats.Series`
- `signal.firwin(numtaps: i32, cortes: stats.Series, pasa_cero: bool, win: stats.Series, escalar: bool, fs: f64) -> stats.Series` — Diseño de un FIR por ventanas (scipy.signal.firwin). `cortes` en Hz, estrictamente crecientes y entre 0 y fs/2. `pasa_cero` true: la banda de 0 al primer corte pasa (pasabajo, rechazabanda); false: no pasa (pasaalto, pasabanda). `win` es la ventana simétrica de `numtaps` puntos. Con `escalar`, la ganancia de la primera banda es 1.
- `signal.fir_lowpass(numtaps: i32, corte: f64, fs: f64) -> stats.Series` — Pasabajo con ventana de Hamming (como firwin(numtaps, corte, fs=fs)).
- `signal.fir_highpass(numtaps: i32, corte: f64, fs: f64) -> stats.Series` — Pasaalto (numtaps impar).
- `signal.fir_bandpass(numtaps: i32, bajo: f64, alto: f64, fs: f64) -> stats.Series`
- `signal.fir_bandstop(numtaps: i32, bajo: f64, alto: f64, fs: f64) -> stats.Series` — Rechazabanda (numtaps impar).
- `signal.butter(orden: i32, cortes: stats.Series, tipo: str, fs: f64) -> Filter` — Un filtro digital Butterworth de ese orden (scipy.signal.butter, forma b/a). `cortes`: un valor en Hz para "pasabajo" y "pasaalto", dos (bajo, alto) para "pasabanda" y "rechazabanda". `fs` es la frecuencia de muestreo. Con orden alto (más de 8) la forma b/a pierde precisión. Si los argumentos no sirven devuelve un filtro vacío (b y a sin coeficientes).
- `signal.filter(b: stats.Series, a: stats.Series) -> Filter`
- `signal.lfilter_zi(f: Filter) -> stats.Series` — El estado inicial que deja al filtro en régimen para una entrada constante de 1 (scipy.signal.lfilter_zi): n - 1 valores.
- `signal.lfilter_with(f: Filter, x: stats.Series, zi: stats.Series) -> stats.Series` — Aplica el filtro a la señal, hacia adelante (scipy.signal.lfilter), con el estado inicial `zi` (n - 1 valores, o una serie vacía para ceros).
- `signal.lfilter(f: Filter, x: stats.Series) -> stats.Series`
- `signal.filtfilt(f: Filter, x: stats.Series) -> stats.Series` — Filtra hacia adelante y hacia atrás: sin desfase y con el doble de atenuación (scipy.signal.filtfilt con relleno impar de 3·max(len a, len b) muestras en cada punta y estado inicial de régimen). La señal tiene que ser más larga que el relleno; si no, devuelve una serie vacía.
- `signal.gain(f: Filter, hz: f64, fs: f64) -> f64` — La ganancia |H| del filtro a la frecuencia `hz` (con muestreo `fs`).
- `signal.periodogram(x: stats.Series, fs: f64, nombre_ventana: str) -> Spectrum` — El periodograma de una señal (scipy.signal.periodogram con scaling "density", quitando la media): la potencia por Hz de 0 a Nyquist. `nombre_ventana`: "boxcar", "hann", "hamming", "blackman" o "bartlett" (en su forma periódica).
- `signal.resample(x: stats.Series, num: i32) -> stats.Series` — Remuestrea la señal a `num` muestras por el método de Fourier (scipy.signal.resample, sin ventana): se recorta o se rellena el espectro.
- `signal.resample_poly(x: stats.Series, arriba: i32, abajo: i32) -> stats.Series` — Remuestrea por el factor arriba/abajo con un filtro polifásico (scipy.signal.resample_poly con su ventana de Kaiser de beta 5 por omisión): sube la tasa `arriba` veces, filtra y baja `abajo` veces, sin calcular las muestras que se tiran.

## `speaker`

hacer sonar un audio.Sound en vivo (use "speaker").

- `speaker.play(s: audio.Sound) -> bool` — Pone el sonido en la cola del parlante. true si quedó sonando.
- `speaker.pending() -> i32` — Cuántas muestras quedan por sonar (de todos los canales; 0 si terminó).
- `speaker.playing() -> bool`
- `speaker.wait()` — Espera a que termine lo que está en la cola.
- `speaker.stop()` — Corta lo que está sonando.

## `stats`

estadística descriptiva, correlación y regresión (use "stats"). Probada contra statistics y numpy de Python.

Tipos: `stats.Series`, `stats.Pair`, `stats.Line`, `stats.Matrix`.

- `stats.series(datos: Vec<f64>) -> Series`
- `stats.new() -> Series`
- `stats.push(s: Series, x: f64)`
- `stats.count(s: Series) -> i32`
- `stats.get(s: Series, i: i32) -> f64`
- `stats.sorted(s: Series) -> Series` — Los datos de menor a mayor, en una serie nueva.
- `stats.sum(s: Series) -> f64` — La suma, compensada (Neumaier): el error de redondeo no se acumula.
- `stats.mean(s: Series) -> f64`
- `stats.minimum(s: Series) -> f64`
- `stats.maximum(s: Series) -> f64`
- `stats.spread(s: Series) -> f64`
- `stats.median(s: Series) -> f64`
- `stats.mode(s: Series) -> f64` — El valor que más se repite; si hay empate, el que apareció primero (statistics.mode).
- `stats.variance(s: Series) -> f64` — Varianza con n - 1 (statistics.variance). Con menos de 2 datos, NaN.
- `stats.pvariance(s: Series) -> f64` — Varianza con n (statistics.pvariance).
- `stats.stdev(s: Series) -> f64`
- `stats.pstdev(s: Series) -> f64`
- `stats.cv(s: Series) -> f64` — Cuánto se aleja la media de la media, relativo a ella: desviación / |media|.
- `stats.mad(s: Series) -> f64` — Desviación mediana absoluta: la mediana de |x - mediana|.
- `stats.quantile(s: Series, p: f64) -> f64` — El cuantil p (de 0 a 1) con interpolación lineal, como numpy.quantile.
- `stats.quantile_sorted(o: Series, p: f64) -> f64` — Lo mismo, para datos que ya están ordenados (se ahorra el orden si se piden varios).
- `stats.percentile(s: Series, p: f64) -> f64` — El percentil p (de 0 a 100), como numpy.percentile.
- `stats.iqr(s: Series) -> f64` — Rango intercuartil: percentil 75 menos percentil 25.
- `stats.covariance(x: Series, y: Series) -> f64` — Covarianza con n - 1 (numpy.cov). x e y con el mismo largo, o NaN.
- `stats.correlation(x: Series, y: Series) -> f64` — Correlación de Pearson, de -1 a 1 (numpy.corrcoef). NaN si un lado no varía.
- `stats.ranks(s: Series) -> Series` — Los rangos de los datos (1 es el menor); los empatados reciben el promedio de sus rangos (scipy.stats.rankdata).
- `stats.spearman(x: Series, y: Series) -> f64` — Correlación de Spearman: la de Pearson entre los rangos.
- `stats.linear_regression(x: Series, y: Series) -> Line` — La recta y = pendiente·x + intercepto que mejor se ajusta (mínimos cuadrados), con su r² (1 - suma de residuos² / suma total²; 1 si y no varía y la recta la acierta).
- `stats.predict(r: Line, x: f64) -> f64`
- `stats.least_squares(a: Series, filas: i32, cols: i32, y: Series) -> Series` — Mínimos cuadrados de A·c ≈ y con A de `filas` x `cols` (por filas, dentro de una Series), con reflexiones de Householder (estable aunque las columnas se parezcan). Devuelve los `cols` coeficientes.
- `stats.polyfit(x: Series, y: Series, grado: i32) -> Series` — Los coeficientes del polinomio de ese grado que mejor ajusta (x, y), del término independiente al de mayor grado: c[0] + c[1]·x + c[2]·x² ... (numpy.polyfit, pero en el otro orden). Por dentro centra y escala x para que sea estable.
- `stats.polyval(c: Series, x: f64) -> f64` — El valor del polinomio (coeficientes del independiente al de mayor grado) en x.
- `stats.bin_edges(s: Series, cajas: i32) -> Series` — `cajas` + 1 bordes entre el mínimo y el máximo (numpy.linspace).
- `stats.histogram(s: Series, cajas: i32) -> Vec<i32>` — Cuántos datos caen en cada caja (numpy.histogram: la última incluye el máximo).
- `stats.rolling_mean(s: Series, ancho: i32) -> Series` — Cada ventana de `ancho` datos seguidos da un valor: salen n - ancho + 1 valores.
- `stats.rolling_stdev(s: Series, ancho: i32) -> Series`
- `stats.rolling_percentile(s: Series, ancho: i32, p: f64) -> Series` — El percentil p (0 a 100) de cada ventana. Mantiene la ventana ordenada y le saca y le pone un dato por paso (n·ancho en total), en vez de ordenar de nuevo cada vez.
- `stats.rolling_median(s: Series, ancho: i32) -> Series`
- `stats.zscore(s: Series) -> Series` — (x - media) / desviación de cada dato (con n - 1, como scipy.stats.zscore(ddof=1)).
- `stats.cumsum(s: Series) -> Series` — La suma acumulada: el dato i es la suma de los i + 1 primeros.
- `stats.normalize(s: Series) -> Series` — Cada dato llevado al rango 0..1.

## `tensor`

matrices de f32 para redes neuronales (use "tensor").

- `tensor.matmul(c: Vec<f32>, a: Vec<f32>, b: Vec<f32>, m: i32, k: i32, n: i32)` — c = a · b: c (m x n), a (m x k), b (k x n)
- `tensor.transpose(t: Vec<f32>, a: Vec<f32>, filas: i32, columnas: i32)` — t (columnas x filas) = a (filas x columnas) transpuesta
- `tensor.exp_f32(x: f32) -> f32` — e elevado a x, calculada en f64 y redondeada a f32 una vez
- `tensor.tanh_f32(x: f32) -> f32` — tanh en f64 a partir de exp, redondeada a f32 al final. Para |x| < 1e-4, tanh(x) = x - x³/3 + ..., y x³/3 ya no cambia un f32: da x (y -0.0 da -0.0).
- `tensor.sigmoid_f32(x: f32) -> f32` — 1 / (1 + e^-x), calculada en f64 y redondeada a f32 una vez
- `tensor.exp_all(v: Vec<f32>)` — v[i] = exp(v[i]), en su lugar
- `tensor.sum_f64(v: Vec<f32>) -> f64` — la suma de todos, en f64 y en orden
- `tensor.max_value(v: Vec<f32>) -> f32` — el mayor (panic si v está vacío)
- `tensor.argmax(v: Vec<f32>) -> i32` — la posición del mayor (el primero, si hay empate)
- `tensor.softmax_rows(v: Vec<f32>, filas: i32, columnas: i32)` — cada fila de v (filas x columnas) pasa a softmax, en su lugar: exp(x - máximo) en f64, sumada en f64 y en orden, y cada número dividido por la suma
- `tensor.rmsnorm_rows(y: Vec<f32>, x: Vec<f32>, g: Vec<f32>, filas: i32, columnas: i32, eps: f64)` — y = x / raíz(media(x²) + eps) * g, por fila; x e y de filas x columnas, g de columnas. y no puede ser el mismo Vec que x (se lee x mientras se escribe y).

## `testing`

un mini framework de pruebas (use "testing").

Tipos: `testing.Test`.

- `testing.new(nombre: str) -> Test` — Un conjunto de pruebas nuevo, sin nada contado.
- `testing.section(t: Test, nombre: str)` — Marca el comienzo de un grupo de pruebas: las fallas de acá en adelante dicen a qué sección pertenecen.
- `testing.check(t: Test, cond: bool, que: str)` — La condición tiene que ser verdadera.
- `testing.check_eq_i32(t: Test, obtenido: i32, esperado: i32, que: str)`
- `testing.check_eq_i64(t: Test, obtenido: i64, esperado: i64, que: str)`
- `testing.check_eq_f64(t: Test, obtenido: f64, esperado: f64, que: str)` — Igualdad exacta de dos f64 (para resultados que tienen que ser exactos; para cuentas con redondeo, afirmar_cerca).
- `testing.check_eq_str(t: Test, obtenido: str, esperado: str, que: str)`
- `testing.check_eq_bool(t: Test, obtenido: bool, esperado: bool, que: str)`
- `testing.check_near(t: Test, obtenido: f64, esperado: f64, tolerancia: f64, que: str)` — |obtenido - esperado| <= tolerancia. Un nan nunca está cerca de nada.
- `testing.total(t: Test) -> i32` — Cuántas pruebas se contaron y cuántas fallaron.
- `testing.failures(t: Test) -> i32`
- `testing.finish(t: Test) -> i32` — Imprime el resumen y devuelve el código de salida: 0 si todo pasó, 1 si no.

## `text`

text (use "text").

Tipos: `text.Digits`.

- `text.substr(s: str, desde: i32, hasta: i32) -> str` — Los caracteres de desde a hasta (sin incluir hasta). Los índices se ajustan al texto, como s[desde:hasta] en Python con índices no negativos.
- `text.join(partes: Vec<str>, sep: str) -> str` — Los textos de la lista con sep entre cada uno (sep.join(partes) de Python). Como toda fn que recibe un Vec, se queda con la lista.
- `text.chars(s: str) -> Vec<str>` — Cada carácter como un texto aparte.
- `text.reverse(s: str) -> str` — Al revés.
- `text.repeat(s: str, n: i32) -> str` — s repetido n veces ("" si n <= 0).
- `text.find_from(s: str, sub: str, desde: i32) -> i32` — La posición de la primera aparición de sub desde la posición desde, o -1 (s.find(sub, desde) de Python, con desde >= 0).
- `text.find(s: str, sub: str) -> i32` — La posición de la primera aparición de sub, o -1 (s.find(sub)).
- `text.rfind(s: str, sub: str) -> i32` — La posición de la última aparición de sub, o -1 (s.rfind(sub)).
- `text.contains(s: str, sub: str) -> bool`
- `text.starts_with(s: str, prefijo: str) -> bool`
- `text.ends_with(s: str, sufijo: str) -> bool`
- `text.count(s: str, sub: str) -> i32` — Cuántas veces aparece sub sin pisarse (s.count(sub); con sub vacío, len + 1).
- `text.replace(s: str, viejo: str, nuevo: str) -> str` — Cada aparición de viejo cambiada por nuevo (s.replace(viejo, nuevo); con viejo vacío, s queda igual).
- `text.split(s: str, sep: str) -> Vec<str>` — Los pedazos entre cada sep (s.split(sep) de Python): "a,,b" da "a", "" y "b"; "" da una lista con "". Un sep vacío es un panic, como en Python.
- `text.split_whitespace(s: str) -> Vec<str>` — Las palabras separadas por espacios, tabs o saltos de línea, sin pedazos vacíos (s.split() de Python).
- `text.lines(s: str) -> Vec<str>` — Las líneas, sin el "\n" ni un "\r" antes de él; un "\n" al final no agrega una línea vacía (como s.splitlines() de Python con "\n" y "\r\n").
- `text.is_space(c: str) -> bool` — Un espacio, un tab, un salto de línea... (los mismos que str.isspace()).
- `text.trim(s: str) -> str` — Sin los espacios del principio y del final (s.strip()).
- `text.trim_start(s: str) -> str` — Sin los espacios del principio (s.lstrip()).
- `text.trim_end(s: str) -> str` — Sin los espacios del final (s.rstrip()).
- `text.pad_left(s: str, ancho: i32, c: str) -> str` — s con relleno a la izquierda hasta tener ancho caracteres (s.rjust(ancho, c)).
- `text.pad_right(s: str, ancho: i32, c: str) -> str` — s con relleno a la derecha hasta tener ancho caracteres (s.ljust(ancho, c)).
- `text.center(s: str, ancho: i32, c: str) -> str` — s centrado en ancho caracteres (s.center(ancho, c): si sobra uno, va a la izquierda cuando ancho es impar, como en Python).
- `text.upper(s: str) -> str` — En mayúsculas, también con tildes y ñ (s.upper(), ver los límites arriba).
- `text.lower(s: str) -> str` — En minúsculas, también con tildes y ñ (s.lower(), ver los límites arriba).
- `text.is_alpha(c: str) -> bool` — Una letra: ASCII, Latin-1 (á, ñ, ü, ç...) o Latin extendido A (ł, ő, š...).
- `text.is_digit(c: str) -> bool` — Un dígito del 0 al 9.
- `text.to_fixed(x: f64, n: i32) -> str` — x con n decimales, redondeado como f"{x:.{n}f}" de Python: to_fixed(2.675, 2) es "2.67" (el f64 de 2.675 es un poco menos), to_fixed(0.125, 2) es "0.12" (empate exacto: al par), to_fixed(-0.001, 2) es "-0.00". nan e inf salen como "nan", "inf" y "-inf". Con n <= 0, sin punto.
- `text.with_thousands(n: i64, sep: str) -> str` — Un entero con separador de miles: with_thousands(1234567, ".") es "1.234.567" (f"{n:,}" de Python con "," cambiada por sep).
- `text.to_fixed_grouped(x: f64, n: i32, sep_miles: str, sep_decimal: str) -> str` — x con n decimales y separador de miles: to_fixed_grouped(1234567.891, 2, ".", ",") es "1.234.567,89" (f"{x:,.{n}f}" de Python, con los separadores elegidos).
- `text.parse_f64(s: str) -> Result<f64>` — Un f64 escrito en texto: "3.25", "-0.5", "1e-3", "6.02E+23", ".5", "7.", "inf", "-inf", "nan" (con espacios alrededor, como float() de Python). Cuando el número es un entero de hasta 15 cifras por 10^k con k entre -22 y 22 (lo de casi todos los archivos de datos: "0.125", "3.25e5", "-12.75") da exactamente el f64 más cercano, igual que float(); si no, puede errar en el último bit.

## `web`

URLs y un cliente HTTP (use "web"). Escrita entera en SCAR, sobre los sockets del lenguaje.

Tipos: `web.Pair`, `web.Url`, `web.StrList`, `web.Params`, `web.Response`, `web.Options`, `web.StatusLine`.

- `web.parse(s: str) -> Result<Url>` — Parte una URL en esquema, autoridad, ruta, consulta y fragmento (urlsplit). Err si hay un [ sin ] o al revés en la autoridad.
- `web.build(u: Url) -> str` — Junta las partes en una URL (urlunsplit): se pierde un ? o un # sin nada detrás.
- `web.host(u: Url) -> str` — El nombre del servidor, en minúsculas y sin los [ ] de una IPv6 (u.hostname de Python). "" si no hay.
- `web.port(u: Url) -> i32` — El puerto: -1 si no hay, -2 si está mal escrito o pasa de 65535 (u.port de Python).
- `web.user(u: Url) -> str`
- `web.password(u: Url) -> str`
- `web.urljoin(base: str, ref: str) -> str` — Resuelve `ref` contra `base` (urljoin): "../z" contra "http://a.cl/x/y.html" da "http://a.cl/z". No separa los ;parámetros de la ruta.
- `web.params() -> Params`
- `web.set(p: Params, nombre: str, valor: str)`
- `web.count(p: Params) -> i32`
- `web.name_at(p: Params, i: i32) -> str`
- `web.value_at(p: Params, i: i32) -> str`
- `web.query_parse(qs: str, conservar_vacios: bool) -> Params` — Los pares nombre=valor de una consulta (parse_qsl). Con `conservar_vacios`, "a=" y "a" dan un par con valor "" (sin eso se saltan).
- `web.query_build(p: Params) -> str` — nombre=valor&nombre=valor con el escape de formularios (urlencode: espacio como +).
- `web.query_value(qs: str, nombre: str, defecto: str) -> str` — El primer valor de `nombre` en una consulta, o `defecto`.
- `web.with_query(url: str, p: Params) -> Result<str>` — Agrega pares a la consulta de una URL: with_query("http://a.cl/x?y=1", p) da "http://a.cl/x?y=1&z=2" si p tiene z=2.
- `web.options() -> Options`
- `web.header(o: Options, nombre: str, valor: str)`
- `web.header_of(r: Response, nombre: str) -> str`
- `web.request(metodo: str, url: str, o: Options, cuerpo: encoding.Bytes) -> Result<Response>` — Un pedido con el método, la URL, las opciones y un cuerpo (bytes; vacío si no hay). Sigue redirecciones y reintenta según `o`. Err solo si no hubo respuesta: un 404 o un 500 llegan como Ok con su código.
- `web.get_with(url: str, o: Options) -> Result<Response>`
- `web.get(url: str) -> Result<Response>`
- `web.post_text(url: str, tipo: str, cuerpo: str, o: Options) -> Result<Response>` — POST de un texto con el Content-Type dado.
- `web.post_json(url: str, doc: json.Doc, o: Options) -> Result<Response>` — POST de un documento de lib/json (Content-Type: application/json).
- `web.post_form(url: str, p: Params, o: Options) -> Result<Response>` — POST de un formulario (application/x-www-form-urlencoded).
- `web.body_text(r: Response) -> Result<str>` — El cuerpo como texto (Err si no es UTF-8).
- `web.json_of(r: Response) -> Result<json.Doc>` — El cuerpo leído como JSON.
- `web.is_success(r: Response) -> bool` — ¿Salió bien (código 200 a 299)?

## `zlib`

comprimir y descomprimir con DEFLATE (use "zlib").

Tipos: `zlib.Bytes`, `zlib.Writer`, `zlib.Tables`, `zlib.Reader`, `zlib.Huff`, `zlib.Output`.

- `zlib.crc32_range(d: Bytes, i: i32, f: i32) -> i32` — CRC-32 (el de zlib, PNG y gzip) de los bytes de d desde i hasta f (sin f), como entero de 32 bits (puede salir negativo). Para sacarlo de un pedazo sin copiarlo (como los chunks de un PNG).
- `zlib.crc32(datos: Vec<i32>) -> i32` — CRC-32 de todos los bytes.
- `zlib.adler32(datos: Vec<i32>) -> i32` — Adler-32 (el del final de un flujo zlib).
- `zlib.deflate(datos: Vec<i32>) -> Vec<i32>` — DEFLATE crudo con LZ77 y Huffman fijo, en un solo bloque.
- `zlib.deflate_stored(datos: Vec<i32>) -> Vec<i32>` — DEFLATE crudo sin comprimir: bloques guardados de hasta 65535 bytes.
- `zlib.compress(datos: Vec<i32>) -> Vec<i32>` — Comprime en formato zlib (encabezado, DEFLATE y Adler-32).
- `zlib.compress_stored(datos: Vec<i32>) -> Vec<i32>` — Formato zlib sin comprimir (bloques guardados).
- `zlib.inflate(datos: Vec<i32>) -> Result<Vec<i32>>` — Descomprime DEFLATE crudo (sin el encabezado de zlib).
- `zlib.decompress(datos: Vec<i32>) -> Result<Vec<i32>>` — Descomprime el formato zlib: comprueba el encabezado y el Adler-32.
