"""Los nombres anteriores, en español, de lo que se escribe en SCAR.

Los nombres de lo que escribe quien programa en SCAR van en inglés (las
palabras clave ya lo estaban). Hasta el 16-12-2026 (SCAR 0.6.0) los anteriores
seguían funcionando con un aviso; desde entonces son nombres desconocidos como
cualquier otro. Estas tablas quedan solo para que el error diga cuál es el
nombre nuevo (`hint`): la pista se agrega a un error que el compilador iba a
dar igual (función no definida, método, tipo o campo que no existe, módulo que
no está), así que nunca cambia lo que hace un programa válido.
"""

import re

from i18n import tr

BUILTINS = {
    "a_texto": "to_str", "compartida_nueva": "shared_new",
    "fijar_nucleo": "pin_core", "fijar_nucleo_libre": "pin_free_core",
    "suma_ciclica": "wrapping_add", "resta_ciclica": "wrapping_sub", "mult_ciclica": "wrapping_mul",
    "bits_unos": "count_ones", "bit_bajo": "trailing_zeros", "bit_alto": "highest_bit",
    "f32_de_bits": "f32_from_bits", "f64_de_bits": "f64_from_bits",
}

# Un método se llama sobre un valor (los nombres de un módulo, `geo.punto`,
# son un Ident calificado, no un MethodCall), así que la tabla no necesita el
# tipo: ningún nombre viejo es de dos tipos con dos nombres nuevos distintos.
METHODS = {
    # Shared
    "leer": "get", "poner": "set", "largo": "len", "clonar": "clone",
    "precargar": "prefetch", "poner_par": "set_pair", "buscar_par": "find_pair",
    # Vec de números
    "suma": "sum", "punto": "dot", "punto_crelu": "dot_crelu", "punto_crelu2": "dot_crelu2",
    "acumular": "accumulate", "acumular_desde": "accumulate_from",
    "acumular_producto": "accumulate_product", "llenar": "fill", "copiar": "copy_from",
    # Listener
    "puerto": "port",
}

TYPE_NAMES = {"Compartida": "Shared"}

# Las librerías de lib/. Por cada una: el nombre nuevo del módulo, el
# de cada cosa pública que declara (fn, struct, enum, variante) y, por struct
# (con su nombre nuevo), el de sus campos. Un `use` con el nombre anterior trae
# la librería nueva y cambia los nombres calificados (`texto.mayusculas` ->
# `text.upper`), con un aviso (modulos._renombradas); un campo anterior
# (`f.anio`) lo cambia el checker, que sabe de qué struct es (campo_nuevo).
LIBRARIES = {
    "texto": ("text", {
        "subtexto": "substr", "unir": "join", "caracteres": "chars", "invertir": "reverse",
        "repetir": "repeat", "buscar_desde": "find_from", "buscar": "find",
        "buscar_ultimo": "rfind", "contiene": "contains", "empieza": "starts_with",
        "termina": "ends_with", "contar": "count", "reemplazar": "replace", "dividir": "split",
        "dividir_espacios": "split_whitespace", "lineas": "lines", "es_espacio": "is_space",
        "recortar": "trim", "recortar_izq": "trim_start", "recortar_der": "trim_end",
        "rellenar_izq": "pad_left", "rellenar_der": "pad_right", "centrar": "center",
        "mayusculas": "upper", "minusculas": "lower", "es_letra": "is_alpha",
        "es_digito": "is_digit", "decimales": "to_fixed", "con_miles": "with_thousands",
        "decimales_miles": "to_fixed_grouped", "a_f64": "parse_f64", "Cifras": "Digits",
    }, {}),
    "fecha": ("date", {
        "Fecha": "Date", "fecha": "new", "es_bisiesto": "is_leap_year",
        "dias_del_mes": "days_in_month", "dias_desde_civil": "days_from_civil",
        "civil_desde_dias": "civil_from_days", "dia_semana": "weekday",
        "dia_del_anio": "day_of_year", "de_segundos": "from_seconds",
        "a_segundos": "to_seconds", "sumar_segundos": "add_seconds", "sumar_dias": "add_days",
        "sumar_meses": "add_months", "diferencia_segundos": "diff_seconds",
        "diferencia_dias": "diff_days", "Zona": "Zone", "fija": "fixed",
        "pascua": "easter_island", "verano_chile": "chile_dst", "desfase": "offset",
        "instante": "instant", "de_iso": "parse_iso", "nombre_dia": "day_name",
        "nombre_mes": "month_name", "formato": "format",
    }, {
        "Date": {"anio": "year", "mes": "month", "dia": "day", "hora": "hour",
                 "minuto": "minute", "segundo": "second"},
        "Zone": {"tipo": "kind", "minutos": "minutes"},
    }),
    "csv": ("csv", {
        "Tabla": "Table", "nueva": "new", "agregar_celda": "add_cell", "cerrar_fila": "end_row",
        "agregar_fila": "add_row", "filas": "rows", "columnas": "columns", "celda": "cell",
        "existe": "has", "indice": "index_of", "dato": "get", "dato_numero": "get_number",
        "numero": "number", "analizar": "parse_bytes", "bytes_de": "to_bytes",
        "analizar_texto": "parse", "bytes_de_archivo": "file_bytes", "leer_archivo": "read_file",
        "escribir_con": "write_with", "escribir": "write", "guardar": "save",
    }, {
        "Table": {"celdas": "cells", "fin": "ends"},
    }),
    "json": ("json", {
        "json_actual": "json_current", "json_espacios": "json_skip_ws", "json_falla": "json_fail",
        "json_cadena": "json_string", "json_hoja": "json_leaf", "json_hijo": "json_child",
        "json_es_numero": "json_is_number", "json_leer": "json_read", "json_hojas": "json_leaves",
        "json_cantidad": "json_count", "json_ruta": "json_path", "json_texto": "json_text",
        "json_buscar": "json_find", "json_numero": "json_number",
        "doc_campo": "doc_field", "doc_nombre": "doc_name", "doc_valor": "doc_value",
        "doc_tipo": "doc_kind", "doc_vacio": "doc_empty", "doc_nodo": "doc_node",
        "doc_enganchar": "doc_attach", "arbol_valor": "tree_value",
        "analizar": "parse_bytes", "bytes_de": "to_bytes", "analizar_texto": "parse",
        "elemento": "element", "hijo": "child", "nodo": "node", "existe": "has", "tipo": "kind",
        "texto": "get_str", "texto_o": "get_str_or", "numero": "get_number",
        "numero_o": "get_number_or", "entero": "get_int", "booleano": "get_bool",
        "largo": "length", "clave": "key", "nuevo_objeto": "new_object",
        "nuevo_arreglo": "new_array", "poner_texto": "set_str", "poner_numero": "set_number",
        "poner_entero": "set_int", "poner_numero_texto": "set_number_str", "poner_bool": "set_bool",
        "poner_nulo": "set_null", "poner_objeto": "set_object", "poner_arreglo": "set_array",
        "agregar_texto": "push_str", "agregar_numero": "push_number", "agregar_entero": "push_int",
        "agregar_numero_texto": "push_number_str", "agregar_bool": "push_bool",
        "agregar_nulo": "push_null", "agregar_objeto": "push_object", "agregar_arreglo": "push_array",
        "Salida": "Output", "entrecomillar": "quote", "entrecomillar_ascii": "quote_ascii",
        "escribir": "write", "escribir_ascii": "write_ascii", "escribir_bonito": "write_pretty",
        "escribir_nodo": "write_node", "bytes_de_archivo": "file_bytes", "leer_archivo": "read_file",
    }, {
        "Json": {"rutas": "paths", "valores": "values"},
        "Doc": {"tipo": "kinds", "nombre": "names", "valor": "values", "primero": "first",
                "ultimo": "last", "siguiente": "next", "cuenta": "count"},
        "Output": {"partes": "parts"},
    }),
    "config": ("config", {
        "entero_de": "int_or", "decimal_de": "float_or", "booleano_de": "bool_or",
        "Sal": "Out", "guardar": "save", "leer_ini": "parse_ini", "leer_ini_archivo": "read_ini_file",
        "ini_tiene": "ini_has", "ini_texto": "ini_str", "ini_entero": "ini_int",
        "ini_decimal": "ini_float", "ini_booleano": "ini_bool", "ini_secciones": "ini_sections",
        "ini_claves": "ini_keys", "escribir_ini": "write_ini", "leer_lineas": "parse_lines",
        "leer_lineas_archivo": "read_lines_file", "ultima": "last", "todas": "all",
        "campo": "field", "escribir_lineas": "write_lines", "Clave": "Key",
        "leer_toml": "parse_toml", "leer_toml_archivo": "read_toml_file", "escribir_toml": "write_toml",
    }, {
        "Out": {"partes": "parts", "escrito": "written"},
    }),
    "colecciones": ("collections", {
        "Pila": "Stack", "pila": "stack", "apilar": "push", "desapilar": "pop", "tope": "peek",
        "pila_largo": "stack_len", "pila_vacia": "stack_empty",
        "Cola": "Queue", "cola": "queue", "encolar": "enqueue", "desencolar": "dequeue",
        "frente": "front", "cola_largo": "queue_len", "cola_vacia": "queue_empty",
        "comparar": "compare", "menor_texto": "str_less",
        "Mapa": "Dict", "mapa": "dict", "poner": "set", "obtener": "get", "contiene": "contains",
        "quitar": "remove", "sumar": "add_to", "largo": "size", "clave": "key", "valor": "value",
        "claves": "keys",
        "MapaEnt": "IntDict", "mapa_ent": "int_dict", "poner_ent": "set_int", "obtener_ent": "get_int",
        "contiene_ent": "contains_int", "quitar_ent": "remove_int", "sumar_ent": "add_to_int",
        "largo_ent": "size_int", "clave_ent": "key_int", "valor_ent": "value_int",
        "claves_ent": "keys_int",
        "Conjunto": "Set", "conjunto": "new_set", "agregar": "insert", "tiene": "has",
        "sacar": "discard", "cardinal": "cardinality", "elemento": "item", "union": "union",
        "interseccion": "intersection", "diferencia": "difference",
        "ConjuntoEnt": "IntSet", "conjunto_ent": "new_int_set", "agregar_ent": "insert_int",
        "tiene_ent": "has_int", "sacar_ent": "discard_int", "cardinal_ent": "cardinality_int",
        "elemento_ent": "item_int", "union_ent": "union_int", "interseccion_ent": "intersection_int",
        "diferencia_ent": "difference_int",
        "Tramo": "Span", "ordenar": "sort", "ordenar_desc": "sort_desc", "ordenar_textos": "sort_strs",
        "ordenar_por": "sort_by",
    }, {
        "Queue": {"entrada": "inbox", "salida": "outbox"},
        "Dict": {"claves": "keys", "valores": "values", "vivo": "alive", "sig": "next",
                 "cubetas": "buckets", "cuantos": "count"},
        "IntDict": {"claves": "keys", "valores": "values", "vivo": "alive", "sig": "next",
                    "cubetas": "buckets", "cuantos": "count"},
    }),
    "mate": ("math", {
        "radianes": "radians", "grados": "degrees", "recortar": "clamp", "interpolar": "lerp",
        "signo": "sign",
        "v2_suma": "v2_add", "v2_resta": "v2_sub", "v2_escala": "v2_scale", "v2_punto": "v2_dot",
        "v2_cruz": "v2_cross", "v2_largo": "v2_len", "v2_normalizar": "v2_normalize",
        "v2_interpolar": "v2_lerp", "v2_rotar": "v2_rotate",
        "v3_suma": "v3_add", "v3_resta": "v3_sub", "v3_escala": "v3_scale", "v3_negar": "v3_neg",
        "v3_punto": "v3_dot", "v3_cruz": "v3_cross", "v3_largo": "v3_len",
        "v3_distancia": "v3_distance", "v3_normalizar": "v3_normalize", "v3_interpolar": "v3_lerp",
        "v4_punto": "v4_point", "v4_direccion": "v4_direction", "v4_suma": "v4_add",
        "v4_resta": "v4_sub", "v4_escala": "v4_scale", "v4_punto_prod": "v4_dot",
        "v4_largo": "v4_len", "v4_a_v3": "v4_to_v3",
        "m4_ceros": "m4_zeros", "m4_identidad": "m4_identity", "m4_de_filas": "m4_from_rows",
        "m4_copia": "m4_copy", "m4_producto": "m4_mul", "m4_por_v4": "m4_mul_v4",
        "m4_punto": "m4_point", "m4_direccion": "m4_direction", "m4_transpuesta": "m4_transpose",
        "Menores4": "Minors4", "m4_determinante": "m4_determinant", "m4_inversa": "m4_inverse",
        "m4_traslacion": "m4_translation", "m4_escala": "m4_scale", "m4_rotacion_x": "m4_rotation_x",
        "m4_rotacion_y": "m4_rotation_y", "m4_rotacion_z": "m4_rotation_z", "m4_rotacion": "m4_rotation",
        "m4_perspectiva": "m4_perspective", "m4_ortografica": "m4_orthographic",
        "m4_mirar_a": "m4_look_at",
        "Cuat": "Quat", "cuat": "quat", "c_identidad": "q_identity",
        "c_desde_eje_angulo": "q_from_axis_angle", "c_producto": "q_mul", "c_conjugado": "q_conjugate",
        "c_punto": "q_dot", "c_largo": "q_len", "c_normalizar": "q_normalize", "c_a_m4": "q_to_m4",
        "c_rotar_v3": "q_rotate_v3", "c_slerp": "q_slerp",
        "Azar": "Rng", "azar": "rng", "azar_siguiente": "rng_next", "azar_uniforme": "rng_uniform",
        "azar_entre": "rng_range", "azar_entero": "rng_int", "azar_normal": "rng_normal",
    }, {
        "Rng": {"estado": "state"},
    }),
    "estadistica": ("stats", {
        "Serie": "Series", "serie": "series", "nueva": "new", "agregar": "push",
        "cantidad": "count", "dato": "get", "ordenada": "sorted", "suma": "sum", "media": "mean",
        "minimo": "minimum", "maximo": "maximum", "rango": "spread", "mediana": "median",
        "moda": "mode", "varianza": "variance", "varianza_poblacion": "pvariance",
        "desviacion": "stdev", "desviacion_poblacion": "pstdev", "coeficiente_variacion": "cv",
        "cuantil": "quantile", "cuantil_ordenado": "quantile_sorted", "percentil": "percentile",
        "covarianza": "covariance", "correlacion": "correlation", "Par": "Pair", "rangos": "ranks",
        "correlacion_spearman": "spearman", "Recta": "Line", "regresion_lineal": "linear_regression",
        "predecir": "predict", "Matriz": "Matrix", "minimos_cuadrados": "least_squares",
        "ajustar_polinomio": "polyfit", "evaluar_polinomio": "polyval", "bordes": "bin_edges",
        "histograma": "histogram", "movil_media": "rolling_mean", "movil_desviacion": "rolling_stdev",
        "movil_percentil": "rolling_percentile", "movil_mediana": "rolling_median",
        "acumulada": "cumsum", "normalizar": "normalize",
    }, {
        "Pair": {"valor": "value"},
        "Line": {"pendiente": "slope", "intercepto": "intercept"},
        "Matrix": {"filas": "rows"},
    }),
    "algebra": ("algebra", {
        "Matriz": "Matrix", "matriz": "matrix", "identidad": "identity", "filas": "rows",
        "columnas": "cols", "poner": "set", "copia": "copy", "desde_texto": "from_str",
        "a_texto_mat": "format_matrix", "decimales": "to_fixed", "suma": "add", "resta": "sub",
        "escala": "scale", "producto": "mul", "transpuesta": "transpose", "traza": "trace",
        "norma": "norm", "iguales_casi": "allclose", "determinante": "det", "resolver": "solve",
        "inversa": "inv", "rango": "rank", "minimos_cuadrados": "lstsq", "Propios": "Eigen",
        "propios": "eig",
    }, {
        "Matrix": {"filas": "rows"},
        "Eigen": {"valores": "values", "vectores": "vectors"},
    }),
    "senal": ("signal", {
        "Complejos": "Complex", "Filtro": "Filter", "Espectro": "Spectrum",
        "complejos_ceros": "complex_zeros", "largo_c": "complex_len", "parte_real": "real",
        "parte_imag": "imag", "fft_c": "fft_complex", "magnitud": "magnitude", "fase": "phase",
        "frecuencias": "fftfreq", "frecuencias_r": "rfftfreq", "convolucion": "convolve",
        "convolucion_fft": "fftconvolve", "correlacion_cruzada": "correlate", "ventana": "window",
        "ventana_kaiser": "kaiser", "fir": "firwin", "fir_pasabajo": "fir_lowpass",
        "fir_pasaalto": "fir_highpass", "fir_pasabanda": "fir_bandpass",
        "fir_rechazabanda": "fir_bandstop", "filtro": "filter", "estado_inicial": "lfilter_zi",
        "aplicar_con": "lfilter_with", "aplicar": "lfilter", "ganancia": "gain",
        "periodograma": "periodogram", "remuestrear": "resample", "remuestrear_poly": "resample_poly",
    }, {}),
    "codigos": ("encoding", {
        "Datos": "Bytes", "datos": "bytes", "vacio": "empty", "largo": "size", "agregar": "push",
        "copia": "copy", "unir": "concat", "son_iguales": "equal", "de_texto": "encode",
        "a_cadena": "decode", "de_archivo": "read_file", "aleatorios": "random", "de_hex": "from_hex",
        "de_base64": "from_base64", "de_base64_url": "from_base64_url", "Estado": "State",
        "resumen": "digest", "uuid4_de": "uuid4_from", "url_codificar": "url_encode",
        "url_decodificar": "url_decode",
    }, {}),
    "patron": ("regex", {
        "Patron": "Regex", "Coincidencia": "Match", "Texto": "Subject", "compilar_con": "compile_with",
        "compilar": "compile", "num_grupos": "group_count", "fuente": "source",
        "indice_grupo": "group_index", "nombre_grupo": "group_name", "Maq": "Vm", "hay": "found",
        "inicio": "start", "fin": "end", "inicio_grupo": "group_start", "fin_grupo": "group_end",
        "hay_grupo": "has_group", "grupo": "group", "grupo_nombre": "group_by_name",
        "texto_de": "matched", "buscar": "search", "buscar_desde": "search_from",
        "al_inicio": "match_start", "completo": "fullmatch", "coincide": "matches",
        "Calces": "Matches", "todas": "finditer", "encontrar": "findall", "contar": "count",
        "Plantilla": "Template", "reemplazar_n": "sub_n", "reemplazar": "sub",
        "reemplazar_texto_n": "sub_literal_n", "reemplazar_texto": "sub_literal",
        "dividir_n": "split_n", "dividir": "split", "escapar": "escape",
        "desensamblar": "disassemble",
    }, {
        "Regex": {"fuente": "source", "ngrupos": "ngroups", "nombres": "names",
                  "cl_ini": "cl_start", "cl_fin": "cl_end", "it_tipo": "it_kind"},
        "Vm": {"marca": "mark", "mejor": "best", "cabeza": "head", "nsig": "nnext"},
    }),
    "colores": ("colors", {
        "canal_r": "red", "canal_g": "green", "canal_b": "blue", "canal_a": "alpha",
        "a_gui": "to_gui", "de_gui": "from_gui", "a_hex": "to_hex", "a_hex_a": "to_hex_alpha",
        "de_hex": "from_hex", "a_hsv": "to_hsv", "de_hsv": "from_hsv", "de_hsv_a": "from_hsv_alpha",
        "a_hsl": "to_hsl", "de_hsl": "from_hsl", "de_hsl_a": "from_hsl_alpha", "a_lab": "to_lab",
        "de_lab": "from_lab", "de_lab_a": "from_lab_alpha", "a_oklab": "to_oklab",
        "de_oklab": "from_oklab", "de_oklab_a": "from_oklab_alpha", "mezclar": "mix",
        "mezclar_oklab": "mix_oklab", "aclarar": "lighten", "oscurecer": "darken",
        "saturar": "saturate", "girar_tono": "rotate_hue", "complementario": "complement",
        "invertir": "invert", "luminancia": "luminance", "gris": "grayscale",
        "contraste": "contrast_ratio", "texto_sobre": "text_on", "mate_pi": "pi",
        "simular": "simulate", "Lista": "List", "lista": "list", "lista_agregar": "list_push",
        "lista_largo": "list_len", "lista_color": "list_get", "degradado": "gradient",
        "paleta_n": "palette_n", "con_nombre": "named", "cantidad_nombres": "name_count",
        "nombre_en": "name_at", "color_en": "color_at", "nombre_mas_cercano": "nearest_name",
        "Paleta": "Palette", "Mapa": "Colormap", "paleta": "palette", "paleta_largo": "palette_len",
        "paleta_color": "palette_color", "cantidad_paletas": "palette_count",
        "nombre_paleta": "palette_name", "mapa": "colormap", "mapa_en": "colormap_at",
        "cantidad_mapas": "colormap_count", "nombre_mapa": "colormap_name",
    }, {}),
    "ansi": ("ansi", {
        "reiniciar": "reset", "rgb_de_16": "rgb_from_16", "rgb_de_256": "rgb_from_256",
        "a_256": "to_256", "a_16": "to_16", "pintar": "paint", "pintar_fondo": "paint_bg",
        "pintar_256": "paint_256", "pintar_16": "paint_16", "negrita": "bold", "tenue": "dim",
        "cursiva": "italic", "subrayado": "underline", "invertido": "reverse", "tachado": "strike",
        "degradado_texto": "gradient_text", "barra": "bar", "quitar": "strip",
        "largo_visible": "visible_len", "rellenar_der": "pad_right",
    }, {}),
    "tablero": ("dashboard", {
        "azul": "blue", "verde": "green", "ambar": "amber", "rojo": "red", "violeta": "violet",
        "gris": "gray", "fraccion": "fraction", "estado": "status", "color_estado": "status_color",
        "compacto": "compact", "ancho_celda": "cell_width", "arco_x": "arc_x", "arco_y": "arc_y",
        "mezclar": "mix", "sobre": "text_on", "tarjeta": "card", "tarjeta_delta": "card_delta",
        "medidor": "gauge", "nivel": "level", "semaforo": "traffic_light", "mini_lineas": "sparkline",
        "boton_grande": "big_button", "interruptor": "toggle", "encabezado": "header",
    }, {}),
    "lienzo": ("canvas", {
        "Lienzo": "Canvas", "color_a": "color_alpha", "canal_r": "channel_r",
        "canal_g": "channel_g", "canal_b": "channel_b", "canal_a": "channel_a", "negro": "black",
        "blanco": "white", "rojo": "red", "verde": "green", "azul": "blue", "amarillo": "yellow",
        "gris": "gray", "transparente": "transparent", "mezclar": "blend", "nuevo": "new",
        "ancho": "width", "alto": "height", "limpiar": "clear", "adentro": "in_bounds",
        "leer": "get", "poner": "set", "pintar": "paint", "suma": "checksum", "Marcas": "Marks",
        "linea": "line", "rect_lleno": "fill_rect", "circulo": "circle",
        "circulo_lleno": "fill_circle", "poligono": "polygon", "poligono_lleno": "fill_polygon",
        "triangulo": "triangle", "triangulo_lleno": "fill_triangle", "copiar": "blit",
        "texto_escala": "draw_text_scaled", "texto": "draw_text", "ancho_texto": "text_width",
    }, {
        "Canvas": {"ancho": "width", "alto": "height", "pixeles": "pixels", "fuente": "font"},
        "Marks": {"activa": "active"},
    }),
    "zlib": ("zlib", {
        "crc32_parte": "crc32_range", "deflate_guardado": "deflate_stored",
        "comprimir": "compress", "comprimir_guardado": "compress_stored",
        "descomprimir": "decompress", "Escritor": "Writer", "Tablas": "Tables",
        "Lector": "Reader", "Salida": "Output",
    }, {
        "Writer": {"acum": "acc"},
        "Tables": {"base_largo": "len_base", "extra_largo": "len_extra",
                   "base_dist": "dist_base", "extra_dist": "dist_extra"},
        "Reader": {"acum": "acc"},
        "Huff": {"cuenta": "counts", "simbolo": "symbols"},
    }),
    "buffer": ("buffer", {
        "n_lineas": "line_count", "linea": "line", "contenido": "content", "nuevo": "new",
        "poner": "set_text", "marcar_guardado": "mark_saved", "hay_sel": "has_sel",
        "sel_f1": "sel_row1", "sel_c1": "sel_col1", "sel_f2": "sel_row2", "sel_c2": "sel_col2",
        "sel_texto": "sel_text", "mover_a": "move_to", "izquierda": "left", "derecha": "right",
        "arriba": "up", "abajo": "down", "pagina": "page", "inicio": "home", "fin": "end",
        "seleccionar_todo": "select_all", "seleccionar_palabra": "select_word",
        "insertar": "insert", "escribir": "type_text", "pegar": "paste",
        "borrar_sel": "delete_sel", "borrar_atras": "backspace",
        "borrar_adelante": "delete_forward", "deshacer": "undo", "rehacer": "redo",
        "buscar": "find", "reemplazar_todo": "replace_all", "ajustar": "wrap",
        "ir_a_linea": "goto_line", "clases": "char_classes", "poner_bytes": "set_bytes",
        "cerrar_pares": "auto_pairs", "comentar": "toggle_comment", "duplicar": "duplicate",
        "Pareja": "Pair", "pareja": "matching_pair", "Historial": "History",
        "historial_vacio": "empty_history", "historial": "history",
        "poner_historial": "set_history",
    }, {
        "Buffer": {"lineas": "lines", "fila": "row", "af": "anchor_row", "ac": "anchor_col",
                   "sucio": "dirty", "cambios": "changes", "mover": "moved", "tipo": "last_op",
                   "uf": "u_row", "uc": "u_col", "rf": "r_row", "rc": "r_col",
                   "pares": "auto_pairs"},
        "Pair": {"hay": "found", "f0": "row0", "c0": "col0", "f1": "row1", "c1": "col1"},
        "History": {"uf": "u_row", "uc": "u_col", "rf": "r_row", "rc": "r_col"},
    }),
    "prueba": ("testing", {
        "Prueba": "Test", "nueva": "new", "seccion": "section", "afirmar": "check",
        "afirmar_igual_i32": "check_eq_i32", "afirmar_igual_i64": "check_eq_i64",
        "afirmar_igual_f64": "check_eq_f64", "afirmar_igual_str": "check_eq_str",
        "afirmar_igual_bool": "check_eq_bool", "afirmar_cerca": "check_near",
        "fallas": "failures", "terminar": "finish",
    }, {
        "Test": {"nombre": "name", "fallas": "failures", "seccion": "section"},
    }),
    "grafos": ("graph", {
        "Grafo": "Graph", "grafo": "graph", "agregar_nodo": "add_node", "nodos": "nodes",
        "aristas": "edges", "arista": "edge", "arista_desde": "edge_from",
        "arista_hasta": "edge_to", "arista_peso": "edge_weight", "vecinos": "neighbors",
        "recorrido_ancho": "bfs_order", "recorrido_profundo": "dfs_order",
        "componentes": "components", "cantidad_componentes": "component_count",
        "Conjuntos": "DisjointSets", "orden_topologico": "topo_sort", "Monticulo": "Heap",
        "Caminos": "Paths", "alcanza": "reaches", "distancia": "distance", "camino": "path",
        "arbol_minimo": "min_spanning_tree", "peso_total": "total_weight", "Grilla": "Grid",
        "grilla": "grid", "pared": "wall", "quitar_pared": "remove_wall", "libre": "is_free",
        "casilla_x": "cell_x", "casilla_y": "cell_y", "a_estrella": "a_star", "costo": "cost",
    }, {
        "Graph": {"dirigido": "directed", "desde": "src", "hasta": "dst", "peso": "weight",
                  "primero": "first", "ultimo": "last", "arco_sig": "arc_next",
                  "arco_dest": "arc_dest", "arco_arista": "arc_edge"},
        "DisjointSets": {"padre": "parent"},
        "Heap": {"clave": "key", "orden": "order", "valor": "value", "contador": "counter"},
        "Paths": {"origen": "source", "previo": "prev", "llega": "reached"},
        "Grid": {"ancho": "width", "alto": "height", "muro": "walls"},
    }),
    "fisica": ("physics", {
        "Mundo": "World", "mundo": "world", "circulo": "circle", "caja": "box",
        "cuerpos": "bodies", "posicion": "set_position", "velocidad": "set_velocity",
        "restitucion": "set_restitution", "friccion": "set_friction", "masa": "mass",
        "energia_cinetica": "kinetic_energy", "Contacto": "Contact", "paso": "step",
        "se_tocan": "touching", "impulso": "impulse", "cuerpo_en": "body_at",
        "contactos_de": "contacts_of", "Rayo": "Ray", "rayo": "raycast",
    }, {
        "World": {"forma": "shape", "inv_masa": "inv_mass", "choques": "contacts"},
        "Ray": {"cuerpo": "body"},
    }),
    "autodiff": ("autodiff", {
        "Cinta": "Tape", "cinta": "tape", "limpiar": "clear", "largo": "size", "valor": "value",
        "gradiente": "grad", "constante": "constant", "suma": "add", "resta": "sub",
        "escalar": "scale", "cuadrado": "square", "exponencial": "exponential",
        "logaritmo": "logarithm", "sigmoide": "sigmoid", "derivar": "backward",
        "CintaV": "TapeV", "cinta_v": "tape_v", "v_limpiar": "v_clear", "v_reiniciar": "v_reset",
        "v_largo": "v_size", "v_matriz": "v_matrix", "v_constante": "v_constant",
        "v_parametro": "v_param", "v_valor": "v_value", "v_gradiente": "v_grad",
        "v_valor_en": "v_value_at", "v_gradiente_en": "v_grad_at", "v_copia": "v_copy",
        "v_suma": "v_add", "v_resta": "v_sub", "v_escalar": "v_scale",
        "v_sigmoide": "v_sigmoid", "v_total": "v_sum", "v_punto": "v_dot", "v_ecm": "v_mse",
        "v_derivar": "v_backward", "v_paso": "v_step", "v_aprender": "v_learn",
    }, {
        "Tape": {"valores": "values", "izq": "lhs", "der": "rhs", "fijos": "consts"},
        "TapeV": {"valores": "values", "izq": "lhs", "der": "rhs", "filas": "rows",
                  "fijos": "consts", "parametros": "params", "dif_op": "def_op",
                  "dif_g": "def_g", "dif_x": "def_x", "fila": "scratch"},
    }),
    "tensor": ("tensor", {
        "producto": "matmul", "transponer": "transpose", "sigmoide_f32": "sigmoid_f32",
        "exp_todo": "exp_all", "suma_f64": "sum_f64", "maximo": "max_value",
        "posicion_maximo": "argmax", "softmax_filas": "softmax_rows",
        "rmsnorm_filas": "rmsnorm_rows",
    }, {}),
    "neuronalgames": ("neuronalgames", {
        "Red": "Net", "lineal": "linear", "sigmoide": "sigmoid", "red": "net", "capa": "layer",
        "momento": "momentum", "mezclar": "shuffle", "salidas": "outputs", "entradas": "inputs",
        "parametros": "param_count", "peso": "weight", "poner_peso": "set_weight",
        "sesgo": "bias", "poner_sesgo": "set_bias", "pesos_totales": "weight_count",
        "sesgos_totales": "bias_count", "entrada": "set_input", "calcular": "forward",
        "salida": "output", "mayor_salida": "best_output", "Datos": "Dataset",
        "datos": "dataset", "ejemplo": "example", "ejemplo_entrada": "example_input",
        "ejemplo_salida": "example_output", "ejemplos": "example_count", "entrenar": "train",
        "aciertos": "accuracy", "copiar": "copy", "mutar": "mutate", "cruzar": "crossover",
        "a_texto_red": "to_text", "Lector": "Reader", "desde_texto": "from_text",
    }, {
        "Net": {"entradas": "inputs", "tam": "sizes", "act": "acts", "pesos": "weights",
                "sesgos": "biases", "momento": "momentum", "mezclar": "shuffle", "azar": "rng"},
        "Dataset": {"n_ent": "n_in", "n_sal": "n_out"},
    }),
    "animacion": ("animation", {
        "lineal": "linear", "entrada_cuad": "ease_in_quad", "salida_cuad": "ease_out_quad",
        "entrada_salida_cuad": "ease_in_out_quad", "entrada_cubica": "ease_in_cubic",
        "salida_cubica": "ease_out_cubic", "entrada_salida_cubica": "ease_in_out_cubic",
        "entrada_cuarta": "ease_in_quart", "salida_cuarta": "ease_out_quart",
        "entrada_salida_cuarta": "ease_in_out_quart", "suave": "smoothstep",
        "mas_suave": "smootherstep", "rebote": "ease_out_bounce",
        "entrada_rebote": "ease_in_bounce", "entrada_retroceso": "ease_in_back",
        "salida_retroceso": "ease_out_back", "entrada_salida_retroceso": "ease_in_out_back",
        "suave_en": "ease", "entre": "interpolate", "repetir": "repeat",
        "ida_vuelta": "ping_pong", "reiniciar": "reset", "avanzar": "advance",
        "progreso": "progress", "valor": "value", "terminado": "finished",
    }, {
        "Tween": {"desde": "start", "hasta": "end", "duracion": "duration", "curva": "curve",
                  "repite": "repeats", "ida_y_vuelta": "ping_pong", "vueltas": "laps"},
    }),
    "gui": ("gui", {
        "aclarar": "lighten", "ventana": "window", "claro": "light_theme",
        "oscuro": "dark_theme", "acento": "accent", "abierta": "is_open", "margen": "padding",
        "preguntar_al_cerrar": "confirm_close", "pidio_cerrar": "close_requested",
        "olvidar_cierre": "cancel_close", "cerrar": "close", "fila": "row",
        "fin_fila": "end_row", "ancho_libre": "free_width", "columna": "column",
        "fin_columnas": "end_columns", "espacio": "space", "separador": "separator",
        "texto": "label", "texto_tenue": "label_dim", "titulo": "heading",
        "subtitulo": "subheading", "texto_color": "label_color", "etiqueta": "badge",
        "parrafo": "paragraph", "boton": "button", "casilla": "checkbox",
        "campo": "text_field", "campo_largo": "text_field_wide", "deslizador": "slider",
        "opciones": "radio", "pestanas": "tabs", "pestanas_cerrables": "closable_tabs",
        "pestana_cerrada": "closed_tab", "menu_nuevo": "menu_new", "menu_agregar": "menu_add",
        "menu_de": "menu_of", "item_de": "item_of", "menu_cerrar": "menu_close",
        "menu_barra": "menu_bar", "menu_desplegable": "menu_dropdown", "Lista": "List",
        "lista_nueva": "list_new", "lista_agregar": "list_add", "lista_vaciar": "list_clear",
        "lista": "list_box", "progreso": "progress_bar", "decimales": "decimals",
        "Serie": "Series", "serie": "series", "agregar": "series_add", "barras": "bar_chart",
        "lineas": "line_chart", "Lienzo": "Area", "lienzo": "area", "pintar": "fill",
        "trazo": "line", "rotular": "draw_text", "reservar": "reserve", "circulo": "circle",
        "marco": "frame", "alto_texto": "text_height", "ancho_texto": "text_width",
        "encima": "hovered", "apretado_en": "pressed_in", "soltado": "released",
        "escrito": "typed", "pieza_id": "widget_id", "recortar": "clip",
        "sin_recortar": "unclip", "rueda": "wheel", "raton_x": "mouse_x",
        "raton_y": "mouse_y", "raton_abajo": "mouse_down", "tecla": "key",
        "tecla_pulsada": "key_raw", "clic_en": "clicked_in", "Onda": "Wave",
        "onda_nueva": "wave_new", "onda_nivel": "wave_level", "onda_agregar": "wave_add",
        "onda_valor": "wave_value", "onda_marcada": "wave_marked", "onda_pico": "wave_peak",
        "onda": "wave", "zoom_nuevo": "zoom_new", "zoom_reiniciar": "zoom_reset",
        "zoom_activo": "zoom_active", "zoom_desde": "zoom_from", "zoom_hasta": "zoom_to",
        "zoom_inicio": "zoom_start", "zoom_fin": "zoom_end", "onda_zoom": "wave_zoom",
        "eje": "axis", "paso_eje": "axis_step", "Tabla": "Table", "tabla_nueva": "table_new",
        "tabla_fila": "table_row", "tabla_color": "table_color",
        "tabla_vaciar": "table_clear", "tabla": "table",
    }, {
        "Ui": {"ancho": "width", "alto": "height", "abierta_ya": "opened", "cuadro": "frame",
               "en_fila": "in_row", "fila_x": "row_x", "fila_alto": "row_height",
               "en_columna": "in_column", "col_ancho": "col_width", "col_fondo": "col_bottom",
               "recortado": "clipped", "activo": "active", "pestana_cerrada": "closed_tab",
               "foco": "focus", "margen": "padding", "preguntar_cierre": "confirm_close",
               "cierre_pedido": "close_requested", "c_fondo": "c_bg", "c_texto": "c_text",
               "c_tenue": "c_dim", "c_acento": "c_accent", "c_sobre_acento": "c_on_accent",
               "c_borde": "c_border", "c_bien": "c_ok", "c_aviso": "c_warn", "c_mal": "c_bad"},
        "Series": {"valores": "values"},
        "List": {"desde": "offset", "arrastrando": "dragging"},
        "Wave": {"valores": "values", "marcas": "marks", "centrada": "centered",
                 "maximo": "max_v", "umbral": "threshold"},
        "Zoom": {"centro": "center", "maximo": "max_v", "arrastrando": "dragging",
                 "ultimo_x": "last_x", "cuadro": "frame"},
        "Table": {"titulos": "titles", "columnas": "columns", "celdas": "cells",
                  "colores": "colors"},
        "Area": {"ancho": "width", "alto": "height"},
        "Menu": {"titulos": "titles", "abierto": "open_index"},
    }),
    "editor": ("editor", {
        "nuevo": "new", "enfocar": "focus", "marcar_linea": "mark_line",
        "limpiar_errores": "clear_errors", "agregar_error": "add_error",
        "cerrar_pares": "auto_pairs", "comentar": "toggle_comment", "duplicar": "duplicate",
        "ir_a_linea": "goto_line", "mostrar_cursor": "show_cursor", "solo_lectura": "read_only",
        "numeros": "line_numbers", "colorear": "highlight", "modificadores": "modifiers",
        "seleccionar_todo": "select_all", "copiar": "copy", "cortar": "cut", "pegar": "paste",
        "deshacer": "undo", "rehacer": "redo", "tamano": "font_size", "dibujar": "draw",
    }, {
        "Editor": {"desde": "top", "izq": "scroll_x", "tam": "size", "pedir_foco": "want_focus",
                   "arrastrando": "dragging", "arrastrando_barra": "dragging_bar",
                   "clic_cuadro": "click_frame", "clic_fila": "click_row",
                   "clic_col": "click_col", "toque": "touch_frame", "marca": "mark",
                   "centrar": "center", "visibles": "visible", "solo_lectura": "read_only",
                   "numeros": "line_numbers", "colorear": "highlight", "errores": "errors",
                   "parejas": "pairs"},
    }),
    "pantalla": ("screen", {"mostrar": "show", "mostrar_en": "show_at"}, {}),
    "parlante": ("speaker", {
        "sonar": "play", "pendientes": "pending", "sonando": "playing", "esperar": "wait",
        "callar": "stop",
    }, {}),
    "juego": ("game", {
        "Reloj": "Clock", "reloj": "clock", "reloj_fijo": "fixed_clock",
        "reloj_maximo": "clock_max_steps", "avanzar": "advance", "alfa": "alpha",
        "ahora": "now_ms", "pasos": "steps", "pasos_ahora": "steps_now", "Entrada": "Input",
        "entrada": "input", "siguiente": "next_step", "fijar": "set_key", "leer": "poll",
        "sostenida": "held", "apretada": "pressed", "soltada": "released", "eje": "axis",
        "Hoja": "Sheet", "hoja": "sheet", "hoja_png": "sheet_png", "cuadros": "frame_count",
        "dibujar": "draw", "dibujar_espejo": "draw_mirrored", "Animacion": "Anim",
        "una_vez": "once", "repetir": "looped", "ida_y_vuelta": "ping_pong",
        "animacion": "anim", "cuadro": "frame", "terminada": "finished",
        "duracion": "duration", "Mapa": "TileMap", "mapa": "tilemap",
        "mapa_texto": "tilemap_text", "celda": "cell", "poner": "set_cell",
        "mapa_fuera": "set_outside", "solida": "solid", "ancho_mundo": "world_width",
        "alto_mundo": "world_height", "dibujar_mapa": "draw_map", "caja_toca": "boxes_overlap",
        "pisa": "overlaps_solid", "Cuerpo": "Body", "cuerpo": "body", "mover": "move_body",
        "sobre_suelo": "on_ground", "Camara": "Camera", "camara": "camera",
        "mirar": "look_at", "centrar": "center_on", "suavizar": "follow",
        "pantalla_x": "screen_x", "pantalla_y": "screen_y", "mundo_x": "world_x",
        "mundo_y": "world_y",
    }, {
        "Clock": {"acum": "acc", "maximo": "max_steps", "ultimo": "last", "empezo": "started",
                  "fijo": "fixed"},
        "Input": {"codigos": "codes", "ahora": "now", "antes": "prev"},
        "Sheet": {"filas": "rows"},
        "Anim": {"primero": "first", "cantidad": "count", "modo": "mode"},
        "TileMap": {"filas": "rows", "tam": "size", "fuera": "outside", "celdas": "cells"},
        "Body": {"suelo": "on_floor", "techo": "hit_ceiling", "pared": "hit_wall"},
        "Camera": {"ancho": "width", "alto": "height", "mundo_w": "world_w",
                   "mundo_h": "world_h"},
    }),
    "motor3d": ("engine3d", {
        "Malla": "Mesh", "malla": "mesh", "vertice": "vertex", "triangulo": "triangle",
        "triangulos": "triangles", "cubo": "cube", "esfera": "sphere",
        "calcular_normales": "compute_normals", "de_obj": "from_obj", "Camara": "Camera",
        "camara": "camera", "Luz": "Light", "luz": "light", "plano": "flat",
        "alambre": "wireframe", "Destino": "Target", "nuevo": "new", "limpiar": "clear",
        "Poligono": "Polygon", "dibujar": "draw",
    }, {
        "Mesh": {"caras": "faces"},
        "Camera": {"ojo": "eye", "centro": "center", "arriba": "up", "cerca": "near",
                   "lejos": "far"},
        "Light": {"ambiente": "ambient", "difusa": "diffuse"},
        "Target": {"lienzo": "surface"},
    }),
    "grafico": ("plot", {
        "Grafico": "Plot", "Diseno": "Layout", "nuevo": "new", "paleta": "palette",
        "color_nombre": "color_named", "colores_paleta": "palette_colors",
        "colores_mapa": "colormap_colors", "ejes": "axes", "limites": "limits",
        "linea": "line", "puntos": "scatter", "categorias": "categories", "barras": "bars",
        "histograma": "histogram", "marcas": "ticks", "etiquetas": "tick_labels",
        "Datos": "Data", "bordes": "bin_edges", "cuentas": "bin_counts", "diseno": "layout",
        "marcas_x": "ticks_x", "marcas_y": "ticks_y", "marca_x": "tick_x", "marca_y": "tick_y",
        "etiqueta_y": "tick_label_y", "etiqueta_x": "tick_label_x", "dibujar": "draw",
        "guardar_png": "save_png",
    }, {
        "Plot": {"ancho": "width", "alto": "height", "titulo": "title",
                 "etiqueta_x": "label_x", "etiqueta_y": "label_y", "tipo": "kinds",
                 "nombre": "names", "color": "colors", "ini": "starts", "cuenta": "counts",
                 "cajas": "bins", "lim": "lims", "fijo": "fixed"},
        "Layout": {"categorico": "categorical"},
    }),
    "web": ("web", {
        "Par": "Pair", "Lista": "StrList", "Pares": "Params", "analizar": "parse",
        "armar": "build", "puerto": "port", "usuario": "user", "clave": "password",
        "unir": "urljoin", "pares": "params", "poner": "set", "cantidad": "count",
        "nombre_en": "name_at", "valor_en": "value_at", "consulta_leer": "query_parse",
        "consulta_armar": "query_build", "consulta_valor": "query_value",
        "con_consulta": "with_query", "Respuesta": "Response", "Opciones": "Options",
        "opciones": "options", "cabecera": "header", "cabecera_de": "header_of",
        "Cabecera": "StatusLine", "enviar": "request", "obtener_con": "get_with", "obtener": "get",
        "enviar_texto": "post_text", "enviar_json": "post_json",
        "enviar_formulario": "post_form", "cuerpo_texto": "body_text", "json_de": "json_of",
        "exito": "is_success",
    }, {
        "Pair": {"nombre": "name", "valor": "value"},
        "Url": {"esquema": "scheme", "autoridad": "authority", "ruta": "path",
                "consulta": "query", "fragmento": "fragment"},
        "Response": {"codigo": "status", "motivo": "reason", "cabeceras": "headers",
                     "cuerpo": "body"},
        "Options": {"cabeceras": "headers", "reintentos": "retries", "pausa": "backoff",
                    "redirecciones": "max_redirects"},
        "StatusLine": {"codigo": "status", "motivo": "reason", "pares": "pairs"},
    }),
    "https": ("https", {
        "Estado": "State", "enviar_con_ca": "request_with_ca", "enviar": "request", "obtener_con": "get_with", "obtener": "get",
        "enviar_texto": "post_text", "enviar_json": "post_json",
        "enviar_formulario": "post_form", "cuerpo_texto": "body_text", "json_de": "json_of",
        "exito": "is_success",
    }, {
        "State": {"codigo": "status", "conexion": "conn"},
    }),
    "imagen": ("image", {
        "a_bmp": "to_bmp", "a_bmp32": "to_bmp32", "guardar_bmp": "save_bmp",
        "guardar_bmp32": "save_bmp32", "leer_bytes": "read_bytes", "de_bmp": "from_bmp",
        "leer_bmp": "load_bmp", "a_png": "to_png", "guardar_png": "save_png", "de_png": "from_png",
        "leer_png": "load_png",
    }, {}),
    "audio": ("audio", {
        "Sonido": "Sound", "silencio": "silence", "largo": "frames", "duracion": "duration",
        "muestra": "sample", "poner": "set_sample", "seno": "sine", "cuadrada": "square",
        "sierra": "sawtooth", "triangulo": "triangle", "ruido": "noise", "envolvente": "envelope",
        "ganancia": "gain", "mezclar": "mix", "concatenar": "concat", "estereo": "stereo",
        "a_16": "to_pcm16", "a_wav": "to_wav", "guardar_wav": "save_wav", "de_wav": "from_wav",
        "leer_wav": "load_wav",
    }, {
        "Sound": {"canales": "channels", "tasa": "rate", "datos": "data"},
    }),
}

# lo que no es un nombre del programa: el modo de `extern lib`
KEYWORD_NAMES = {"en_proceso": "in_process"}


def new_field(struct, field_c):
    """El nombre nuevo de `campo` en el struct `struct` ("date.Date") de una
    librería renombrada, o None si no es un campo anterior."""
    module, _, short = struct.partition(".")
    for fresh, _, fields in LIBRARIES.values():
        if fresh == module:
            return fields.get(short, {}).get(field_c)
    return None


def _qualified(name):
    """`texto.recortar` o `text.recortar` -> `text.trim`; `reglas.bits_unos` (un
    builtin anterior usado adentro de un módulo, que llega calificado) ->
    `count_ones`. None si no es un nombre anterior."""
    module, _, rest = name.rpartition(".")
    if not module:
        return BUILTINS.get(name) or TYPE_NAMES.get(name)
    for old_lib, (fresh, names, _) in LIBRARIES.items():
        if module in (old_lib, fresh) and rest in names:
            return f"{fresh}.{names[rest]}"
    return BUILTINS.get(rest) or TYPE_NAMES.get(rest)


def say(old, fresh):
    """La pista que se agrega al final de un error."""
    return tr(f" ('{old}' is the old Spanish name, removed in SCAR 0.6.0: use '{fresh}')",
              f" ('{old}' es el nombre anterior, en español, que se quitó en SCAR 0.6.0: usa '{fresh}')")


_FORMS = [
    # (patrón de los dos idiomas, cómo sacar el nombre viejo y el nuevo)
    (re.compile(r"(?:has no method|no tiene método) '\.(\w+)\(\)'"),
     lambda m: (f".{m.group(1)}()", f".{METHODS[m.group(1)]}()") if m.group(1) in METHODS else None),
    (re.compile(r"(?:undefined function|función no definida): '([\w.]+)'"),
     lambda m: (m.group(1), _qualified(m.group(1))) if _qualified(m.group(1)) else None),
    (re.compile(r"(?:unknown type|tipo desconocido): '([\w.]+)'"),
     lambda m: (m.group(1), _qualified(m.group(1))) if _qualified(m.group(1)) else None),
    (re.compile(r"'([\w.]+)' (?:has no field|no tiene campo) '(\w+)'"),
     lambda m: (m.group(2), new_field(m.group(1), m.group(2))) if new_field(m.group(1), m.group(2)) else None),
]


def hint(msg):
    """Si el error `msg` es por un nombre anterior, la pista con el nuevo; si no, ""."""
    for pattern, names in _FORMS:
        m = pattern.search(msg)
        if m:
            found = names(m)
            if found:
                return say(*found)
    return ""


def library_hint(name):
    """La pista para `use "texto"` cuando no hay un módulo con ese nombre."""
    table = LIBRARIES.get(name)
    if table is None or table[0] == name:
        return ""
    return say(f'use "{name}"', f'use "{table[0]}"')
