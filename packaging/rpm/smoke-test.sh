#!/bin/bash
# Collaudo dell'rpm in container puliti di Fedora e openSUSE. In ognuno:
#
#   1. dnf o zypper installa l'rpm e le sue dipendenze dai repository
#   2. nessuna libreria mancante (ldd) per i file ELF in /opt/plico: le
#      dipendenze calcolate da rpm coprono tutto ciò che l'albero chiede
#   3. i controlli dell'AppImage (packaging/appimage/smoke_check.py) con il
#      Python installato
#   4. plico, dal PATH, resta aperto 10 secondi (offscreen) senza errori
#   5. la rimozione non lascia niente in /opt/plico né /usr/bin/plico
#
# L'intera suite di test non gira qui: è lo stesso albero che
# packaging/appimage/smoke-test.sh ha già provato con la suite.
#
# Uso: packaging/rpm/smoke-test.sh dist/plico-X.Y.Z-1.x86_64.rpm [immagine…]
#      (default: fedora:42 fedora:43 opensuse/tumbleweed opensuse/leap:16.0)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
RPM="$(readlink -f "${1:?uso: smoke-test.sh <file .rpm> [immagine…]}")"
shift
IMAGES=("$@")
[ "${#IMAGES[@]}" -gt 0 ] || IMAGES=(fedora:42 fedora:43 opensuse/tumbleweed opensuse/leap:16.0)

for image in "${IMAGES[@]}"; do
    echo "== $image"
    docker run --rm \
        -v "$RPM:/tmp/plico.rpm:ro" \
        -v "$ROOT/packaging/appimage/smoke_check.py:/tmp/smoke_check.py:ro" \
        "$image" bash -euo pipefail -c '
# l uscita del gestore dei pacchetti si mostra solo se fallisce
quiet() { "$@" > /tmp/pm.log 2>&1 || { cat /tmp/pm.log; return 1; }; }
if command -v dnf >/dev/null; then
    quiet dnf -y install /tmp/plico.rpm
    remove() { quiet dnf -y remove plico; }
else
    quiet zypper --gpg-auto-import-keys refresh
    # strumenti del collaudo, non di Plico: l immagine di Tumbleweed non ha
    # find né awk, e senza awk il controllo delle librerie passerebbe a vuoto
    quiet zypper -n install findutils gawk
    # pacchetto locale senza firma interna (la verifica è SHA256SUMS e
    # l attestazione della release)
    quiet zypper -n --no-gpg-checks install --allow-unsigned-rpm /tmp/plico.rpm
    remove() { quiet zypper -n remove plico; }
fi

for tool in find awk ldd; do
    command -v "$tool" >/dev/null || { echo "manca $tool per il collaudo" >&2; exit 1; }
done
# come nel collaudo del .deb: contano solo le librerie assenti dal pacchetto
find /opt/plico -name "*.so*" -printf "%f\n" | sort -u > /tmp/bundled
missing=0
while IFS= read -r -d "" f; do
    head -c 4 "$f" | grep -q ELF || continue
    if LC_ALL=C ldd "$f" 2>/dev/null | awk "/not found/ { print \$1 }" \
            | grep -vxFf /tmp/bundled | sed "s|^|$f: |" | grep .; then
        missing=1
    fi
done < <(find /opt/plico -type f -print0)
if [ "$missing" -ne 0 ]; then
    echo "librerie mancanti: dipendenze incomplete" >&2
    exit 1
fi
echo "librerie: tutte presenti"

export QT_QPA_PLATFORM=offscreen XDG_CONFIG_HOME=/tmp/config
APPDIR=/opt/plico PLICO_TESSDATA=/opt/plico/usr/share/tessdata \
    PLICO_ICON=/usr/share/icons/hicolor/scalable/apps/io.github.gradia64.plico.svg \
    /opt/plico/usr/python/bin/python3 -E -s /tmp/smoke_check.py

[ "$(readlink -f "$(command -v plico)")" = /opt/plico/AppRun ]
set +e
timeout 10 plico > /tmp/app.log 2>&1
rc=$?
set -e
if [ "$rc" -ne 124 ] || grep -Eq "Traceback|Error|error" /tmp/app.log; then
    cat /tmp/app.log
    echo "avvio fallito (codice $rc)" >&2
    exit 1
fi
echo "avvio OK"

remove
if [ -e /opt/plico ] || [ -e /usr/bin/plico ]; then
    echo "la rimozione ha lasciato dei file" >&2
    exit 1
fi
echo "rimozione OK"
'
done
