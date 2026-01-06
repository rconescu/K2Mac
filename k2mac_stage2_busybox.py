#!/usr/bin/env python3
# k2mac_stage2_v4.py
# Stage 2: robust rootfs cloning, BusyBox ARM-musl static build, OEM preservation, telemetry strip,
# optional repack. macOS (Apple Silicon) friendly; no Docker.

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path
from datetime import datetime

# --------------------------- utilities ---------------------------

def log(msg: str):
    print(msg, flush=True)

def run(cmd, cwd=None, env=None, check=True, capture=False):
    """Run a command with sensible defaults and nice printing."""
    if isinstance(cmd, list):
        pretty = " ".join(cmd)
        shell = False
    else:
        pretty = cmd
        shell = True
    log(f"🖥️  Running: {pretty}")
    proc = subprocess.run(
        cmd, cwd=cwd, env=env, check=check,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.STDOUT if capture else None,
        text=True, shell=shell,
    )
    if capture and proc.stdout:
        sys.stdout.write(proc.stdout)
    return proc

def which(bin_name: str) -> str | None:
    p = shutil.which(bin_name)
    return p

def ensure_dir(p: Path):
    p.mkdir(parents=True, exist_ok=True)

# --------------------------- copy helpers ---------------------------

def safe_copy_file(src: Path, dst: Path):
    """Copy file/symlink if src exists; create parent; skip specials we can’t represent."""
    try:
        if not src.exists() and not src.is_symlink():
            return
        ensure_dir(dst.parent)
        if src.is_symlink():
            # replicate symlink target (don’t resolve)
            if dst.exists() or dst.is_symlink():
                dst.unlink()
            target = os.readlink(src)
            os.symlink(target, dst)
        elif src.is_file():
            shutil.copy2(src, dst)
        else:
            # skip devices/sockets/fifos on macOS
            pass
    except FileNotFoundError:
        # benign: dangling source during race
        pass

def safe_copytree(src: Path, dst: Path):
    """Robust directory copy: tolerates missing entries, symlinks, special files."""
    for root, dirs, files in os.walk(src, followlinks=False):
        rpath = Path(root)
        rel = rpath.relative_to(src)
        out_dir = dst / rel
        ensure_dir(out_dir)
        # directories: ensure exist
        for d in dirs:
            ensure_dir(out_dir / d)
        # files/symlinks
        for f in files:
            s = rpath / f
            t = out_dir / f
            safe_copy_file(s, t)

# --------------------------- BusyBox build ---------------------------

POSSIBLE_PREFIXES = [
    "arm-linux-musleabihf-",
    "arm-unknown-linux-musleabihf-",
]

def detect_toolchain_prefix(user_prefix: str | None) -> str:
    if user_prefix:
        gcc = which(user_prefix + "gcc")
        if gcc:
            log(f"🔧 Using user-specified toolchain: {user_prefix} (found {gcc})")
            return user_prefix
        else:
            raise SystemExit(f"❌ Toolchain prefix '{user_prefix}' not found in PATH.")
    for pref in POSSIBLE_PREFIXES:
        if which(pref + "gcc"):
            log(f"🔧 Detected toolchain: {pref}")
            return pref
    raise SystemExit("❌ Could not find an ARM musl toolchain. Install:\n"
                     "   brew install messense/macos-cross-toolchains/arm-linux-musleabihf-cross")

def ensure_busybox(basedir: Path) -> Path:
    """Clone BusyBox (mirror) into fetch/busybox_build if not present."""
    bb_dir = basedir / "fetch" / "busybox_build"
    if (bb_dir / ".git").exists():
        log("✅ BusyBox source already present.")
        return bb_dir
    ensure_dir(bb_dir.parent)
    run(["git", "clone", "--depth=1", "https://github.com/mirror/busybox.git", str(bb_dir)])
    return bb_dir

def configure_and_build_busybox(bb_dir: Path, prefix: str, jobs: int) -> Path:
    env = os.environ.copy()
    # Direct tools
    env["CC"]     = prefix + "gcc"
    env["LD"]     = prefix + "ld"
    env["AR"]     = prefix + "ar"
    env["NM"]     = prefix + "nm"
    env["STRIP"]  = prefix + "strip"
    # Target
    env["ARCH"]   = "arm"
    env["CROSS_COMPILE"] = prefix
    # Make sure gettext (msgfmt) etc. if needed are found
    gprefix = which("msgfmt")
    if gprefix:
        log(f"🔎 gettext tools available ({gprefix}); good.")

    # Clean & defconfig
    run(["make", "distclean"], cwd=bb_dir, env=env)
    run(["make", "defconfig"], cwd=bb_dir, env=env)

    # Turn on static linking (CONFIG_STATIC=y)
    # Prefer scripts/config if available:
    sc = bb_dir / "scripts" / "config"
    if sc.exists():
        run([str(sc), "--enable", "STATIC"], cwd=bb_dir, env=env)
    else:
        # Fallback: edit .config line
        cfg = bb_dir / ".config"
        lines = cfg.read_text().splitlines()
        out = []
        saw = False
        for ln in lines:
            if ln.startswith("# CONFIG_STATIC"):
                out.append("CONFIG_STATIC=y")
                saw = True
            else:
                out.append(ln)
        if not saw:
            out.append("CONFIG_STATIC=y")
        cfg.write_text("\n".join(out) + "\n")

    # Non-interactive finalize
    # Not all trees have olddefconfig; if it fails, ignore (configs already set)
    try:
        run(["make", "olddefconfig"], cwd=bb_dir, env=env)
    except subprocess.CalledProcessError:
        log("⚠️  'make olddefconfig' not supported here; continuing with defconfig + STATIC=y.")

    # Build
    run(["make", f"-j{jobs}"], cwd=bb_dir, env=env)

    busybox_bin = bb_dir / "busybox"
    if not busybox_bin.exists():
        raise SystemExit("❌ BusyBox build finished without producing 'busybox'. Check the build log above.")
    # Ensure it’s ARM static
    file_out = subprocess.run(["file", str(busybox_bin)], capture_output=True, text=True).stdout.strip()
    log(f"🔎 {file_out}")
    if "ARM" not in file_out:
        log("⚠️  Built BusyBox does not look like ARM. Verify toolchain prefix.")
    if "statically linked" not in file_out:
        log("⚠️  BusyBox not static. We set CONFIG_STATIC=y; double-check config if you need full-static.")

    return busybox_bin

# --------------------------- OEM preserve / telemetry strip ---------------------------

OEM_DIRS_DEFAULT = [
    "etc/init.d",
    "etc/inittab",
    "etc/passwd",
    "etc/group",
    "etc/shadow",
    "etc/network",
    "etc/board.d",
    "etc/hotplug.d",
    "etc/rc.local",
    "etc/sysctl.conf",
    "etc/udev",
    "etc/mtab",
    "etc/resolv.conf",
    "etc/TZ",
    "etc/ssl",
    "lib/firmware",
    "usr/lib",
    "usr/share/zoneinfo",
    "usr/share/ucode",
]

MACRO_HINTS = [
    "usr/share/klipper_config",
    "etc/klipper",
    "usr/share/klippy-env",
    "usr/data/klipper",   # varies by image
    "root/klipper_config",
]

TELEMETRY_PATHS = [
    "usr/bin/creality_cloud",
    "usr/sbin/creality_cloud",
    "usr/bin/mosquitto*",
    "usr/sbin/mosquitto*",
    "etc/mosquitto",
    "etc/init.d/creality_cloud",
    "etc/init.d/mosquitto",
    "etc/rc.d/*mosquitto*",
    "etc/rc.d/*creality*",
    "usr/lib/systemd/system/creality*",
    "usr/lib/systemd/system/mosquitto*",
]

def strip_telemetry(rootfs_new: Path):
    import glob
    removed = 0
    for pat in TELEMETRY_PATHS:
        for hit in glob.glob(str(rootfs_new / pat), recursive=True):
            p = Path(hit)
            try:
                if p.is_dir() and not p.is_symlink():
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    p.unlink(missing_ok=True)
                removed += 1
            except Exception:
                pass
    log(f"🧹 Stripped telemetry paths: {removed} items removed.")

def preserve_oem(src_rootfs: Path, dst_rootfs: Path, preserve_macros: bool):
    log("🛡️  Preserving OEM hardware/configuration files…")
    for rel in OEM_DIRS_DEFAULT:
        s = src_rootfs / rel
        d = dst_rootfs / rel
        if s.exists():
            safe_copytree(s, d)

    if preserve_macros:
        found = False
        for hint in MACRO_HINTS:
            s = src_rootfs / hint
            if s.exists():
                d = dst_rootfs / hint
                safe_copytree(s, d)
                found = True
        if found:
            log("✅ OEM Klipper macros/configs preserved.")
        else:
            log("⚠️  No OEM Klipper macros found; continuing.")

# --------------------------- rootfs + inject ---------------------------

def inject_busybox(rootfs_new: Path, busybox_bin: Path):
    dst = rootfs_new / "bin" / "busybox"
    ensure_dir(dst.parent)
    shutil.copy2(busybox_bin, dst)
    os.chmod(dst, 0o755)
    # Optionally ensure common applets symlink to /bin/busybox exist (not strictly needed if init scripts call busybox)
    for applet in ["sh", "ash", "ls", "mount", "umount", "cp", "mv"]:
        link = rootfs_new / "bin" / applet
        try:
            if link.exists() or link.is_symlink():
                continue
            os.symlink("busybox", link)
        except Exception:
            pass
    log("✅ BusyBox injected into rootfs.")

# --------------------------- repack (optional) ---------------------------

def have_tool(name: str) -> bool:
    return which(name) is not None

def repack_rootfs_and_swupdate(stage1_dir: Path, rootfs_new: Path, outdir: Path) -> Path:
    """Rebuild squashfs and wrap into SWUpdate (SVR4 CRC CPIO) if tools exist."""
    if not have_tool("mksquashfs"):
        log("⚠️  mksquashfs not found; skipping repack.")
        return Path()
    if not have_tool("cpio"):
        log("⚠️  cpio not found; skipping SWUpdate image wrap.")
        return Path()

    ensure_dir(outdir)
    squash_out = outdir / "rootfs_new.squashfs"
    run(["mksquashfs", str(rootfs_new), str(squash_out), "-all-root", "-comp", "xz", "-noappend", "-no-xattrs"])

    # Build minimal SWUpdate CPIO from original layout if possible
    # Expect stage1_dir contains sw-description, kernel, uboot, etc. Replace rootfs with our squash
    items = ["sw-description", "kernel", "uboot", "cpio_item_md5", "rootfs"]
    tmp = outdir / "swu_tmp"
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)

    # copy stage1 artifacts except rootfs; then drop our squashfs as 'rootfs'
    for it in items:
        s = stage1_dir / it
        if it == "rootfs":
            # ours:
            (tmp / "rootfs").write_bytes(squash_out.read_bytes())
        else:
            if s.exists():
                if s.is_dir():
                    safe_copytree(s, tmp / it)
                else:
                    ensure_dir((tmp / it).parent)
                    shutil.copy2(s, tmp / it)

    out_img = outdir / f"stage2_{datetime.utcnow().strftime('%Y%m%d%H%M%S')}.img"
    # pack CPIO
    cwd = os.getcwd()
    try:
        os.chdir(tmp)
        # find top-level entries only, then cpio
        run('find . -mindepth 1 -maxdepth 1 -print0 | LC_ALL=C tr "\\0" "\\n" | sed "s|^\\./||" | cpio -ov -H crc > ../out.img')
    finally:
        os.chdir(cwd)
    (outdir / "out.img").rename(out_img)
    log(f"🎁 SWUpdate image built: {out_img}")
    return out_img

# --------------------------- main ---------------------------

def main():
    ap = argparse.ArgumentParser(description="K2Mac Stage 2 (BusyBox + OEM preserve + strip + optional repack)")
    ap.add_argument("--stage1-dir", required=True, help="Path to stage1 extracted SWUpdate (where sw-description/rootfs etc. live)")
    ap.add_argument("--work-dir",  required=True, help="Working/output directory for stage2")
    ap.add_argument("--toolchain-prefix", default=None, help="Override cross prefix (e.g., arm-linux-musleabihf-)")
    ap.add_argument("--jobs", type=int, default=max(4, (os.cpu_count() or 4)), help="Parallel build jobs for BusyBox")
    ap.add_argument("--preserve-macros", action="store_true", help="Try to copy OEM klipper macros/configs")
    ap.add_argument("--modernize", action="store_true", help="(reserved) additional userland tweaks beyond BusyBox injection")
    ap.add_argument("--repack", action="store_true", help="Repack rootfs and SWUpdate image if tools available")
    args = ap.parse_args()

    stage1_dir = Path(args.stage1_dir).resolve()
    work_dir   = Path(args.work_dir).resolve()
    extract_root = stage1_dir
    src_rootfs = None

    # Accept both forms: either 'rootfs' (squash) + extracted dir sibling exists, or a fully extracted rootfs_extracted
    # Prefer already extracted rootfs_extracted if present
    candidates = [
        extract_root / "rootfs_extracted",
        extract_root / "rootfs"  # squashfs image
    ]
    for c in candidates:
        if c.exists():
            src_rootfs = c
            break
    if src_rootfs is None:
        raise SystemExit("❌ Could not find rootfs or rootfs_extracted under --stage1-dir")

    rootfs_extracted: Path
    if src_rootfs.is_file():
        # If user pointed to squashfs only, they should’ve extracted in stage1; bail
        raise SystemExit("❌ '--stage1-dir' contains only 'rootfs' (squashfs). Please extract first (stage1) so we have 'rootfs_extracted'.")

    rootfs_extracted = src_rootfs
    rootfs_new = work_dir / "rootfs_new"
    fetch_dir  = work_dir / "fetch"
    ensure_dir(fetch_dir)
    ensure_dir(rootfs_new)

    # 1) Clone the rootfs into new space (robust copy)
    log("🧬 Cloning extracted rootfs → rootfs_new …")
    if rootfs_new.exists() and any(rootfs_new.iterdir()):
        log("ℹ️  rootfs_new already exists; merging changes on top.")
    safe_copytree(rootfs_extracted, rootfs_new)

    # 2) Preserve OEM configs/macros, strip telemetry
    preserve_oem(rootfs_extracted, rootfs_new, args.preserve_macros)
    strip_telemetry(rootfs_new)

    # 3) BusyBox: ensure source, build with musl toolchain, inject
    prefix = detect_toolchain_prefix(args.toolchain_prefix)
    bb_dir = ensure_busybox(work_dir)
    busybox_bin = configure_and_build_busybox(bb_dir, prefix, args.jobs)
    inject_busybox(rootfs_new, busybox_bin)

    # 4) Optional: extra modernization hooks (kept minimal for now)
    if args.modernize:
        # Placeholder: keep as a no-op; we’ve already injected BusyBox which modernizes core tools.
        log("✨ Modernize: BusyBox injected. Additional userland tweaks can be added here if needed.")

    # 5) Optional repack
    out_img = Path()
    if args.repack:
        out_dir = work_dir / "repack"
        out_img = repack_rootfs_and_swupdate(stage1_dir, rootfs_new, out_dir)

    log("🎉 Stage 2 complete.")
    log(f"➡️ Rootfs (modified): {rootfs_new}")
    if out_img:
        log(f"➡️ SWUpdate image:   {out_img}")

if __name__ == "__main__":
    main()
