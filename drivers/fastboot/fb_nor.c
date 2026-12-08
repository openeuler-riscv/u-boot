// SPDX-License-Identifier: GPL-2.0+
/*
 * (C) Copyright 2025 Zhihe Computing Technology (Shenzhen) Co., Ltd.
 */

#include <config.h>
#include <blk.h>
#include <mtd.h>

#include <fastboot.h>
#include <fb_nor.h>

#ifdef CONFIG_FASTBOOT_MMC_RAW_DISK_ONLY
#include <asm/unaligned.h>
#include <memalign.h>
#include <sparse_format.h>
#endif

static struct mtd_info *get_mtd_by_name(const char *name)
{
	struct mtd_info *mtd;

	if (!name || !*name || mtd_probe_devices())
		return NULL;

	mtd = get_mtd_device_nm(name);
	return IS_ERR(mtd) ? NULL : mtd;
}

#ifdef CONFIG_FASTBOOT_MMC_RAW_DISK_ONLY
static bool nor_is_fixed_partition(struct mtd_info *mtd)
{
	struct mtd_info *parent = mtd->parent;
	ofnode partitions, node;

	if (!parent || parent->parent || !parent->dev ||
	    mtd->type != MTD_NORFLASH || !(mtd->flags & MTD_WRITEABLE) ||
	    !mtd->erasesize || !mtd->size || mtd->size % mtd->erasesize ||
	    mtd->offset % mtd->erasesize)
		return false;

	partitions = ofnode_find_subnode(mtd_get_ofnode(parent), "partitions");
	if (!ofnode_valid(partitions) || !ofnode_is_enabled(partitions) ||
	    !ofnode_device_is_compatible(partitions, "fixed-partitions"))
		return false;

	/* Environment mtdparts can override the partition table. */
	ofnode_for_each_subnode(node, partitions) {
		const char *label = ofnode_read_string(node, "label");
		fdt_size_t size;
		fdt_addr_t offset;

		if (!label)
			label = ofnode_read_string(node, "name");
		if (!label || strcmp(label, mtd->name) ||
		    !ofnode_is_enabled(node) || ofnode_read_bool(node, "read-only"))
			continue;
		offset = ofnode_get_addr_size_index_notrans(node, 0, &size);
		if (offset != FDT_ADDR_T_NONE && offset == mtd->offset &&
		    size == mtd->size)
			return true;
	}
	return false;
}

static const char *nor_update(struct mtd_info *mtd, const u8 *data, u32 bytes)
{
	const u32 sector = mtd->erasesize;
	const char *error = NULL;
	u8 *readback;
	u32 offset;

	readback = malloc_cache_aligned(sector);
	if (!readback)
		return "cannot allocate NOR readback buffer";

	for (offset = 0; offset < bytes; offset += sector) {
		struct erase_info erase = {
			.mtd = mtd,
			.addr = offset,
			.len = sector,
		};
		size_t len;

		if (mtd_read(mtd, offset, sector, &len, readback) || len != sector) {
			error = "NOR read failed";
			break;
		}
		if (!memcmp(readback, data + offset, sector))
			continue;
		if (mtd_erase(mtd, &erase)) {
			error = "NOR erase failed";
			break;
		}
		if (mtd_write(mtd, offset, sector, &len, data + offset) ||
		    len != sector) {
			error = "NOR write failed";
			break;
		}
		if (mtd_read(mtd, offset, sector, &len, readback) || len != sector ||
		    memcmp(readback, data + offset, sector)) {
			error = "NOR readback verification failed";
			break;
		}
	}
	free(readback);
	if (error)
		printf("%s at offset 0x%x\n", error, offset);
	return error;
}

static void nor_flash_raw(struct mtd_info *mtd, const void *buffer, u32 bytes,
			  char *response)
{
	const char *error;

	if (!bytes || bytes > mtd->size || bytes % mtd->erasesize) {
		fastboot_fail("NOR image is empty, unaligned or too large", response);
		return;
	}
	if (bytes >= sizeof(u32) &&
	    get_unaligned_le32(buffer) == SPARSE_HEADER_MAGIC) {
		fastboot_fail("NOR requires a raw image", response);
		return;
	}
	error = nor_update(mtd, buffer, bytes);
	if (error) {
		fastboot_fail(error, response);
		return;
	}
	printf("Verified %u bytes on %s\n", bytes, mtd->name);
	fastboot_okay(NULL, response);
}
#endif

static struct mtd_info *get_nor_target(const char *name)
{
	struct mtd_info *mtd = get_mtd_by_name(name);

#ifdef CONFIG_FASTBOOT_MMC_RAW_DISK_ONLY
	if (mtd && !nor_is_fixed_partition(mtd)) {
		put_mtd_device(mtd);
		return NULL;
	}
#endif
	return mtd;
}

int fastboot_nor_get_part_size(const char *name, size_t *size)
{
	struct mtd_info *mtd = get_nor_target(name);

	if (!mtd)
		return -ENOENT;
	if (size)
		*size = mtd->size;
	put_mtd_device(mtd);
	return 0;
}

/**
 * fastboot_nor_flash_write() - Write image to NOR for fastboot
 *
 * @cmd: Named device to write image to
 * @download_buffer: Pointer to image data
 * @download_bytes: Size of image data
 * @response: Pointer to fastboot response buffer
 * Return: true if a NOR target handled the request
 */
bool fastboot_nor_flash_write(const char *cmd, void *download_buffer,
			      u32 download_bytes, char *response)
{
	struct mtd_info *mtd = get_nor_target(cmd);

#ifndef CONFIG_FASTBOOT_MMC_RAW_DISK_ONLY
	size_t retlen;
	int ret;
#endif

	if (!mtd)
		return false;

#ifdef CONFIG_FASTBOOT_MMC_RAW_DISK_ONLY
	nor_flash_raw(mtd, download_buffer, download_bytes, response);
#else
	printf("Flashing raw image at offset 0x%llx\n", mtd->offset);
	ret = mtd_write(mtd, 0, download_bytes, &retlen, download_buffer);

	if (ret || retlen != download_bytes) {
		fastboot_fail("error writing the image", response);
	} else {
		printf("........ wrote %u bytes to '%s'\n",
		       download_bytes, mtd->name);
		fastboot_okay(NULL, response);
	}
#endif
	put_mtd_device(mtd);
	return true;
}

/**
 * fastboot_nor_flash_erase() - Erase NOR for fastboot
 *
 * @cmd: Named device to erase
 * @response: Pointer to fastboot response buffer
 */
void fastboot_nor_erase(const char *cmd, char *response)
{
	int ret;

	struct mtd_info *mtd = NULL;
	struct erase_info erase = { 0 };

	mtd = get_nor_target(cmd);

	if (mtd == NULL) {
		pr_err("mtd device %s not found", cmd);
		return;
	}

	printf("Erasing blocks 0x%llx to 0x%llx\n", mtd->offset, mtd->offset + mtd->size);

	erase.mtd = mtd;
	erase.addr = 0;
	erase.len = mtd->size;

	ret = mtd_erase(mtd, &erase);
	if (ret) {
		fastboot_fail("failed erasing from device", response);
		put_mtd_device(mtd);
		return;
	}

	printf("........ erased 0x%llx bytes from '%s'\n",
	       mtd->size, mtd->name);
	put_mtd_device(mtd);

	fastboot_okay(NULL, response);
}
