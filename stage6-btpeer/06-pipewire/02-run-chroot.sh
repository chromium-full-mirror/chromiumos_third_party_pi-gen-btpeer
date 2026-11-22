#!/bin/bash -e

# Copyright 2024 The ChromiumOS Authors
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

# Check if build should be skipped
if [ -f /tmp/skip_pipewire_build ]; then
  echo "Pipewire and Wireplumber already installed. Skipping compilation."
  rm /tmp/skip_pipewire_build
  exit 0
fi

# Remove the legacy pipewire binary to prevent conflicts
apt remove -y pipewire-bin || true

# Build the pipewire from source
PIPEWIRE_SRC_ROOTFS_DIR="/etc/chromiumos/src/third_party/pipewire"
(cd "${PIPEWIRE_SRC_ROOTFS_DIR}" && ./autogen.sh --prefix=/usr &&
meson setup --wipe -Dbluez5=enabled -Dbluez5-codec-lc3=enabled -Dsndfile=enabled -Dpw-cat=enabled builddir &&
make -j"$(nproc)" &&
make install)

install -d /usr/share/doc/pipewire-custom /usr/share/doc/wireplumber-custom
{
  echo "PipeWire (https://gitlab.freedesktop.org/pipewire/pipewire)"
  echo ""
  cat "${PIPEWIRE_SRC_ROOTFS_DIR}/COPYING"
  if [ -d "${PIPEWIRE_SRC_ROOTFS_DIR}/LICENSES" ]; then
    for lf in "${PIPEWIRE_SRC_ROOTFS_DIR}/LICENSES/"*; do
      [ -f "${lf}" ] || continue
      echo ""
      echo "--- $(basename "${lf}") ---"
      cat "${lf}"
    done
  fi
} > /usr/share/doc/pipewire-custom/copyright
chmod 0644 /usr/share/doc/pipewire-custom/copyright

{
  echo "WirePlumber (https://gitlab.freedesktop.org/pipewire/wireplumber)"
  echo ""
  cat "${PIPEWIRE_SRC_ROOTFS_DIR}/subprojects/wireplumber/LICENSE"
} > /usr/share/doc/wireplumber-custom/copyright
chmod 0644 /usr/share/doc/wireplumber-custom/copyright

rm -rf "${PIPEWIRE_SRC_ROOTFS_DIR}/builddir"

# Save version info
if [ -f /tmp/pipewire_version_to_install ]; then
  mkdir -p /etc/chromiumos
  mv /tmp/pipewire_version_to_install /etc/chromiumos/pipewire_version
fi

# Keep the user session login for pipewire
mkdir -p /var/lib/systemd/linger && touch /var/lib/systemd/linger/pi
