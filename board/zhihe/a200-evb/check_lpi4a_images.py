#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0+
"""Check A200-based TH1520 firmware images and inputs offline."""

import argparse
import gzip
import hashlib
from pathlib import Path
import re
import struct

import libfdt


RVBL_MAGIC = b'\x6f\x00\x10\x00RVBL'
RVBL_HEADER_SIZE = 0x800
SPL_BSS_OFFSET = 0x140000
BOARDS = {
    'lpi4a': ('th1520-lichee-pi-4a', 'fdt-licheepi', 'sipeed,lichee-pi-4a'),
    'ahead': ('th1520-beaglev-ahead', 'fdt-ahead', 'beagle,beaglev-ahead'),
    'meles': ('th1520-milkv-meles', 'fdt-meles', 'milkv,meles'),
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_rvbl(image, spl, fit, media, nor_geometry):
    require(len(image) >= RVBL_HEADER_SIZE, 'truncated RVBL header')
    magic, image_size, payload_size = struct.unpack_from('<8sII', image)
    expected_size = (RVBL_HEADER_SIZE + len(spl) + 15) & ~15
    require(magic == RVBL_MAGIC, 'bad RVBL magic')
    require(image_size == expected_size, 'incorrect RVBL SPL length')
    require(not any(image[16:RVBL_HEADER_SIZE]), 'nonzero RVBL reserved bytes')
    require(image[RVBL_HEADER_SIZE:RVBL_HEADER_SIZE + len(spl)] == spl,
            'RVBL SPL does not match the assembled SPL')
    require(not any(image[RVBL_HEADER_SIZE + len(spl):image_size]),
            'nonzero alignment padding after SPL')
    if media == 'ram':
        require(payload_size == len(fit), 'incorrect RVBL RAM payload length')
        require(image[image_size:] == fit, 'RAM payload does not match the FIT')
        require(len(image) <= SPL_BSS_OFFSET, 'RAM image overlaps SPL BSS')
        return image_size, payload_size, image_size

    if media == 'nor':
        capacity, alignment = nor_geometry
        fit_offset, pad = 0x80000, b'\xff'
    else:
        fit_offset, capacity, alignment, pad = 0xd0000, 0x400000, 512, b'\x00'
    require(payload_size == 0, 'cold boot header must report no appended payload')
    require(image_size <= fit_offset, 'wrapped SPL overlaps the cold boot FIT')
    require(image[image_size:fit_offset] == pad * (fit_offset - image_size),
            'unexpected padding before cold boot FIT')
    fit_end = fit_offset + len(fit)
    require(image[fit_offset:fit_end] == fit, f'missing or different FIT at {fit_offset:#x}')
    padded_end = (fit_end + alignment - 1) & -alignment
    require(len(image) == padded_end <= capacity, 'wrong cold boot image length')
    require(image[fit_end:] == pad * (padded_end - fit_end),
            'unexpected trailing alignment padding')
    return image_size, payload_size, fit_offset


def check_fit(fit, inputs, board, fdt_name):
    tree = libfdt.Fdt(fit)
    require(tree.totalsize() == len(fit), 'FIT must contain all image data inline')
    configs = tree.path_offset('/configurations')
    require(tree.getprop(configs, 'default').as_str() == board, 'wrong default FIT config')
    config = tree.subnode_offset(configs, board)
    require(tree.getprop(config, 'fdt').as_str() == fdt_name and
            tree.getprop(config, 'firmware').as_str() == 'opensbi-1' and
            bytes(tree.getprop(config, 'loadables')) == b'u-boot-1\0aon-1\0',
            'wrong FIT handoff or loadables')

    for name, (path, address, compression) in inputs.items():
        node = tree.path_offset('/images/' + name)
        require(tree.getprop(node, 'load').as_uint64() == address,
                f'{name}: incorrect load address')
        if name != fdt_name:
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


def check_board(tree, compatible):
    compatibles = bytes(tree.getprop(0, 'compatible')).rstrip(b'\0').split(b'\0')
    require(compatibles[0] == compatible.encode() and compatibles[-1] == b'thead,th1520',
            'wrong board compatible')


def nor_image_geometry(build):
    config = dict(re.findall(r'^(CONFIG_\w+)=(.*)$', (build / '.config').read_text(), re.M))
    if config.get('CONFIG_ENV_IS_IN_SPI_FLASH') != 'y':
        return 0x800000, 1

    offset = int(config['CONFIG_ENV_OFFSET'], 0)
    size = int(config['CONFIG_ENV_SIZE'], 0)
    sector = int(config['CONFIG_ENV_SECT_SIZE'], 0)
    require(sector == 0x1000 and offset % sector == 0 and size % sector == 0 and
            0 < size <= 0x800000 - offset, 'invalid Meles SPI environment region')
    print(f'Meles SPI environment: [{offset:#x}, {offset + size:#x}), erase size {sector:#x}')
    return offset, sector


def check_control_fdt(build, compatible, spi_boot):
    uboot = (build / 'u-boot-dtb.bin').read_bytes()
    dtb = (build / 'u-boot.dtb').read_bytes()
    offset = len(uboot) - len(dtb)
    # The vendor SPL searches only this window for the appended DTB.
    require(0x80000 <= offset < 0x180000 and offset % 4 == 0 and
            uboot[offset:] == dtb, 'U-Boot control FDT outside SPL search window')

    for path in [build / 'u-boot.dtb', build / 'spl/u-boot-spl.dtb']:
        tree = libfdt.Fdt(path.read_bytes())
        check_board(tree, compatible)
        aliases = tree.path_offset('/aliases')
        if spi_boot:
            spi = '/soc/spi@ffea000000'
            bus = tree.path_offset(spi)
            flash = tree.path_offset(spi + '/flash@0')
            require(tree.getprop(aliases, 'spi0').as_str() == spi and
                    tree.getprop(bus, 'status').as_str() == 'okay' and
                    tree.getprop(bus, 'compatible').as_str() == 'snps,dw-apb-ssi' and
                    tree.getprop(flash, 'compatible').as_str() == 'jedec,spi-nor' and
                    tree.getprop(flash, 'reg').as_uint32() == 0 and
                    tree.getprop(flash, 'spi-max-frequency').as_uint32() == 10000000,
                    f'{path.name}: wrong QSPI0 NOR binding')
            clock = tree.node_offset_by_phandle(tree.getprop(bus, 'clocks').as_uint32())
            require(tree.getprop(clock, 'clock-frequency').as_uint32() == 792000000,
                    f'{path.name}: wrong QSPI0 input clock')
            if path.name == 'u-boot-spl.dtb':
                continue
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
    parser.add_argument('--board', choices=BOARDS, default='lpi4a')
    parser.add_argument('--opensbi', type=Path, required=True)
    parser.add_argument('--aon', type=Path, required=True)
    args = parser.parse_args()
    build = args.build
    board, fdt_name, compatible = BOARDS[args.board]
    opensbi_dtb = build / f'arch/riscv/dts/th1520-{args.board}-opensbi.dtb'
    spi_boot = args.board == 'meles'

    try:
        spl = (build / 'spl/u-boot-spl.bin').read_bytes()
        fit = (build / 'binman-riscv-boot.itb').read_bytes()
        check_fit(fit, {
            fdt_name: (opensbi_dtb, 0x0c000000, 'gzip'),
            'opensbi-1': (args.opensbi, 0x0, 'gzip'),
            'u-boot-1': (build / 'u-boot-dtb.bin', 0x10000000, 'gzip'),
            'aon-1': (args.aon, 0xffffef8000, 'none'),
        }, board, fdt_name)
        require(args.aon.read_bytes().startswith(b'AON_CONFIG\0' b'1.0.0\0') and
                0xc00 < args.aon.stat().st_size <= 0x10000,
                'unexpected AON header or size')
        check_board(libfdt.Fdt(opensbi_dtb.read_bytes()), compatible)
        check_control_fdt(build, compatible, spi_boot)

        cold_boot = ('binman-spi-nor-loader.img', 'nor') if spi_boot else (
            'binman-emmc_boot-loader.img', 'emmc')
        nor_geometry = nor_image_geometry(build) if spi_boot else None
        for filename, media in [('binman-spl-with-fit-rvbl.bin', 'ram'), cold_boot]:
            image = (build / filename).read_bytes()
            image_size, payload_size, fit_offset = check_rvbl(image, spl, fit, media,
                                                              nor_geometry)
            print(f'{filename}: {len(image)} bytes, SPL wrapper {image_size:#x}, '
                  f'RVBL payload {payload_size:#x}, FIT at {fit_offset:#x}, '
                  f'SHA256 {hashlib.sha256(image).hexdigest()}')
    except (OSError, KeyError, ValueError, libfdt.FdtException) as error:
        parser.exit(1, f'image validation failed: {error}\n')


if __name__ == '__main__':
    main()
