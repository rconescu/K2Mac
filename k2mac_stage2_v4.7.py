#!/usr/bin/env python3
# K2Mac Stage 2 Builder — v4.7 (macOS, cross-compile BusyBox for ARM/armhf, static)
import os
import sys
import shutil
import subprocess
from pathlib import Path
from datetime import datetime

# ----------------- Logging / Runner -----------------
def log(msg: str):
    ts = datetime.now().strftime("%H:%M:%S")
    print(f"{ts} | {msg}")

def _stringify(cmd):
    if isinstance(cmd, str):
        return cmd, True
    # map all items to str to avoid PosixPath errors
    return [str(x) for x in cmd], False

def run(cmd, cwd=None, env=None, check=True):
    cmd_disp, shell = _stringify(cmd)
    shown = cmd if isinstance(cmd, str) else " ".join(map(str, cmd))
    log(f"🖥️  Running: {shown}")
    proc = subprocess.run(
        cmd_disp,
        cwd=cwd,
        env=env,
        check=check,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        shell=shell,
    )
    if proc.stdout:
        print(proc.stdout, end="" if proc.stdout.endswith("\n") else "\n")
    return proc

# ----------------- Utilities -----------------
def ensure_dir(p: Path):
    p.mkdir(parents=True, exist_ok=True)

def safe_copytree(src: Path, dst: Path):
    """
    Fault-tolerant clone: recreates directories, copies regular files,
    preserves symlinks when valid, skips broken items with warnings.
    """
    log(f"🧬 Cloning {src} → {dst} (safe mode)")
    if not src.exists():
        raise FileNotFoundError(f"Source rootfs not found: {src}")
    for root, dirs, files in os.walk(src, followlinks=False):
        rel = Path(root).relative_to(src)
        target_dir = dst / rel
        ensure_dir(target_dir)
        for d in dirs:
            ensure_dir(target_dir / d)
        for f in files:
            s = Path(root) / f
            d = target_dir / f
            try:
                if s.is_symlink():
                    tgt = os.readlink(s)
                    # If symlink is broken at copy time, skip with a warning
                    src_dir = os.path.dirname(s)
                    if not os.path.exists(os.path.join(src_dir, tgt)):
                        log(f"⚠️  Skipping broken symlink: {s}")
                        continue
                    # recreate symlink (relative target preserved)
                    if d.exists() or d.is_symlink():
                        d.unlink()
                    d.symlink_to(tgt)
                else:
                    shutil.copy2(s, d)
            except FileNotFoundError:
                log(f"⚠️  Missing file skipped: {s}")
            except Exception as e:
                log(f"⚠️  Copy error for {s}: {e}")

def resolve_toolchain_prefix() -> str:
    """
    Pick the first available cross prefix that works on macOS via brew taps:
      - arm-linux-musleabihf- (messense)
      - arm-unknown-linux-musleabihf- (alternate messense)
    """
    candidates = [
        "arm-linux-musleabihf-",
        "arm-unknown-linux-musleabihf-",
    ]
    for prefix in candidates:
        gcc = shutil.which(prefix + "gcc")
        ar  = shutil.which(prefix + "ar")
        ld  = shutil.which(prefix + "ld")
        nm  = shutil.which(prefix + "nm")
        strip = shutil.which(prefix + "strip")
        if all([gcc, ar, ld, nm, strip]):
            log(f"✅ Using toolchain prefix: {prefix}")
            return prefix
    raise RuntimeError(
        "No suitable musl ARM hard-float toolchain found.\n"
        "Install one (either is fine):\n"
        "  brew tap messense/macos-cross-toolchains\n"
        "  brew install arm-linux-musleabihf-cross\n"
        "  # or\n"
        "  brew install arm-unknown-linux-musleabihf-cross\n"
    )

def fetch_busybox_source(fetch_dir: Path, version: str = "1.37.0") -> Path:
    tar = fetch_dir / f"busybox-{version}.tar.bz2"
    src = fetch_dir / f"busybox-{version}"
    if src.exists():
        log(f"📦 BusyBox source already present: {src}")
        return src
    url = f"https://busybox.net/downloads/busybox-{version}.tar.bz2"
    log(f"🌐 Downloading BusyBox {version} …")
    run(["curl", "-L", url, "-o", tar])
    run(["tar", "-xjf", tar, "-C", fetch_dir])
    log("📦 BusyBox source extracted.")
    return src

def patch_busybox_config(cfg_path: Path):
    """
    Disable SHA HW acceleration and enforce static build flags in BusyBox config.
    Works with defconfig/olddefconfig output.
    """
    if not cfg_path.exists():
        return
    txt = cfg_path.read_text()
    # disable HW accel that trips shaNI/x86 asm on non-x86 paths
    for flag in ["CONFIG_SHA1_HWACCEL", "CONFIG_SHA256_HWACCEL", "CONFIG_TLS_SHA1", "CONFIG_FEATURE_TLS_SHA1"]:
        txt = txt.replace(f"{flag}=y", f"# {flag} is not set")
    # ensure static busybox (we still pass LDFLAGS=-static at build)
    txt = txt.replace("CONFIG_FEATURE_SHARED_BUSYBOX=y", "# CONFIG_FEATURE_SHARED_BUSYBOX is not set")
    cfg_path.write_text(txt)
    log("🧩 Disabled SHA hardware acceleration and shared BusyBox in .config.")

def configure_and_build_busybox(bb_dir: Path, prefix: str, jobs: int) -> Path:
    env = os.environ.copy()
    # make sure gettext headers are accessible if present
    gettext_inc = shutil.which("brew") and subprocess.run(
        ["bash", "-lc", 'echo -n $(brew --prefix gettext 2>/dev/null || echo "not_found")'],
        capture_output=True, text=True).stdout.strip()
    if gettext_inc and gettext_inc != "not_found":
        env["CPPFLAGS"] = (env.get("CPPFLAGS", "") + f" -I{gettext_inc}/include").strip()
        env["LDFLAGS"]  = (env.get("LDFLAGS", "")  + f" -L{gettext_inc}/lib").strip()

    # Set cross tools explicitly to avoid host leakage
    env.update({
        "CC":     prefix + "gcc",
        "AR":     prefix + "ar",
        "LD":     prefix + "ld",
        "NM":     prefix + "nm",
        "STRIP":  prefix + "strip",
        "ARCH":   "arm",
    })

    # Fresh tree bootstrap if needed
    if not (bb_dir / ".config").exists():
        log("⚙️  Running defconfig…")
        run(["make", "defconfig"], cwd=bb_dir, env=env)

    # Patch config (disable SHA HW accel, shared busybox)
    patch_busybox_config(bb_dir / ".config")

    # Try to normalize config; do not fail run if kconfig tool is missing
    try:
        run(["make", "olddefconfig"], cwd=bb_dir, env=env)
    except subprocess.CalledProcessError:
        log("⚠️  olddefconfig failed — continuing with current .config.")

    # Build unstripped binary (static)
    log(f"🏗️  Building BusyBox (static) with {prefix}gcc …")
    run([
        "make", f"-j{jobs}",
        f"CC={prefix}gcc",
        f"AR={prefix}ar",
        f"LD={prefix}ld",
        f"NM={prefix}nm",
        f"STRIP={prefix}strip",
        "ARCH=arm",
        "LDFLAGS=-static",
        "busybox_unstripped",
    ], cwd=bb_dir, env=env)

    bb_unstripped = bb_dir / "busybox_unstripped"
    if not bb_unstripped.exists():
        raise FileNotFoundError("❌ busybox_unstripped not produced — build failed.")
    # Strip into final "busybox" for rootfs
    run([prefix + "strip", "-o", "busybox", "busybox_unstripped"], cwd=bb_dir, env=env)
    bb = bb_dir / "busybox"
    if not bb.exists():
        raise FileNotFoundError("❌ busybox final binary missing after strip.")
    # Quick file(1) sanity
    try:
        out = subprocess.run(["file", str(bb)], check=True, capture_output=True, text=True).stdout.strip()
        log(f"🔎 {bb}: {out}")
    except Exception:
        pass
    return bb

def inject_busybox(rootfs: Path, busybox_bin: Path):
    dest = rootfs / "bin" / "busybox"
    ensure_dir(dest.parent)
    shutil.copy2(busybox_bin, dest)
    os.chmod(dest, 0o755)
    log(f"📦 Injected BusyBox → {dest}")
    # Minimal symlinks set
    for util in ["sh", "ls", "cat", "echo", "mount", "umount", "dmesg"]:
        link = rootfs / "bin" / util
        if not link.exists():
            link.symlink_to("busybox")
    log("🔗 Created basic symlinks for BusyBox utilities.")

def validate_with_qemu(rootfs_busybox: Path):
    # Try to locate qemu user emu (Homebrew often lacks qemu-arm user; MacPorts or manual build may be needed)
    candidates = [
        shutil.which("qemu-arm"),
        shutil.which("qemu-arm-static"),
        "/opt/local/libexec/qemu-arm",  # some MacPorts layouts
        "/usr/local/bin/qemu-arm",
        "/opt/homebrew/bin/qemu-arm",
    ]
    qemu = next((p for p in candidates if p and os.path.exists(p)), None)
    if not qemu:
        log("⚠️  qemu-arm not found; skipping runtime test.")
        log("    To enable validation on macOS: build qemu user emulator manually:")
        print("      git clone https://gitlab.com/qemu-project/qemu.git")
        print("      cd qemu && ./configure --target-list=arm-linux-user && make -j$(sysctl -n hw.ncpu)")
        print("      sudo make install")
        return
    try:
        subprocess.run([qemu, "--version"], check=True)
        subprocess.run([qemu, str(rootfs_busybox), "--help"], check=True)
        log("✅ BusyBox runs under qemu-arm user emulation.")
    except subprocess.CalledProcessError as e:
        log(f"❌ BusyBox qemu validation failed: {e}")

# ----------------- Main -----------------
def main():
    import argparse
    parser = argparse.ArgumentParser(description="K2Mac Stage 2 (v4.7) — robust BusyBox cross build & inject")
    parser.add_argument("--stage1-dir", required=True, help="Path to Stage1 extraction dir containing rootfs_extracted")
    parser.add_argument("--work-dir", required=True, help="Working dir (will contain rootfs_new, fetch, etc.)")
    parser.add_argument("--jobs", type=int, default=os.cpu_count() or 8)
    parser.add_argument("--toolchain-prefix", default=None, help="Override toolchain prefix (e.g., arm-linux-musleabihf-)")
    parser.add_argument("--fetch-busybox", action="store_true", help="Force re-fetch BusyBox source")
    parser.add_argument("--reuse-busybox", action="store_true", help="Reuse existing built BusyBox in fetch/busybox-*/busybox if present")
    parser.add_argument("--skip-copy", action="store_true", help="Skip cloning rootfs_extracted → rootfs_new")
    parser.add_argument("--validate", action="store_true", help="Run qemu-arm user emulation check for BusyBox")
    args = parser.parse_args()

    stage1 = Path(args.stage1_dir).resolve()
    work   = Path(args.work_dir).resolve()
    fetch  = work / "fetch"
    rootfs_extracted = stage1 / "rootfs_extracted"
    rootfs_new       = work / "rootfs_new"

    ensure_dir(work); ensure_dir(fetch)

    # Safe clone (or reuse)
    if not args.skip_copy:
        if rootfs_new.exists():
            shutil.rmtree(rootfs_new)
        safe_copytree(rootfs_extracted, rootfs_new)
    else:
        log("⏩ Skipping rootfs clone per --skip-copy.")

    # Toolchain
    prefix = args.toolchain_prefix or resolve_toolchain_prefix()

    # BusyBox source
    bb_src = fetch_busybox_source(fetch, version="1.37.0") if (args.fetch_busybox or not (fetch / "busybox-1.37.0").exists()) else (fetch / "busybox-1.37.0")

    # Build (or reuse) BusyBox
    busybox_bin = bb_src / "busybox"
    if args.reuse_busybox and busybox_bin.exists():
        log(f"🔁 Reusing existing BusyBox binary: {busybox_bin}")
    else:
        busybox_bin = configure_and_build_busybox(bb_src, prefix, args.jobs)

    # Inject
    inject_busybox(rootfs_new, busybox_bin)

    # Optional runtime validation with qemu-arm
    if args.validate:
        validate_with_qemu(rootfs_new / "bin" / "busybox")

    log("✅ Stage 2 complete.")

if __name__ == "__main__":
    main()
