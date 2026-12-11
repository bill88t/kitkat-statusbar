# Maintainer: Bill Sideris <bill88t@feline.gr>
pkgname=nirikat
pkgver="r$(git -C "${startdir:-.}" rev-list --count HEAD).g$(git -C "${startdir:-.}" rev-parse --short HEAD)"
pkgrel=1
pkgdesc="Android KitKat-inspired status bar, notifications and app launcher for Niri"
arch=('any')
url='https://github.com/bill88t/nirikat'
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
provides=("kitkat-statusbar=$pkgver")
conflicts=('kitkat-statusbar')
replaces=('kitkat-statusbar')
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
    local module_dir="$pkgdir/usr/lib/nirikat/kitkat_statusbar"
    for module_file in "$startdir"/kitkat_statusbar/*.py; do
        [[ -f "$module_file" ]] || continue
        install -Dm644 "$module_file" \
            "$module_dir/${module_file##*/}"
    done
    install -Dm644 "$startdir/kitkat_statusbar/assets/ic_notify_clear_normal.png" \
        "$module_dir/assets/ic_notify_clear_normal.png"

    install -Dm644 "$startdir/config.toml" \
        "$pkgdir/etc/kitkat-statusbar/config.toml"
    install -Dm755 "$startdir/packaging/nirikat-bar" "$pkgdir/usr/bin/nirikat-bar"
    install -Dm755 "$startdir/packaging/nirikat-launcher" "$pkgdir/usr/bin/nirikat-launcher"
    ln -s nirikat-bar "$pkgdir/usr/bin/kitkat-statusbar"
}
