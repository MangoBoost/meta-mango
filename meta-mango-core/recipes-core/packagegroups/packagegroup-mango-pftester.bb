SUMMARY = "MangoBoost PfTester on-card packages"
DESCRIPTION = "The PfTester engine and the kernel module that provides its \
DMA buffers."
LICENSE = "MIT"

PACKAGE_ARCH = "${MACHINE_ARCH}"

inherit packagegroup

RDEPENDS:${PN} = " \
    pftester-engine \
    pftester-lcpu \
"
