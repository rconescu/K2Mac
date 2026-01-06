#!/usr/bin/env python3
"""
K2Mac Stage 2 — Firmware Reconstruction and Modernization
=========================================================
Builds a modern open firmware image for Creality K2/K2 Plus printers.
Preserves OEM configs/macros, injects open-source stack, and rebuilds BusyBox locally.
"""

import os, shutil, subprocess, json
from datetime import datetime
from pathlib import Path

# ---------------------------------------------------------------------
# Utility helpers
# ---------------------------------------------------------------------

def run(cmd, cwd=None, check=True, env=None, capture=False):
    """Run a command with better logging and control."""
    print(f"🖥️  Running: {' '.join(cmd) if isinstance(cmd, list) else cmd}")
    proc = subprocess.run(
        cmd, shell=isinstance(cmd, str), cwd=cwd, check=check,
        env=env, capture_output=capture, text=True
    )
    return proc.stdout.strip() if capture else None


def safe_copytree(src, dst):
    """Recursively copy, skipping broken symlinks and missing files."""
    src, dst = Path(src), Path(dst)
    for root, dirs, files in os.walk(src):
        rel = Path(root).relative_to(src)
        target_dir = dst / rel
        target_dir.mkdir(parents=True, exist_ok=True)

        for file in files:
            s, t = Path(root) / file, target_dir / file
            try:
                if s.is_symlink():
                    target = os.readlink(s)
                    if not os.path.exists(s.resolve(strict=False)):
                        print(f"⚠️  Skipping broken symlink: {s}")
                        continue
                    os.symlink(target, t)
                else:
                    shutil.copy2(s, t)
            except FileNotFoundError:
                print(f"⚠️  Skipping missing file: {s}")
            except Exception as e:
                print(f"⚠️  Copy failed for {s}: {e}")


# ---------------------------------------------------------------------
# Stage 2 — Core operations
# ---------------------------------------------------------------------

def preserve_oem_hardware(src_rootfs, dst_rootfs):
    """Copy OEM configs, firmware components, and macros."""
    print("🛡️  Preserving OEM hardware/config files…")
    paths = [
        "etc/init.d", "etc/config", "etc/fstab", "etc/inittab",
        "usr/sbin", "usr/bin", "usr/share/klippy-env", "usr/data/macros"
    ]
    for path in paths:
        s, d = Path(src_rootfs) / path, Path(dst_rootfs) / path
        if s.exists():
            safe_copytree(s, d)

    macros_dir = Path(dst_rootfs) / "usr/data/macros"
    if not macros_dir.exists() or not any(macros_dir.iterdir()):
        print("⚠️  No OEM Klipper macros found; continuing.")


def strip_telemetry(rootfs):
    """Remove Creality cloud/telemetry binaries."""
    print("🧹 Stripping telemetry…")
    patterns = ["creality", "telemetry", "cloud", "mqtt", "ota"]
    for root, _, files in os.walk(rootfs):
        for file in files:
            if any(p in file.lower() for p in patterns):
                try:
                    os.remove(Path(root) / file)
                    print(f"🗑️  Removed telemetry file: {file}")
                except Exception:
                    pass


def fetch_open_stack(fetch_dir: Path):
    """Fetch Klipper, Moonraker, and Mainsail."""
    fetch_dir.mkdir(parents=True, exist_ok=True)
    print("⬇️  Fetching open-source stack…")

    def clone(repo, dest):
        if dest.exists():
            run(["git", "-C", str(dest), "pull", "--rebase"])
        else:
            run(["git", "clone", "--depth=1", repo, str(dest)])

    klipper = fetch_dir / "klipper"
    moonraker = fetch_dir / "moonraker"
    mainsail_zip = fetch_dir / "mainsail.zip"

    clone("https://github.com/Klipper3d/klipper.git", klipper)
    clone("https://github.com/Arksine/moonraker.git", moonraker)
    if not mainsail_zip.exists():
        run(["curl", "-L", "-o", str(mainsail_zip),
             "https://github.com/mainsail-crew/mainsail/releases/latest/download/mainsail.zip"])

    return {"klipper": klipper, "moonraker": moonraker, "mainsail": mainsail_zip}


def inject_stack(rootfs_new: Path, fetch: dict):
    """Install Klipper, Moonraker, and Mainsail into new rootfs."""
    print("➕ Injecting Klipper/Moonraker/Mainsail…")
    share = rootfs_new / "usr/share"
    www = rootfs_new / "www"
    share.mkdir(parents=True, exist_ok=True)
    www.mkdir(parents=True, exist_ok=True)
    shutil.copytree(fetch["klipper"], share / "klipper", dirs_exist_ok=True)
    shutil.copytree(fetch["moonraker"], share / "moonraker", dirs_exist_ok=True)
    run(["unzip", "-o", str(fetch["mainsail"]), "-d", str(www)])


def build_busybox(rootfs_new: Path, fetch_dir: Path):
    """Cross-compile BusyBox statically for Linux using a musl toolchain (safe for macOS)."""
    print("⚙️  Building BusyBox via musl-cross for Linux…")

    cache_bin = fetch_dir / "busybox_static"
    if cache_bin.exists() and cache_bin.stat().st_size > 300000:
        print("✅ Using cached BusyBox binary.")
        target = rootfs_new / "bin" / "busybox-new"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(cache_bin, target)
        run(["chmod", "+x", str(target)])
        return target

    build_dir = fetch_dir / "busybox_build"
    build_dir.mkdir(parents=True, exist_ok=True)
    os.chdir(build_dir)

    # --- Handle existing repo safely ---
    git_dir = build_dir / ".git"
    if git_dir.exists():
        print("🔁 BusyBox repo already present, updating instead of cloning…")
        try:
            run(["git", "-C", str(build_dir), "pull", "--rebase"])
        except subprocess.CalledProcessError:
            print("⚠️  Existing repo corrupt, recloning…")
            shutil.rmtree(build_dir)
            build_dir.mkdir(parents=True, exist_ok=True)
            run(["git", "clone", "--depth=1", "https://github.com/mirror/busybox.git", str(build_dir)])
    else:
        run(["git", "clone", "--depth=1", "https://github.com/mirror/busybox.git", str(build_dir)])

    # --- Fetch musl cross toolchain ---
    cross_dir = fetch_dir / "musl-cross"
    cross_bin = cross_dir / "bin" / "x86_64-linux-musl-cc"
    if not cross_bin.exists():
        print("⬇️  Downloading musl cross toolchain…")
        run([
            "curl", "-L", "-o", str(fetch_dir / "musl-cross.tgz"),
            "https://musl.cc/x86_64-linux-musl-cross.tgz"
        ])
        run(["tar", "-xzf", str(fetch_dir / "musl-cross.tgz"), "-C", str(fetch_dir)])

    # --- Compile BusyBox ---
    env = os.environ.copy()
    env["CROSS_COMPILE"] = str(cross_dir / "bin" / "x86_64-linux-musl-")
    env["CC"] = f"{cross_bin}"
    env["ARCH"] = "x86_64"

    run(["make", "distclean"], env=env, check=False)
    run(["make", "defconfig"], env=env)
    run(["make", "-j8", "busybox"], env=env)

    # --- Cache & install ---
    shutil.copy2(build_dir / "busybox", cache_bin)
    target = rootfs_new / "bin" / "busybox-new"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(cache_bin, target)
    run(["chmod", "+x", str(target)])

    sha = run(["shasum", "-a", "256", str(target)], capture=True).split()[0]
    with open(rootfs_new.parent / "busybox_manifest.json", "w") as f:
        json.dump({"busybox": str(target), "sha256": sha}, f, indent=2)
    print(f"✅ BusyBox built and installed. SHA256={sha[:16]}…")
    return target


def reassemble_rootfs(stage1_dir, rootfs_new, work_dir):
    squash_out = Path(work_dir) / "rootfs_new.squashfs"
    run(["mksquashfs", str(rootfs_new), str(squash_out),
         "-all-root", "-comp", "xz", "-noappend", "-no-xattrs"])
    print(f"✅  Rebuilt SquashFS at: {squash_out}")
    return squash_out


def build_swupdate_cpio(stage1_dir, squashfs_path, work_dir):
    """Reassemble SWUpdate image."""
    out_dir = Path(work_dir)
    out_cpio = out_dir / f"stage2_{datetime.now().strftime('%Y%m%d%H%M%S')}.img"
    os.chdir(Path(stage1_dir))
    run("find . -mindepth 1 -maxdepth 1 -print0 | LC_ALL=C tr '\\0' '\\n' | "
        "sed 's|^\\./||' | cpio -ov -H crc > ../tmp_stage2.img", shell=True)
    shutil.move(Path(stage1_dir).parent / "tmp_stage2.img", out_cpio)
    print(f"🎉 Firmware image assembled at: {out_cpio}")
    return out_cpio


# ---------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------

def main():
    import argparse
    parser = argparse.ArgumentParser(description="K2Mac Stage 2 Firmware Builder")
    parser.add_argument("--stage1-dir", required=True)
    parser.add_argument("--work-dir", required=True)
    parser.add_argument("--preserve-macros", action="store_true")
    parser.add_argument("--modernize", action="store_true")
    args = parser.parse_args()

    stage1_dir = Path(args.stage1_dir)
    work_dir = Path(args.work_dir)
    rootfs_extracted = stage1_dir / "rootfs_extracted"
    rootfs_new = work_dir / "rootfs_new"
    fetch_dir = work_dir / "fetch"

    print("🧬 Cloning extracted rootfs → rootfs_new …")
    if rootfs_new.exists():
        shutil.rmtree(rootfs_new)
    rootfs_new.mkdir(parents=True, exist_ok=True)
    safe_copytree(rootfs_extracted, rootfs_new)

    preserve_oem_hardware(rootfs_extracted, rootfs_new)
    strip_telemetry(rootfs_new)

    fetch = fetch_open_stack(fetch_dir)
    inject_stack(rootfs_new, fetch)

    if args.modernize:
        build_busybox(rootfs_new, fetch_dir)

    squashfs_path = reassemble_rootfs(stage1_dir, rootfs_new, work_dir)
    build_swupdate_cpio(stage1_dir, squashfs_path, work_dir)


if __name__ == "__main__":
    main()
