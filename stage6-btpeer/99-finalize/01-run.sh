#!/bin/bash -e

# Copyright 2024 The ChromiumOS Authors
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

# Verify required environment variables are set
: "${BASE_DIR:?BASE_DIR must be set}"
: "${ROOTFS_DIR:?ROOTFS_DIR must be set}"
: "${BUILD_INFO_FILE_PATH:?BUILD_INFO_FILE_PATH must be set}"
: "${WORK_DIR:?WORK_DIR must be set}"
: "${ARCHIVE_FILENAME:?ARCHIVE_FILENAME must be set}"

# Ensure strict APT pin and purge any unallowlisted RPi helper/keyring packages
install -m 644 "${BASE_DIR}/stage0/00-configure-apt/files/99-raspi-pin" \
  "${ROOTFS_DIR}/etc/apt/preferences.d/99-raspi-pin"

on_chroot << 'EOF'
for pkg in raspberrypi-archive-keyring userconf-pi; do
  if dpkg-query -W -f='${db:Status-Status}' "${pkg}" 2>/dev/null | grep -qx installed; then
    apt-get remove --purge -y "${pkg}"
  fi
done
EOF

gpg --dearmor < "${BASE_DIR}/stage0/00-configure-apt/files/raspberrypi.gpg.key" \
  > "${ROOTFS_DIR}/etc/apt/trusted.gpg.d/raspberrypi-archive-stable.gpg"
chmod 644 "${ROOTFS_DIR}/etc/apt/trusted.gpg.d/raspberrypi-archive-stable.gpg"

# Run dist-upgrade and autoremove before compliance gates and notice/source
# collection so export-image/02-set-sources cannot drift installed packages
# away from THIRD_PARTY_NOTICES.txt and *-btpeer-sources.tar.gz.
on_chroot << 'EOF'
apt-get update
apt-get -y dist-upgrade --auto-remove --purge
apt-get clean
EOF

# Copy the final build info file from the rootfs to the docker deploy dir, which
# will be copied to the deploy dir outside of the docker container when built
# images are exported.
# Enforce /etc permissions are 755 to prevent PulseAudio startup failures.
chmod 755 "${ROOTFS_DIR}/etc"

DEPLOY_DIR="/pi-gen/deploy"
mkdir -p "${DEPLOY_DIR}"
SOURCES_ARCHIVE_PATH="${DEPLOY_DIR}/${ARCHIVE_FILENAME}-btpeer-sources.tar.gz"

python3 "$(dirname "$0")/collect_notices_and_sources.py" \
  --rootfs "${ROOTFS_DIR}" \
  --cache-dir "${WORK_DIR}/cache" \
  --output-tar "${SOURCES_ARCHIVE_PATH}"

echo "Copying final build info file to deploy dir"
cp "${ROOTFS_DIR}/${BUILD_INFO_FILE_PATH}" "${DEPLOY_DIR}"
echo -e "Final Build info:\n$(cat "${ROOTFS_DIR}/${BUILD_INFO_FILE_PATH}")"
