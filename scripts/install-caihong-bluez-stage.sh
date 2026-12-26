#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# Build bluez 5.88 with the Caihong GATT large-value patch into the common
# platform-package stage.  The patched bluetoothd is installed as
# /usr/lib/bluetooth/bluetoothd-caihong and started through a vendor drop-in
# for the distribution bluetooth.service, so the stock bluez package (and
# bluez-utils) stays installed and updatable.
set -Eeuo pipefail
CDPATH=

project_dir=$(cd -- "$(dirname -- "$0")/.." && pwd)
stage=${1:-}
build_root=${CAIHONG_BUILD_ROOT:-}
patch_file=$project_dir/packaging/bluez/0001-gatt-client-allow-large-attribute-values.patch
bluez_version=5.88
bluez_sha256=6952c39eb5f8b0ee712cc50ab3bcff03be17c410dd97ca640f4849d9a1653ba3
tarball=${CAIHONG_BLUEZ_TARBALL:-"$project_dir/downloads/bluez-$bluez_version.tar.xz"}

if [[ -z $stage || ! -d $stage ]]; then
	echo "usage: CAIHONG_BUILD_ROOT=ROOT $0 STAGE_DIR" >&2
	exit 2
fi
stage=$(cd -- "$stage" && pwd)
case $stage in
	/|/boot|/home|/usr|/var)
		echo "refusing unsafe stage directory: $stage" >&2
		exit 1
		;;
esac
if [[ -z $build_root || ! -d $build_root ]]; then
	echo "CAIHONG_BUILD_ROOT must point to a prepared AArch64 build root" >&2
	exit 1
fi
build_root=$(cd -- "$build_root" && pwd)
case $build_root in
	/|/boot|/home|/usr|/var)
		echo "refusing unsafe build root: $build_root" >&2
		exit 1
		;;
esac
[[ -f $patch_file ]] || {
	echo "missing bluez patch: $patch_file" >&2
	exit 1
}
for tool in chroot patch rsync sha256sum tar; do
	command -v "$tool" >/dev/null 2>&1 || {
		echo "missing host tool: $tool" >&2
		exit 1
	}
done

mkdir -p "$(dirname -- "$tarball")"
if [[ ! -f $tarball ]] || [[ $(sha256sum "$tarball" | awk '{ print $1 }') != "$bluez_sha256" ]]; then
	command -v curl >/dev/null 2>&1 || {
		echo "missing host tool: curl (needed to download bluez $bluez_version)" >&2
		exit 1
	}
	echo "downloading bluez $bluez_version" >&2
	temporary="$tarball.part"
	rm -f -- "$temporary"
	curl -fL --retry 4 --retry-delay 2 -o "$temporary" \
		"https://www.kernel.org/pub/linux/bluetooth/bluez-$bluez_version.tar.xz"
	mv -- "$temporary" "$tarball"
fi
actual=$(sha256sum "$tarball" | awk '{ print $1 }')
if [[ $actual != "$bluez_sha256" ]]; then
	echo "bluez tarball checksum mismatch: $actual" >&2
	exit 1
fi

work_dir=$(mktemp -d "$project_dir/build/caihong-bluez-stage.XXXXXX")
cleanup()
{
	rm -rf -- "$work_dir"
	rm -rf -- "$build_root/var/tmp/caihong-bluez-src" \
		"$build_root/var/tmp/caihong-bluez-install"
}
trap cleanup EXIT HUP INT TERM

echo "extracting and patching bluez $bluez_version" >&2
tar -xJf "$tarball" -C "$work_dir"
source_dir="$work_dir/bluez-$bluez_version"
if [[ ! -f $source_dir/configure ]]; then
	echo "bluez tarball does not contain configure" >&2
	exit 1
fi
patch -d "$source_dir" -Np1 --batch -i "$patch_file" >&2

install -d -m 0755 "$build_root/var/tmp"
rsync -aHAX --numeric-ids --exclude=.git \
	"$source_dir/" "$build_root/var/tmp/caihong-bluez-src/"

chroot_env=(/usr/bin/env -i HOME=/root LANG=C
	PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin)
# shellcheck disable=SC2016 # the build script runs inside the chroot
chroot "$build_root" "${chroot_env[@]}" /bin/sh -ceu '
	cd /var/tmp/caihong-bluez-src
	./configure --prefix=/usr --sysconfdir=/etc --localstatedir=/var \
		--enable-library --enable-experimental --enable-deprecated \
		--enable-systemd \
		--with-systemdsystemunitdir=/usr/lib/systemd/system \
		--with-systemduserunitdir=/usr/lib/systemd/user \
		--enable-udev --with-udevdir=/usr/lib/udev \
		--disable-cups --disable-obex --disable-mesh --disable-midi \
		--disable-client --disable-tools --disable-monitor \
		--disable-manpages --disable-testing --disable-datafiles
	make -j"$1"
' sh "$(nproc)"

daemon=$build_root/var/tmp/caihong-bluez-src/src/bluetoothd
[[ -x $daemon ]] || {
	echo "bluez build did not produce src/bluetoothd" >&2
	exit 1
}
install -D -m 0755 "$daemon" "$stage/usr/lib/bluetooth/bluetoothd-caihong"
install -D -m 0644 "$source_dir/COPYING" \
	"$stage/usr/share/licenses/caihong-bluez/LICENSE.bluez"
install -d -m 0755 "$stage/usr/share/caihong"
cat > "$stage/usr/share/caihong/bluez-build-info" <<EOF
version=$bluez_version
source_sha256=$bluez_sha256
patch=$(basename -- "$patch_file")
EOF
chmod 0644 "$stage/usr/share/caihong/bluez-build-info"
echo "bluez bluetoothd staged for the platform package"
