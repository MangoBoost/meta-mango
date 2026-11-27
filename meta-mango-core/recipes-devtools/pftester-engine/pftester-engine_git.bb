SUMMARY = "MangoBoost BoostX platform-tester on-card engine"
DESCRIPTION = "On-card PfTester engine (pfcore) and its eBPF interpreter (libpfebpf.so)."
HOMEPAGE = "https://github.com/MangoBoost/PfTester-SW"
SECTION = "devel/python"
LICENSE = "BSD-3-Clause"
LIC_FILES_CHKSUM = "file://LICENSE;md5=3e12b41d8a3b24c1594e834fe43d6e0c"

PFTESTER_URI ?= "git://github.com/MangoBoost/PfTester-SW.git;protocol=https;branch=main"
PFTESTER_SRCREV ?= "91170684156ef8a74e5df7bb694d3e841c64f11f"

SRC_URI = "${PFTESTER_URI} \
    file://pftester-engine.service \
    file://pftester-engine.default \
    file://interface.json \
"
SRCREV = "${PFTESTER_SRCREV}"
PV = "0.0.1+git${SRCPV}"
S = "${WORKDIR}/git"

inherit python_setuptools_build_meta systemd
FILESEXTRAPATHS:prepend := "${THISDIR}/files:"

# pfcore loads libpfebpf.so through ctypes and cannot build it on the card.
do_compile:append() {
    ${CC} -std=gnu11 -O2 -fPIC -shared -I${S}/pfrun ${LDFLAGS} \
        -o ${S}/pfrun/libpfebpf.so ${S}/pfrun/ebpf.c ${S}/pfrun/dma_sync.c
}

do_install:append() {
    install -d ${D}${libdir}
    install -m 0644 ${S}/pfrun/libpfebpf.so ${D}${libdir}/libpfebpf.so
    install -d ${D}${systemd_system_unitdir}
    install -m 0644 ${WORKDIR}/pftester-engine.service ${D}${systemd_system_unitdir}/
    install -d ${D}${sysconfdir}/default
    install -m 0644 ${WORKDIR}/pftester-engine.default ${D}${sysconfdir}/default/pftester-engine
    install -d ${D}${datadir}/pftester
    install -m 0644 ${WORKDIR}/interface.json ${D}${datadir}/pftester/interface.json
    install -d ${D}${localstatedir}/lib/pftester
}

# Keep the unversioned libpfebpf.so in the main package, not in ${PN}-dev.
SOLIBS = ".so"
FILES_SOLIBSDEV = ""
FILES:${PN} += " ${libdir}/libpfebpf.so ${datadir}/pftester/interface.json "
CONFFILES:${PN} = "${sysconfdir}/default/pftester-engine"
INSANE_SKIP:${PN} += "ldflags"

SYSTEMD_SERVICE:${PN} = "pftester-engine.service"
SYSTEMD_AUTO_ENABLE:${PN} = "enable"

RDEPENDS:${PN} = " \
    python3-core python3-mmap python3-ctypes python3-fcntl python3-json \
    python3-logging python3-datetime python3-io python3-threading \
    python3-netclient python3-compression python3-misc \
"
