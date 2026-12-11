# Maintainer: Bill Sideris <bill88t@feline.gr>
pkgname=kitkat-statusbar
pkgver=0.3.0
pkgrel=1
pkgdesc="Android KitKat-inspired GTK3 Wayland status bar"
arch=('any')
license=('unknown')
depends=(
    'python>=3.11'
    'gtk3'
    'python-gobject'
    'python-setproctitle'
    'python-cairo'
    'gtk-layer-shell'
    'libdbusmenu-gtk3'
)
backup=('etc/kitkat-statusbar/config.toml')
optdepends=(
    'brightnessctl: brightness slider'
    'wireplumber: PipeWire volume slider'
    'networkmanager: Wi-Fi and Airplane mode tiles'
    'nm-connection-editor: Wi-Fi tile tap action'
    'bluez-utils: Bluetooth tile power control'
    'blueman: Bluetooth tile tap action'
)

# This is a local-tree package: makepkg reads the checkout at $startdir.
# No network source or build step is needed for pure Python sources.
source=()
sha256sums=()

package() {
    local module_file

    install -d "$pkgdir/usr/lib/kitkat-statusbar/kitkat_statusbar"
    for module_file in "$startdir"/kitkat_statusbar/*.py; do
        [[ -f "$module_file" ]] || continue
        install -Dm644 "$module_file" \
            "$pkgdir/usr/lib/kitkat-statusbar/kitkat_statusbar/${module_file##*/}"
    done
    install -Dm644 "$startdir/kitkat_statusbar/assets/ic_notify_clear_normal.png" \
        "$pkgdir/usr/lib/kitkat-statusbar/kitkat_statusbar/assets/ic_notify_clear_normal.png"

    install -Dm644 "$startdir/config.toml" \
        "$pkgdir/etc/kitkat-statusbar/config.toml"
    install -d "$pkgdir/usr/bin"
    cat > "$pkgdir/usr/bin/kitkat-statusbar" <<'EOF'
#!/bin/sh
export PYTHONPATH="/usr/lib/kitkat-statusbar${PYTHONPATH:+:$PYTHONPATH}"
exec /usr/bin/python -m kitkat_statusbar.app \
    --config /etc/kitkat-statusbar/config.toml "$@"
EOF
    chmod 755 "$pkgdir/usr/bin/kitkat-statusbar"
}
