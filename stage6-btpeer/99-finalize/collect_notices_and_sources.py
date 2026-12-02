#!/usr/bin/env python3
# Copyright 2026 The ChromiumOS Authors
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Audit btpeer image compliance, embed notices, and bundle sources."""

import argparse
import fnmatch
import glob
import hashlib
import os
from pathlib import Path
import re
import shutil
import sys
import tarfile
import urllib.error
import urllib.request


RASPI_ARCHIVE_BASE_URL = "https://archive.raspberrypi.com/debian"

ALLOWED_NONFREE_PACKAGES = frozenset({"bluez-firmware", "raspi-firmware"})

ALLOWED_ORIGINS = frozenset(
    {
        "deb.debian.org",
        "archive.raspberrypi.com",
        "local-custom-deb",
    }
)

ALLOWED_RPI_ARCHIVE_PATTERNS = (
    "raspi-firmware",
    "linux-image-rpi-v7l",
    "linux-image-rpi-v8",
    "linux-image-*-rpi-v7l",
    "linux-image-*-rpi-v8",
    "bluez-firmware",
    "pi-bluetooth",
    "raspberrypi-sys-mods",
    "raspi-config",
    "raspi-utils",
    "raspi-utils-*",
    "raspinfo",
    "libdtovl0",
    "libgpiolib0",
    "kms++-utils",
    "libkms++0",
    "rpi-eeprom",
)

ALLOWED_VENV_PACKAGES = frozenset(
    {
        "pip",
        "pkg_resources",
        "setuptools",
        "wheel",
        "btsocket",
        "bluetooth_grpc",
        "bluetooth-grpc",
        "chameleond",
    }
)

REQUIRED_CUSTOM_DOC_DIRS = (
    "chameleond",
    "btsocket",
    "bluetooth-grpc",
    "btpeerd",
    "audio-test-data",
    "pipewire-custom",
    "wireplumber-custom",
    "ofono-phonesim",
)

FIRMWARE_BINARY_ORIG_PREFIXES = (
    "raspi-firmware_",
    "bluez-firmware_",
    "rpi-eeprom_",
)

AGPL_RE = re.compile(
    r"^License:.*\b(AGPL|Affero)\b", re.IGNORECASE | re.MULTILINE
)


def parse_deb822_paragraphs(text: str) -> list[dict[str, str]]:
    paragraphs: list[dict[str, str]] = []
    current: dict[str, str] = {}
    last_key: str | None = None
    for raw_line in text.splitlines():
        if not raw_line.strip():
            if current:
                paragraphs.append(current)
                current = {}
                last_key = None
            continue
        if raw_line[0].isspace() and last_key is not None:
            current[last_key] += "\n" + raw_line
        elif ":" in raw_line:
            key, val = raw_line.split(":", 1)
            last_key = key.strip()
            current[last_key] = val.strip()
    if current:
        paragraphs.append(current)
    return paragraphs


def load_apt_origin_index(
    apt_lists_dir: Path,
) -> dict[tuple[str, str], set[str]]:
    index: dict[tuple[str, str], set[str]] = {}
    for pkg_file in sorted(apt_lists_dir.glob("*_Packages")):
        fname = pkg_file.name
        if fname.startswith(("deb.debian.org_", "security.debian.org_")):
            origin = "deb.debian.org"
        elif fname.startswith("archive.raspberrypi.com_"):
            origin = "archive.raspberrypi.com"
        elif fname.startswith("raspbian.raspberrypi.com_"):
            origin = "raspbian.raspberrypi.com"
        else:
            origin = fname.split("_", 1)[0]
        content = pkg_file.read_text(encoding="utf-8", errors="replace")
        for para in parse_deb822_paragraphs(content):
            pkg = para.get("Package")
            ver = para.get("Version")
            if pkg and ver:
                index.setdefault((pkg, ver), set()).add(origin)
    return index


def parse_source_field(
    pkg: str, ver: str, source_field: str | None
) -> tuple[str, str]:
    if not source_field:
        return pkg, ver
    m = re.match(r"^([^\s(]+)(?:\s*\(([^)]+)\))?", source_field.strip())
    if not m:
        return pkg, ver
    src_name = m.group(1)
    src_ver = m.group(2) or ver
    return src_name, src_ver


def is_allowed_rpi_pkg(pkg_name: str) -> bool:
    return any(
        fnmatch.fnmatch(pkg_name, pat) for pat in ALLOWED_RPI_ARCHIVE_PATTERNS
    )


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_raspi_sources_index(
    apt_lists_dir: Path,
) -> dict[tuple[str, str], dict]:
    sources: dict[tuple[str, str], dict] = {}
    for src_file in sorted(
        apt_lists_dir.glob("archive.raspberrypi.com_*_source_Sources")
    ):
        content = src_file.read_text(encoding="utf-8", errors="replace")
        for para in parse_deb822_paragraphs(content):
            pkg = para.get("Package")
            ver = para.get("Version")
            directory = para.get("Directory", "")
            sha256_block = para.get("Checksums-Sha256", "")
            if not (pkg and ver and directory and sha256_block):
                continue
            files = []
            for line in sha256_block.splitlines():
                parts = line.strip().split()
                if len(parts) >= 3:
                    files.append(
                        {
                            "sha256": parts[0],
                            "size": int(parts[1]),
                            "name": parts[2],
                        }
                    )
            if files:
                sources[(pkg, ver)] = {"directory": directory, "files": files}
                if ":" in ver:
                    sources.setdefault(
                        (pkg, ver.split(":", 1)[1]),
                        {"directory": directory, "files": files},
                    )
    return sources


def fetch_raspi_pool_dsc_meta(src_name: str, src_ver: str) -> dict | None:
    """Fallback to fetching pinned source metadata directly from pool .dsc."""
    prefix = src_name[:4] if src_name.startswith("lib") else src_name[0]
    directory = f"pool/main/{prefix}/{src_name}"
    ver_no_epoch = src_ver.split(":", 1)[1] if ":" in src_ver else src_ver
    dsc_name = f"{src_name}_{ver_no_epoch}.dsc"
    url = f"{RASPI_ARCHIVE_BASE_URL}/{directory}/{dsc_name}"
    try:
        with urllib.request.urlopen(url, timeout=60) as resp:
            raw = resp.read()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(
            f"Warning: failed to fetch RPi pool .dsc fallback {url}: {exc}",
            file=sys.stderr,
        )
        return None
    text = raw.decode("utf-8", errors="replace")
    files = [
        {
            "sha256": hashlib.sha256(raw).hexdigest(),
            "size": len(raw),
            "name": dsc_name,
        }
    ]
    in_sha256 = False
    for line in text.splitlines():
        if line.startswith("Checksums-Sha256:"):
            in_sha256 = True
            continue
        if in_sha256:
            if not line or not line[0].isspace():
                break
            parts = line.strip().split()
            if len(parts) >= 3:
                fname = parts[2]
                if "/" in fname or fname in (".", ".."):
                    raise RuntimeError(
                        f"Invalid filename in .dsc {url}: {fname!r}"
                    )
                files.append(
                    {
                        "sha256": parts[0],
                        "size": int(parts[1]),
                        "name": fname,
                    }
                )
    if len(files) < 2:
        return None
    print(
        f"Using RPi pool .dsc fallback for {src_name}={src_ver} "
        f"({url}, {len(files)} files)"
    )
    return {"directory": directory, "files": files}


def audit_and_collect(
    rootfs_dir: Path, cache_dir: Path, output_tar_path: Path
) -> None:
    status_path = rootfs_dir / "var/lib/dpkg/status"
    apt_lists_dir = rootfs_dir / "var/lib/apt/lists"
    doc_root = rootfs_dir / "usr/share/doc"

    if not status_path.is_file():
        raise RuntimeError(f"Missing dpkg status file: {status_path}")

    origin_index = load_apt_origin_index(apt_lists_dir)
    if not origin_index:
        raise RuntimeError(
            f"APT origin index is empty (no *_Packages found in {apt_lists_dir})"
        )
    installed_pkgs = []

    for para in parse_deb822_paragraphs(
        status_path.read_text(encoding="utf-8", errors="replace")
    ):
        status_parts = para.get("Status", "").split()
        if len(status_parts) < 3 or status_parts[2] != "installed":
            continue
        pkg = para["Package"]
        ver = para["Version"]
        sec = para.get("Section", "")
        arch = para.get("Architecture", "")
        src_name, src_ver = parse_source_field(pkg, ver, para.get("Source"))

        origins = origin_index.get((pkg, ver), set())
        if "deb.debian.org" in origins:
            origin = "deb.debian.org"
        elif "archive.raspberrypi.com" in origins:
            origin = "archive.raspberrypi.com"
        elif "raspbian.raspberrypi.com" in origins:
            origin = "raspbian.raspberrypi.com"
        elif "+cros" in ver:
            origin = "local-custom-deb"
        else:
            origin = ",".join(sorted(origins)) if origins else "unknown"

        installed_pkgs.append(
            {
                "package": pkg,
                "version": ver,
                "arch": arch,
                "section": sec,
                "source_name": src_name,
                "source_version": src_ver,
                "origin": origin,
            }
        )

    installed_pkgs.sort(key=lambda x: x["package"])

    # Gate 1: No AGPL/Affero licenses.
    for cp_file in sorted(doc_root.glob("*/copyright")):
        txt = cp_file.read_text(encoding="utf-8", errors="replace")
        if AGPL_RE.search(txt):
            raise RuntimeError(
                f"Disallowed AGPL/Affero license detected in {cp_file}"
            )

    # Gates 2-5: Section, copyright presence, and APT origin checks.
    rpi_sources_needed: dict[tuple[str, str], list[str]] = {}
    for p in installed_pkgs:
        pkg = p["package"]
        sec = p["section"]
        origin = p["origin"]

        top_sec = sec.split("/", 1)[0]
        if (
            top_sec in ("non-free", "non-free-firmware", "contrib")
            and pkg not in ALLOWED_NONFREE_PACKAGES
        ):
            raise RuntimeError(f"Unexpected {sec} package installed: {pkg}")

        pkg_doc_dir = doc_root / pkg
        if pkg_doc_dir.is_symlink():
            link_target = os.readlink(pkg_doc_dir)
            if link_target.startswith("/"):
                pkg_doc_dir = rootfs_dir / link_target.lstrip("/")
        cp_path = pkg_doc_dir / "copyright"
        if not cp_path.is_file() or cp_path.stat().st_size == 0:
            raise RuntimeError(
                f"Package '{pkg}' is missing /usr/share/doc/{pkg}/copyright"
            )

        if origin == "raspbian.raspberrypi.com":
            raise RuntimeError(
                "Disallowed raspbian.raspberrypi.com package installed: "
                f"{pkg} ({p['version']})"
            )

        if origin not in ALLOWED_ORIGINS:
            raise RuntimeError(
                f"Disallowed or unknown APT origin '{origin}' for package: "
                f"{pkg} ({p['version']})"
            )

        if origin == "archive.raspberrypi.com":
            if not is_allowed_rpi_pkg(pkg):
                raise RuntimeError(
                    "Unapproved archive.raspberrypi.com package installed: "
                    f"{pkg} ({p['version']})"
                )
            rpi_sources_needed.setdefault(
                (p["source_name"], p["source_version"]), []
            ).append(pkg)

    # Gate 6: Custom component copyright files.
    for comp in REQUIRED_CUSTOM_DOC_DIRS:
        cp_path = doc_root / comp / "copyright"
        if not cp_path.is_file() or cp_path.stat().st_size == 0:
            raise RuntimeError(
                "Missing required custom component license file: "
                f"/usr/share/doc/{comp}/copyright"
            )

    # Gate 7: Python venv check (zero unapproved PyPI packages).
    venv_pattern = str(
        rootfs_dir
        / "etc/chromiumos/src/platform/chameleon/venv/lib/python*/site-packages"
    )
    for sp_dir in glob.glob(venv_pattern):
        for entry in sorted(os.listdir(sp_dir)):
            if entry.endswith((".dist-info", ".egg-info")):
                base = re.split(r"-\d", entry, maxsplit=1)[0]
                if base not in ALLOWED_VENV_PACKAGES:
                    raise RuntimeError(
                        f"Unapproved PyPI package '{entry}' in chameleon venv"
                    )

    # Generate embedded /etc/chromiumos/THIRD_PARTY_NOTICES.txt.
    notices_lines = [
        "CHROMEOS RASPBERRY PI BTPEER IMAGE - THIRD-PARTY SOFTWARE NOTICES",
        "=================================================================",
        "",
        "1. Per-package copyright notices and license texts for installed",
        "   Debian and Raspberry Pi APT packages are embedded in:",
        "     /usr/share/doc/<package>/copyright",
        "   Common license texts referenced by Debian packages reside in:",
        "     /usr/share/common-licenses/",
        "",
        "2. Corresponding source archives for non-Debian-main and custom",
        "   components are in the companion *-sources.tar.gz archive.",
        "",
        f"3. Installed APT Packages Summary ({len(installed_pkgs)} total):",
    ]
    by_origin_counts: dict[str, int] = {}
    for p in installed_pkgs:
        by_origin_counts[p["origin"]] = by_origin_counts.get(p["origin"], 0) + 1
        notices_lines.append(
            f"   - {p['package']} ({p['version']}) "
            f"[source: {p['source_name']}, origin: {p['origin']}] "
            f"-> /usr/share/doc/{p['package']}/copyright"
        )

    notices_lines.extend(
        [
            "",
            "4. Custom & Non-APT Components Copyright / License / Notice Text:",
        ]
    )
    divider = "-" * 65
    for comp in REQUIRED_CUSTOM_DOC_DIRS:
        cp_path = doc_root / comp / "copyright"
        notices_lines.extend(
            [
                "",
                divider,
                f"Component: {comp} (/usr/share/doc/{comp}/copyright)",
                divider,
                cp_path.read_text(encoding="utf-8", errors="replace"),
            ]
        )

    notices_path = rootfs_dir / "etc/chromiumos/THIRD_PARTY_NOTICES.txt"
    notices_path.parent.mkdir(parents=True, exist_ok=True)
    notices_path.write_text("\n".join(notices_lines) + "\n", encoding="utf-8")

    print(
        f"Compliance audit PASSED: {len(installed_pkgs)} APT packages "
        f"({by_origin_counts}), "
        f"{len(rpi_sources_needed)} RPi archive source packages."
    )

    # Download & verify corresponding APT source tarballs for RPi archive pkgs.
    raspi_sources_idx = parse_raspi_sources_index(apt_lists_dir)
    apt_src_cache = cache_dir / "apt-sources"
    apt_src_cache.mkdir(parents=True, exist_ok=True)

    bundled_files: list[tuple[Path, str]] = []
    for (src_name, src_ver), bin_pkgs in sorted(rpi_sources_needed.items()):
        meta = raspi_sources_idx.get((src_name, src_ver))
        if meta is None and ":" in src_ver:
            meta = raspi_sources_idx.get((src_name, src_ver.split(":", 1)[1]))
        if meta is None:
            meta = fetch_raspi_pool_dsc_meta(src_name, src_ver)
        if meta is None:
            raise RuntimeError(
                "Could not find source entry in RPi Sources index or pool for "
                f"{src_name}={src_ver} (binaries: {bin_pkgs})"
            )
        pkg_cache_dir = apt_src_cache / src_name
        pkg_cache_dir.mkdir(parents=True, exist_ok=True)
        for fmeta in meta["files"]:
            fname = fmeta["name"]
            if (
                fname.startswith(FIRMWARE_BINARY_ORIG_PREFIXES)
                and ".orig." in fname
            ):
                print(f"Skipping binary-only firmware orig archive: {fname}")
                continue
            dest = pkg_cache_dir / fname
            if not dest.is_file() or sha256_file(dest) != fmeta["sha256"]:
                url = f"{RASPI_ARCHIVE_BASE_URL}/{meta['directory']}/{fname}"
                print(f"Downloading RPi corresponding source {url} ...")
                tmp_dest = dest.with_name(f"{dest.name}.tmp")
                try:
                    with (
                        urllib.request.urlopen(url, timeout=60) as resp,
                        tmp_dest.open("wb") as out_fh,
                    ):
                        shutil.copyfileobj(resp, out_fh)
                    tmp_dest.replace(dest)
                except Exception:
                    tmp_dest.unlink(missing_ok=True)
                    raise
                actual_sha = sha256_file(dest)
                if actual_sha != fmeta["sha256"]:
                    raise RuntimeError(
                        f"SHA256 mismatch for {fname}: "
                        f"expected {fmeta['sha256']}, got {actual_sha}"
                    )
            bundled_files.append((dest, f"apt-sources/{src_name}/{fname}"))

    # Add stage6 custom third-party source tarballs & patches.
    bluez_dir = rootfs_dir / "etc/chromiumos/src/third_party/bluez-deb"
    if bluez_dir.is_dir():
        for bf in sorted(bluez_dir.iterdir()):
            if bf.is_file() and (
                bf.name.endswith((".dsc", ".tar.xz", ".tar.gz"))
            ):
                bundled_files.append((bf, f"custom-sources/bluez/{bf.name}"))
        patches_dir = bluez_dir / "patches"
        if patches_dir.is_dir():
            for pf in sorted(patches_dir.glob("*.patch")):
                bundled_files.append(
                    (pf, f"custom-sources/bluez/patches/{pf.name}")
                )

    bt_iface_arc = (
        "custom-sources/bt-test-interfaces/bt-test-interfaces-v0.0.6.tar.gz"
    )
    for extra_name, arc_sub in (
        (
            "pipewire-1.1.82.tar.bz2",
            "custom-sources/pipewire/pipewire-1.1.82.tar.bz2",
        ),
        (
            "wireplumber-0.5.2.tar.bz2",
            "custom-sources/wireplumber/wireplumber-0.5.2.tar.bz2",
        ),
        ("phonesim-2.1.tar.gz", "custom-sources/phonesim/phonesim-2.1.tar.gz"),
        ("v0.0.6.tar.gz", bt_iface_arc),
    ):
        cand = cache_dir / extra_name
        if not cand.is_file():
            raise RuntimeError(
                f"Expected cached custom source archive missing: {cand}"
            )
        bundled_files.append((cand, arc_sub))

    bundled_files.append((notices_path, "THIRD_PARTY_NOTICES.txt"))
    build_info = (
        rootfs_dir / "etc/chromiumos/raspios_cros_btpeer_build_info.json"
    )
    if build_info.is_file():
        bundled_files.append(
            (build_info, "raspios_cros_btpeer_build_info.json")
        )

    output_tar_path.parent.mkdir(parents=True, exist_ok=True)
    print(
        f"Creating companion source bundle {output_tar_path} "
        f"({len(bundled_files)} files)..."
    )
    with tarfile.open(output_tar_path, "w:gz") as tf:
        for local_path, arcname in bundled_files:
            tf.add(local_path, arcname=arcname)
    sz_mb = output_tar_path.stat().st_size / (1024 * 1024)
    print(f"Successfully created {output_tar_path} ({sz_mb:.2f} MB)")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rootfs", type=Path, required=True)
    parser.add_argument("--cache-dir", type=Path, required=True)
    parser.add_argument("--output-tar", type=Path, required=True)
    args = parser.parse_args()
    audit_and_collect(args.rootfs, args.cache_dir, args.output_tar)
    return 0


if __name__ == "__main__":
    sys.exit(main())
