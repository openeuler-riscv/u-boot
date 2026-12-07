#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0+
"""Check the Lichee Pi 4A firmware image layout and inputs offline."""

import argparse
import gzip
import hashlib
from pathlib import Path
import struct

import libfdt


RVBL_MAGIC = b'\x6f\x00\x10\x00RVBL'
RVBL_HEADER_SIZE = 0x800
FIT_OFFSET = 0x680 * 512
BOOT_PART_SIZE = 0x400000
SPL_BSS_OFFSET = 0x140000
BOARD = 'th1520-lichee-pi-4a'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_rvbl(image, spl, fit, in_ram):
    require(len(image) >= RVBL_HEADER_SIZE, 'truncated RVBL header')
    magic, image_size, payload_size = struct.unpack_from('<8sII', image)
    expected_size = (RVBL_HEADER_SIZE + len(spl) + 15) & ~15
    require(magic == RVBL_MAGIC, 'bad RVBL magic')
    require(image_size == expected_size, 'incorrect RVBL SPL length')
    require(not any(image[16:RVBL_HEADER_SIZE]), 'nonzero RVBL reserved bytes')
    require(image[RVBL_HEADER_SIZE:RVBL_HEADER_SIZE + len(spl)] == spl,
            'RVBL SPL does not match the assembled SPL')
    if in_ram:
        require(payload_size == len(fit), 'incorrect RVBL RAM payload length')
        require(image[image_size:] == fit, 'RAM payload does not match the FIT')
        require(len(image) <= SPL_BSS_OFFSET, 'RAM image overlaps SPL BSS')
        padding_end = image_size
    else:
        require(payload_size == 0, 'BOOT0 header must report no appended payload')
        require(image_size <= FIT_OFFSET, 'wrapped SPL overlaps the BOOT0 FIT')
        require(image[FIT_OFFSET:FIT_OFFSET + len(fit)] == fit,
                'BOOT0 FIT is missing or different at sector 0x680')
        require(len(image) % 512 == 0 and len(image) <= BOOT_PART_SIZE,
                'BOOT0 image is unaligned or exceeds 4 MiB')
        require(not any(image[FIT_OFFSET + len(fit):]), 'nonzero BOOT0 trailing padding')
        padding_end = FIT_OFFSET
    require(not any(image[RVBL_HEADER_SIZE + len(spl):padding_end]),
            'nonzero padding after SPL')
    return image_size, payload_size


def check_fit(fit, inputs):
    tree = libfdt.Fdt(fit)
    require(tree.totalsize() == len(fit), 'FIT must contain all image data inline')
    configs = tree.path_offset('/configurations')
    require(tree.getprop(configs, 'default').as_str() == BOARD, 'wrong default FIT config')
    config = tree.subnode_offset(configs, BOARD)
    require(tree.getprop(config, 'fdt').as_str() == 'fdt-licheepi' and
            tree.getprop(config, 'firmware').as_str() == 'opensbi-1' and
            bytes(tree.getprop(config, 'loadables')) == b'u-boot-1\0aon-1\0',
            'wrong FIT handoff or loadables')

    for name, (path, address, compression) in inputs.items():
        node = tree.path_offset('/images/' + name)
        require(tree.getprop(node, 'load').as_uint64() == address,
                f'{name}: incorrect load address')
        if name != 'fdt-licheepi':
            require(tree.getprop(node, 'entry').as_uint64() == address,
                    f'{name}: incorrect entry address')
        require(tree.getprop(node, 'compression').as_str() == compression,
                f'{name}: incorrect compression')
        data = bytes(tree.getprop(node, 'data'))
        hash_node = tree.subnode_offset(node, 'hash')
        require(tree.getprop(hash_node, 'algo').as_str() == 'sha256' and
                tree.getprop(hash_node, 'value') == hashlib.sha256(data).digest(),
                f'{name}: incorrect FIT hash')
        payload = gzip.decompress(data) if compression == 'gzip' else data
        require(payload == path.read_bytes(), f'{name}: wrong packaged input')
        print(f'{name}: {len(data)} bytes stored, {len(payload)} bytes loaded at {address:#x}')


def check_control_fdt(build):
    uboot = (build / 'u-boot-dtb.bin').read_bytes()
    dtb = (build / 'u-boot.dtb').read_bytes()
    offset = len(uboot) - len(dtb)
    # The vendor SPL searches only this window for the appended DTB.
    require(0x80000 <= offset < 0x180000 and offset % 4 == 0 and
            uboot[offset:] == dtb, 'U-Boot control FDT outside SPL search window')

    for path in [build / 'u-boot.dtb', build / 'spl/u-boot-spl.dtb']:
        tree = libfdt.Fdt(path.read_bytes())
        aliases = tree.path_offset('/aliases')
        require(tree.getprop(aliases, 'mmc0').as_str() == '/soc/sdhci@ffe7080000',
                f'{path.name}: wrong eMMC alias')
        tree.path_offset('/soc/sdhci@ffe7080000')
    control = libfdt.Fdt(dtb)
    require(control.getprop(control.path_offset('/aliases'), 'mmc1').as_str() ==
            '/soc/sd@ffe7090000', 'wrong SD alias')
    control.path_offset('/soc/sd@ffe7090000')
    control.path_offset('/soc/aon/aon_pmic_config')
    control.path_offset('/config')
    print(f'Appended U-Boot control FDT: offset {offset:#x}, {len(dtb)} bytes')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('build', type=Path, help='U-Boot build directory')
    parser.add_argument('--opensbi', type=Path, required=True)
    parser.add_argument('--aon', type=Path, required=True)
    args = parser.parse_args()
    build = args.build

    try:
        spl = (build / 'spl/u-boot-spl.bin').read_bytes()
        fit = (build / 'binman-riscv-boot.itb').read_bytes()
        check_fit(fit, {
            'fdt-licheepi': (build / 'arch/riscv/dts/th1520-lpi4a-opensbi.dtb',
                            0x0c000000, 'gzip'),
            'opensbi-1': (args.opensbi, 0x0, 'gzip'),
            'u-boot-1': (build / 'u-boot-dtb.bin', 0x10000000, 'gzip'),
            'aon-1': (args.aon, 0xffffef8000, 'none'),
        })
        require(args.aon.read_bytes().startswith(b'AON_CONFIG\0' b'1.0.0\0') and
                0xc00 < args.aon.stat().st_size <= 0x10000,
                'unexpected AON header or size')
        check_control_fdt(build)

        for filename, in_ram in [('binman-spl-with-fit-rvbl.bin', True),
                                 ('binman-emmc_boot-loader.img', False)]:
            image = (build / filename).read_bytes()
            image_size, payload_size = check_rvbl(image, spl, fit, in_ram)
            fit_offset = image_size if in_ram else FIT_OFFSET
            print(f'{filename}: {len(image)} bytes, SPL wrapper {image_size:#x}, '
                  f'RVBL payload {payload_size:#x}, FIT at {fit_offset:#x}, '
                  f'SHA256 {hashlib.sha256(image).hexdigest()}')
    except (OSError, ValueError, libfdt.FdtException) as error:
        parser.exit(1, f'image validation failed: {error}\n')


if __name__ == '__main__':
    main()
