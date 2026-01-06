#!/usr/bin/env bash
set -euo pipefail

# ==========================================================
# Configuration (update if necessary)
# ==========================================================
PRINTER_HOST="${PRINTER_HOST:-63.19.1.253}"
PRINTER_USER="${PRINTER_USER:-root}"
SSH_OPTS="${SSH_OPTS:--o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null}"

# Path to your extracted firmware's U-Boot binary
UBOOT_BIN_SRC="/Users/richardconescu/git/K2Mac/output/extracted/CR0CN240110C10_ota_img_V1.1.2.10/uboot"

# Optional: your extracted DTB (from firmware image)
DTB_SRC="${DTB_SRC:-${PWD}/sun8iw20p1.dtb}"

WORKDIR="${PWD}/sun8iw20_work"
OUT_DIR="${WORKDIR}/out"
QEMU_DIR="${WORKDIR}/qemu"
ARM_TARGET_LIST="arm-softmmu"

mkdir -p "${WORKDIR}" "${OUT_DIR}"

# ==========================================================
# 1) Pull live info from printer using rsync (BusyBox-friendly)
# ==========================================================
echo "==> Checking SSH connectivity to ${PRINTER_USER}@${PRINTER_HOST}"
if ! ssh ${SSH_OPTS} "${PRINTER_USER}@${PRINTER_HOST}" 'echo ok' >/dev/null 2>&1; then
  echo "ERROR: Cannot SSH to ${PRINTER_USER}@${PRINTER_HOST}"
  exit 1
fi

REMOTE_TMP="/tmp/qemu_probe_$$"
echo "==> Gathering live board data over SSH..."

ssh ${SSH_OPTS} "${PRINTER_USER}@${PRINTER_HOST}" "set -e;
mkdir -p ${REMOTE_TMP};
command -v dtc >/dev/null 2>&1 && dtc -I fs -O dts -o ${REMOTE_TMP}/running.dts /sys/firmware/devicetree/base || true;
[ ! -s ${REMOTE_TMP}/running.dts ] && [ -e /sys/firmware/fdt ] && cp /sys/firmware/fdt ${REMOTE_TMP}/running.dtb || true;
cat /proc/cpuinfo > ${REMOTE_TMP}/cpuinfo.txt 2>/dev/null || true;
cat /proc/iomem > ${REMOTE_TMP}/iomem.txt 2>/dev/null || true;
cat /proc/interrupts > ${REMOTE_TMP}/interrupts.txt 2>/dev/null || true;
dmesg > ${REMOTE_TMP}/dmesg.txt 2>/dev/null || true;
[ -f /etc/hostname ] && cat /etc/hostname > ${REMOTE_TMP}/hostname.txt || true;
[ -f /etc/os-release ] && cat /etc/os-release > ${REMOTE_TMP}/os-release.txt || true;
command -v fw_printenv >/dev/null 2>&1 && fw_printenv > ${REMOTE_TMP}/uenv.txt || true;
"

echo "==> Using rsync to pull collected data..."
mkdir -p "${WORKDIR}/remote_dump"
rsync -avz -e "ssh ${SSH_OPTS}" \
  ${PRINTER_USER}@${PRINTER_HOST}:${REMOTE_TMP}/ \
  ${WORKDIR}/remote_dump/ || true

ssh ${SSH_OPTS} "${PRINTER_USER}@${PRINTER_HOST}" "rm -rf ${REMOTE_TMP}" || true
echo "==> Remote data saved under ${WORKDIR}/remote_dump"

# ==========================================================
# 2) Use runtime DTS if found, otherwise convert DTB
# ==========================================================
DTS_PATH=""
if [ -s "${WORKDIR}/remote_dump/running.dts" ]; then
  DTS_PATH="${WORKDIR}/remote_dump/running.dts"
else
  if [ ! -f "${DTB_SRC}" ]; then
    echo "ERROR: No DTS from printer and DTB_SRC not found at ${DTB_SRC}"
    exit 1
  fi
  DTS_PATH="${OUT_DIR}/firmware_extracted.dts"
  dtc -I dtb -O dts -o "${DTS_PATH}" "${DTB_SRC}"
fi

# ==========================================================
# 3) Parse UART + DRAM info
# ==========================================================
UART_BASE_HEX="$(awk '
  BEGIN{IGNORECASE=1}
  /uart@/ {ua=$0}
  /reg = <0x[0-9a-fA-F]+/ {
    if (ua ~ /uart@/ && match($0, /<0x([0-9a-fA-F]+)/, m)) {print "0x" m[1]; exit}
  }' "${DTS_PATH}" 2>/dev/null || true)"
[ -z "${UART_BASE_HEX}" ] && UART_BASE_HEX="0x02500000"

RAM_START_HEX="$(grep -A2 -E 'dram@|memory@' "${DTS_PATH}" | grep -o '0x[0-9a-fA-F]\+' | head -n1 || true)"
RAM_SIZE_HEX="$(grep -A4 -E 'dram@|memory@' "${DTS_PATH}" | grep -o '0x[0-9a-fA-F]\+' | sed -n '2p' || true)"

# Default/fallback for Allwinner T113
[ -z "${RAM_START_HEX}" ] && RAM_START_HEX="0x40000000"
[ "${RAM_START_HEX}" = "0x00" ] && RAM_START_HEX="0x40000000"
[ -z "${RAM_SIZE_HEX}" ] && RAM_SIZE_HEX="0x40000000"

echo "==> Parsed UART base: ${UART_BASE_HEX}"
echo "==> Parsed RAM start: ${RAM_START_HEX}, size: ${RAM_SIZE_HEX}"

# ==========================================================
# 4) Build DTB-appended U-Boot
# ==========================================================
if [ ! -f "${UBOOT_BIN_SRC}" ]; then
  echo "ERROR: U-Boot blob not found at ${UBOOT_BIN_SRC}"
  exit 1
fi

if [ ! -f "${WORKDIR}/remote_dump/running.dtb" ] && [ ! -f "${DTB_SRC}" ]; then
  echo "ERROR: No DTB found to append to U-Boot."
  exit 1
fi

# Prefer runtime DTB
if [ -f "${WORKDIR}/remote_dump/running.dtb" ]; then
  DTB_USE="${WORKDIR}/remote_dump/running.dtb"
else
  DTB_USE="${DTB_SRC}"
fi

UBOOT_DTB_BIN="${OUT_DIR}/u-boot-dtb.bin"
cp "${UBOOT_BIN_SRC}" "${UBOOT_DTB_BIN}"
cat "${DTB_USE}" >> "${UBOOT_DTB_BIN}"
echo "==> Created DTB-appended U-Boot at ${UBOOT_DTB_BIN}"

# ==========================================================
# 5) Clone and patch QEMU
# ==========================================================
if [ ! -d "${QEMU_DIR}" ]; then
  echo "==> Cloning QEMU source..."
  git clone https://github.com/qemu/qemu.git "${QEMU_DIR}"
fi

cd "${QEMU_DIR}"
MACH_C="hw/arm/sun8iw20p1_creality.c"

if [ ! -f "${MACH_C}" ]; then
  cat > "${MACH_C}" <<EOF
/*
 * Minimal sun8iw20p1 (Allwinner T113-I) skeleton machine for Creality boards.
 */

#include "qemu/osdep.h"
#include "hw/boards.h"
#include "hw/sysbus.h"
#include "hw/char/serial.h"
#include "hw/arm/arm.h"
#include "exec/address-spaces.h"
#include "sysemu/sysemu.h"
#include "qemu/log.h"

#define TYPE_AW_T113_MACHINE "sun8iw20p1-creality"
#define AW_T113_MACHINE(obj) OBJECT_CHECK(MachineState, (obj), TYPE_AW_T113_MACHINE)

static void aw_t113_init(MachineState *ms)
{
    MemoryRegion *sysmem = get_system_memory();
    MemoryRegion *ram = g_new0(MemoryRegion, 1);

    hwaddr ram_base = (hwaddr)${RAM_START_HEX};
    uint64_t ram_size = (uint64_t)${RAM_SIZE_HEX};
    hwaddr uart_base = (hwaddr)${UART_BASE_HEX};

    memory_region_init_ram(ram, NULL, "aw.t113.ram", ram_size, &error_fatal);
    memory_region_add_subregion(sysmem, ram_base, ram);

    DeviceState *uart = qdev_new(TYPE_SERIAL_16550);
    qdev_prop_set_chr(uart, "chardev", serial_hd(0));
    qdev_prop_set_uint32(uart, "fifo-size", 16);
    SysBusDevice *s = SYS_BUS_DEVICE(uart);
    sysbus_realize_and_unref(s, &error_fatal);
    sysbus_mmio_map(s, 0, uart_base);

    qemu_log_mask(LOG_GUEST_ERROR,
        "sun8iw20p1-creality: RAM @ 0x%llx size 0x%llx, UART @ 0x%llx\\n",
        (unsigned long long)ram_base,
        (unsigned long long)ram_size,
        (unsigned long long)uart_base);
}

static void aw_t113_class_init(ObjectClass *oc, void *data)
{
    MachineClass *mc = MACHINE_CLASS(oc);
    mc->desc = "Allwinner T113-I (sun8iw20p1) minimal (Creality)";
    mc->init = aw_t113_init;
    mc->ignore_memory_transaction_failures = true;
    mc->default_cpu_type = ARM_CPU_TYPE_NAME("cortex-a7");
}

static const TypeInfo aw_t113_info = {
    .name          = TYPE_AW_T113_MACHINE,
    .parent        = TYPE_MACHINE,
    .class_init    = aw_t113_class_init,
};

static void aw_t113_register_types(void)
{
    type_register_static(&aw_t113_info);
}
type_init(aw_t113_register_types);
EOF

  sed -i.bak '/^arm_ss\.sources/ a \ \ \ \ files("sun8iw20p1_creality.c"),' hw/arm/meson.build
fi

# ==========================================================
# 6) Build QEMU
# ==========================================================
BUILD_DIR="${QEMU_DIR}/build-sun8iw20"
mkdir -p "${BUILD_DIR}"
cd "${BUILD_DIR}"

if [ ! -f "build.ninja" ]; then
  echo "==> Configuring QEMU..."
  ../configure --target-list=${ARM_TARGET_LIST} >/dev/null
fi

echo "==> Building QEMU (this can take a few minutes)..."
ninja >/dev/null

# ==========================================================
# 7) Run U-Boot in QEMU
# ==========================================================
echo
echo "==> Running U-Boot inside stub QEMU machine..."
"${BUILD_DIR}/qemu-system-arm" \
  -M sun8iw20p1-creality \
  -cpu cortex-a7 \
  -m 1024 \
  -nographic \
  -bios "${UBOOT_DTB_BIN}" || true

echo
echo "==> Done!"
echo "Artifacts stored in: ${WORKDIR}"
