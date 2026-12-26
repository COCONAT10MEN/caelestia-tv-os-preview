#!/usr/bin/env bash
# shellcheck disable=SC2034
iso_name="caelestia-tv"
iso_label="CAELESTIA_TV"
iso_publisher="COCONAT10MEN <https://github.com/COCONAT10MEN/caelestia-tv-os>"
iso_application="Caelestia TV OS"
iso_version="${CTV_VERSION:-dev}"
install_dir="arch"
bootmodes=('bios.syslinux' 'uefi.systemd-boot')
pacman_conf="pacman.conf"
airootfs_image_type="squashfs"
# zstd: an old laptop's processor and USB port read it back much faster than xz.
airootfs_image_tool_options=('-comp' 'zstd' '-Xcompression-level' '19' '-b' '512K')
file_permissions=()
