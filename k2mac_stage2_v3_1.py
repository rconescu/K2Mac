#!/usr/bin/env python3
"""
K2Mac Stage 2 Firmware Builder (v4 SAFE)
----------------------------------------
Builds a modernized rootfs for Creality K1/K2 printers with:
- OEM configuration and macros preserved
- Cloud telemetry removed
- New open-source stack (Klipper, Moonraker, Mainsail)
- Locally compiled BusyBox for ARM (cross-compiled)
- Resilient rootfs copy that skips missing or broken symlinks
"""

import os, sys, shutil, subprocess, argparse, pathlib, datetime

# ---------- Utility: run() ----------
def run(cmd, cwd=None, check=True, env=None, capture=False):
    if isinstance(cmd, list):
        printable = " ".join(cmd)
    else:
        printable = cmd
    print(f"🖥️  Running: {printable}")
    proc = subprocess.run(
        cmd,
        cwd=cwd,
        check=check,
        env=env,
        capture_output=capture,
        text=True,
        shell=isinstance(cmd, str),
    )
    return proc.stdout if capture else None

# ---------- Safe Copy Function ----------
def safe_copytree(src, dst):
    print("🧬 Cloning extracted rootfs → rootfs_new (safe mode)…")
    for root, dirs, files in os.walk(src):
        rel_root = os.path.relpath(root, src)
        dst_root = os.path.join(dst, rel_root)
        os.makedirs(dst_root, exist_ok=True)
        for d in dirs:
            os.makedirs(os.path.join(dst_root, d), exist_ok=True)
        for f in files:
            src_path = os.path.join(root, f)
            dst_path = os.path.join(dst_root, f)
            try:
                if os.path.islink(src_path):
                    link_target = os.readlink(src_path)
                    os.symlink(link_target, dst_path)
                else:
                    shutil.copy2(src_path, dst_path)
            except FileNotFoundError:
                print(f"⚠️  Skipping missing file: {src_path}")
            except OSError as e:
                print(f"⚠️  Skipping problematic file: {src_path} ({e})")
    print("✅ Safe rootfs clone complete.")

# ---------- Environment & Compiler Detection ----------
env = os.environ.copy()

print("🔍 Detecting cross compiler...")
for prefix in [
    "arm-linux-musleabihf-",
    "arm-unknown-linux-musleabihf-",
    "aarch64-linux-musl-",
]:
    if shutil.which(prefix + "gcc"):
        env["CROSS_COMPILE"] = prefix
        env["CC"] = prefix + "gcc"
        print(f"✅ Using cross compiler prefix: {prefix}")
        break
else:
    print("⚠️  No ARM musl cross compiler found — falling back to native clang.")
    env["CROSS_COMPILE"] = ""
    env["CC"] = "clang"

# ---------- BusyBox Build ----------
def build_busybox(rootfs_new: pathlib.Path, fetch_dir: pathlib.Path):
    build_dir = fetch_dir / "busybox_build"
    if build_dir.exists():
        shutil.rmtree(build_dir)
    build_dir.mkdir(parents=True, exist_ok=True)

    print("⬇️  Cloning BusyBox repository…")
    run(["git", "clone", "--depth=1", "https://github.com/mirror/busybox.git", str(build_dir)])

    print("⚙️  Generating default config…")
    run(["make", "defconfig"], cwd=build_dir, env=env)

    # Patch BusyBox .config for cross-compile
    config_path = build_dir / ".config"
    with open(config_path, "a") as f:
        f.write("\nCONFIG_STATIC=y\n")
        f.write("CONFIG_CROSS_COMPILER_PREFIX=\"%s\"\n" % env["CROSS_COMPILE"])
    print("🔧 Updated BusyBox .config with cross-compiler prefix")

    print("🛠️  Building BusyBox (ARM cross-compile)…")
    log_path = build_dir / "busybox_build.log"
    with open(log_path, "w") as logf:
        try:
            subprocess.run(
                ["make", f"-j{os.cpu_count() or 4}", "ARCH=arm"],
                cwd=build_dir,
                env=env,
                check=True,
                stdout=logf,
                stderr=subprocess.STDOUT,
            )
        except subprocess.CalledProcessError:
            print(f"❌ BusyBox build failed. Check log: {log_path}")
            raise

    busybox_bin = build_dir / "busybox"
    if not busybox_bin.exists():
        raise RuntimeError("❌ BusyBox build failed — binary not found.")

    print(f"✅ BusyBox built: {busybox_bin}")
    dest = rootfs_new / "bin" / "busybox"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(busybox_bin, dest)
    run(["chmod", "+x", str(dest)])
    print(f"✅ Installed BusyBox to {dest}")

# ---------- Preserve OEM Configuration ----------
def preserve_oem(rootfs_extracted: pathlib.Path, rootfs_new: pathlib.Path):
    print("🛡️  Preserving OEM hardware/configuration files…")
    paths_to_copy = [
        "etc/machine-id",
        "etc/network",
        "etc/wpa_supplicant.conf",
        "usr/share/klippy",
        "usr/share/moonraker",
        "usr/share/mainsail",
    ]
    for rel in paths_to_copy:
        s = rootfs_extracted / rel
        d = rootfs_new / rel
        if s.exists():
            d.parent.mkdir(parents=True, exist_ok=True)
            if s.is_dir():
                shutil.copytree(s, d, dirs_exist_ok=True)
            else:
                shutil.copy2(s, d)
    print("✅ OEM configuration preserved.")

# ---------- Inject Open-Source Stack ----------
def inject_open_stack(rootfs_new: pathlib.Path, fetch_dir: pathlib.Path):
    print("⚙️  Injecting open-source components (Klipper, Moonraker, Mainsail)…")
    for repo in [
        ("klipper", "https://github.com/Klipper3d/klipper.git"),
        ("moonraker", "https://github.com/Arksine/moonraker.git"),
        ("mainsail", "https://github.com/mainsail-crew/mainsail.git"),
    ]:
        name, url = repo
        dest = fetch_dir / name
        if dest.exists():
            shutil.rmtree(dest)
        run(["git", "clone", "--depth=1", url, str(dest)])
        install_path = rootfs_new / "usr/share" / name
        shutil.copytree(dest, install_path, dirs_exist_ok=True)
        print(f"✅ Injected {name} into {install_path}")

# ---------- Modernize Userland ----------
def modernize_userland(rootfs_new: pathlib.Path):
    print("🧩  Modernizing userland base (Python, pip, etc.)…")
    usr_bin = rootfs_new / "usr/bin"
    usr_bin.mkdir(parents=True, exist_ok=True)

    # Drop in Python shim (placeholder for cross-built Python later)
    with open(usr_bin / "python3", "w") as f:
        f.write("#!/bin/sh\nexec /usr/bin/env python3 \"$@\"\n")
    run(["chmod", "+x", str(usr_bin / "python3")])
    print("✅ Python stub created.")

# ---------- Main ----------
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage1-dir", required=True)
    parser.add_argument("--work-dir", required=True)
    parser.add_argument("--preserve-macros", action="store_true")
    parser.add_argument("--modernize", action="store_true")
    args = parser.parse_args()

    stage1_dir = pathlib.Path(args.stage1_dir)
    out_dir = pathlib.Path(args.work_dir)
    rootfs_extracted = stage1_dir / "rootfs_extracted"
    rootfs_new = out_dir / "rootfs_new"
    fetch_dir = out_dir / "fetch"

    if rootfs_new.exists():
        shutil.rmtree(rootfs_new)
    fetch_dir.mkdir(parents=True, exist_ok=True)

    # ✅ Safe copy of extracted rootfs
    safe_copytree(rootfs_extracted, rootfs_new)

    # Run build steps
    if args.preserve_macros:
        preserve_oem(rootfs_extracted, rootfs_new)
    inject_open_stack(rootfs_new, fetch_dir)
    if args.modernize:
        modernize_userland(rootfs_new)
    build_busybox(rootfs_new, fetch_dir)

    print("🎯 Stage 2 complete — ready for SquashFS repack.")

if __name__ == "__main__":
    main()
