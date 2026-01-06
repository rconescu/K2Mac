#!/usr/bin/env python3
# k2mac_stage2.py — Stage 2: Inject Klipper/Moonraker/Mainsail into extracted K2 firmware and rebuild SWUpdate image.
#
# Usage (typical):
#   python3 k2mac_stage2.py \
#     --extracted-dir output/extracted/CR0CN240110C10_ota_img_V1.1.2.10 \
#     --work-dir       output/work_stage2 \
#     --final-img      output/k2mac_stage2.img
#
# Requirements on macOS host (installed already by your setup_k2mac.sh):
#   - git, cpio (GNU preferred), xz, squashfs-tools (mksquashfs), python3
#
# Notes:
#   - We keep u-boot & kernel as-is.
#   - We replace the rootfs with a re-squashed image after injection.
#   - OpenWrt/procd init scripts are used (Creality’s OS reports OpenWrt).
#   - First-boot provisioning happens on the printer (opkg, venv, pip).
#
# Safety:
#   - This script does not flash anything; it only builds an image.
#   - Validate on test hardware or QEMU prior to any real device use.

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

# -------------------------
# Configurable defaults
# -------------------------

KLIPPER_REPO   = "https://github.com/Klipper3d/klipper.git"
MOONRAKER_REPO = "https://github.com/Arksine/moonraker.git"
MAINSAIL_REPO  = "https://github.com/mainsail-crew/mainsail.git"

# Where components will live in the target rootfs
KLIPPER_DST    = Path("/usr/local/klipper")
MOONRAKER_DST  = Path("/usr/local/moonraker")
MAINSAIL_DST   = Path("/usr/local/mainsail")

# First boot bootstrap location
BOOTSTRAP_DIR  = Path("/usr/local/k2mac")
BOOTSTRAP_SH   = BOOTSTRAP_DIR / "bootstrap.sh"
BOOTSTRAP_FLAG = Path("/etc/k2mac_bootstrap_done")

# Init scripts (OpenWrt/procd)
INITD_DIR      = Path("/etc/init.d")

# SquashFS pack flags (tune if needed)
SQUASHFS_ARGS  = ["-comp", "xz", "-noappend"]

# -------------------------
# Utilities
# -------------------------

def run(cmd, cwd=None, check=True, capture=False, env=None):
    if isinstance(cmd, str):
        cmd_list = shlex.split(cmd)
    else:
        cmd_list = cmd
    kwargs = {"cwd": cwd, "env": env}
    if capture:
        kwargs["stdout"] = subprocess.PIPE
        kwargs["stderr"] = subprocess.STDOUT
        kwargs["text"] = True
    print(f"▶️  {cmd_list if not cwd else f'(cwd={cwd}) $ ' + ' '.join(cmd_list)}")
    p = subprocess.run(cmd_list, **kwargs)
    if check and p.returncode != 0:
        if capture:
            print(p.stdout, file=sys.stderr)
        raise subprocess.CalledProcessError(p.returncode, cmd_list)
    return (p.stdout if capture else None)

def ensure_tools(tools):
    missing = []
    for t in tools:
        if shutil.which(t) is None:
            missing.append(t)
    if missing:
        print("❌ Missing host tools:", ", ".join(missing))
        print("   Please run setup_k2mac.sh and/or brew install the missing items.")
        sys.exit(1)

def sha256sum(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

def md5sum(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

def write_text(target: Path, content: str, mode=0o644):
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    os.chmod(target, mode)

def copy_tree(src: Path, dst: Path):
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst, symlinks=True)

def safe_mkdir(p: Path):
    p.mkdir(parents=True, exist_ok=True)

# -------------------------
# Firmware discovery helpers
# -------------------------

def find_parts(extracted_dir: Path):
    """
    Expect a directory with:
      sw-description, uboot, kernel, rootfs   (rootfs can be file)
    -or-
      sw-description, uboot, kernel, rootfs_extracted/ (dir)
    """
    swdesc = extracted_dir / "sw-description"
    uboot  = extracted_dir / "uboot"
    kernel = extracted_dir / "kernel"
    rootfs_file = extracted_dir / "rootfs"
    rootfs_dir  = extracted_dir / "rootfs_extracted"

    if not swdesc.exists():
        raise RuntimeError(f"sw-description not found in {extracted_dir}")
    if not uboot.exists() or not kernel.exists():
        raise RuntimeError(f"uboot or kernel missing in {extracted_dir}")

    if rootfs_dir.is_dir():
        return swdesc, uboot, kernel, None, rootfs_dir
    elif rootfs_file.exists():
        return swdesc, uboot, kernel, rootfs_file, None
    else:
        raise RuntimeError("No rootfs found (neither file nor rootfs_extracted dir).")

# -------------------------
# Injection: sources and services
# -------------------------

def clone_into(repo_url: str, dest_rootfs: Path, dest_path: Path, branch_or_tag: str = None):
    """
    Clone repo shallow into dest_rootfs/<dest_path>
    """
    target = dest_rootfs / dest_path.relative_to("/")
    if target.exists():
        shutil.rmtree(target)
    safe_mkdir(target.parent)
    cmd = ["git", "clone", "--depth=1", repo_url, str(target)]
    if branch_or_tag:
        cmd = ["git", "clone", "--depth=1", "--branch", branch_or_tag, repo_url, str(target)]
    run(cmd)
    return target

def place_mainsail_static(dest_rootfs: Path) -> Path:
    # Mainsail is a static SPA. Place it into /usr/local/mainsail and we’ll
    # serve it via uhttpd or nginx configured by bootstrap.sh.
    return clone_into(MAINSAIL_REPO, dest_rootfs, MAINSAIL_DST)

def place_klipper(dest_rootfs: Path) -> Path:
    return clone_into(KLIPPER_REPO, dest_rootfs, KLIPPER_DST)

def place_moonraker(dest_rootfs: Path) -> Path:
    return clone_into(MOONRAKER_REPO, dest_rootfs, MOONRAKER_DST)

def install_init_scripts(dest_rootfs: Path):
    """
    Install procd init scripts for OpenWrt.
    These call the one-time bootstrap if needed, then start services.
    """
    initd = dest_rootfs / INITD_DIR.relative_to("/")
    safe_mkdir(initd)

    klipper_init = f"""#!/bin/sh /etc/rc.common
# Klipper (procd)
START=95
USE_PROCD=1

start_service() {{
    # first boot bootstrap
    [ -x {BOOTSTRAP_SH} ] && {BOOTSTRAP_SH} || true
    procd_open_instance
    procd_set_param command /opt/klippy-venv/bin/python /usr/local/klipper/klippy/klippy.py /etc/klipper/printer.cfg -l /var/log/klipper.log
    procd_set_param respawn
    procd_close_instance
}}

stop_service() {{
    killall -q -9 python klippy.py || true
}}
"""
    moonraker_init = f"""#!/bin/sh /etc/rc.common
# Moonraker (procd)
START=96
USE_PROCD=1

start_service() {{
    [ -x {BOOTSTRAP_SH} ] && {BOOTSTRAP_SH} || true
    procd_open_instance
    procd_set_param command /opt/klippy-venv/bin/python /usr/local/moonraker/moonraker/moonraker.py -c /etc/moonraker.conf
    procd_set_param respawn
    procd_close_instance
}}

stop_service() {{
    killall -q -9 python moonraker.py || true
}}
"""
    # Minimal web server hook (we allow bootstrap to configure uhttpd/nginx)
    mainsail_init = f"""#!/bin/sh /etc/rc.common
# Mainsail static content; rely on bootstrap to ensure HTTP server
START=97
USE_PROCD=1

start_service() {{
    [ -x {BOOTSTRAP_SH} ] && {BOOTSTRAP_SH} || true
    # If nginx installed by bootstrap, make sure it's running:
    [ -x /etc/init.d/nginx ] && /etc/init.d/nginx start || true
    [ -x /etc/init.d/uhttpd ] && /etc/init.d/uhttpd start || true
}}

stop_service() {{
    [ -x /etc/init.d/nginx ] && /etc/init.d/nginx stop || true
    [ -x /etc/init.d/uhttpd ] && /etc/init.d/uhttpd stop || true
}}
"""

    write_text(initd / "klipper", klipper_init, 0o755)
    write_text(initd / "moonraker", moonraker_init, 0o755)
    write_text(initd / "mainsail", mainsail_init, 0o755)

def install_firstboot(dest_rootfs: Path):
    """
    One-time bootstrap script:
      - opkg install python, pip, git, nginx/uhttpd
      - create venv /opt/klippy-venv
      - pip install Klipper & Moonraker deps
      - configure HTTP root for mainsail
      - enable services
    It is safe/idempotent via the flag at /etc/k2mac_bootstrap_done
    """
    script = f"""#!/bin/sh
set -e

FLAG="{BOOTSTRAP_FLAG}"
if [ -f "$FLAG" ]; then
  exit 0
fi

echo "[k2mac] Running first-boot provisioning..."

# Try opkg (OpenWrt)
if command -v opkg >/dev/null 2>&1; then
  opkg update || true
  # Minimal set; adjust as needed for target
  opkg install python3 python3-pip git ca-bundle ca-certificates coreutils \
               nginx || opkg install uhttpd uhttpd-mod-ubus || true
fi

# Python venv for klipper
if [ ! -d /opt/klippy-venv ]; then
  python3 -m venv /opt/klippy-venv || true
fi

if [ -x /opt/klippy-venv/bin/pip ]; then
  /opt/klippy-venv/bin/pip install --upgrade pip wheel setuptools || true
  # Klipper requirements
  if [ -f /usr/local/klipper/scripts/klippy-requirements.txt ]; then
    /opt/klippy-venv/bin/pip install -r /usr/local/klipper/scripts/klippy-requirements.txt || true
  fi
  # Moonraker
  /opt/klippy-venv/bin/pip install tornado==6.* flask==3.* jinja2==3.* pyyaml requests \
                                      markupsafe werkzeug click packaging \
                                      itsdangerous simple-websocket websocket-client \
                                      pyserial || true
fi

# Basic dirs/files
mkdir -p /etc/klipper /var/log
[ -f /etc/moonraker.conf ] || cat >/etc/moonraker.conf <<'EOF'
[server]
host: 0.0.0.0
port: 7125
EOF

# HTTP server root → Mainsail
if [ -d /usr/local/mainsail ]; then
  # nginx default site
  if [ -d /etc/nginx ]; then
    mkdir -p /etc/nginx/conf.d
    cat >/etc/nginx/conf.d/mainsail.conf <<'NGX'
server {
    listen 80;
    server_name _;

    root /usr/local/mainsail;
    index index.html;

    location / {
        try_files $uri $uri/ /index.html;
    }
}
NGX
    /etc/init.d/nginx enable || true
    /etc/init.d/nginx restart || true
  fi
  # uhttpd (fallback)
  if [ -x /etc/init.d/uhttpd ]; then
    uci set uhttpd.main.home='/usr/local/mainsail'
    uci commit uhttpd
    /etc/init.d/uhttpd enable || true
    /etc/init.d/uhttpd restart || true
  fi
fi

# Enable services
[ -x /etc/init.d/klipper ] && /etc/init.d/klipper enable || true
[ -x /etc/init.d/moonraker ] && /etc/init.d/moonraker enable || true
[ -x /etc/init.d/mainsail ] && /etc/init.d/mainsail enable || true

touch "$FLAG"
echo "[k2mac] First-boot provisioning complete."
exit 0
"""
    target = dest_rootfs / BOOTSTRAP_SH.relative_to("/")
    write_text(target, script, 0o755)

# -------------------------
# RootFS handling
# -------------------------

def ensure_rootfs_dir(extracted_dir: Path, rootfs_file: Path|None, rootfs_dir: Path|None) -> Path:
    """
    If we have a file rootfs, unsquash it into a dir.
    If we already have rootfs_extracted/ (dir), return it.
    """
    if rootfs_dir is not None and rootfs_dir.is_dir():
        print(f"📁 Using existing rootfs dir: {rootfs_dir}")
        return rootfs_dir

    if rootfs_file is None or not rootfs_file.exists():
        raise RuntimeError("No rootfs file found to unsquash.")

    out_dir = extracted_dir / "rootfs_extracted"
    if out_dir.exists():
        print("ℹ️  rootfs_extracted exists; leaving as-is.")
        return out_dir

    print("🧯 Unsquashing rootfs ...")
    safe_mkdir(out_dir)
    # unsquashfs writes into the working directory by default
    # Use -d to specify destination
    run(["unsquashfs", "-d", str(out_dir), str(rootfs_file)])
    return out_dir

def inject_components(rootfs_dir: Path):
    """
    Clone Klipper, Moonraker, Mainsail; place init scripts; first-boot bootstrap.
    """
    print("📦 Injecting Klipper/Moonraker/Mainsail into rootfs...")
    place_klipper(rootfs_dir)
    place_moonraker(rootfs_dir)
    place_mainsail_static(rootfs_dir)
    install_init_scripts(rootfs_dir)
    install_firstboot(rootfs_dir)
    # sanity: create expected dirs
    safe_mkdir(rootfs_dir / "etc" / "klipper")
    safe_mkdir(rootfs_dir / "var" / "log")

def rebuild_squashfs(rootfs_dir: Path, output_file: Path):
    if output_file.exists():
        output_file.unlink()
    print(f"🧱 Building SquashFS → {output_file.name}")
    cmd = ["mksquashfs", str(rootfs_dir), str(output_file)] + SQUASHFS_ARGS
    run(cmd)

# -------------------------
# SWUpdate (CPIO) rebuild
# -------------------------

def patch_sw_description(swdesc_path: Path, md5s: dict, size_map: dict):
    """
    Best-effort patch of sw-description if it contains md5/size fields for members.
    We do conservative regex replace on md5: and size: for known part names.
    """
    txt = swdesc_path.read_text(encoding="utf-8", errors="ignore")
    orig = txt

    # Map keys to cpio member names
    for name in ["uboot", "kernel", "rootfs"]:
        # md5: "xxxxxxxx..."
        md5 = md5s.get(name)
        if md5:
            txt = re.sub(rf'(md5\s*:\s*")[0-9a-fA-F]{{32}}(".*?name\s*:\s*"{name}")',
                         rf'\1{md5}\2', txt, flags=re.DOTALL)
        # size: 12345
        sz = size_map.get(name)
        if sz is not None:
            txt = re.sub(rf'(size\s*:\s*)\d+(\s*,\s*.*?name\s*:\s*"{name}")',
                         rf'\1{sz}\2', txt, flags=re.DOTALL)

    if txt != orig:
        print("📝 Patched sw-description md5/size fields.")
        write_text(swdesc_path, txt, 0o644)
    else:
        print("ℹ️  sw-description did not require md5/size patch (or patterns not found).")

def write_cpio_item_md5(dst_dir: Path):
    """
    Create cpio_item_md5 file listing md5 sums of parts, matching the pattern used by many SWUpdate images.
    """
    parts = ["sw-description", "uboot", "kernel", "rootfs"]
    lines = []
    for p in parts:
        f = dst_dir / p
        if not f.exists():
            continue
        lines.append(f"{p}:{md5sum(f)}")
    content = "\n".join(lines) + "\n"
    write_text(dst_dir / "cpio_item_md5", content, 0o644)

def rebuild_cpio(extracted_dir: Path, out_img: Path):
    """
    Rebuild SWUpdate CPIO from directory containing:
      sw-description, uboot, kernel, rootfs, cpio_item_md5
    """
    print(f"📦 Rebuilding SWUpdate CPIO → {out_img}")
    with TemporaryDirectory() as td:
        # Copy the four standard members & md5 file into a temp folder to control names
        temp = Path(td)
        for name in ["sw-description", "uboot", "kernel", "rootfs", "cpio_item_md5"]:
            src = (extracted_dir / name)
            if src.exists():
                shutil.copy2(src, temp / name)

        # Create CRC (SVR4) cpio (same flavor binwalk reported)
        # Important: use --owner=0:0 and no absolute paths
        # BSD cpio on macOS supports -H odc/crc; gnu cpio: -H crc
        # We'll try GNU style first, fallback to BSD style.
        out_img.parent.mkdir(parents=True, exist_ok=True)
        try:
            # GNU style
            run(f"cd {shlex.quote(str(temp))} && find . -type f -maxdepth 1 -mindepth 1 -print0 | "
                "xargs -0 cpio -ov -H crc --owner 0:0 > " + shlex.quote(str(out_img)))
        except Exception:
            # BSD fallback (no --owner)
            run(f"cd {shlex.quote(str(temp))} && find . -type f -maxdepth 1 -mindepth 1 -print0 | "
                "xargs -0 cpio -ov -H crc > " + shlex.quote(str(out_img)))

# -------------------------
# Main
# -------------------------

def main():
    ap = argparse.ArgumentParser(description="K2Mac Stage 2 — inject OSS stack and rebuild SWUpdate image.")
    ap.add_argument("--extracted-dir", required=True,
                    help="Path to extracted firmware dir (contains sw-description, uboot, kernel, rootfs or rootfs_extracted/)")
    ap.add_argument("--work-dir", default="output/work_stage2",
                    help="Staging dir for intermediate outputs")
    ap.add_argument("--final-img", default="output/k2mac_stage2.img",
                    help="Output SWUpdate .img path")
    ap.add_argument("--branch-klipper", help="Optional Klipper branch/tag")
    ap.add_argument("--branch-moonraker", help="Optional Moonraker branch/tag")
    ap.add_argument("--branch-mainsail", help="Optional Mainsail branch/tag")
    ap.add_argument("--skip-inject", action="store_true",
                    help="Do not inject components; just repack existing rootfs_extracted")
    args = ap.parse_args()

    ensure_tools(["git", "cpio", "xz", "mksquashfs"])

    extracted_dir = Path(args.extracted_dir).resolve()
    work_dir = Path(args.work_dir).resolve()
    final_img = Path(args.final_img).resolve()

    print("🔎 Locating firmware parts...")
    swdesc, uboot, kernel, rootfs_file, rootfs_dir = find_parts(extracted_dir)

    print("🗂️  Ensuring rootfs directory...")
    rootfs_dir = ensure_rootfs_dir(extracted_dir, rootfs_file, rootfs_dir)

    if not args.skip_inject:
        print("🚀 Injecting components...")
        # Optionally pin branches/tags
        if args.branch_klipper or args.branch_moonraker or args.branch_mainsail:
            # temporarily swap clone to specific branches
            def clone_branch(repo_url, dest_rootfs, dest_path, branch):
                target = dest_rootfs / dest_path.relative_to("/")
                if target.exists():
                    shutil.rmtree(target)
                safe_mkdir(target.parent)
                cmd = ["git", "clone", "--depth=1"]
                if branch:
                    cmd += ["--branch", branch]
                cmd += [repo_url, str(target)]
                run(cmd)
                return target
            # Custom inject with branches
            print("📌 Using custom branches/tags where provided...")
            clone_branch(KLIPPER_REPO, rootfs_dir, KLIPPER_DST, args.branch_klipper)
            clone_branch(MOONRAKER_REPO, rootfs_dir, MOONRAKER_DST, args.branch_moonraker)
            clone_branch(MAINSAIL_REPO, rootfs_dir, MAINSAIL_DST, args.branch_mainsail)
            install_init_scripts(rootfs_dir)
            install_firstboot(rootfs_dir)
            safe_mkdir(rootfs_dir / "etc" / "klipper")
            safe_mkdir(rootfs_dir / "var" / "log")
        else:
            inject_components(rootfs_dir)
    else:
        print("⏭️  Skipping injection as requested.")

    # Build new SquashFS
    new_rootfs = work_dir / "rootfs_new.squashfs"
    safe_mkdir(work_dir)
    rebuild_squashfs(rootfs_dir, new_rootfs)

    # Place new rootfs in extracted dir (replacing old file if existed)
    rebuilt_dir = work_dir / "rebuilt_cpioroot"
    if rebuilt_dir.exists():
        shutil.rmtree(rebuilt_dir)
    shutil.copytree(extracted_dir, rebuilt_dir, symlinks=True)

    # Replace rootfs file in the rebuilt directory
    write_rootfs_path = rebuilt_dir / "rootfs"
    if write_rootfs_path.exists():
        write_rootfs_path.unlink()
    shutil.copy2(new_rootfs, write_rootfs_path)

    # Compute md5/size maps for sw-description patching and cpio_item_md5
    md5s = {
        "sw-description": md5sum(rebuilt_dir / "sw-description"),
        "uboot": md5sum(rebuilt_dir / "uboot"),
        "kernel": md5sum(rebuilt_dir / "kernel"),
        "rootfs": md5sum(rebuilt_dir / "rootfs"),
    }
    size_map = {
        "uboot":  (rebuilt_dir / "uboot").stat().st_size,
        "kernel": (rebuilt_dir / "kernel").stat().st_size,
        "rootfs": (rebuilt_dir / "rootfs").stat().st_size,
    }

    # Attempt to patch sw-description (best effort)
    patch_sw_description(rebuilt_dir / "sw-description", md5s, size_map)

    # Write cpio_item_md5
    write_cpio_item_md5(rebuilt_dir)

    # Rebuild CPIO (SWUpdate image)
    final_img.parent.mkdir(parents=True, exist_ok=True)
    rebuild_cpio(rebuilt_dir, final_img)

    # Summarize
    print("\n✅ Stage 2 complete!")
    print(f"   SWUpdate image : {final_img}")
    print(f"   SHA256         : {sha256sum(final_img)}")
    print("\n🔬 Next:")
    print("  • (Optional) Validate on a sacrificial board or under emulation (partial kernel boot).")
    print("  • Always keep a known-good recovery path before flashing any live printer.")

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n👋 Aborted by user.")
        sys.exit(130)
    except Exception as e:
        print(f"❌ Error: {e}")
        sys.exit(1)
