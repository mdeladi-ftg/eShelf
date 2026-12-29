#!/bin/bash
# Tests the plugin inside KOReader's Linux version: koreader/test_plugin.sh <folder with KOReader's bin and lib>
# It draws to a pretend screen: gray like most e-readers, in color, and turned on its side.
cd "$(dirname "$0")/.." || exit
KO=$(realpath "$1")/lib/koreader
TMP=$(mktemp -d)
python3 koreader/test_server.py "$TMP/port" & SERVER=$!
trap 'kill $SERVER' EXIT
until [ -s "$TMP/port" ]; do sleep 0.2; kill -0 $SERVER || exit 1; done
one() {
    mkdir -p "$TMP/$1" && cp -r "$KO" "$TMP/$1/ko" && cp -r koreader/eshelf.koplugin koreader/test.koplugin "$TMP/$1/ko/plugins/"
    cd "$TMP/$1/ko" && env HOME="$TMP/$1" KO_MULTIUSER=1 SDL_VIDEO_DRIVER=dummy SDL_RENDER_DRIVER=software \
        EMULATE_READER_W=758 EMULATE_READER_H=1024 ESHELF_PORT="$(cat "$TMP/port")" ESHELF_OUT="$TMP/$1/out" "${@:2}" \
        timeout 90 ./luajit reader.lua "$TMP/$1" > "$TMP/$1/log.txt" 2>&1
    if [ "$(cat "$TMP/$1/out.txt" 2>&1)" = ok ]; then echo "ok     KOReader plugin, $1"
    else echo "FAILED KOReader plugin, $1"; cat "$TMP/$1/out.txt"; tail -15 "$TMP/$1/log.txt"; false; fi
}
one gray EMULATE_BB_TYPE=BB8 & A=$!
one color EMULATE_BB_TYPE=BBRGB32 & B=$!
one sideways EMULATE_BB_TYPE=BB8 ESHELF_ROTATION=1 & C=$!
wait $A; a=$?; wait $B; b=$?; wait $C; c=$?
echo "pictures are in $TMP"
exit $((a + b + c))
