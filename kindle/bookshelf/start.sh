#!/bin/sh
# Pauses the normal Kindle screen, runs the app, and always puts things back. Same steps as KOReader's.
HERE=/mnt/us/bookshelf
# Kindle software updates could undo the jailbreak, so hold them off while the app keeps Wi-Fi busy.
UPDATERS="otav3 otaupd"
restore() {
    trap - EXIT INT TERM HUP
    for job in $UPDATERS; do start "$job"; done
    killall -CONT awesome
    lipc-set-prop com.lab126.powerd preventScreenSaver 0
    lipc-set-prop com.lab126.pillow disableEnablePillow enable
    lipc-set-prop com.lab126.appmgrd start app://com.lab126.booklet.home
}
trap restore EXIT
trap 'exit 1' INT TERM HUP
lipc-set-prop com.lab126.powerd preventScreenSaver 1
lipc-set-prop com.lab126.pillow disableEnablePillow disable
killall -STOP awesome
for job in $UPDATERS; do stop "$job"; done
cd /mnt/us/koreader && ./luajit "$HERE/bookshelf.lua" "$HERE" >"$HERE/errors.txt" 2>&1
