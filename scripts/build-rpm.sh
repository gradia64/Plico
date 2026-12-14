#!/bin/bash
# Costruisce il pacchetto rpm di Plico: dist/plico-<versione>-1.x86_64.rpm
#
# Un solo pacchetto per Fedora e openSUSE (Tumbleweed, Leap 16), dalla spec
# packaging/rpm/plico.spec.in. Come il .deb è autosufficiente: lo stesso
# albero dell'AppImage x86_64 (build/appimage/AppDir-x86_64, da
# scripts/build-appimage.sh) messo in /opt/plico, con /usr/bin/plico e
# l'integrazione desktop in /usr/share.
#
# La build gira in un container Fedora: sull'host servono git e docker.
# Dopo la build, rpmlint (gli errori bloccano). La prova d'installazione è in
# packaging/rpm/smoke-test.sh.
#
# Ripreso da build-rpm.sh di OllaDesk (container, riproducibilità, rpmlint).
#
# Uso: scripts/build-rpm.sh [AppDir]   (sull'host; default build/appimage/AppDir-x86_64)
#      scripts/build-rpm.sh --inside   (nel container, lo lancia lo script)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
APP_ID="io.github.gradia64.plico"
IMAGE="${PLICO_RPM_IMAGE:-fedora:43}"

VERSION="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' src/plico/__init__.py)"
[ -n "$VERSION" ] || { echo "versione non trovata in src/plico/__init__.py" >&2; exit 1; }

if [ "${1:-}" != "--inside" ]; then
    APPDIR="${1:-build/appimage/AppDir-x86_64}"
    [ -x "$APPDIR/AppRun" ] || { echo "manca $APPDIR: esegui prima scripts/build-appimage.sh" >&2; exit 1; }
    # come per il .deb: un AppDir rimasto da una build precedente non deve
    # finire in un rpm più nuovo
    TREE_VERSION="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$APPDIR/usr/share/plico/plico/__init__.py")"
    if [ "$VERSION" != "$TREE_VERSION" ]; then
        echo "versione del codice '$VERSION', dell'AppDir '$TREE_VERSION': ricostruisci l'AppImage" >&2
        exit 1
    fi
    if [ -z "${SOURCE_DATE_EPOCH:-}" ]; then
        SOURCE_DATE_EPOCH="$(git log -1 --format=%ct)"
    fi
    docker run --rm -v "$ROOT":/src -w /src \
        -e SOURCE_DATE_EPOCH="$SOURCE_DATE_EPOCH" -e HOST_IDS="$(id -u):$(id -g)" \
        -e APPDIR="$APPDIR" \
        "$IMAGE" scripts/build-rpm.sh --inside
    exit
fi

# --- nel container Fedora ----------------------------------------------------
: "${SOURCE_DATE_EPOCH:?serve SOURCE_DATE_EPOCH (data dell ultimo commit)}"
: "${APPDIR:?serve APPDIR}"
dnf -q -y install rpm-build rpmlint desktop-file-utils >/dev/null 2>&1 \
    || { echo "installazione degli strumenti di build fallita" >&2; exit 1; }

TOP="$(mktemp -d)"
mkdir -p "$TOP"/{SOURCES,SPECS,RPMS,BUILD,SRPMS}
STAGE="$TOP/stage"
mkdir -p "$STAGE/opt" "$STAGE/usr/bin" "$STAGE/usr/share"

# --- l'albero dell'AppImage, come in scripts/build-deb.sh ---------------------
cp -a "$APPDIR" "$STAGE/opt/plico"
rm -f "$STAGE/opt/plico/$APP_ID.desktop" "$STAGE/opt/plico/$APP_ID.svg" "$STAGE/opt/plico/.DirIcon"
for d in applications icons metainfo; do
    mv "$STAGE/opt/plico/usr/share/$d" "$STAGE/usr/share/$d"
done
rm -f "$STAGE/usr/share/metainfo/$APP_ID.appdata.xml"   # il vecchio nome, per appimagetool
# l'AppRun ricava la sua cartella con readlink -f: dal collegamento arriva
# a /opt/plico
ln -s /opt/plico/AppRun "$STAGE/usr/bin/plico"
chmod -R u=rwX,go=rX "$STAGE"

# le librerie dell'albero, che rpm non deve chiedere al sistema: il nome del
# file è il soname (libQt6Core.so.6), la dipendenza «libQt6Core.so.6()(64bit)»
# Nella regex niente barre rovesciate, che macro di rpm e awk toccherebbero:
# i caratteri speciali vanno in una classe ([.], [+], [(])
BUNDLED="$(find "$STAGE/opt/plico" \( -type f -o -type l \) -name '*.so*' -printf '%f\n' \
    | LC_ALL=C sort -u | sed -e 's/[.+]/[&]/g' -e 's/$/[(].*/' | paste -sd '|')"
[ -n "$BUNDLED" ] || { echo "nessuna libreria nell'albero: AppDir sbagliato?" >&2; exit 1; }

LC_ALL=C sed -e "s/@VERSION@/$VERSION/g" \
    -e "s|@STAGE@|$STAGE|" \
    -e "s|@LICENSE@|/src/LICENSE|" \
    -e "s/@CHANGELOG_DATE@/$(LC_ALL=C date -u -d "@$SOURCE_DATE_EPOCH" '+%a %b %d %Y')/" \
    packaging/rpm/plico.spec.in > "$TOP/SPECS/plico.spec.tmp"
# @BUNDLED@ è lungo e pieno di caratteri speciali per sed: lo sostituisce awk
BUNDLED="$BUNDLED" awk '{ gsub(/@BUNDLED@/, ENVIRON["BUNDLED"]) } 1' \
    "$TOP/SPECS/plico.spec.tmp" > "$TOP/SPECS/plico.spec"

rpmbuild --quiet -bb --define "_topdir $TOP" "$TOP/SPECS/plico.spec"
RPM="$TOP/RPMS/x86_64/plico-$VERSION-1.x86_64.rpm"

echo '--- dipendenze dal sistema'
rpm -qp --requires "$RPM"

# rpmlint: gli errori bloccano, gli avvisi si mostrano. Quelli attesi da un
# pacchetto autosufficiente in /opt: librerie e binari inclusi, file .pyc,
# file dell'albero di Python (packaging/rpm/rpmlint.toml li filtra)
echo '--- rpmlint'
if ! rpmlint -c packaging/rpm/rpmlint.toml "$RPM"; then
    echo "rpmlint ha trovato errori" >&2
    exit 1
fi

mkdir -p dist
cp "$RPM" dist/
chown "${HOST_IDS:-0:0}" "dist/$(basename "$RPM")"
echo "pacchetto rpm: dist/$(basename "$RPM") ($(du -h "$RPM" | cut -f1))"
