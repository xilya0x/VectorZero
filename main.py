"""VectorZero (V0-GIS) — offline geospatial intelligence.

Usage:
    python main.py [--model models/yolov8n_int8.onnx] [--vault-dir DIR]
    python main.py --quantize yolov8n.onnx models/yolov8n_int8.onnx
    python main.py --wipe
"""
from __future__ import annotations

import argparse
import faulthandler
import logging
import os
import signal
import sys
from pathlib import Path

VERSION = "1.2.0"
DEFAULT_MODEL = Path(__file__).resolve().parent / "models" / "yolov8n_int8.onnx"


def _configure_platform_env() -> None:
    """Cross-platform Qt env. Never force xcb on Windows/macOS."""
    os.environ.setdefault("QT_STYLE_OVERRIDE", "Fusion")
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")
    os.environ.setdefault("QT_AUTO_SCREEN_SCALE_FACTOR", "1")

    if sys.platform.startswith("linux"):
        os.environ["QT_OPENGL"] = "software"
        os.environ["QT_QUICK_BACKEND"] = "software"
        # GTK and portal themes can read a removed GNOME xsettings key and
        # abort during QApplication creation. The generic Qt theme avoids
        # those settings while keeping the app's cross-platform Fusion style.
        if os.environ.get("QT_QPA_PLATFORMTHEME", "") in (
            "", "gtk3", "gnome", "xdgdesktopportal"
        ):
            os.environ["QT_QPA_PLATFORMTHEME"] = "generic"
        # Software rendering avoids QPainter/QBackingStore crashes on Wayland,
        # while XWayland/XCB keeps clipboard and text input predictable on GNOME.
        os.environ["QT_QPA_PLATFORM"] = "xcb"
    elif sys.platform == "darwin":
        # Cocoa is default; leave QT_QPA_PLATFORM alone
        os.environ.pop("QT_QPA_PLATFORM", None) if os.environ.get("QT_QPA_PLATFORM") == "xcb" else None
    elif sys.platform == "win32":
        if os.environ.get("QT_QPA_PLATFORM") == "xcb":
            os.environ.pop("QT_QPA_PLATFORM", None)


def _parse(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    p = argparse.ArgumentParser(description="VectorZero V0-GIS", add_help=True)
    p.add_argument("--model", default=str(DEFAULT_MODEL), help="path to ONNX model")
    p.add_argument("--vault-dir", default=None, help="vault directory (default: ~/.v0gis)")
    p.add_argument("--wipe", action="store_true", help="securely wipe the vault and exit")
    p.add_argument("--quantize", nargs=2, metavar=("SRC", "DST"), help="dynamic INT8 quantisation")
    p.add_argument("--version", action="version", version=f"VectorZero {VERSION}")
    return p.parse_known_args(argv)


def _app_icon():
    """Window / taskbar icon. Looks in the PyInstaller bundle first, then next to the sources."""
    from qt_compat import QtGui

    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    path = base / "assets" / "icon-512.png"
    return QtGui.QIcon(str(path)) if path.is_file() else QtGui.QIcon()


def main(argv: list[str] | None = None) -> int:
    _configure_platform_env()

    argv = sys.argv[1:] if argv is None else argv
    args, qt_args = _parse(argv)
    if args.vault_dir:
        # logs and tile caches follow the vault, so the Kill-Switch removes them too
        os.environ["V0GIS_HOME"] = os.path.abspath(args.vault_dir)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    log = logging.getLogger("v0gis")

    if args.quantize:
        from ai_worker import quantize_to_int8

        quantize_to_int8(*args.quantize)
        print(f"quantised model written to {args.quantize[1]}")
        return 0

    if args.wipe:
        from secure_vault import default_root, wipe_vault_dir

        report = wipe_vault_dir(args.vault_dir or default_root())
        print("vault wiped:", report.summary())
        return 0 if report.clean else 2

    try:
        from qt_compat import QtCore, QtGui, QtWidgets
    except ImportError as e:
        print("Qt binding missing. Install: pip install PySide6", file=sys.stderr)
        # the PySide6 failure is the interesting one; PyQt6 is only the fallback
        cause = e.__context__ if e.__context__ is not None else e
        print(f"PySide6 import failed: {cause}", file=sys.stderr)
        if cause is not e:
            print(f"PyQt6 fallback failed: {e}", file=sys.stderr)
        return 1

    from secure_vault import default_root

    try:
        default_root().mkdir(parents=True, exist_ok=True)
        crash_file = open(default_root() / "native_crash.log", "a", buffering=1, encoding="utf-8")
        faulthandler.enable(crash_file)
    except Exception:
        faulthandler.enable()

    # Software-friendly defaults (Intel iGPU / VMs / weak laptops)
    fmt = QtGui.QSurfaceFormat()
    fmt.setSwapInterval(1)
    fmt.setSamples(0)
    QtGui.QSurfaceFormat.setDefaultFormat(fmt)

    try:
        QtWidgets.QApplication.setHighDpiScaleFactorRoundingPolicy(
            QtCore.Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
    except Exception:
        pass

    try:
        QtWidgets.QApplication.setAttribute(
            QtCore.Qt.ApplicationAttribute.AA_UseSoftwareOpenGL,
            True,
        )
    except Exception:
        pass
    app = QtWidgets.QApplication([sys.argv[0], *qt_args])
    try:
        signal.signal(signal.SIGINT, lambda _sig, _frame: app.quit())
    except Exception:
        pass
    app.setApplicationName("VectorZero")
    app.setOrganizationName("VectorZero")
    app.setStyle("Fusion")
    app.setWindowIcon(_app_icon())
    try:
        # Linux: ties the window to the installed org.vectorzero.V0GIS.desktop entry and its icon
        QtGui.QGuiApplication.setDesktopFileName("org.vectorzero.V0GIS")
    except Exception:
        pass
    try:
        app.setAttribute(QtCore.Qt.ApplicationAttribute.AA_DontCreateNativeWidgetSiblings, True)
    except Exception:
        pass

    log.info("startup phase: imports complete")
    try:
        from secure_vault import Vault
        from theme import ThemeManager
        from ui_window import MainWindow

        vault = Vault(args.vault_dir)
        log.info("startup phase: vault and theme")
        theme = ThemeManager(app, vault.prefs)
        log.info("startup phase: creating main window")
        window = MainWindow(vault, default_model=args.model, theme=theme)
        log.info("startup phase: main window created")
        app.aboutToQuit.connect(vault.close)
        window.setWindowTitle(f"VectorZero {VERSION}  \u00b7  V0-GIS")
        window.show()
        window.start_update_check(VERSION)
        log.info("startup phase: window shown, event loop starting")
        model_path = Path(args.model)
        if not model_path.is_file():
            log.warning("model not found at %s — use Download model in the app", model_path)
        return app.exec()
    except Exception as e:
        log.exception("startup failed")
        try:
            QtWidgets.QMessageBox.critical(
                None, "VectorZero — startup error",
                f"{type(e).__name__}: {e}\n\nSee terminal for details.",
            )
        except Exception:
            print(f"startup failed: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
