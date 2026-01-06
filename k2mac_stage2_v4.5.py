#!/usr/bin/env python3
import os
import sys
import subprocess
import shutil
from pathlib import Path
from datetime import datetime

# ---------- Utility ----------
def log(msg: str):
    ts = datetime.now().strftime("%H:%M:%S")
    print(f"{ts} | {msg}")

def run(cmd, cwd=None, env=None, check=True, shell=False):
    """Run a subprocess with unified logging and error capture."""
    display = cmd if isinstance(cmd, str) else " ".join(map(str, cmd))
    log(f"🖥️  Running: {display}")
    proc = subprocess.run(
        cmd, cwd=cwd, env=env, check=check,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, shell=shell
    )
    if proc.stdout:
        print(proc.stdout)
    return proc


# ---------- BusyBox build ----------
def configure_and_build_busybox(bb_dir: Path, prefix: str, jobs: int):
    env = os.environ.copy()
    env["PATH"] = f"/opt/homebrew/bin:/usr/local/bin:/usr/bin:" + env.get("PATH", "")
    env["CC"] = f"{prefix}gcc"
    env["AR"] = f"{prefix}ar"
    env["LD"] = f"{prefix}ld"
    env["NM"] = f"{prefix}nm"
    env["STRIP"] = f"{prefix}strip"
    env["ARCH"] = "arm"

    log("⚙️  Configuring BusyBox ...")
    if not (bb_dir / ".config").exists():
        run(["make", "defconfig"], cwd=bb_dir, env=env)

    # Disable SHA HW accel for cross-compatibility
    cfg = bb_dir / ".config"
    text = cfg.read_text()
    for flag in [
        "CONFIG_SHA1_HWACCEL",
        "CONFIG_SHA256_HWACCEL",
        "CONFIG_TLS_SHA1"
    ]:
        text = text.replace(f"{flag}=y", f"# {flag} is not set")
    cfg.write_text(text)

    try:
        run(["make", "olddefconfig"], cwd=bb_dir, env=env)
    except subprocess.CalledProcessError:
        log("⚠️  olddefconfig failed — continuing anyway.")

    log(f"🏗️  Building BusyBox using {prefix}gcc ...")
    run([
        "make", f"-j{jobs}",
        f"CC={prefix}gcc",
        f"AR={prefix}ar",
        f"LD={prefix}ld",
        f"NM={prefix}nm",
        f"STRIP={prefix}strip",
        "ARCH=arm",
        "LDFLAGS=-static",
        "busybox_unstripped"
    ], cwd=bb_dir, env=env)

    bb_bin = bb_dir / "busybox_unstripped"
    if not bb_bin.exists():
        raise FileNotFoundError("❌ busybox_unstripped missing — build failed.")

    return bb_bin


# ---------- Post-build validation ----------
def validate_qemu_and_busybox(rootfs_bin: Path):
    log("🧪 Validating QEMU and BusyBox runtime...")

    qemu_candidates = [
        shutil.which("qemu-arm-static"),
        shutil.which("qemu-arm"),
        "/usr/local/bin/qemu-arm-static",
        "/opt/homebrew/bin/qemu-arm-static",
        "/usr/local/bin/qemu-arm",
        "/opt/homebrew/bin/qemu-arm"
    ]
    qemu = next((q for q in qemu_candidates if q and os.path.exists(q)), None)

    if not qemu:
        log("⚠️  No qemu-arm user emulator found. Install via:")
        print("    git clone https://gitlab.com/qemu-project/qemu.git && "
              "./configure --target-list=arm-linux-user && make -j$(nproc) && sudo make install")
        return False

    log(f"✅ Found QEMU user emulator: {qemu}")
    try:
        subprocess.run([qemu, "--version"], check=True)
        subprocess.run([qemu, rootfs_bin, "--help"], check=True)
        log("✅ BusyBox executed successfully under emulation.")
        return True
    except subprocess.CalledProcessError as e:
        log(f"❌ BusyBox validation failed: {e}")
        return False


# ---------- Main build pipeline ----------
def main():
    import argparse
    parser = argparse.ArgumentParser(description="K2Mac Stage2 Builder (v4.5)")
    parser.add_argument("--stage1-dir", required=True)
    parser.add_argument("--work-dir", required=True)
    parser.add_argument("--fetch-busybox", action="store_true")
    parser.add_argument("--jobs", type=int, default=os.cpu_count() or 8)
    parser.add_argument("--toolchain-prefix", default="arm-linux-musleabihf-")
    args = parser.parse_args()

    stage1 = Path(args.stage1_dir)
    work = Path(args.work_dir)
    fetch = work / "fetch"
    rootfs_extracted = stage1 / "rootfs_extracted"
    rootfs_new = work / "rootfs_new"
    bb_dir = fetch / "busybox-1.37.0"

    # Stage setup
    work.mkdir(parents=True, exist_ok=True)
    fetch.mkdir(parents=True, exist_ok=True)
    if rootfs_new.exists():
        shutil.rmtree(rootfs_new)
    shutil.copytree(rootfs_extracted, rootfs_new, dirs_exist_ok=True)
    log(f"🧬 Cloned {rootfs_extracted} → {rootfs_new}")

    # Fetch BusyBox if missing
    if args.fetch_busybox or not bb_dir.exists():
        url = "https://busybox.net/downloads/busybox-1.37.0.tar.bz2"
        tar = fetch / "busybox.tar.bz2"
        log("🌐 Downloading BusyBox 1.37.0 …")
        run(["curl", "-L", url, "-o", str(tar)])
        run(["tar", "-xjf", str(tar), "-C", str(fetch)])
        log("📦 BusyBox source extracted.")

    # Build BusyBox
    bb_bin = configure_and_build_busybox(bb_dir, args.toolchain_prefix, args.jobs)

    # Inject into rootfs
    dest_bin = rootfs_new / "bin" / "busybox"
    shutil.copy2(bb_bin, dest_bin)
    os.chmod(dest_bin, 0o755)
    log(f"📦 Injected BusyBox → {dest_bin}")

    # Create minimal symlinks
    for util in ["sh", "ls", "cat", "echo", "mount", "umount", "dmesg"]:
        p = rootfs_new / "bin" / util
        if not p.exists():
            p.symlink_to("busybox")
    log("🔗 Created basic symlinks for BusyBox utilities.")

    # Validate QEMU + BusyBox
    validate_qemu_and_busybox(dest_bin)

    log("✅ Stage2 build complete!")

if __name__ == "__main__":
    main()
