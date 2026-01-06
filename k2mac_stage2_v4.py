#!/usr/bin/env python3
# ============================================================
#  K2Mac Stage 2 Builder — v4.3
#  Cross-compiles BusyBox for ARM, disables SHA-NI, static link
# ============================================================

import os, sys, subprocess, shutil, time
from pathlib import Path
import argparse

def log(msg: str):
    print(f"{time.strftime('%H:%M:%S')} | {msg}", flush=True)

def run(cmd, cwd=None, env=None, check=True, shell=False, log_file=None):
    """Run a command with optional output logging to file."""
    if isinstance(cmd, list):
        display = " ".join(cmd)
    else:
        display = cmd
    log(f"🖥️  Running: {display}")
    with subprocess.Popen(
        cmd, cwd=cwd, env=env, shell=shell,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    ) as proc:
        output = []
        for line in proc.stdout:
            sys.stdout.write(line)
            output.append(line)
        proc.wait()
        if log_file:
            Path(log_file).write_text("".join(output))
        if check and proc.returncode != 0:
            raise subprocess.CalledProcessError(proc.returncode, cmd)
    return 0

# ------------------------------------------------------------
#  BusyBox builder with SHA disable and static linking
# ------------------------------------------------------------
def configure_and_build_busybox(bb_dir: Path, prefix: str, jobs: int) -> Path:
    env = os.environ.copy()
    for tool in ["gcc", "ld", "ar", "nm", "strip"]:
        env[tool.upper()] = prefix + tool
    env["ARCH"] = "arm"
    env["CROSS_COMPILE"] = prefix

    log(f"🔧 Using cross tools with prefix {prefix}")

    # Clean, configure, patch
    run(["make", "distclean"], cwd=bb_dir, env=env)
    run(["make", "defconfig"], cwd=bb_dir, env=env)

    cfg = bb_dir / ".config"
    if cfg.exists():
        lines = cfg.read_text().splitlines()
        patched = []
        for line in lines:
            if line.startswith("CONFIG_SHA1_HWACCEL") or line.startswith("CONFIG_SHA256_HWACCEL"):
                patched.append("# " + line.split("=")[0] + " is not set")
            else:
                patched.append(line)
        if "CONFIG_STATIC=y" not in patched:
            patched.append("CONFIG_STATIC=y")
        patched.append("# CONFIG_SHA1_HWACCEL is not set")
        patched.append("# CONFIG_SHA256_HWACCEL is not set")
        cfg.write_text("\n".join(patched) + "\n")
        log("🧩 Disabled SHA hardware acceleration and enforced static build.")

    # Attempt to apply updated defaults
    try:
        run(["make", "olddefconfig"], cwd=bb_dir, env=env)
    except subprocess.CalledProcessError:
        log("⚠️  olddefconfig failed — continuing anyway.")

    # Add compiler undefines to block x86 SHA routines
    extra_cflags = "-UENABLE_SHA1_HWACCEL -UENABLE_SHA256_HWACCEL -Usha1_process_block64_shaNI"

    make_cmd = [
        "make", f"-j{jobs}",
        f"CC={prefix}gcc", f"AR={prefix}ar",
        f"LD={prefix}ld", f"NM={prefix}nm",
        f"STRIP={prefix}strip", "ARCH=arm",
        f"CFLAGS={extra_cflags}",
    ]
    log_file = bb_dir / "build_busybox.log"

    try:
        run(make_cmd, cwd=bb_dir, env=env, log_file=log_file)
    except subprocess.CalledProcessError:
        log("⚠️  Parallel build failed — retrying single-threaded …")
        run(["make", "-j1"] + make_cmd[6:], cwd=bb_dir, env=env, log_file=log_file)

    # Find output binary
    busybox_bin = bb_dir / "busybox"
    if not busybox_bin.exists():
        alt = bb_dir / "busybox_unstripped"
        if alt.exists():
            busybox_bin = alt
        else:
            raise SystemExit("❌ BusyBox did not produce a binary. Check log above.")

    file_out = subprocess.run(["file", str(busybox_bin)], capture_output=True, text=True).stdout.strip()
    log(f"🔎 {file_out}")
    if "ARM" not in file_out:
        log("⚠️  Warning: built binary not recognized as ARM.")
    if "statically linked" not in file_out:
        log("⚠️  Warning: binary may not be fully static.")
    return busybox_bin

# ------------------------------------------------------------
#  Helpers for rootfs manipulation
# ------------------------------------------------------------
def clone_rootfs(src: Path, work: Path):
    dst = work / "rootfs_new"
    log(f"🧬 Cloning {src} → {dst}")
    if dst.exists():
        shutil.rmtree(dst)
    try:
        shutil.copytree(src, dst, symlinks=True, dirs_exist_ok=True)
    except shutil.Error as e:
        log(f"⚠️  Partial copy: {e}")
    return dst

def inject_busybox(rootfs: Path, bb: Path):
    dst = rootfs / "bin" / "busybox"
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(bb, dst)
    os.chmod(dst, 0o755)
    log(f"📦 Injected BusyBox → {dst}")

def setup_links(rootfs: Path):
    b = rootfs / "bin"
    for name in ["sh", "ls", "cat", "mount", "umount", "echo", "grep"]:
        link = b / name
        if not link.exists():
            link.symlink_to("busybox")
    log("🔗 Created basic symlinks for BusyBox utilities.")

def fetch_busybox(fetch_dir: Path):
    """Download and extract BusyBox 1.37.0 if not already present."""
    url = "https://busybox.net/downloads/busybox-1.37.0.tar.bz2"
    tar = fetch_dir / "busybox.tar.bz2"

    if not tar.exists():
        log(f"📦 Fetching BusyBox source from {url}")
        run(["curl", "-L", url, "-o", str(tar)])
        run(["tar", "xjf", str(tar), "-C", str(fetch_dir)])

    # Locate extracted directory (e.g., busybox-1.37.0)
    extracted_dirs = list(fetch_dir.glob("busybox-*"))
    if not extracted_dirs:
        raise SystemExit("❌ Could not locate extracted BusyBox source directory.")
    bb_dir = extracted_dirs[0]
    log(f"📥 BusyBox source prepared → {bb_dir}")
    return bb_dir

# ------------------------------------------------------------
#  Main entry
# ------------------------------------------------------------
def main():
    p = argparse.ArgumentParser()
    p.add_argument("--stage1-dir", required=True)
    p.add_argument("--work-dir", required=True)
    p.add_argument("--jobs", type=int, default=os.cpu_count() or 4)
    p.add_argument("--toolchain-prefix", default="arm-linux-musleabihf-")
    p.add_argument("--fetch-busybox", action="store_true")
    args = p.parse_args()

    stage1 = Path(args.stage1_dir) / "rootfs_extracted"
    stage2 = Path(args.work_dir)
    fetch = stage2 / "fetch"
    fetch.mkdir(parents=True, exist_ok=True)

    rootfs = clone_rootfs(stage1, stage2)
    bb_dir = fetch_busybox(fetch) if args.fetch_busybox else fetch / "busybox_build"
    if not bb_dir.exists():
        raise SystemExit("❌ BusyBox source missing; use --fetch-busybox.")

    bb_bin = configure_and_build_busybox(bb_dir, args.toolchain_prefix, args.jobs)
    inject_busybox(rootfs, bb_bin)
    setup_links(rootfs)
    log("✅ Stage2 build complete!")

if __name__ == "__main__":
    main()
