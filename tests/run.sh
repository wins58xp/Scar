#!/bin/sh
# Corre las pruebas de la librería estándar (lib/):
#
#   ./tests/run.sh            # todas
#   ./tests/run.sh json       # solo las de una librería
#
# Hay tres clases:
#   - tests/lib_<nombre>.scar: la librería se prueba a sí misma, en SCAR, con
#     la librería `testing`;
#   - tests/test_<nombre>_python.py: compara sus resultados con los de Python
#     (y a veces numpy, scipy, matplotlib o Pillow). Si falta un paquete, esa
#     prueba se salta con un aviso;
#   - tests/must_fail/*.scar: programas que rompen una regla del lenguaje;
#     `scar check` tiene que rechazarlos con el mensaje de sus líneas
#     `# espera:` (./tests/run.sh must_fail corre solo esos).
# Las de interfaces gráficas necesitan libscarsdl (SDL2); corren sin ventana.

set -u
# los mensajes que se comparan (`# espera:`, "falta la librería") están en español; sin
# esto SCAR los da en inglés, que es el idioma por defecto
export SCAR_LANG=es
root=$(dirname "$(dirname "$(readlink -f "$0")")")
cd "$root" || exit 1
filter=${1:-}
export SDL_VIDEODRIVER=dummy SDL_AUDIODRIVER=dummy SCAR_SDL_MAX_FRAMES=10
# sin D-Bus: SDL_Init no se conecta al escritorio (ver scripts/ci.py)
export DBUS_SESSION_BUS_ADDRESS=disabled: DBUS_SYSTEM_BUS_ADDRESS=disabled:

passed=0; failed=0; skipped=0
tmp=$(mktemp); trap 'rm -f "$tmp"' EXIT

for f in tests/lib_*.scar; do
    case "$f" in *"$filter"*) ;; *) continue ;; esac
    # el guion de clics de una prueba con ventana (ci-env: SCAR_SDL_SCRIPT=...)
    script=$(sed -n 's/^# ci-env: SCAR_SDL_SCRIPT=\(.*\)/\1/p' "$f")
    (cd tests && SCAR_SDL_SCRIPT=$script python3 "$root/cli.py" run "$root/$f") > "$tmp" 2>&1
    rc=$?
    if grep -q "falta la librería" "$tmp"; then
        echo "  · $f: se salta ($(grep -o 'falta la librería [a-z]*' "$tmp" | head -1))"
        skipped=$((skipped + 1))
    elif [ $rc -eq 0 ]; then
        echo "  ✓ $f: $(tail -1 "$tmp")"
        passed=$((passed + 1))
    else
        echo "  ✗ $f"; tail -15 "$tmp" | sed 's/^/      /'
        failed=$((failed + 1))
    fi
done

for f in tests/test_*.py; do
    case "$f" in *"$filter"*) ;; *) continue ;; esac
    python3 "$f" > "$tmp" 2>&1
    rc=$?
    last_line=$(tail -1 "$tmp")
    if [ $rc -ne 0 ]; then
        echo "  ✗ $f"; tail -15 "$tmp" | sed 's/^/      /'
        failed=$((failed + 1))
    elif grep -q "se omite" "$tmp"; then
        echo "  · $f: $last_line"
        skipped=$((skipped + 1))
    else
        echo "  ✓ $f: $last_line"
        passed=$((passed + 1))
    fi
done

rejections=0
for f in tests/must_fail/*.scar; do
    case "$f" in *"$filter"*) ;; *) continue ;; esac
    rejections=$((rejections + 1))
    python3 cli.py check "$f" > "$tmp" 2>&1
    rc=$?
    missing=""
    if [ $rc -eq 0 ]; then
        missing="scar check lo acepta, y no debería"
    elif grep -q "Traceback (most recent call last)" "$tmp"; then
        missing="scar check se cae (Traceback)"
    else
        expected=$(sed -n 's/^# espera: *//p' "$f")
        [ -n "$expected" ] || missing="le falta la línea '# espera: ...'"
        # una línea # espera: por renglón; cada una tiene que estar en el mensaje
        while IFS= read -r e; do
            [ -z "$e" ] || grep -qF -- "$e" "$tmp" || { missing="lo rechaza con otro mensaje (esperaba: $e)"; break; }
        done <<EOF2
$expected
EOF2
    fi
    if [ -z "$missing" ]; then
        passed=$((passed + 1))
    else
        echo "  ✗ $f: $missing"; tail -8 "$tmp" | sed 's/^/      /'
        failed=$((failed + 1))
    fi
done
[ $rejections -eq 0 ] || echo "  · tests/must_fail: $rejections programas que rompen reglas, revisados"

echo
echo "$passed pasaron, $failed fallaron, $skipped saltadas"
[ $failed -eq 0 ]
