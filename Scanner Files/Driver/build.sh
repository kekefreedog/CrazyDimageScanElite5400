#!/bin/sh
# Build the private FS-V4 backend from Homebrew's pinned SANE 1.4.0 source.
# Pass the source archive as argument 1 to build offline.
set -eu
driver_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
build_dir=$(mktemp -d)
trap 'rm -rf "$build_dir"' EXIT
archive="$build_dir/sane-backends-1.4.0.tar.gz"
if [ "$#" -gt 0 ]; then
    cp "$1" "$archive"
else
    curl -fLsS --output "$archive" 'https://gitlab.com/-/project/429008/uploads/843c156420e211859e974f78f64c3ea3/sane-backends-1.4.0.tar.gz'
fi
cd "$build_dir"
echo 'f99205c903dfe2fb8990f0c531232c9a00ec9c2c66ac7cb0ce50b4af9f407a72  sane-backends-1.4.0.tar.gz' | shasum -a 256 -c -
tar xzf "$archive"
cd sane-backends-1.4.0
patch -p1 < "$driver_dir/5400-transport.patch"
patch -p1 < "$driver_dir/5400-focus.patch"
patch -p1 < "$driver_dir/5400-startup.patch"
patch -p1 < "$driver_dir/5400-frame-ready.patch"
patch -p1 < "$driver_dir/5400-native-focus.patch"
patch -p1 < "$driver_dir/5400-capture.patch"
patch -p1 < "$driver_dir/5400-standalone-startup.patch"
cp "$driver_dir/minolta_startup.c" backend/minolta_startup.c
cp "$driver_dir/minolta_focus.c" backend/minolta_focus.c
brew_prefix=$(brew --prefix)
env BACKENDS=avision ./configure --prefix="$brew_prefix" --sysconfdir="$brew_prefix/etc" \
    --localstatedir="$brew_prefix/var" --without-gphoto2 --without-avahi --without-snmp \
    --with-usb=yes --enable-pthread
make -C lib -j4
make -C sanei -j4
make -C backend -j4 libsane-avision.la
# Replace atomically so an in-progress scan keeps its loaded version.
candidate=$(mktemp "$driver_dir/.minolta-driver.XXXXXXXX")
trap 'rm -rf "$build_dir"; rm -f "$candidate"' EXIT
cp backend/.libs/libsane-avision.1.so "$candidate"
chmod 755 "$candidate"
mv -f "$candidate" "$driver_dir/libsane-minolta5400.so"
