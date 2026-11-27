SUMMARY = "MangoBoost system configuration files"
DESCRIPTION = "systemd-networkd configuration that gives the management \
netdev of mango-mgmt its address."
SECTION = "base"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = "file://20-mango_mgmt.network"

S = "${WORKDIR}"

RDEPENDS:${PN} = "systemd"

do_install() {
    install -d ${D}${sysconfdir}/systemd/network
    install -m 0644 ${S}/20-mango_mgmt.network ${D}${sysconfdir}/systemd/network/
}

FILES:${PN} = "${sysconfdir}/systemd/network/20-mango_mgmt.network"
CONFFILES:${PN} = "${sysconfdir}/systemd/network/20-mango_mgmt.network"
