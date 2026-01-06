#!/usr/bin/env python3
# K2Mac – Full firmware extraction & reconstruction utility
# Compatible with Creality K1 / K2 / K2 Plus printers on macOS
# Author: Rich Conescu + GPT-5 assisted

import os, sys, subprocess, platform, json, time, hashlib, re, shutil, stat
import tempfile
from pathlib import Path

# Colors
try:
    from colorama import Fore, Style, init as colorama_init
except ImportError:
    Fore = type('', (), {'CYAN': '', 'GREEN': '', 'RED': '', 'RESET_ALL': ''})()
    Style = type('', (), {'RESET_ALL': ''})()
    def colorama_init(): pass

colorama_init()

# -------------------------------------------------------------------
# Relaunch under Homebrew Python (if not already)
# -------------------------------------------------------------------
def relaunch_under_brew_python():
    brew_py = "/opt/homebrew/bin/python3"
    exe = os.path.realpath(sys.executable)
    if "/opt/homebrew/" in exe or not os.path.exists(brew_py):
        return
    print(f"{Fore.CYAN}⚙️ Relaunching under Homebrew Python: {brew_py}{Style.RESET_ALL}")
    os.execv(brew_py, [brew_py, *sys.argv])

relaunch_under_brew_python()

# -------------------------------------------------------------------
# Dependency installer
# -------------------------------------------------------------------
def ensure_python_deps():
    import importlib
    deps = ["requests", "bs4", "lxml", "paramiko", "colorama", "dnspython"]
    missing = []
    for mod in deps:
        name = mod if mod != "bs4" else "bs4"
        try:
            importlib.import_module(name)
        except ImportError:
            missing.append(mod)

    if missing:
        print(f"📦 Installing Python deps → {' '.join(missing)}")
        try:
            subprocess.run(
                [sys.executable, "-m", "pip", "install", "--upgrade", "pip", "setuptools", "wheel", "--break-system-packages"],
                check=False
            )
            subprocess.run(
                [sys.executable, "-m", "pip", "install", "--break-system-packages", *missing],
                check=True
            )
        except subprocess.CalledProcessError as e:
            print(f"❌ Failed to install Python deps: {e}")
            sys.exit(1)

ensure_python_deps()

# -------------------------------------------------------------------
# Imports (after deps)
# -------------------------------------------------------------------
import requests
from bs4 import BeautifulSoup
import paramiko

# -------------------------------------------------------------------
# Helpers
# -------------------------------------------------------------------
OUT_DIR = Path("./output")
WORK_DIR = OUT_DIR / "work"
EXTRACT_DIR = OUT_DIR / "extracted"
CATALOG_DIR = OUT_DIR / "catalog"
for d in [OUT_DIR, WORK_DIR, EXTRACT_DIR, CATALOG_DIR]:
    d.mkdir(parents=True, exist_ok=True)

def checksum_file(path):
    sha256 = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            sha256.update(chunk)
    return sha256.hexdigest()

# -------------------------------------------------------------------
# SSH fingerprint printer
# -------------------------------------------------------------------
def fingerprint_printer(host, user, password):
    print(f"🔌 Attempting SSH connection to {user}@{host}:22 ...")
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        client.connect(host, username=user, password=password, timeout=10)
    except Exception as e:
        print(f"{Fore.RED}❌ SSH connection failed: {e}{Style.RESET_ALL}")
        return None

    def sh(cmd):
        try:
            stdin, stdout, stderr = client.exec_command(cmd)
            return stdout.read().decode().strip()
        except Exception:
            return ""

    os_release = sh("cat /etc/os-release 2>/dev/null | head -n 2")
    cpu_info = sh("cat /proc/cpuinfo | head -n 10")
    hostname = sh("hostname")
    client.close()

    print(f"✅ SSH connection established.")
    print(f"🧠 Printer looks like: K2 Plus" if "K2" in hostname or "Plus" in hostname else "")
    info = {"hostname": hostname, "os_release": os_release, "cpu_info": cpu_info}
    (OUT_DIR / "printer_info.json").write_text(json.dumps(info, indent=2))
    return info

# -------------------------------------------------------------------
# Firmware downloader
# -------------------------------------------------------------------
def download_firmware(printer_model="K2", output_dir=WORK_DIR):
    known_fw = {
        "K2": "https://file2-cdn.creality.com/file/0be5c59fef5b8640712d8213a0ed1cc2/CR0CN240110C10_ota_img_V1.1.2.10.img",
        "K2Plus": "https://file2-cdn.creality.com/file/0be5c59fef5b8640712d8213a0ed1cc2/CR0CN240110C10_ota_img_V1.1.2.10.img",
    }
    url = known_fw.get(printer_model, known_fw["K2"])
    filename = url.split("/")[-1]
    dest = output_dir / filename

    if dest.exists():
        print(f"✅ Firmware already downloaded: {dest}")
        return dest

    print(f"⬇️  Trying: {url}")
    try:
        with requests.get(url, stream=True, timeout=30) as r:
            r.raise_for_status()
            with open(dest, "wb") as f:
                for chunk in r.iter_content(8192):
                    if chunk:
                        f.write(chunk)
    except Exception as e:
        print(f"❌ Download failed: {e}")
        sys.exit(1)

    print(f"✅ Downloaded: {dest}")
    print(f"🔑 SHA256: {checksum_file(dest)}")
    return dest

# -------------------------------------------------------------------
# Extraction logic
# -------------------------------------------------------------------
def extract_firmware_container(fw_path):
    print(f"🔍 Analyzing {fw_path.name} ...")
    try:
        out = subprocess.check_output(["file", fw_path], text=True)
    except Exception:
        out = ""

    if "cpio" in out:
        print(Fore.GREEN + "✅ Firmware image is a valid SWUpdate CPIO; extracting directly." + Style.RESET_ALL)
        extract_cpio_newc(fw_path, EXTRACT_DIR / fw_path.stem)
        return

    # Try binwalk fallback
    try:
        import binwalk
    except ImportError:
        subprocess.run([sys.executable, "-m", "pip", "install", "--break-system-packages", "binwalk"], check=False)
        import binwalk

    print("🔬 Scanning with binwalk ...")
    results = binwalk.scan(fw_path, signature=True, quiet=True)
    offsets = []
    for module in results:
        for r in module.results:
            if "cpio" in r.description:
                offsets.append(r.offset)

    if offsets:
        offset = offsets[0]
        carved = WORK_DIR / f"{fw_path.stem}_carved.cpio"
        with open(fw_path, "rb") as f, open(carved, "wb") as o:
            f.seek(offset)
            o.write(f.read())
        print(f"✅ Carved cpio at offset {offset}")
        extract_cpio_newc(carved, EXTRACT_DIR / fw_path.stem)
    else:
        raise SystemExit("❌ Could not locate SWUpdate cpio inside firmware image.")

# -------------------------------------------------------------------
# Extract a cpio archive (newc)
# -------------------------------------------------------------------
def extract_cpio_newc(cpio_path, dest_dir):
    dest_dir.mkdir(parents=True, exist_ok=True)
    print(f"📦 Extracting CPIO → {dest_dir}")
    cmd = ["cpio", "-idmv"]
    # BSD cpio chokes on --no-absolute-filenames
    if shutil.which("gcpio"):
        cmd.append("--no-absolute-filenames")
    subprocess.run(cmd, cwd=dest_dir, input=open(cpio_path, "rb").read())

    # Detect rootfs inside extracted contents
    for f in dest_dir.rglob("*"):
        if f.is_file() and re.search(r"rootfs(\.squashfs)?$", f.name):
            print(f"📁 Found rootfs: {f}")
            extract_rootfs(f, dest_dir / "rootfs_extracted")

# -------------------------------------------------------------------
# Extract SquashFS rootfs
# -------------------------------------------------------------------
def extract_rootfs(rootfs_file, dest_dir):
    print(f"🧩 Extracting rootfs → {dest_dir}")
    dest_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["unsquashfs", "-no-xattrs", "-d", str(dest_dir), str(rootfs_file)], check=False)

    # Build basic catalog
    catalog = []
    for path in dest_dir.rglob("*"):
        if path.is_file():
            rel = path.relative_to(dest_dir)
            catalog.append({"path": str(rel), "size": path.stat().st_size})
    json.dump(catalog, open(CATALOG_DIR / "rootfs_catalog.json", "w"), indent=2)
    print(f"✅ Rootfs catalog built: {CATALOG_DIR / 'rootfs_catalog.json'}")

# -------------------------------------------------------------------
# Main
# -------------------------------------------------------------------
def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["full"], help="Action to perform")
    parser.add_argument("--printer", required=False, help="Printer IP or hostname")
    parser.add_argument("--user", default="root")
    parser.add_argument("--password", default="dunwoody")
    args = parser.parse_args()

    if args.action == "full":
        printer_info = None
        if args.printer:
            printer_info = fingerprint_printer(args.printer, args.user, args.password)
        model = "K2Plus" if printer_info and "Plus" in printer_info.get("hostname", "") else "K2"
        fw = download_firmware(model)
        extract_firmware_container(fw)
        print(f"{Fore.GREEN}🎉 Firmware extracted successfully!{Style.RESET_ALL}")

if __name__ == "__main__":
    main()
