#!/usr/bin/env python3
"""
K2Mac Stage 2 (v3) — ARMhf firmware modernization for Creality K2 Plus
Auto-detects & builds BusyBox/Python for ARM Linux, preserving OEM hardware,
injecting Klipper/Moonraker/Mainsail, and stripping telemetry.
"""

import os, shutil, subprocess, json, platform
from datetime import datetime
from pathlib import Path

# ----------------------- Core utilities -----------------------
def run(cmd, cwd=None, env=None, check=True, capture=False):
    print(f"🖥️  Running: {' '.join(cmd) if isinstance(cmd, list) else cmd}")
    proc = subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        shell=isinstance(cmd, str),
        check=check,
        capture_output=capture,
        text=True,
    )
    return proc.stdout.strip() if capture else None


# ----------------------- Toolchain detection -----------------------
def detect_cross_toolchain(fetch_dir: Path):
    """
    Prefer musl.cc toolchain for ARM Linux (provides <byteswap.h>),
    fallback to Homebrew arm-none-eabi if needed.
    """
    toolchain_dir = fetch_dir / "musl-cross-armhf"
    gcc_path = toolchain_dir / "bin" / "arm-linux-musleabihf-gcc"

    if not gcc_path.exists():
        print("⬇️  Fetching musl ARMhf cross-compiler (includes libc + headers)…")
        tgz = fetch_dir / "arm-linux-musleabihf-cross.tgz"
        run(["curl", "-L", "-o", str(tgz), "https://musl.cc/arm-linux-musleabihf-cross.tgz"])
        run(["tar", "-xzf", str(tgz), "-C", str(fetch_dir)])
        extracted = fetch_dir / "arm-linux-musleabihf-cross"
        if extracted.exists() and not toolchain_dir.exists():
            extracted.rename(toolchain_dir)

    if not gcc_path.exists():
        raise FileNotFoundError(f"Cross compiler not found: {gcc_path}")

    print(f"✅ Toolchain ready: {gcc_path}")
    return {"prefix": "arm-linux-musleabihf-", "path": toolchain_dir / "bin"}


# ----------------------- BusyBox builder -----------------------
def patch_busybox_for_macos(build_dir: Path):
    """If <byteswap.h> missing, patch platform.h to use __builtin_bswap*"""
    plat_header = build_dir / "include" / "platform.h"
    if not plat_header.exists():
        return
    with open(plat_header, "r+") as f:
        content = f.read()
        if "<byteswap.h>" in content:
            print("🧩 Patching BusyBox platform.h for macOS (no byteswap.h)…")
            patched = content.replace(
                "# include <byteswap.h>",
                (
                    "#include <machine/endian.h>\n"
                    "#ifndef bswap_16\n#define bswap_16(x) __builtin_bswap16(x)\n#endif\n"
                    "#ifndef bswap_32\n#define bswap_32(x) __builtin_bswap32(x)\n#endif\n"
                    "#ifndef bswap_64\n#define bswap_64(x) __builtin_bswap64(x)\n#endif"
                ),
            )
            f.seek(0)
            f.write(patched)
            f.truncate()
            print("✅ Patched byteswap includes.")


def build_busybox(rootfs_new: Path, fetch_dir: Path, toolchain: dict):
    print("⚙️  Building BusyBox for ARMhf (static)…")
    cache_bin = fetch_dir / "busybox_static_armhf"
    if cache_bin.exists() and cache_bin.stat().st_size > 300000:
        print("✅ Using cached BusyBox binary.")
        shutil.copy2(cache_bin, rootfs_new / "bin" / "busybox")
        return

    build_dir = fetch_dir / "busybox_build"
    if build_dir.exists():
        shutil.rmtree(build_dir)
    build_dir.mkdir(parents=True)

    run(["git", "clone", "--depth=1", "https://github.com/mirror/busybox.git", "."], cwd=build_dir)

    env = os.environ.copy()
    env["ARCH"] = "arm"
    env["CROSS_COMPILE"] = toolchain["prefix"]
    env["PATH"] = str(toolchain["path"]) + os.pathsep + env.get("PATH", "")
    env["CFLAGS"] = "-O2 -static"

    # Configure & build
    run(["make", "defconfig"], cwd=build_dir, env=env)

    try:
        run(["make", "-j8", "busybox"], cwd=build_dir, env=env)
    except subprocess.CalledProcessError:
        if platform.system() == "Darwin":
            patch_busybox_for_macos(build_dir)
            run(["make", "-j8", "busybox"], cwd=build_dir, env=env)
        else:
            raise

    built = build_dir / "busybox"
    shutil.copy2(built, cache_bin)

    target = rootfs_new / "bin" / "busybox"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(cache_bin, target)
    run(["chmod", "+x", str(target)])
    print("✅ BusyBox built & installed.")


# ----------------------- Python builder -----------------------
def build_python(rootfs_new: Path, fetch_dir: Path, toolchain: dict):
    print("🐍 Building Python 3.11 for ARMhf…")
    prefix_dir = rootfs_new / "usr" / "local"
    py_exe = prefix_dir / "bin" / "python3"
    if py_exe.exists():
        print("✅ Python already present.")
        return

    build_dir = fetch_dir / "python_build"
    if build_dir.exists():
        shutil.rmtree(build_dir)
    build_dir.mkdir(parents=True)

    run(["git", "clone", "--depth=1", "--branch", "3.11", "https://github.com/python/cpython.git", "."], cwd=build_dir)

    env = os.environ.copy()
    env["CC"] = str(toolchain["path"] / (toolchain["prefix"] + "gcc"))
    env["CXX"] = str(toolchain["path"] / (toolchain["prefix"] + "g++"))
    env["AR"] = str(toolchain["path"] / (toolchain["prefix"] + "ar"))
    env["RANLIB"] = str(toolchain["path"] / (toolchain["prefix"] + "ranlib"))
    env["LD"] = str(toolchain["path"] / (toolchain["prefix"] + "ld"))
    env["CFLAGS"] = "-O2 -pipe"
    env["LDFLAGS"] = "-static"

    cfg = [
        "./configure",
        f"--host={toolchain['prefix'][:-1]}",
        "--build=x86_64-apple-darwin",
        "--prefix=/usr/local",
        "--enable-optimizations",
        "--with-ensurepip=install",
        "--without-doc-strings",
        "--enable-shared",
    ]
    run(cfg, cwd=build_dir, env=env)
    run(["make", "-j8"], cwd=build_dir, env=env)
    run(["make", "install", "DESTDIR=" + str(rootfs_new)], cwd=build_dir, env=env)

    print("✅ Python installed into rootfs.")
    run([str(py_exe), "-m", "ensurepip", "--upgrade"], check=False)


# ----------------------- OEM preservation -----------------------
def safe_copytree(src: Path, dst: Path):
    for root, _, files in os.walk(src, followlinks=False):
        rel = Path(root).relative_to(src)
        target_dir = dst / rel
        target_dir.mkdir(parents=True, exist_ok=True)
        for file in files:
            s = Path(root) / file
            t = target_dir / file
            try:
                if s.is_symlink():
                    linkto = os.readlink(s)
                    os.symlink(linkto, t)
                else:
                    shutil.copy2(s, t)
            except Exception as e:
                print(f"⚠️  Skipped {s}: {e}")


def preserve_oem(rootfs_extracted: Path, rootfs_new: Path):
    print("🛡️  Preserving OEM hardware/configuration files…")
    safe_paths = [
        ("etc", "etc"),
        ("lib/firmware", "lib/firmware"),
        ("lib/modules", "lib/modules"),
        ("usr/share/klipper_config", "usr/share/klipper_config"),
    ]
    for src_rel, dst_rel in safe_paths:
        s, d = rootfs_extracted / src_rel, rootfs_new / dst_rel
        if s.exists():
            safe_copytree(s, d)
        else:
            print(f"⚠️  Missing: {s}")
    print("✅ OEM hardware/configs preserved.")


# ----------------------- System update -----------------------
def strip_telemetry(rootfs_new: Path):
    print("🧹 Stripping telemetry & Creality cloud services…")
    for p in ["etc/init.d/creality_cloud", "usr/bin/creality_cloud"]:
        f = rootfs_new / p
        if f.exists():
            f.unlink()
            print(f"🗑️  Removed {f}")
    print("✅ Telemetry removed.")


def fetch_open_stack(fetch_dir: Path):
    print("🌐 Fetching Klipper / Moonraker / Mainsail…")
    stack_dir = fetch_dir / "stack"
    stack_dir.mkdir(parents=True, exist_ok=True)
    repos = {
        "klipper": "https://github.com/Klipper3d/klipper.git",
        "moonraker": "https://github.com/Arksine/moonraker.git",
    }
    for name, url in repos.items():
        dest = stack_dir / name
        if dest.exists():
            run(["git", "-C", str(dest), "pull"], check=False)
        else:
            run(["git", "clone", "--depth=1", url, str(dest)])
    mainsail_zip = stack_dir / "mainsail.zip"
    if not mainsail_zip.exists():
        run(["curl", "-L", "-o", str(mainsail_zip), "https://github.com/mainsail-crew/mainsail/releases/latest/download/mainsail.zip"])
        run(["unzip", "-o", str(mainsail_zip), "-d", str(stack_dir / "mainsail")])
    print("✅ Open stack ready.")
    return stack_dir


def inject_stack(rootfs_new: Path, stack_dir: Path):
    print("➕ Injecting Klipper / Moonraker / Mainsail…")
    opt = rootfs_new / "opt"
    opt.mkdir(parents=True, exist_ok=True)
    for comp in ["klipper", "moonraker"]:
        dst = opt / comp
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(stack_dir / comp, dst, dirs_exist_ok=True)
    mainsail_src = stack_dir / "mainsail"
    dst_mainsail = opt / "mainsail"
    if dst_mainsail.exists():
        shutil.rmtree(dst_mainsail)
    shutil.copytree(mainsail_src, dst_mainsail, dirs_exist_ok=True)
    print("✅ Stack injected.")


# ----------------------- Firmware assembly -----------------------
def rebuild_squashfs(rootfs_new: Path, work_dir: Path):
    squash_out = work_dir / "rootfs_new.squashfs"
    run(["mksquashfs", str(rootfs_new), str(squash_out), "-all-root", "-comp", "xz", "-noappend", "-no-xattrs"])
    print(f"✅ Rebuilt SquashFS → {squash_out}")
    return squash_out


def reassemble_cpio(stage1_dir: Path, squashfs_path: Path, work_dir: Path):
    print("🧩 Reassembling SWUpdate CPIO…")
    os.chdir(stage1_dir)
    out_img = work_dir / f"stage2_{datetime.utcnow().strftime('%Y%m%d%H%M%S')}.img"
    run(f'find . -mindepth 1 -maxdepth 1 -print0 | LC_ALL=C tr "\\0" "\\n" | '
        f'sed "s|^\\./||" | cpio -ov -H crc > "{out_img}"', shell=True)
    print(f"🎉 Firmware assembled → {out_img}")
    return out_img


# ----------------------- Main -----------------------
def main():
    import argparse
    parser = argparse.ArgumentParser(description="K2Mac Stage 2 v3")
    parser.add_argument("--stage1-dir", required=True)
    parser.add_argument("--work-dir", required=True)
    parser.add_argument("--preserve-macros", action="store_true")
    parser.add_argument("--modernize", action="store_true")
    args = parser.parse_args()

    stage1 = Path(args.stage1_dir).resolve()
    work = Path(args.work_dir).resolve()
    fetch = work / "fetch"
    fetch.mkdir(parents=True, exist_ok=True)
    rootfs_extracted = stage1 / "rootfs_extracted"
    rootfs_new = work / "rootfs_new"

    if rootfs_new.exists():
        shutil.rmtree(rootfs_new)
    print("🧬 Cloning extracted rootfs → rootfs_new …")
    shutil.copytree(rootfs_extracted, rootfs_new, dirs_exist_ok=True, ignore_dangling_symlinks=True)

    toolchain = detect_cross_toolchain(fetch)
    preserve_oem(rootfs_extracted, rootfs_new)
    strip_telemetry(rootfs_new)

    if args.modernize:
        build_busybox(rootfs_new, fetch, toolchain)
        build_python(rootfs_new, fetch, toolchain)

    stack = fetch_open_stack(fetch)
    inject_stack(rootfs_new, stack)

    squash = rebuild_squashfs(rootfs_new, work)
    reassemble_cpio(stage1, squash, work)

    print("✅ Stage 2 build complete — ready for flashing!")


if __name__ == "__main__":
    main()
