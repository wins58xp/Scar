#!/bin/sh
# Corre cada programa de tutorial/ con el intérprete (scar run) y compilado
# (scar build), y compara: tienen que imprimir lo mismo (la salida estándar; un
# programa puede usar stderr para algo que cambia en cada corrida, como un
# tiempo medido) y salir con el mismo código.
#
#   ./tutorial/test.sh
#
# Necesita el comando `scar` (./install.sh) y un compilador de C. El ejemplo de
# interfaces gráficas se salta si no está libscarsdl (SDL2); se corre sin
# ventana, unos pocos cuadros.

set -u
# los avisos que este script busca están en español; SCAR los da en inglés si no se le dice
export SCAR_LANG=es
here=$(dirname "$(readlink -f "$0")")
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

export SDL_VIDEODRIVER=dummy SDL_AUDIODRIVER=dummy SCAR_SDL_MAX_FRAMES=3
# sin D-Bus: SDL_Init no se conecta al escritorio (ver scripts/ci.py)
export DBUS_SESSION_BUS_ADDRESS=disabled: DBUS_SYSTEM_BUS_ADDRESS=disabled:

passed=0; failed=0; skipped=0
for f in "$here"/*.scar "$here"/*/*.scar; do
    [ -f "$f" ] || continue
    grep -q '^fn main' "$f" || continue          # un módulo, no un programa
    name=${f#"$here"/}
    cd "$(dirname "$f")" || exit 1

    output_run=$(scar run "$f" 2>"$tmp/err"); rc_run=$?
    if grep -q "falta la librería" "$tmp/err" || printf '%s' "$output_run" | grep -q "falta la librería"; then
        echo "  · $name: se salta ($( { cat "$tmp/err"; printf '%s' "$output_run"; } | grep -o 'falta la librería [a-z]*' | head -1))"
        skipped=$((skipped + 1)); continue
    fi
    if ! scar build "$f" -o "$tmp/prog" > "$tmp/build.txt" 2>&1; then
        echo "  ✗ $name: no compila"; sed 's/^/      /' "$tmp/build.txt"
        failed=$((failed + 1)); continue
    fi
    output_bin=$("$tmp/prog" 2>/dev/null); rc_bin=$?

    if [ "$output_run" = "$output_bin" ] && [ $rc_run -eq $rc_bin ]; then
        echo "  ✓ $name"
        passed=$((passed + 1))
    else
        echo "  ✗ $name: el intérprete y el binario no coinciden (códigos $rc_run y $rc_bin)"
        printf '%s\n' "$output_run" > "$tmp/a"; printf '%s\n' "$output_bin" > "$tmp/b"
        diff "$tmp/a" "$tmp/b" | head -10 | sed 's/^/      /'
        failed=$((failed + 1))
    fi
done

echo
echo "$passed iguales, $failed distintos, $skipped saltados"
[ $failed -eq 0 ]
