#!/bin/bash -e

# Copyright 2024 The ChromiumOS Authors
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

BTPEERD_DIR="/etc/chromiumos/src/platform/btpeerd"
BTPEERD_EXE_PATH="${BTPEERD_DIR}/go/bin/btpeerd"
CHROMIUMOS_CONFIG_DIR="/etc/chromiumos/src/config"

# Compile btpeerd with local go compiler.
echo "Compiling btpeerd executable from go source"
"${BTPEERD_DIR}/scripts/build.sh"
if [ ! -x "${BTPEERD_EXE_PATH}" ]; then
  echo "Error: btpeerd executable not found at '${BTPEERD_EXE_PATH}'"
  exit 1
fi
echo "Successfully compiled btpeerd executable from go source"

# Surface btpeerd and all linked Go module LICENSE/NOTICE files on the image
install -d /usr/share/doc/btpeerd
{
  echo "btpeerd (https://chromium.googlesource.com/chromiumos/platform/btpeerd)"
  echo ""
  cat "${BTPEERD_DIR}/LICENSE"
  if [ -d "${BTPEERD_DIR}/go/pkg/mod" ]; then
    while IFS= read -r -d '' lic_file; do
      rel_mod="${lic_file#"${BTPEERD_DIR}/go/pkg/mod/"}"
      echo ""
      echo "================================================================================"
      echo "Go Module File: ${rel_mod}"
      echo "================================================================================"
      cat "${lic_file}"
    done < <(find "${BTPEERD_DIR}/go/pkg/mod" -path "${BTPEERD_DIR}/go/pkg/mod/cache" -prune -o \
      -type f \( -iname 'LICENSE*' -o -iname 'NOTICE*' -o -iname 'COPYING*' -o -iname 'PATENTS*' \) -print0 | sort -z)
  fi
} > /usr/share/doc/btpeerd/copyright
chmod 0644 /usr/share/doc/btpeerd/copyright

# Enable systemd service.
systemctl enable btpeerd.service

echo "Removing ChromeOS config generated go code and Go build SDK/caches from rootfs"
rm -rf "${CHROMIUMOS_CONFIG_DIR}" \
  "${BTPEERD_DIR}/go/pkg" \
  "${BTPEERD_DIR}/go/bin/go1.22.2" \
  /root/sdk \
  /root/go \
  /root/.cache

apt-get remove --purge --yes golang-go golang
apt-get autoremove -y
