import importlib
import os
import subprocess
import sys

REQUIRED_PACKAGES = [
    ("httpx", "httpx>=0.27.0"),
    ("PIL", "pillow>=10.0.0"),
    ("telegram", "python-telegram-bot==21.6"),
    ("flask", "flask>=3.0.0"),
]


def _in_managed_server() -> bool:
    return bool(
        os.environ.get("RENDER")
        or os.environ.get("RAILWAY_ENVIRONMENT")
        or os.environ.get("SKIP_AUTO_PIP") == "1"
    )


def nap_thu_vien(packages=REQUIRED_PACKAGES, quiet: bool = False):
    missing = []
    for module_name, pip_spec in packages:
        try:
            importlib.import_module(module_name)
        except ImportError:
            missing.append((module_name, pip_spec))

    if not missing:
        return True

    if _in_managed_server():
        raise RuntimeError(
            "Thiếu thư viện trên server: "
            + ", ".join(p for _, p in missing)
            + ". Kiểm tra Build Command: pip install -r requirements.txt"
        )

    if not quiet:
        print("[IMPOT] Đang thiếu:", ", ".join(m for m, _ in missing))

    for _, pip_spec in missing:
        if not quiet:
            print(f"[IMPOT] Đang cài {pip_spec} ...")
        res = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", pip_spec],
            check=False,
        )
        if res.returncode != 0:
            subprocess.run(
                [sys.executable, "-m", "pip", "install", "--user", "--disable-pip-version-check", pip_spec],
                check=True,
            )

    importlib.invalidate_caches()
    for module_name, _ in missing:
        importlib.import_module(module_name)

    if not quiet:
        print("[IMPOT] Đã nạp xong thư viện.")
    return True