// SPDX-License-Identifier: GPL-2.0+
/*
 * (C) Copyright 2024-2025 Zhihe Computing Technology (Shenzhen) Co., Ltd.
 */

#include <cpu_func.h>
#include <asm/io.h>
#include <linux/bitops.h>
#include "include/board.h"

/*
0 x x : Fastboot
1 0 0 : eMMC Boot
1 0 1 : SD Boot,SDIO0
1 1 0 : SPI NAND boot,QSPI0,CS0
1 1 1 : SPI NOR boot,QSPI0,CS0
*/
int loader_get_boot_sel(void)
{
	int boot_sel = readl((void *)SOC_OM_ADDRBASE) & 0x7;
	return boot_sel;
}

#ifdef CONFIG_A200_MELES_OERV
void a200_meles_enable_nor(void)
{
	/* Enable the QSPI0 clock and select native QSPI0 on its six pads. */
	setbits_le32((void *)0xffef010204, BIT(17));
	clrbits_le32((void *)0xffec007400, GENMASK(31, 20) | GENMASK(15, 8));
	clrbits_le32((void *)0xffec007404, GENMASK(3, 0));
}
#endif

/*
 * Check whether the system is in flashing mode.
 */
int uboot_bootrom_fastboot(void)
{
	if (loader_get_boot_sel() == 0) {
		return 1;
	}
	return 0;
}
