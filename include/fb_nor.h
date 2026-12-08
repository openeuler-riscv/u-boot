/* SPDX-License-Identifier: GPL-2.0+ */
/*
 * (C) Copyright 2025 Zhihe Computing Technology (Shenzhen) Co., Ltd.
 */

#ifndef _FB_NOR_H_
#define _FB_NOR_H_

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
			      u32 download_bytes, char *response);

/**
 * fastboot_nor_flash_erase() - Erase NOR for fastboot
 *
 * @cmd: Named device to erase
 * @response: Pointer to fastboot response buffer
 */
void fastboot_nor_erase(const char *cmd, char *response);

/**
 * fastboot_nor_get_part_size() - Look up a supported NOR target
 * @name: Name of the target
 * @size: Optional output for the target size in bytes
 * Return: 0 on success or -ENOENT if the target is unavailable
 */
int fastboot_nor_get_part_size(const char *name, size_t *size);
#endif
