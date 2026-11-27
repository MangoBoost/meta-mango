DESCRIPTION = "PfTester DMA buffer provider kernel module"
SECTION = "kernel"
LICENSE = "GPL-2.0-only"
# kdrv-lcpu/ has no LICENSE file; use the SPDX line of the source.
LIC_FILES_CHKSUM = "file://pftester_lcpu.c;beginline=1;endline=1;md5=50d2ba0afecd20f74c12a4bdbcfcfe61"

PFTESTER_URI ?= "git://github.com/MangoBoost/PfTester-SW.git;protocol=https;branch=main"
PFTESTER_SRCREV ?= "91170684156ef8a74e5df7bb694d3e841c64f11f"

SRC_URI = "${PFTESTER_URI}"
SRCREV = "${PFTESTER_SRCREV}"
PV = "1.0+git${SRCPV}"
S = "${WORKDIR}/git/kdrv-lcpu"

inherit module

EXTRA_OEMAKE = "KDIR=${STAGING_KERNEL_BUILDDIR}"

KERNEL_MODULE_AUTOLOAD += "pftester_lcpu"
