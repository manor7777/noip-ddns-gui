#!/bin/bash
# Builds dist/noip-ddns-gui_<version>_all.deb from this folder.
set -euo pipefail
cd "$(dirname "$0")"
VERSION=$(python3 -c 'import sys; sys.path.insert(0,"src"); from noipddns import core; print(core.VERSION)')
PKG=noip-ddns-gui
ROOT=build/${PKG}_${VERSION}_all
rm -rf build && mkdir -p "$ROOT/DEBIAN" dist

chmod_fix() { chmod -R u+rwX,go+rX,go-w "$ROOT"; }
# Byte-compile check: fail the build on any syntax error.
python3 -m py_compile src/noipddns/*.py

install -Dm755 data/noip-ddns-gui            "$ROOT/usr/bin/noip-ddns-gui"
install -d "$ROOT/usr/lib/$PKG/noipddns"
install -m644 src/noipddns/*.py               "$ROOT/usr/lib/$PKG/noipddns/"
install -Dm644 data/noip-ddns.service         "$ROOT/usr/lib/systemd/user/noip-ddns.service"
install -Dm644 data/noip-ddns.timer           "$ROOT/usr/lib/systemd/user/noip-ddns.timer"
install -Dm644 data/noip-ddns-gui.desktop     "$ROOT/usr/share/applications/noip-ddns-gui.desktop"
install -Dm644 data/noip-ddns-gui.svg         "$ROOT/usr/share/icons/hicolor/scalable/apps/noip-ddns-gui.svg"

cat > "$ROOT/DEBIAN/control" <<CTRL
Package: $PKG
Version: $VERSION
Section: net
Priority: optional
Architecture: all
Depends: python3 (>= 3.8), python3-gi, gir1.2-gtk-3.0, systemd
Installed-Size: $(du -sk "$ROOT/usr" | cut -f1)
Maintainer: Local build <root@localhost>
Description: GUI dynamic DNS updater for No-IP
 Signs in to No-IP, detects this computer's public IP address as the
 internet sees it (works behind CGNAT and VPNs) and keeps No-IP hostnames
 updated, with a systemd user timer for background updates.
CTRL

cat > "$ROOT/DEBIAN/postinst" <<'POST'
#!/bin/sh
set -e
if [ "$1" = configure ]; then
  command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t /usr/share/icons/hicolor || true
  command -v update-desktop-database >/dev/null && update-desktop-database -q /usr/share/applications || true
  python3 -m compileall -q /usr/lib/noip-ddns-gui || true
fi
POST
cat > "$ROOT/DEBIAN/prerm" <<'PRERM'
#!/bin/sh
set -e
rm -rf /usr/lib/noip-ddns-gui/noipddns/__pycache__
PRERM
chmod 755 "$ROOT/DEBIAN/postinst" "$ROOT/DEBIAN/prerm"

chmod_fix
fakeroot dpkg-deb --build --root-owner-group "$ROOT" "dist/${PKG}_${VERSION}_all.deb"
echo "Built dist/${PKG}_${VERSION}_all.deb"
